"""W3C section 6: stratified evaluation with a reference fixpoint path."""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from time import perf_counter
from uuid import uuid4

from sparql_rl.analysis import PreparedRuleSet
from sparql_rl.errors import ExpressionError
from sparql_rl.model import (
    AssignmentElement,
    FilterElement,
    GroupElement,
    NegationElement,
    Rule,
    RuleElement,
    TriplePatternElement,
    Variable,
)
from sparql_rl.rdf.io import DisjointGraphUnion, Graph, merge_triples
from sparql_rl.rdf.parser import IRI, BNode, Node, TripleTerm
from sparql_rl.rdf.terms import RDFTriple, is_rdf_triple, make_triple_term

from .aggregates import evaluate_aggregate
from .expressions import Context, ebv, evaluate
from .matcher import MatchGraph, SolutionMapping, graph_match


@dataclass
class EvaluationStats:
    """Work performed by the most recent inference or query."""

    base_triples: int = 0
    data_triples: int = 0
    inferred_triples: int = 0
    inference_seconds: float = 0.0
    rule_evaluations: int = 0
    triple_pattern_matches: int = 0
    rounds_per_stratum: list[int] = field(default_factory=list)


def evaluate_body(
    body: tuple[RuleElement, ...],
    evaluation_graph: MatchGraph,
    base_graph: Graph,
    solutions: list[SolutionMapping],
    context: Context,
    stats: EvaluationStats | None = None,
) -> list[SolutionMapping]:
    for element in body:
        if isinstance(element, TriplePatternElement):
            solutions = graph_match(evaluation_graph, element.pattern, solutions)
            if stats is not None:
                stats.triple_pattern_matches += len(solutions)
        elif isinstance(element, NegationElement):
            graph = base_graph if element.data_only else evaluation_graph
            solutions = [
                s
                for s in solutions
                if not evaluate_body(
                    element.body, graph, base_graph, [s], context, stats
                )
            ]
        elif isinstance(element, GroupElement):
            solutions = [
                result
                for solution in solutions
                for result in evaluate_group(
                    element, evaluation_graph, base_graph, solution, context, stats
                )
            ]
        else:
            updated = []
            for solution in solutions:
                try:
                    value = evaluate(element.expression, solution, context)
                    if isinstance(element, AssignmentElement):
                        updated.append({**solution, element.variable: value})
                    elif isinstance(element, FilterElement) and ebv(value):
                        updated.append(solution)
                except ExpressionError:
                    continue
            solutions = updated
    return solutions


def evaluate_group(
    group: GroupElement,
    graph: MatchGraph,
    base_graph: Graph,
    incoming: SolutionMapping,
    context: Context,
    stats: EvaluationStats | None = None,
) -> list[SolutionMapping]:
    keys = tuple(dict.fromkeys(group.keys))
    bound_keys = {key: incoming[key] for key in keys if key in incoming}
    rows = evaluate_body(group.body, graph, base_graph, [bound_keys], context, stats)
    groups: dict[tuple[Node, ...], list[SolutionMapping]] = {(): []} if not keys else {}
    for row in rows:
        key_values = tuple(row[key] for key in keys)
        groups.setdefault(key_values, []).append(row)
    results = []
    for key_values, members in groups.items():
        try:
            aggregates = {
                assignment.variable: evaluate_aggregate(assignment, members, context)
                for assignment in group.assignments
            }
        except ExpressionError:
            continue
        results.append({**incoming, **dict(zip(keys, key_values)), **aggregates})
    return results


def instantiate_head(
    rule: Rule, solutions: list[SolutionMapping]
) -> Iterator[RDFTriple]:
    for solution in solutions:
        blanks: dict[BNode, BNode] = {}

        def substitute(
            term: Node,
            solution: SolutionMapping = solution,
            blanks: dict[BNode, BNode] = blanks,
        ) -> Node:
            if isinstance(term, Variable):
                return solution[term]
            if isinstance(term, BNode):
                return blanks.setdefault(term, BNode(uuid4().hex))
            if isinstance(term, TripleTerm):
                s, p, o = (
                    substitute(term.subject),
                    substitute(term.predicate),
                    substitute(term.object),
                )
                if not isinstance(p, IRI):
                    raise ExpressionError("invalid instantiated triple term")
                return make_triple_term(s, p, o)
            return term

        for head in rule.head:
            try:
                s, p, o = (substitute(t) for t in head)
                triple = (s, p, o)
                if is_rdf_triple(triple):
                    yield triple
            except (ExpressionError, ValueError):
                continue


def delta_matches(
    body: tuple[TriplePatternElement, ...],
    graph: MatchGraph,
    delta: Graph,
    stats: EvaluationStats | None,
) -> Iterator[list[SolutionMapping]]:
    # Split the joins by the first pattern that matched a new triple.
    for pivot, element in enumerate(body):
        # Start with the delta to constrain the remaining patterns immediately.
        solutions = graph_match(delta, element.pattern, [{}])
        if stats is not None:
            stats.triple_pattern_matches += len(solutions)
        for i, pattern in enumerate(body):
            if not solutions:
                break
            if i == pivot:
                continue
            solutions = graph_match(
                graph,
                pattern.pattern,
                solutions,
                exclude=delta if i < pivot else None,
            )
            if stats is not None:
                stats.triple_pattern_matches += len(solutions)
        yield solutions


def evaluate_rules(
    prepared: PreparedRuleSet,
    base_graph: Graph,
    context: Context | None = None,
    *,
    stats: EvaluationStats | None = None,
    reference: bool = False,
) -> Graph:
    started = perf_counter() if stats is not None else 0.0
    data_graph = Graph(merge_triples((prepared.rule_set.data,)))
    inference_graph = Graph(t for t in data_graph if t not in base_graph)
    evaluation_graph = DisjointGraphUnion(base_graph, inference_graph)
    context = context or Context()
    if stats is not None:
        stats.base_triples = len(base_graph)
        stats.data_triples = len(data_graph)
        stats.inferred_triples = 0
        stats.rule_evaluations = 0
        stats.triple_pattern_matches = 0
        stats.rounds_per_stratum.clear()

    def run(rule: Rule) -> bool:
        if stats is not None:
            stats.rule_evaluations += 1
        graph = base_graph if rule.data_only else evaluation_graph
        solutions = evaluate_body(
            rule.body, graph, base_graph, [{}], context.for_rule(rule.base_iri), stats
        )
        fresh = {
            t: None
            for t in instantiate_head(rule, solutions)
            if t not in evaluation_graph
        }
        inference_graph.update(fresh)
        return bool(fresh)

    for stratum in prepared.stratification:
        for rule in stratum.once:
            run(rule)
        plans = tuple(
            (rule, tuple(e for e in rule.body if isinstance(e, TriplePatternElement)))
            for rule in stratum.general
        )
        if not reference and all(len(body) == len(rule.body) for rule, body in plans):
            rounds = 0
            delta: Graph | None = None
            while plans:
                rounds += 1
                fresh = Graph()
                for rule, body in plans:
                    if delta is not None and (rule.data_only or not body):
                        continue
                    if stats is not None:
                        stats.rule_evaluations += 1
                    batches: Iterable[list[SolutionMapping]]
                    if delta is None:
                        graph = base_graph if rule.data_only else evaluation_graph
                        batches = (
                            evaluate_body(
                                rule.body, graph, base_graph, [{}], context, stats
                            ),
                        )
                    else:
                        batches = delta_matches(body, evaluation_graph, delta, stats)
                    for solutions in batches:
                        for triple in instantiate_head(rule, solutions):
                            if triple not in evaluation_graph:
                                fresh.add(triple)
                if not fresh:
                    break
                inference_graph.update(fresh)
                delta = fresh
        else:
            rounds = 0
            while stratum.general:
                rounds += 1
                changed = False
                for rule in stratum.general:
                    changed = run(rule) or changed
                if not changed:
                    break
        if stats is not None:
            stats.rounds_per_stratum.append(rounds)
    if stats is not None:
        stats.inferred_triples = len(inference_graph)
        stats.inference_seconds = perf_counter() - started
    return inference_graph

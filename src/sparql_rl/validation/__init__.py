"""W3C section 4.2: sequential variable scope and blank node validation."""

from sparql_rl.errors import WellFormednessError
from sparql_rl.model import (
    AssignmentElement,
    GroupElement,
    NegationElement,
    RuleElement,
    RuleSet,
    TriplePatternElement,
    Variable,
    variables,
)
from sparql_rl.rdf.parser import BNode, Node, TripleTerm


def blank_nodes(term: Node) -> set[BNode]:
    if isinstance(term, BNode):
        return {term}
    if isinstance(term, TripleTerm):
        return (
            blank_nodes(term.subject)
            | blank_nodes(term.predicate)
            | blank_nodes(term.object)
        )
    return set()


def validate_body(
    body: tuple[RuleElement, ...], defined: set[Variable]
) -> set[Variable]:
    return _validate_sequence(body, defined, set(), set())[0]


def _validate_sequence(
    body: tuple[RuleElement, ...],
    defined: set[Variable],
    in_use: set[Variable],
    previous_blanks: set[BNode],
) -> tuple[set[Variable], set[Variable]]:
    defined = defined.copy()
    in_use = in_use.copy()
    block_blanks: set[BNode] = set()
    for element in body:
        if isinstance(element, TriplePatternElement):
            names = variables(element.pattern)
            if names & in_use:
                raise WellFormednessError(
                    "triple pattern reuses out-of-scope variables"
                )
            defined.update(names)
            for term in element.pattern:
                block_blanks.update(blank_nodes(term))
            if block_blanks & previous_blanks:
                raise WellFormednessError(
                    "blank node label reused across triple pattern blocks"
                )
            continue

        previous_blanks.update(block_blanks)
        block_blanks.clear()
        if isinstance(element, NegationElement):
            inner, inner_use = _validate_sequence(
                element.body, defined, in_use, previous_blanks
            )
            in_use.update((inner | inner_use) - defined)
        elif isinstance(element, GroupElement):
            keys = set(element.keys)
            inner, inner_use = _validate_sequence(
                element.body, defined & keys, in_use | (defined - keys), previous_blanks
            )
            if keys - inner:
                raise WellFormednessError(
                    "GROUP keys must be defined by the group pattern or the outer body"
                )
            for assignment in element.assignments:
                if assignment.variable in defined | in_use | inner | inner_use:
                    raise WellFormednessError(
                        f"GROUP reuses ?{assignment.variable.value}"
                    )
                if assignment.argument is not None and assignment.argument not in inner:
                    raise WellFormednessError("aggregate argument is out of scope")
                defined.add(assignment.variable)
            defined.update(keys)
            in_use.update((inner | inner_use) - defined)
        else:
            missing = variables(element.expression) - defined
            if missing:
                raise WellFormednessError(
                    "variables used before definition: "
                    + ", ".join(sorted(v.value for v in missing))
                )
            if isinstance(element, AssignmentElement):
                if element.variable in defined | in_use:
                    raise WellFormednessError(f"SET reuses ?{element.variable.value}")
                defined.add(element.variable)
    previous_blanks.update(block_blanks)
    return defined, in_use


def validate_rules(rule_set: RuleSet) -> None:
    for index, rule in enumerate(rule_set.rules):
        try:
            defined = validate_body(rule.body, set())
            if variables(rule.head) - defined:
                raise WellFormednessError(
                    "head contains variables not defined by the body"
                )
        except WellFormednessError as error:
            raise WellFormednessError(
                f"{rule.source or '<rules>'}: rule {rule.identifier or index + 1}: {error}"
            ) from error

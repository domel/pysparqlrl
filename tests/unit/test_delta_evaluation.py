from random import Random

import pytest

from sparql_rl import IRI, EvaluationStats, infer, parse_rules, prepare_rules
from sparql_rl.evaluation.engine import evaluate_rules
from sparql_rl.rdf.canonical import isomorphic
from sparql_rl.rdf.io import parse_data

PREFIX = "PREFIX : <urn:delta:>\n"
TRANSITIVE = """
    RULE { ?s :reach ?o } WHERE { ?s :edge ?o }
    RULE { ?s :reach ?o } WHERE { ?s :reach ?m . ?m :reach ?o }
"""


@pytest.mark.parametrize("seed", range(8))
def test_recursive_joins_agree_with_reference(seed):
    random = Random(seed)
    rules = [
        *TRANSITIVE.strip().splitlines(),
        "RULE { ?s :marked ?s } WHERE { ?s :reach ?s }",
        "RULE { ?s :join ?o } WHERE { ?s ?p ?m . ?m ?p ?o . ?o :tag :yes }",
    ]
    random.shuffle(rules)
    prepared = prepare_rules(parse_rules(PREFIX + "\n".join(rules)))
    data = (
        PREFIX
        + ":n0 :tag :yes . :n4 :tag :yes . "
        + " ".join(
            f":n{s} :edge :n{o} ."
            for s in range(5)
            for o in range(5)
            if random.random() < 0.3
        )
    )
    base = parse_data(data)
    assert set(evaluate_rules(prepared, base)) == set(
        evaluate_rules(prepared, base, reference=True)
    )


def test_deltas_respect_strata_and_ground_graph():
    prepared = prepare_rules(
        parse_rules(
            PREFIX
            + TRANSITIVE
            + """
        DATA { :b :edge :c }
        RULE { ?s :ground ?o } WHERE GROUND { ?s :edge ?o }
        RULE { ?o :report [ :count ?n ] }
        WHERE {
            :a :reach ?o
            NOT { ?o :reach :c }
            GROUP BY ?o { ?s :reach ?o } [ ?n := COUNT(*) ]
        }
    """
        )
    )
    base = parse_data(PREFIX + ":a :edge :b .")
    result = evaluate_rules(prepared, base)
    assert isomorphic(result, evaluate_rules(prepared, base, reference=True))
    assert (IRI("urn:delta:a"), IRI("urn:delta:ground"), IRI("urn:delta:b")) in result
    assert (
        IRI("urn:delta:b"),
        IRI("urn:delta:ground"),
        IRI("urn:delta:c"),
    ) not in result
    assert len(result) == 7


def test_recursive_chain_needs_fewer_matches():
    prepared = prepare_rules(
        parse_rules(
            PREFIX
            + """
        RULE { ?s :reach ?o } WHERE { ?s :edge ?o }
        RULE { ?s :reach ?o } WHERE { ?s :reach ?m . ?m :edge ?o }
    """
        )
    )
    n = 20
    base = parse_data(PREFIX + "\n".join(f":n{i} :edge :n{i + 1} ." for i in range(n)))
    delta_stats, reference_stats = EvaluationStats(), EvaluationStats()
    delta = infer(prepared, base, stats=delta_stats)
    reference = evaluate_rules(prepared, base, stats=reference_stats, reference=True)
    assert set(delta) == set(reference)
    assert delta_stats.inferred_triples == n * (n + 1) // 2
    assert delta_stats.triple_pattern_matches < reference_stats.triple_pattern_matches
    assert len(base) == n

import pytest

from sparql_rl.analysis import build_dependency_graph, stratify
from sparql_rl.analysis.dependency import Label, compatible
from sparql_rl.errors import StratificationError, WellFormednessError
from sparql_rl.model import Variable
from sparql_rl.rdf.parser import IRI
from sparql_rl.syntax.parser import parse_rules
from sparql_rl.validation import validate_rules

P = "PREFIX : <urn:example:> "


@pytest.mark.parametrize(
    "body,head",
    [
        ("?s :p ?o FILTER(?x > 1)", "?s :out ?o"),
        ("?s :p ?o SET(?s := 1)", "?s :out ?o"),
        ("?s :p ?o SET(?x := ?unbound)", "?s :out ?o"),
        ("?s :p ?o NOT {?s :p ?x}", "?s :out ?x"),
        ("?s :p ?o NOT {FILTER(?x > 0) ?s :p ?x}", "?s :out ?o"),
    ],
)
def test_variable_flow(body, head):
    rules = parse_rules(P + f"RULE {{{head}}} WHERE {{{body}}}")
    with pytest.raises(WellFormednessError):
        validate_rules(rules)


def test_repeated_variables_in_compatibility():
    x = Variable("x")
    assert not compatible(
        (x, IRI("urn:p"), x), (IRI("urn:a"), IRI("urn:p"), IRI("urn:b"))
    )
    assert compatible((x, IRI("urn:p"), x), (IRI("urn:a"), IRI("urn:p"), IRI("urn:a")))


def test_closed_cycle():
    rules = parse_rules(P + "RULE {?x :p ?y} WHERE {?x :p ?y SET(?z := 1)}")
    graph = build_dependency_graph(rules)
    assert graph.edges == ((0, 0, Label.CLOSED),)
    with pytest.raises(StratificationError):
        stratify(rules, graph)


def test_data_matching_has_no_runtime_dependencies():
    rules = parse_rules(P + "RULE {?x :p ?v} WHERE GROUND {?x :p ?o SET(?v := 1)}")
    assert not build_dependency_graph(rules).edges


def test_head_blank_node_cannot_generate_an_iri():
    from sparql_rl.rdf.parser import BNode

    assert not compatible(
        (IRI("urn:fixed"), IRI("urn:p"), Variable("v")),
        (BNode("fresh"), IRI("urn:p"), IRI("urn:o")),
    )


def test_distinct_head_blank_nodes_cannot_match_one_pattern_variable():
    rules = parse_rules(P + "RULE { _:a :p _:b } WHERE { ?x :p ?x }")
    assert not build_dependency_graph(rules).edges


def test_group_has_no_dependency_on_head_that_cannot_generate_rdf():
    rules = parse_rules(
        P + "RULE { 1 :p ?n } WHERE { GROUP { ?s :p ?o } [ ?n := COUNT(*) ] }"
    )
    graph = build_dependency_graph(rules)
    assert not graph.edges
    stratify(rules, graph)


def test_anonymous_blank_node_cannot_collide_with_explicit_label_before_dot():
    rules = parse_rules(
        P + "RULE { :s :out :o } WHERE { [] :p :v FILTER(true) :s :q _:genid0. }"
    )
    validate_rules(rules)


def test_unification_rejects_recursive_triple_term_substitution():
    from sparql_rl.rdf.parser import TripleTerm

    x, y = Variable("x"), Variable("y")
    assert not compatible(
        (x, IRI("urn:p"), x),
        (y, IRI("urn:p"), TripleTerm(y, IRI("urn:q"), IRI("urn:o"))),
    )

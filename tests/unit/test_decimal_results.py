import pytest

from sparql_rl import IRI, Literal, infer
from sparql_rl.rdf.parser import XSD_NS


@pytest.mark.parametrize(
    "expression, expected",
    [
        ("0.0000001 + 0.0000001", "0.0000002"),
        ("(0.0000001 + 0.0000001) * 2", "0.0000004"),
        ("1 / 10000000", "0.0000001"),
        ("ABS(-0.0000001)", "0.0000001"),
        ('SECONDS("2026-01-01T00:00:00.0000001Z"^^xsd:dateTime)', "0.0000001"),
    ],
)
def test_small_decimal_rule_results(expression, expected):
    rules = f"""
        PREFIX xsd: <{XSD_NS}>
        RULE {{ <urn:s> <urn:p> ?v }} WHERE {{ SET(?v := {expression}) }}
    """
    assert set(infer(rules)) == {
        (IRI("urn:s"), IRI("urn:p"), Literal(expected, datatype=XSD_NS + "decimal"))
    }


def test_group_sum_keeps_small_decimal_usable():
    rules = """
        RULE { <urn:s> <urn:p> ?v }
        WHERE {
            GROUP { <urn:s> <urn:input> ?x } [ ?sum := SUM(?x) ]
            SET(?v := ?sum * 2)
        }
    """
    data = "<urn:s> <urn:input> 0.0000001, 0.0000002 ."
    assert set(infer(rules, data)) == {
        (IRI("urn:s"), IRI("urn:p"), Literal("0.0000006", datatype=XSD_NS + "decimal"))
    }

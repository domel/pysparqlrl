"""SPARQL set functions for GROUP assignments."""

from sparql_rl.errors import ExpressionError
from sparql_rl.model import AggregateAssignment, Expression
from sparql_rl.rdf.parser import IRI, BNode, Literal, Node, TripleTerm

from .expressions import Context, ebv, evaluate, literal
from .matcher import SolutionMapping

_TERM_ORDER = {BNode: 0, IRI: 1, Literal: 2, TripleTerm: 3}


def _precedes(left: Node, right: Node, context: Context) -> bool:
    left_rank, right_rank = _TERM_ORDER[type(left)], _TERM_ORDER[type(right)]
    if left_rank != right_rank:
        return left_rank < right_rank
    if isinstance(left, IRI) and isinstance(right, IRI):
        return left.value < right.value
    if isinstance(left, Literal) and isinstance(right, Literal):
        try:
            return ebv(evaluate(Expression("<", (left, right)), {}, context))
        except ExpressionError:
            # SPARQL leaves the order of incomparable literals unspecified.
            return False
    return False


def evaluate_aggregate(
    assignment: AggregateAssignment, rows: list[SolutionMapping], context: Context
) -> Node:
    argument = assignment.argument
    if argument is None:
        count = (
            len({frozenset(row.items()) for row in rows})
            if assignment.distinct
            else len(rows)
        )
        return literal(count)

    values = [row[argument] for row in rows]
    if assignment.function == "COUNT":
        return literal(len(set(values)) if assignment.distinct else len(values))
    if assignment.function == "SUM":
        total: Node = literal(0)
        for value in values:
            total = evaluate(Expression("+", (total, value)), {}, context)
        return total

    if not values:
        raise ExpressionError(f"{assignment.function} requires a nonempty group")
    result = values[0]
    for value in values[1:]:
        left, right = (
            (value, result) if assignment.function == "MIN" else (result, value)
        )
        if _precedes(left, right, context):
            result = value
    return result

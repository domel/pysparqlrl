"""SPARQL-RL recursive descent grammar and ordered abstract syntax."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from sparql_rl.model import (
    AggregateAssignment,
    AssignmentElement,
    Expression,
    FilterElement,
    GroupElement,
    NegationElement,
    Rule,
    RuleElement,
    RuleSet,
    TriplePatternElement,
    Variable,
)
from sparql_rl.rdf.parser import (
    IRI,
    XSD_NS,
    BNode,
    Literal,
    Node,
    Triple,
    TripleTerm,
    TurtleParser,
    is_keyword_ci_with_extra_boundary,
    skip_ws_comments,
)
from sparql_rl.spec_version import SUPPORTED_VERSION_LABELS

BUILTINS = {
    "STR",
    "LANG",
    "LANGMATCHES",
    "LANGDIR",
    "DATATYPE",
    "IRI",
    "URI",
    "STRLANG",
    "STRLANGDIR",
    "STRDT",
    "BNODE",
    "UUID",
    "STRUUID",
    "ABS",
    "CEIL",
    "FLOOR",
    "ROUND",
    "CONCAT",
    "SUBSTR",
    "STRLEN",
    "REPLACE",
    "UCASE",
    "LCASE",
    "ENCODE_FOR_URI",
    "CONTAINS",
    "STRSTARTS",
    "STRENDS",
    "STRBEFORE",
    "STRAFTER",
    "REGEX",
    "YEAR",
    "MONTH",
    "DAY",
    "HOURS",
    "MINUTES",
    "SECONDS",
    "TIMEZONE",
    "TZ",
    "NOW",
    "IF",
    "SAMETERM",
    "ISIRI",
    "ISURI",
    "ISBLANK",
    "ISLITERAL",
    "ISNUMERIC",
    "HASLANG",
    "HASLANGDIR",
    "ISTRIPLE",
    "TRIPLE",
    "SUBJECT",
    "PREDICATE",
    "OBJECT",
}


@dataclass(frozen=True)
class Path(IRI):
    steps: tuple[tuple[IRI, bool], ...] = ()


class RuleParser(TurtleParser):
    def __init__(self, text: str, source: str = "<rules>", base_iri: str | None = None):
        super().__init__(text, source, base_iri)
        self.document_iri = base_iri
        self.context = "data"
        self.counter = 0
        self.path_allowed = True
        if any(0xD800 <= ord(c) <= 0xDFFF for c in text):
            self.scanner.error("Unicode surrogate is not permitted")

    def ws(self) -> None:
        skip_ws_comments(self.scanner)

    def keyword(self, word: str) -> bool:
        self.ws()
        if not is_keyword_ci_with_extra_boundary(self.scanner, word, "{}()<>?$*\"'"):
            return False
        for _ in word:
            self.scanner.advance()
        self.ws()
        return True

    def expect(self, token: str) -> None:
        self.ws()
        self.scanner.expect(token)
        self.ws()

    def fresh(self) -> Variable:
        self.counter += 1
        return Variable(f"@path{self.counter}")

    def parse_iri_ref_turtle(self) -> str:
        iri = super().parse_iri_ref_turtle()
        if not urlsplit(iri).scheme:
            self.scanner.error("relative IRI requires a base IRI")
        return iri

    def parse_var_or_iri(self) -> IRI:
        if self.scanner.peek() in ("?", "$"):
            if self.context == "data":
                self.scanner.error("variables are not allowed in DATA")
            self.scanner.advance()
            match = re.match(
                r"(?:[^\W\d]|\d)[\w\u00b7\u0300-\u036f\u203f-\u2040]*",
                self.scanner.text[self.scanner.i :],
            )
            if match is None:
                self.scanner.error("expected variable name")
            name = match.group()
            for _ in name:
                self.scanner.advance()
            return Variable(name)
        return super().parse_iri()

    def parse_object(self) -> Node:
        if self.scanner.peek() in ("?", "$"):
            return self.parse_var_or_iri()
        for word in ("true", "false"):
            if self.keyword(word):
                return Literal(word, datatype=XSD_NS + "boolean")
        return super().parse_object()

    def parse_tt_subject(self) -> Node:
        if self.context == "expression" and self.scanner.startswith("<<("):
            self.scanner.error(
                "nested triple term is not permitted as expression triple subject"
            )
        return self.parse_tt_object()

    def parse_tt_object(self) -> Node:
        if self.scanner.startswith("<<") and not self.scanner.startswith("<<("):
            self.scanner.error("reified syntax is not allowed inside a triple term")
        if self.scanner.peek() == "[":
            if self.context == "expression":
                self.scanner.error("blank nodes are not expression terms")
            return self.parse_rt_empty_blank_node()
        if self.scanner.peek() == "(":
            self.scanner.error("collections are not triple-term components")
        if self.context == "expression" and self.scanner.startswith("_:"):
            self.scanner.error("blank nodes are not expression terms")
        return self.parse_object()

    def parse_rt_object(self) -> Node:
        if self.scanner.peek() in ("?", "$"):
            return self.parse_var_or_iri()
        return super().parse_rt_object()

    def parse_iri_or_blanknode(self) -> IRI | BNode:
        if self.scanner.peek() in ("?", "$"):
            return self.parse_var_or_iri()
        return super().parse_iri_or_blanknode()

    def parse_rt_subject(self) -> Node:
        return self.parse_rt_object()

    def parse_triple_term(self) -> TripleTerm:
        previous = self.path_allowed
        self.path_allowed = False
        try:
            return super().parse_triple_term()
        finally:
            self.path_allowed = previous

    def constraint(self) -> Expression | Node:
        # W3C [16]-[18]: FILTER accepts a bracketed expression or function call.
        if self.scanner.consume("("):
            value = self.expression()
            self.expect(")")
            return value
        value = self.expression(6)
        if not isinstance(value, Expression) or value.operator.startswith("unary"):
            self.scanner.error("FILTER requires parentheses or a function call")
        return value

    def parse_subject(self) -> Node:
        return self.parse_object()

    def can_start_iri_or_blanknode(self) -> bool:
        return self.scanner.peek() in ("?", "$") or super().can_start_iri_or_blanknode()

    def can_start_verb(self) -> bool:
        return self.scanner.peek() in ("?", "$", "^", "(") or super().can_start_verb()

    def parse_pairs_structure(self, terminators: tuple[str, ...], allow_a_verb: bool):
        return super().parse_pairs_structure(terminators + ("}",), allow_a_verb)

    def simple_verb(self, allow_a: bool) -> IRI:
        if self.scanner.peek() in ("?", "$"):
            return self.parse_var_or_iri()
        return super().parse_verb(allow_a)

    def parse_verb(self, allow_a: bool) -> IRI:
        # W3C [72]-[75]: finite inverse and sequence paths.
        if not self.path_allowed or self.context not in ("body", "negation", "group"):
            return self.simple_verb(allow_a)
        steps: list[tuple[IRI, bool]] = []
        while True:
            self.ws()
            reverse = self.scanner.consume("^")
            self.ws()
            if self.scanner.consume("("):
                nested = self.parse_verb(allow_a)
                self.expect(")")
                part = (
                    list(nested.steps)
                    if isinstance(nested, Path)
                    else [(nested, False)]
                )
            else:
                part = [(self.simple_verb(allow_a), False)]
            if reverse:
                part = [(p, not inv) for p, inv in reversed(part)]
            steps.extend(part)
            self.ws()
            if not self.scanner.consume("/"):
                break
        if any(isinstance(p, Variable) for p, inverse in steps) and (
            len(steps) != 1 or steps[0][1]
        ):
            self.scanner.error("variables cannot be used inside property paths")
        if len(steps) == 1 and not steps[0][1]:
            return steps[0][0]
        return Path("@path", tuple(steps))

    def emit(self, subject: Node, predicate: IRI, obj: Node) -> None:
        if not isinstance(predicate, Path):
            super().emit(subject, predicate, obj)
            return
        current = subject
        for index, (p, inverse) in enumerate(predicate.steps):
            end = obj if index == len(predicate.steps) - 1 else self.fresh()
            if inverse:
                super().emit(end, p, current)
            else:
                super().emit(current, p, end)
            current = end

    def document(self) -> RuleSet:
        # W3C [1] RuleSet, [2]-[10] prologue, [11] Rule.
        rules = []
        data: list[Triple] = []
        imports = []
        self.ws()
        while not self.scanner.eof():
            if self.scanner.peek() == "@":
                self.scanner.error("Turtle directives are not rule-set directives")
            if self.keyword("VERSION"):
                if self.parse_version_specifier() not in SUPPORTED_VERSION_LABELS:
                    self.scanner.error("unsupported VERSION")
            elif self.parse_directive_if_present():
                pass
            elif self.keyword("IMPORTS"):
                imports.append(self.parse_iri().value)
            elif self.keyword("DATA"):
                elements = self.block("data")
                data.extend(
                    e.pattern for e in elements if isinstance(e, TriplePatternElement)
                )
            elif self.keyword("RULE"):
                self.context = "head"
                identifier = None if self.scanner.peek() == "{" else self.parse_iri()
                head = self.block("head")
                if not self.keyword("WHERE"):
                    self.scanner.error("expected WHERE")
                data_only = self.keyword("GROUND")
                body = self.block("body")
                rules.append(
                    Rule(
                        tuple(
                            e.pattern
                            for e in head
                            if isinstance(e, TriplePatternElement)
                        ),
                        body,
                        data_only,
                        identifier,
                        self.scanner.source,
                        self.base_iri,
                    )
                )
            else:
                self.scanner.error("expected prologue, RULE or DATA")
            self.ws()
        return RuleSet(tuple(rules), tuple(data), tuple(imports), self.document_iri)

    def block(self, context: str) -> tuple[RuleElement, ...]:
        previous = self.context
        self.context = context
        self.expect("{")
        elements: list[RuleElement] = []
        while not self.scanner.consume("}"):
            self.ws()
            if context in ("body", "negation", "group") and self.keyword("FILTER"):
                elements.append(FilterElement(self.constraint()))
            elif context == "body" and self.keyword("NOT"):
                data_only = self.keyword("GROUND")
                elements.append(NegationElement(self.block("negation"), data_only))
            elif context == "body" and self.keyword("GROUP"):
                elements.append(self.group())
            elif context in ("body", "group") and self.keyword("SET"):
                self.expect("(")
                variable = self.require_variable()
                self.expect(":=")
                expression = self.expression()
                self.expect(")")
                elements.append(AssignmentElement(variable, expression))
            else:
                start = len(self.triples)
                self.parse_triples_statement()
                elements.extend(TriplePatternElement(t) for t in self.triples[start:])
                del self.triples[start:]
                self.ws()
                if (
                    self.scanner.peek() != "}"
                    and not self.scanner.consume(".")
                    and not any(
                        is_keyword_ci_with_extra_boundary(self.scanner, word, "(")
                        for word in ("FILTER", "SET", "NOT", "GROUP")
                    )
                ):
                    self.scanner.error("expected '.' between triple patterns")
            self.ws()
            if elements and not isinstance(elements[-1], TriplePatternElement):
                self.scanner.consume(".")
            self.ws()
        self.context = previous
        self.ws()
        return tuple(elements)

    def require_variable(self) -> Variable:
        self.ws()
        if self.scanner.peek() not in ("?", "$"):
            self.scanner.error("expected variable")
        variable = self.parse_var_or_iri()
        assert isinstance(variable, Variable)
        return variable

    def group(self) -> GroupElement:
        keys = []
        if self.keyword("BY"):
            keys.append(self.require_variable())
            self.ws()
            while self.scanner.peek() in ("?", "$"):
                keys.append(self.require_variable())
                self.ws()
        body = self.block("group")
        self.expect("[")
        assignments = []
        if not self.scanner.consume("]"):
            while True:
                variable = self.require_variable()
                self.expect(":=")
                function = next(
                    (
                        name
                        for name in ("COUNT", "MIN", "MAX", "SUM")
                        if self.keyword(name)
                    ),
                    None,
                )
                if function is None:
                    self.scanner.error("expected COUNT, MIN, MAX or SUM")
                assert function is not None
                self.expect("(")
                distinct = function == "COUNT" and self.keyword("DISTINCT")
                argument = (
                    None
                    if function == "COUNT" and self.scanner.consume("*")
                    else self.require_variable()
                )
                self.expect(")")
                assignments.append(
                    AggregateAssignment(variable, function, argument, distinct)
                )
                if not self.scanner.consume(","):
                    break
            self.expect("]")
        return GroupElement(tuple(keys), body, tuple(assignments))

    def expression(self, minimum: int = 0) -> Expression | Node:
        self.ws()
        if self.scanner.peek() in ("!", "+", "-"):
            unary_op = self.scanner.advance()
            left: Expression | Node = Expression(
                "unary" + unary_op, (self.expression(6),)
            )
        elif self.scanner.consume("("):
            left = self.expression()
            self.expect(")")
        else:
            mark = self.scanner.mark()
            match = re.match(
                r"[A-Za-z_][A-Za-z_0-9]*", self.scanner.text[self.scanner.i :]
            )
            if match:
                for _ in match.group():
                    self.scanner.advance()
                self.ws()
            builtin = bool(match and self.scanner.peek() == "(")
            self.scanner.reset(mark)
            if builtin and match:
                name = match.group().upper()
                if name not in BUILTINS:
                    self.scanner.error(f"unsupported built-in {name}")
                for _ in match.group():
                    self.scanner.advance()
                arguments = self.arguments()
                count = len(arguments)
                allowed = {
                    "NOW": {0},
                    "UUID": {0},
                    "STRUUID": {0},
                    "BNODE": {0, 1},
                    "SUBSTR": {2, 3},
                    "REPLACE": {3, 4},
                    "REGEX": {2, 3},
                    "IF": {3},
                    "STRLANGDIR": {3},
                    "TRIPLE": {3},
                }
                binary = {
                    "LANGMATCHES",
                    "CONTAINS",
                    "STRSTARTS",
                    "STRENDS",
                    "STRBEFORE",
                    "STRAFTER",
                    "STRLANG",
                    "STRDT",
                    "SAMETERM",
                }
                if name != "CONCAT" and count not in allowed.get(
                    name, {2} if name in binary else {1}
                ):
                    self.scanner.error(f"invalid argument count for {name}")
                left = Expression(name, arguments)
            else:
                if (
                    self.scanner.peek() == "["
                    or self.scanner.startswith("_:")
                    or (
                        self.scanner.startswith("<<")
                        and not self.scanner.startswith("<<(")
                    )
                ):
                    self.scanner.error("invalid expression term")
                previous = self.context
                self.context = "expression"
                try:
                    left = self.parse_object()
                finally:
                    self.context = previous
                self.ws()
                if (
                    isinstance(left, IRI)
                    and not isinstance(left, Variable)
                    and self.scanner.peek() == "("
                ):
                    left = Expression(left.value, self.arguments())
        precedence = {
            "||": 1,
            "&&": 2,
            "=": 3,
            "!=": 3,
            "<": 3,
            ">": 3,
            "<=": 3,
            ">=": 3,
            "+": 4,
            "-": 4,
            "*": 5,
            "/": 5,
        }
        relational_seen = False
        while True:
            self.ws()
            mark = self.scanner.mark()
            membership = None
            if minimum <= 3:
                if self.keyword("IN"):
                    membership = "IN"
                elif self.keyword("NOT"):
                    if not self.keyword("IN"):
                        self.scanner.error("expected IN")
                    membership = "NOT IN"
            if membership:
                if relational_seen:
                    self.scanner.error("only one relational operator is permitted")
                relational_seen = True
                left = Expression(membership, (left, *self.arguments()))
                continue
            self.scanner.reset(mark)
            op = next(
                (
                    x
                    for x in (
                        "||",
                        "&&",
                        "!=",
                        "<=",
                        ">=",
                        "=",
                        "<",
                        ">",
                        "+",
                        "-",
                        "*",
                        "/",
                    )
                    if self.scanner.startswith(x)
                ),
                None,
            )
            if op is None or precedence[op] < minimum:
                break
            if precedence[op] == 3:
                if relational_seen:
                    self.scanner.error(
                        "chained relational operators require parentheses"
                    )
                relational_seen = True
            self.scanner.consume(op)
            left = Expression(op, (left, self.expression(precedence[op] + 1)))
        return left

    def arguments(self) -> tuple[Expression | Node, ...]:
        self.expect("(")
        args = []
        if self.scanner.consume(")"):
            return ()
        while True:
            args.append(self.expression())
            self.ws()
            if self.scanner.consume(")"):
                return tuple(args)
            self.expect(",")


def parse_rules(
    text: str,
    *,
    base_iri: str | None = None,
    source_name: str | None = None,
    document_iri: str | None = None,
) -> RuleSet:
    parser = RuleParser(text, source_name or "<rules>", base_iri)
    if document_iri is not None:
        parser.document_iri = document_iri
    return parser.document()

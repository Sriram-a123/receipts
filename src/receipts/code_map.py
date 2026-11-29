"""Which function does a line of Python belong to?

WHAT this file does
    `function_spans(source)` reads a Python file and lists every function and
    method in it, with the first and last line it covers and a readable name,
    for example "StreamResponse.last_modified#setter".
    `enclosing_function(spans, line)` returns the name of the innermost function
    containing a line, or "<module>" for lines outside any function (imports,
    class attributes, constants).

WHY it exists
    Step 1 builds the test map, "which tests run which function", from coverage
    data that is recorded per LINE. Step 2 finds which lines a pull request
    changed. Both must turn lines into the same function names, so that step 3
    can look the changed functions up in the map. This file is that shared rule.

WHY this particular way
    - Python's own parser (ast) gives exact start and end lines for every
      function, including async functions and functions nested inside others.
      A text search for "def" would get decorators, nesting and multi-line
      signatures wrong.
    - Decorator lines count as part of their function (they are written right
      above it and belong to it).
    - A property's getter and setter have the same name in the source
      ("last_modified" twice). Merging them would make step 3 choose the
      getter's tests for a change to the setter, so the setter and deleter get
      a suffix: "#setter", "#deleter".
    - Nested functions are named like Python's own __qualname__:
      "outer.<locals>.inner".

EXAMPLE
    spans = function_spans(open("aiohttp/web_response.py").read())
    enclosing_function(spans, 412)  -> "StreamResponse.last_modified#setter"
    enclosing_function(spans, 3)    -> "<module>"
"""

from __future__ import annotations

import ast
from typing import NamedTuple

MODULE = "<module>"


class Span(NamedTuple):
    start: int  # first line, including decorators
    end: int  # last line
    name: str  # readable qualified name, e.g. "StreamResponse.last_modified#setter"


def _accessor_suffix(function: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    """'#setter' or '#deleter' for property accessors, '' for everything else."""
    for decorator in function.decorator_list:
        if isinstance(decorator, ast.Attribute) and decorator.attr in ("setter", "deleter"):
            return f"#{decorator.attr}"
    return ""


def function_spans(source: str) -> list[Span]:
    """Every function and method in the source, with its line range and name.

    Source that does not parse (a pull request with a syntax error) has no known functions: every line of it
    is outside functions, so each step takes its safe side (step 3 runs the whole file's tests).
    """
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):  # ValueError: a NUL byte in the source
        return []
    spans: list[Span] = []

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([d.lineno for d in child.decorator_list] + [child.lineno])
                spans.append(
                    Span(
                        start, child.end_lineno or child.lineno, prefix + child.name + _accessor_suffix(child)
                    )
                )
                visit(child, f"{prefix}{child.name}.<locals>.")
            elif isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            else:
                # Functions can sit inside if/try/with blocks; keep looking with the same prefix.
                visit(child, prefix)

    visit(tree, "")
    return spans


def enclosing_function(spans: list[Span], line: int) -> str:
    """The innermost function containing the line, or "<module>"."""
    best: Span | None = None
    for span in spans:
        if span.start <= line <= span.end and (best is None or span.end - span.start < best.end - best.start):
            best = span
    return best.name if best else MODULE

#!/usr/bin/env python3
"""Static linter for recurring q/kdb+ defect patterns."""

from __future__ import annotations

import argparse
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = Path("src/q")
DEFAULT_BASELINE = Path("tests/tools/q_lint_baseline.txt")

WHERE_RE = re.compile(r"\bwhere\b")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
CALLABLE_IDENT_RE = re.compile(r"\.?[A-Za-z_][A-Za-z0-9_.]*")
FREE_IMPLICIT_RE = re.compile(r"(?<![A-Za-z0-9_.`])([xyz])(?![A-Za-z0-9_.])")
NOT_PREFIX_RE = re.compile(r"^not(?=\s|\()")
MINMAX_RE = re.compile(r"(?<![A-Za-z0-9_.`])(?:min|max)\s*\[")
AT_APPLY_RE = re.compile(r"@\s*\[")
NAMESPACE_RE = re.compile(r"^\\d\s+(\.[A-Za-z0-9_.]*)\s*$")
ASSIGN_RE = re.compile(r"(?<![A-Za-z0-9_.`])(\.?[A-Za-z_][A-Za-z0-9_.]*)\s*(::?)(?![=:])")
QSQL_SELECT_RE = re.compile(r"\b(?:select|exec|update)\b")
QSQL_FROM_RE = re.compile(r"\bfrom\b")
TABLE_LITERAL_RE = re.compile(r"^\(\s*\[")
SEQUENTIAL_BLOCK_KEYWORDS = frozenset({"if", "do", "while"})

OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}
CLOSERS = frozenset(")]}")
EQ_PREV_DISALLOWED = frozenset("<>~!:=")
EQ_NEXT_DISALLOWED = frozenset("=:")

UNARY_BUILTINS = frozenset(
    {
        "abs", "all", "any", "asc", "asin", "acos", "atan", "attr", "avg",
        "ceiling", "cols", "cos", "count", "deltas", "desc", "dev", "differ",
        "distinct", "enlist", "eval", "exit", "exp", "fills", "first", "flip",
        "floor", "get", "group", "hclose", "hopen", "hsym", "iasc", "idesc",
        "inv", "key", "last", "load", "log", "lower", "ltrim", "max", "maxs",
        "md5", "med", "meta", "min", "mins", "neg", "next", "not", "null",
        "parse", "prd", "prds", "prev", "rank", "ratios", "raze", "read0",
        "read1", "reciprocal", "reval", "reverse", "rtrim", "save", "sdev",
        "show", "signum", "sin", "sqrt", "string", "sum", "sums", "svar",
        "system", "tables", "tan", "til", "trim", "type", "ungroup", "upper",
        "value", "var", "views", "where", ".j.j", ".j.k", ".Q.chk", ".Q.id",
        ".Q.s", ".Q.s1", ".Q.ty", ".Q.v", ".Q.V",
    }
)

BINARY_BUILTINS = frozenset(
    {
        "+", "-", "*", "%", "=", "<", ">", "<=", ">=", "<>", "~", ",", "#",
        "_", "$", "!", "?", "@", ".", "&", "|", "aj", "aj0", "asof", "bin",
        "binr", "cor", "cov", "cross", "cut", "div", "ema", "except", "ij",
        "in", "insert", "inter", "lj", "like", "lsq", "mavg", "mcount",
        "mdev", "mmax", "mmin", "mmu", "mod", "msum", "pj", "rotate", "scov",
        "set", "ss", "ssr", "sublist", "sv", "uj", "union", "upsert", "vs",
        "wavg", "within", "wj", "wj1", "wsum", "xasc", "xbar", "xcol",
        "xcols", "xdesc", "xgroup", "xkey", "xprev", "xrank", ".Q.dpft",
        ".Q.en", ".Q.par",
    }
)


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    text: str


def _mask_line_code(line: str) -> str:
    """Replace string literals and line comments with spaces, preserving offsets."""
    chars = list(line)
    in_string = False
    escaped = False
    for idx, ch in enumerate(chars):
        if in_string:
            chars[idx] = " "
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            chars[idx] = " "
        elif ch == "/" and (idx == 0 or line[idx - 1] in " \t"):
            for rest in range(idx, len(chars)):
                chars[rest] = " "
            break
    return "".join(chars)


def _mask_q_source(lines: list[str]) -> tuple[str, int | None]:
    """Mask comments and strings; return (masked_text, unclosed_block_line)."""
    masked: list[str] = []
    block_open_line: int | None = None
    for line_no, raw in enumerate(lines, start=1):
        stripped = raw.strip()
        if block_open_line is not None:
            masked.append(" " * len(raw))
            if stripped == "\\":
                block_open_line = None
        elif stripped == "/":
            block_open_line = line_no
            masked.append(" " * len(raw))
        else:
            masked.append(_mask_line_code(raw))
    return "\n".join(masked), block_open_line


def _find_matching_bracket(text: str, open_pos: int) -> int | None:
    """Return index of the bracket closing text[open_pos], or None."""
    stack: list[str] = []
    for pos in range(open_pos, len(text)):
        ch = text[pos]
        if ch in OPEN_TO_CLOSE:
            stack.append(OPEN_TO_CLOSE[ch])
        elif ch in CLOSERS:
            if not stack or stack[-1] != ch:
                return None
            stack.pop()
            if not stack:
                return pos
    return None


def _split_top_level(segment: str, delimiter: str) -> list[tuple[int, str]]:
    """Split segment on delimiter at bracket depth 0, returning (offset, part) pairs."""
    parts: list[tuple[int, str]] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(segment):
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS and depth > 0:
            depth -= 1
        elif ch == delimiter and depth == 0:
            parts.append((start, segment[start:idx]))
            start = idx + 1
    parts.append((start, segment[start:]))
    return parts


def _split_top_level_semicolons(segment: str) -> list[str]:
    return [part for _, part in _split_top_level(segment, ";")]


def _strip_outer_parens(expr: str) -> str:
    """Trim whitespace and redundant outer matching parentheses."""
    text = expr.strip()
    while text.startswith("(") and text.endswith(")"):
        if _find_matching_bracket(text, 0) != len(text) - 1:
            break
        text = text[1:-1].strip()
    return text


def _unwrap_outer_parens_with_offset(expr: str, offset: int) -> tuple[str, int]:
    """Peel whitespace and redundant outer parens while preserving start offset."""
    start = 0
    end = len(expr)
    while True:
        while start < end and expr[start].isspace():
            start += 1
        while end > start and expr[end - 1].isspace():
            end -= 1
        if (
            start < end
            and expr[start] == "("
            and expr[end - 1] == ")"
            and _find_matching_bracket(expr, start) == end - 1
        ):
            start += 1
            end -= 1
            continue
        break
    return expr[start:end], offset + start


def _where_clause_end(text: str, start: int) -> int:
    """Find the end offset of a qSQL where clause starting at start."""
    depth = 0
    for pos in range(start, len(text)):
        ch = text[pos]
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS:
            if depth == 0:
                return pos
            depth -= 1
        elif depth == 0 and (
            ch == ";"
            or (ch == "\n" and pos + 1 < len(text) and text[pos + 1] not in " \t\n")
        ):
            return pos
    return len(text)


def _line_number(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _strip_nested_braces(body: str) -> str:
    """Replace nested {...} blocks with spaces so inner implicit params do not leak."""
    out: list[str] = []
    pos = 0
    while pos < len(body):
        if body[pos] == "{":
            close_pos = _find_matching_bracket(body, pos)
            if close_pos is not None:
                out.append(" " * (close_pos - pos + 1))
                pos = close_pos + 1
                continue
        out.append(body[pos])
        pos += 1
    return "".join(out)


def _lambda_params(lambda_expr: str) -> set[str]:
    """Return parameter names bound by a q lambda expression '{...}'."""
    body = lambda_expr[1:-1].lstrip()
    if body.startswith("["):
        close_pos = _find_matching_bracket(body, 0)
        if close_pos is not None:
            header = body[1:close_pos].strip()
            if not header:
                return set()
            return {p.strip() for p in _split_top_level_semicolons(header) if p.strip()}
    flat_body = _strip_nested_braces(body)
    implicit = {m.group(1) for m in FREE_IMPLICIT_RE.finditer(flat_body)}
    if "z" in implicit:
        return {"x", "y", "z"}
    if "y" in implicit:
        return {"x", "y"}
    return {"x"}


def _lambda_arity(lambda_expr: str) -> int:
    """Return arity of a q lambda expression '{...}'."""
    return len(_lambda_params(lambda_expr))


def _namespace_by_line(orig_lines: list[str]) -> list[str]:
    ns_by_line: list[str] = []
    current_ns = "."
    for line in orig_lines:
        code_part = line.split(" /", 1)[0].strip()
        ns_match = NAMESPACE_RE.match(code_part)
        if ns_match:
            current_ns = ns_match.group(1)
        ns_by_line.append(current_ns)
    return ns_by_line


def _collect_bracket_spans(
    masked: str,
) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    """Return (lambda_spans, group_spans) of matched {...} and (...)/[...] pairs."""
    lambda_spans: list[tuple[int, int]] = []
    group_spans: list[tuple[int, int]] = []
    stack: list[tuple[str, int]] = []
    for pos, ch in enumerate(masked):
        if ch in OPEN_TO_CLOSE:
            stack.append((OPEN_TO_CLOSE[ch], pos))
        elif ch in CLOSERS and stack and stack[-1][0] == ch:
            expected, open_pos = stack.pop()
            if expected == "}":
                lambda_spans.append((open_pos, pos))
            else:
                group_spans.append((open_pos, pos))
    return lambda_spans, group_spans


def _innermost_lambda(
    pos: int, lambda_spans: list[tuple[int, int]]
) -> tuple[int, int] | None:
    best: tuple[int, int] | None = None
    for span in lambda_spans:
        if span[0] < pos < span[1] and (
            best is None or (span[1] - span[0]) < (best[1] - best[0])
        ):
            best = span
    return best


def _enclosing_groups(
    pos: int,
    scope: tuple[int, int] | None,
    group_spans: list[tuple[int, int]],
) -> frozenset[tuple[int, int]]:
    return frozenset(
        span
        for span in group_spans
        if span[0] < pos < span[1]
        and (scope is None or (span[0] > scope[0] and span[1] < scope[1]))
    )


def _is_non_variable_colon(
    masked: str,
    assign_start: int,
    scope: tuple[int, int] | None,
    groups: frozenset[tuple[int, int]],
) -> bool:
    """Return True for table-literal columns or qSQL select/exec/update aliases."""
    paren_groups = [g for g in groups if masked[g[0]] == "("]
    if paren_groups:
        innermost_paren = min(paren_groups, key=lambda g: g[1] - g[0])
        if TABLE_LITERAL_RE.match(masked[innermost_paren[0] : innermost_paren[1] + 1]):
            return True
    floor = scope[0] + 1 if scope is not None else 0
    stmt_start = floor
    for pos in range(assign_start - 1, floor - 1, -1):
        ch = masked[pos]
        if ch in ";{([})]" or (
            ch == "\n" and pos + 1 < len(masked) and masked[pos + 1] not in " \t\n"
        ):
            stmt_start = pos + 1
            break
    prefix = masked[stmt_start:assign_start]
    return bool(QSQL_SELECT_RE.search(prefix) and not QSQL_FROM_RE.search(prefix))


@dataclass(frozen=True)
class _Assignment:
    pos: int
    name: str
    scope: tuple[int, int] | None
    is_local: bool
    global_key: str | None
    rhs: str
    enclosing_groups: frozenset[tuple[int, int]]


def _static_rhs_arity(rhs: str) -> tuple[bool, int | None, str | None]:
    """Return (resolved, arity, alias_name) for an assignment RHS expression."""
    expr = _strip_outer_parens(rhs)
    if not expr:
        return True, None, None
    if (
        expr.startswith("{")
        and expr.endswith("}")
        and _find_matching_bracket(expr, 0) == len(expr) - 1
    ):
        return True, _lambda_arity(expr), None
    if expr in UNARY_BUILTINS:
        return True, 1, None
    if expr in BINARY_BUILTINS:
        return True, 2, None
    if CALLABLE_IDENT_RE.fullmatch(expr):
        return False, None, expr
    return True, None, None


def _merge_arity(
    table: dict[str, int | None], key: str, value: int | None
) -> None:
    if key not in table:
        table[key] = value
    elif table[key] != value:
        table[key] = None


def _merge_qualified_table(
    target: dict[str, int | None], source: dict[str, int | None]
) -> None:
    for key, value in source.items():
        if key.startswith("."):
            _merge_arity(target, key, value)


@dataclass(frozen=True)
class _FileScopeIndex:
    ns_by_line: list[str]
    lambda_spans: list[tuple[int, int]]
    group_spans: list[tuple[int, int]]
    global_assignments: list[_Assignment]
    globals_all: dict[str, int | None]
    locals_by_scope: dict[tuple[int, int], list[_Assignment]]


def _build_file_scope_index(orig_lines: list[str], masked: str) -> _FileScopeIndex:
    ns_by_line = _namespace_by_line(orig_lines)
    lambda_spans, group_spans = _collect_bracket_spans(masked)
    global_assignments: list[_Assignment] = []
    locals_by_scope: dict[tuple[int, int], list[_Assignment]] = {}

    for match in ASSIGN_RE.finditer(masked):
        pos = match.start()
        name = match.group(1)
        op = match.group(2)
        scope = _innermost_lambda(pos, lambda_spans)
        groups = _enclosing_groups(pos, scope, group_spans)
        if _is_non_variable_colon(masked, pos, scope, groups):
            continue
        rhs_end = _where_clause_end(masked, match.end())
        rhs = masked[match.end() : rhs_end].strip()
        is_local = scope is not None and op == ":" and "." not in name
        global_key: str | None = None
        if not is_local:
            ns = ns_by_line[_line_number(masked, pos) - 1]
            if name.startswith("."):
                global_key = name
            elif ns != ".":
                global_key = f"{ns}.{name}"
            else:
                global_key = name
        assignment = _Assignment(
            pos=pos,
            name=name,
            scope=scope,
            is_local=is_local,
            global_key=global_key,
            rhs=rhs,
            enclosing_groups=groups,
        )
        if is_local:
            assert scope is not None
            locals_by_scope.setdefault(scope, []).append(assignment)
        else:
            global_assignments.append(assignment)

    globals_all: dict[str, int | None] = {}
    for assignment in global_assignments:
        assert assignment.global_key is not None
        resolved, arity, alias = _static_rhs_arity(assignment.rhs)
        if not resolved and alias is not None:
            ns = ns_by_line[_line_number(masked, assignment.pos) - 1]
            alias_key = (
                alias if alias.startswith(".") else (f"{ns}.{alias}" if ns != "." else alias)
            )
            arity = globals_all.get(alias_key)
        _merge_arity(globals_all, assignment.global_key, arity)

    return _FileScopeIndex(
        ns_by_line=ns_by_line,
        lambda_spans=lambda_spans,
        group_spans=group_spans,
        global_assignments=global_assignments,
        globals_all=globals_all,
        locals_by_scope=locals_by_scope,
    )


def _is_sequential_block_open(masked: str, open_pos: int) -> bool:
    """Return True if masked[open_pos] opens an if/do/while sequential block."""
    if masked[open_pos] != "[":
        return False
    end = open_pos
    while end > 0 and masked[end - 1] in " \t":
        end -= 1
    start = end
    while start > 0 and (masked[start - 1].isalnum() or masked[start - 1] in "_.`"):
        start -= 1
    return masked[start:end] in SEQUENTIAL_BLOCK_KEYWORDS


def _sequential_container(
    masked: str,
    first_pos: int,
    second_pos: int,
    scope: tuple[int, int] | None,
    group_spans: list[tuple[int, int]],
) -> tuple[int, int]:
    """Return (start, end) of innermost sequential block enclosing both positions."""
    best = scope if scope is not None else (-1, len(masked))
    for g_start, g_end in group_spans:
        if (
            g_start < first_pos
            and second_pos < g_end
            and (scope is None or (g_start > scope[0] and g_end < scope[1]))
            and _is_sequential_block_open(masked, g_start)
            and (g_end - g_start) < (best[1] - best[0])
        ):
            best = (g_start, g_end)
    return best


def _has_statement_boundary_between(
    masked: str,
    start_pos: int,
    end_pos: int,
    container: tuple[int, int],
    *,
    allow_newline_boundary: bool,
) -> bool:
    """Return True if a depth-0 statement separator occurs in container between positions."""
    c_start, c_end = container
    if not (c_start < start_pos < end_pos < c_end):
        return True
    depth = 0
    for pos in range(c_start + 1, end_pos):
        ch = masked[pos]
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS and depth > 0:
            depth -= 1
        elif (
            pos > start_pos
            and depth == 0
            and (
                ch == ";"
                or (
                    allow_newline_boundary
                    and ch == "\n"
                    and pos + 1 < len(masked)
                    and masked[pos + 1] not in " \t\n"
                )
            )
        ):
            return True
    return False


def _resolve_global_at_top_level(
    key: str,
    call_pos: int,
    call_groups: frozenset[tuple[int, int]],
    masked: str,
    scope_index: _FileScopeIndex,
    shared_qualified: dict[str, int | None],
) -> int | None:
    seen = False
    value: int | None = None
    for assignment in scope_index.global_assignments:
        if assignment.global_key != key or assignment.scope is not None:
            continue
        resolved, arity, alias = _static_rhs_arity(assignment.rhs)
        if not resolved and alias is not None:
            ns = scope_index.ns_by_line[_line_number(masked, assignment.pos) - 1]
            alias_key = (
                alias if alias.startswith(".") else (f"{ns}.{alias}" if ns != "." else alias)
            )
            arity = scope_index.globals_all.get(alias_key)
        if assignment.pos < call_pos:
            if assignment.enclosing_groups <= call_groups:
                seen = True
                value = arity
            elif not seen or value != arity:
                seen = True
                value = None
        elif (
            seen
            and value != arity
            and not _has_statement_boundary_between(
                masked,
                call_pos,
                assignment.pos,
                _sequential_container(
                    masked, call_pos, assignment.pos, None, scope_index.group_spans
                ),
                allow_newline_boundary=True,
            )
        ):
            value = None
    if seen:
        return value
    if key in scope_index.globals_all:
        return scope_index.globals_all[key]
    if key.startswith("."):
        return shared_qualified.get(key)
    return None


def _resolve_callable_arity(
    func_expr: str,
    call_pos: int,
    masked: str,
    scope_index: _FileScopeIndex,
    shared_qualified: dict[str, int | None],
) -> int | None:
    """Establish arity of the callable passed to @[f; ...; h] at call_pos, or None."""
    expr = _strip_outer_parens(func_expr)
    if not expr:
        return None
    if (
        expr.startswith("{")
        and expr.endswith("}")
        and _find_matching_bracket(expr, 0) == len(expr) - 1
    ):
        return _lambda_arity(expr)
    if expr in UNARY_BUILTINS:
        return 1
    if expr in BINARY_BUILTINS:
        return 2
    if not CALLABLE_IDENT_RE.fullmatch(expr):
        return None

    scope = _innermost_lambda(call_pos, scope_index.lambda_spans)
    call_ns = scope_index.ns_by_line[_line_number(masked, call_pos) - 1]
    call_groups = _enclosing_groups(call_pos, scope, scope_index.group_spans)

    def _resolve_global(key: str) -> int | None:
        if scope is None:
            return _resolve_global_at_top_level(
                key, call_pos, call_groups, masked, scope_index, shared_qualified
            )
        if key in scope_index.globals_all:
            return scope_index.globals_all[key]
        if key.startswith("."):
            return shared_qualified.get(key)
        return None

    if expr.startswith("."):
        return _resolve_global(expr)

    if scope is not None:
        local_env: dict[str, int | None] = {
            param: None for param in _lambda_params(masked[scope[0] : scope[1] + 1])
        }
        for assignment in scope_index.locals_by_scope.get(scope, ()):
            resolved, arity, alias = _static_rhs_arity(assignment.rhs)
            if not resolved and alias is not None:
                if alias.startswith("."):
                    arity = _resolve_global(alias)
                elif alias in local_env:
                    arity = local_env[alias]
                else:
                    alias_key = f"{call_ns}.{alias}" if call_ns != "." else alias
                    arity = _resolve_global(alias_key)
            if assignment.pos < call_pos:
                if assignment.enclosing_groups <= call_groups:
                    local_env[assignment.name] = arity
                elif assignment.name not in local_env or local_env[assignment.name] != arity:
                    local_env[assignment.name] = None
            elif assignment.name not in local_env or (
                local_env[assignment.name] != arity
                and not _has_statement_boundary_between(
                    masked,
                    call_pos,
                    assignment.pos,
                    _sequential_container(
                        masked, call_pos, assignment.pos, scope, scope_index.group_spans
                    ),
                    allow_newline_boundary=False,
                )
            ):
                local_env[assignment.name] = None
        if expr in local_env:
            return local_env[expr]

    global_key = f"{call_ns}.{expr}" if call_ns != "." else expr
    return _resolve_global(global_key)


def _is_multi_arg_tuple(arg: str) -> bool:
    stripped = arg.strip()
    while stripped.startswith("(") and stripped.endswith(")"):
        if _find_matching_bracket(stripped, 0) != len(stripped) - 1:
            return False
        inner = stripped[1:-1].strip()
        if len(_split_top_level_semicolons(inner)) > 1:
            return True
        stripped = inner
    return False


def _iter_top_level_eqs(expr: str) -> list[int]:
    """Return indices of standalone '=' operators at bracket depth 0."""
    positions: list[int] = []
    depth = 0
    for idx, ch in enumerate(expr):
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS and depth > 0:
            depth -= 1
        elif ch == "=" and depth == 0:
            prev_ch = expr[idx - 1] if idx > 0 else ""
            next_ch = expr[idx + 1] if idx + 1 < len(expr) else ""
            if prev_ch not in EQ_PREV_DISALLOWED and next_ch not in EQ_NEXT_DISALLOWED:
                positions.append(idx)
    return positions


def _peel_boolean_lhs_prefix(lhs: str) -> str:
    """Return the subexpression after the last top-level '&' or '|' on the LHS of '='."""
    depth = 0
    split_pos: int | None = None
    for idx, ch in enumerate(lhs):
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS and depth > 0:
            depth -= 1
        elif ch in "&|" and depth == 0 and (idx + 1 >= len(lhs) or lhs[idx + 1] != ":"):
            split_pos = idx
    return lhs[split_pos + 1 :] if split_pos is not None else lhs


def _iter_top_level_paren_groups(expr: str) -> list[tuple[int, str]]:
    """Return (inner_offset, inner_text) for each top-level '(...)' group in expr."""
    groups: list[tuple[int, str]] = []
    pos = 0
    while pos < len(expr):
        if expr[pos] == "(":
            close_pos = _find_matching_bracket(expr, pos)
            if close_pos is not None:
                groups.append((pos + 1, expr[pos + 1 : close_pos]))
                pos = close_pos + 1
                continue
        pos += 1
    return groups


def _check_where_expr(expr: str, offset: int, masked: str, hit_lines: set[int]) -> None:
    """Check one where-clause predicate (and nested parenthesized sub-predicates)."""
    text, base = _unwrap_outer_parens_with_offset(expr, offset)
    not_match = NOT_PREFIX_RE.match(text)
    if not_match:
        text, base = _unwrap_outer_parens_with_offset(
            text[not_match.end() :], base + not_match.end()
        )
    for eq_idx in _iter_top_level_eqs(text):
        lhs_raw = _peel_boolean_lhs_prefix(text[:eq_idx]).lstrip()
        lhs_not = NOT_PREFIX_RE.match(lhs_raw)
        if lhs_not:
            lhs_raw = lhs_raw[lhs_not.end() :]
        lhs = _strip_outer_parens(lhs_raw)
        rhs = _strip_outer_parens(text[eq_idx + 1 :])
        if IDENT_RE.fullmatch(lhs) and IDENT_RE.fullmatch(rhs) and lhs == rhs:
            hit_lines.add(_line_number(masked, base + eq_idx))
    for inner_rel, inner_text in _iter_top_level_paren_groups(text):
        _check_where_expr(inner_text, base + inner_rel, masked, hit_lines)


def _check_where_self_compare(
    display_path: str, masked: str, orig_lines: list[str]
) -> list[Finding]:
    hit_lines: set[int] = set()
    for where_match in WHERE_RE.finditer(masked):
        clause_start = where_match.end()
        clause_end = _where_clause_end(masked, clause_start)
        clause = masked[clause_start:clause_end]
        for rel_offset, predicate in _split_top_level(clause, ","):
            _check_where_expr(predicate, clause_start + rel_offset, masked, hit_lines)
    return [
        Finding(display_path, line_no, "where-self-compare", orig_lines[line_no - 1].strip())
        for line_no in sorted(hit_lines)
    ]


def _check_two_arg_minmax(
    display_path: str, masked: str, orig_lines: list[str]
) -> list[Finding]:
    seen_lines: set[int] = set()
    findings: list[Finding] = []
    for match in MINMAX_RE.finditer(masked):
        open_pos = match.end() - 1
        close_pos = _find_matching_bracket(masked, open_pos)
        if close_pos is None:
            continue
        inner = masked[open_pos + 1 : close_pos]
        if len(_split_top_level_semicolons(inner)) > 1:
            line_no = _line_number(masked, match.start())
            if line_no not in seen_lines:
                seen_lines.add(line_no)
                findings.append(
                    Finding(display_path, line_no, "two-arg-minmax", orig_lines[line_no - 1].strip())
                )
    return findings


def _check_unary_protected_apply(
    display_path: str,
    masked: str,
    orig_lines: list[str],
    scope_index: _FileScopeIndex,
    shared_qualified: dict[str, int | None],
) -> list[Finding]:
    seen_lines: set[int] = set()
    findings: list[Finding] = []
    for match in AT_APPLY_RE.finditer(masked):
        open_pos = match.end() - 1
        close_pos = _find_matching_bracket(masked, open_pos)
        if close_pos is None:
            continue
        parts = _split_top_level_semicolons(masked[open_pos + 1 : close_pos])
        if len(parts) != 3 or not _is_multi_arg_tuple(parts[1]):
            continue
        arity = _resolve_callable_arity(
            parts[0], match.start(), masked, scope_index, shared_qualified
        )
        if arity is not None and arity >= 2:
            line_no = _line_number(masked, match.start())
            if line_no not in seen_lines:
                seen_lines.add(line_no)
                findings.append(
                    Finding(
                        display_path,
                        line_no,
                        "unary-protected-apply",
                        orig_lines[line_no - 1].strip(),
                    )
                )
    return findings


def _load_repo_qualified_arities() -> tuple[dict[str, int | None], set[Path]]:
    """Index qualified global definitions (.ns.fn) under src/q for cross-file lookup."""
    src_q = REPO_ROOT / DEFAULT_TARGET
    if not src_q.is_dir():
        return {}, set()
    qualified: dict[str, int | None] = {}
    indexed: set[Path] = set()
    for child in sorted(src_q.rglob("*.q")):
        resolved = child.resolve()
        indexed.add(resolved)
        orig_lines = child.read_text(encoding="utf-8", errors="replace").splitlines()
        masked, _ = _mask_q_source(orig_lines)
        scope_index = _build_file_scope_index(orig_lines, masked)
        _merge_qualified_table(qualified, scope_index.globals_all)
    return qualified, indexed


def lint_file(
    path: Path,
    display_path: str,
    extra_arities: dict[str, int | None] | None = None,
) -> list[Finding]:
    orig_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    masked, unclosed_line = _mask_q_source(orig_lines)
    scope_index = _build_file_scope_index(orig_lines, masked)
    shared_qualified = dict(extra_arities) if extra_arities else {}

    findings: list[Finding] = []
    if unclosed_line is not None:
        findings.append(
            Finding(
                display_path,
                unclosed_line,
                "unclosed-block-comment",
                orig_lines[unclosed_line - 1].strip(),
            )
        )
    findings.extend(_check_where_self_compare(display_path, masked, orig_lines))
    findings.extend(_check_two_arg_minmax(display_path, masked, orig_lines))
    findings.extend(
        _check_unary_protected_apply(
            display_path, masked, orig_lines, scope_index, shared_qualified
        )
    )
    findings.sort(key=lambda item: (item.path, item.line, item.rule))
    return findings


def _format_display_path(file_path: Path, root: Path) -> str:
    try:
        return file_path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return file_path.as_posix()


def _collect_q_files(raw_paths: list[str], cwd: Path) -> list[tuple[Path, str]]:
    collected: list[tuple[Path, str]] = []
    for raw in raw_paths:
        target = Path(raw)
        resolved = target if target.is_absolute() else cwd / target
        if resolved.is_dir():
            for child in sorted(resolved.rglob("*.q")):
                display = (
                    child.as_posix()
                    if target.is_absolute()
                    else _format_display_path(child, cwd)
                )
                collected.append((child, display))
        else:
            display = raw if target.is_absolute() else _format_display_path(resolved, cwd)
            collected.append((resolved, display))
    return collected


def _load_baseline(baseline_path: Path) -> Counter[tuple[str, str, str]]:
    counts: Counter[tuple[str, str, str]] = Counter()
    for line_no, raw in enumerate(baseline_path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = raw.split(":", 2)
        if len(parts) != 3:
            raise ValueError(f"Invalid baseline line {line_no} in {baseline_path}: {raw!r}")
        counts[(parts[0], parts[1], parts[2])] += 1
    return counts


def _compare_with_baseline(
    findings: list[Finding], baseline_counts: Counter[tuple[str, str, str]]
) -> tuple[list[Finding], list[tuple[str, str, str]]]:
    remaining = Counter(baseline_counts)
    unexpected: list[Finding] = []
    for finding in findings:
        key = (finding.path, finding.rule, finding.text)
        if remaining[key] > 0:
            remaining[key] -= 1
        else:
            unexpected.append(finding)
    stale: list[tuple[str, str, str]] = []
    for key, count in sorted(remaining.items()):
        stale.extend([key] * count)
    return unexpected, stale


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Static linter for q/kdb+ source files.")
    parser.add_argument("paths", nargs="*", help="Files or directories to lint (default: src/q).")
    parser.add_argument("--baseline", type=Path, default=None, help="Baseline file of known hits.")
    parser.add_argument(
        "--no-baseline",
        action="store_true",
        help="Disable the default baseline when linting src/q.",
    )
    args = parser.parse_args(argv)

    cwd = Path.cwd()
    using_default_target = not args.paths
    raw_paths = args.paths if args.paths else [DEFAULT_TARGET.as_posix()]

    baseline_path = args.baseline
    if baseline_path is None and using_default_target and not args.no_baseline:
        baseline_path = cwd / DEFAULT_BASELINE

    files = _collect_q_files(raw_paths, cwd)
    shared_arities, indexed_paths = _load_repo_qualified_arities()
    for file_path, _ in files:
        resolved_path = file_path.resolve()
        if resolved_path in indexed_paths:
            continue
        indexed_paths.add(resolved_path)
        orig_lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        masked, _ = _mask_q_source(orig_lines)
        scope_index = _build_file_scope_index(orig_lines, masked)
        _merge_qualified_table(shared_arities, scope_index.globals_all)

    all_findings: list[Finding] = []
    for file_path, display_path in files:
        all_findings.extend(lint_file(file_path, display_path, shared_arities))
    all_findings.sort(key=lambda item: (item.path, item.line, item.rule))

    if baseline_path is None:
        for finding in all_findings:
            sys.stdout.write(f"{finding.path}:{finding.line}:{finding.rule}\n")
        return 1 if all_findings else 0

    baseline_counts = _load_baseline(baseline_path)
    unexpected, stale = _compare_with_baseline(all_findings, baseline_counts)
    for finding in unexpected:
        sys.stdout.write(f"{finding.path}:{finding.line}:{finding.rule}\n")
    for path_str, rule, text in stale:
        sys.stderr.write(f"stale baseline: {path_str}:{rule}:{text}\n")
    return 1 if (unexpected or stale) else 0


if __name__ == "__main__":
    raise SystemExit(main())

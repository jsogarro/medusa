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
FREE_IMPLICIT_RE = re.compile(r"(?<![A-Za-z0-9_.`])([xyz])(?![A-Za-z0-9_.])")
NOT_PREFIX_RE = re.compile(r"^not(?=\s|\()")
MINMAX_RE = re.compile(r"(?<![A-Za-z0-9_.`])(?:min|max)\s*\[")
AT_APPLY_RE = re.compile(r"@\s*\[")
NAMESPACE_RE = re.compile(r"^\\d\s+(\.[A-Za-z0-9_.]*)\s*$")
FUNC_DEF_RE = re.compile(r"(?<![A-Za-z0-9_.`])(\.?[A-Za-z_][A-Za-z0-9_.]*)\s*::?\s*\{")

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
        "key", "last", "load", "log", "lower", "ltrim", "max", "maxs", "md5",
        "med", "meta", "min", "mins", "neg", "next", "not", "null", "parse",
        "prd", "prds", "prev", "rank", "ratios", "raze", "read0", "read1",
        "reciprocal", "reval", "reverse", "rtrim", "save", "sdev", "show",
        "signum", "sin", "sqrt", "string", "sum", "sums", "svar", "system",
        "tables", "tan", "til", "trim", "type", "ungroup", "upper", "value",
        "var", "views", "where", ".j.j", ".j.k", ".Q.id", ".Q.s", ".Q.s1",
        ".Q.ty", ".Q.v", ".Q.V",
    }
)

BINARY_BUILTINS = frozenset(
    {
        "+", "-", "*", "%", "=", "<", ">", "<=", ">=", "<>", "~", ",", "#",
        "_", "$", "!", "?", "@", ".", "&", "|", "aj", "aj0", "asof", "bin",
        "binr", "cor", "cov", "cross", "cut", "div", "dot", "ema", "except",
        "ij", "in", "insert", "inter", "inv", "lj", "like", "lsq", "mavg",
        "mcount", "mdev", "mmax", "mmin", "mmu", "mod", "msum", "pj", "rotate",
        "scov", "set", "ss", "ssr", "sublist", "sv", "uj", "union", "upsert",
        "vs", "wavg", "within", "wj", "wj1", "wsum", "xasc", "xbar", "xcol",
        "xcols", "xdesc", "xgroup", "xkey", "xprev", "xrank", ".Q.chk",
        ".Q.dpft", ".Q.en", ".Q.par",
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


def _lambda_arity(lambda_expr: str) -> int:
    """Return arity of a q lambda expression '{...}'."""
    body = lambda_expr[1:-1].lstrip()
    if body.startswith("["):
        close_pos = _find_matching_bracket(body, 0)
        if close_pos is not None:
            header = body[1:close_pos].strip()
            if not header:
                return 0
            return len(_split_top_level_semicolons(header))
    flat_body = _strip_nested_braces(body)
    implicit = {m.group(1) for m in FREE_IMPLICIT_RE.finditer(flat_body)}
    if "z" in implicit:
        return 3
    if "y" in implicit:
        return 2
    return 1


def _index_file_arities(orig_lines: list[str], masked: str) -> dict[str, int]:
    """Collect function name -> arity definitions from a single q file."""
    ns_by_line: list[str] = []
    current_ns = "."
    for line in orig_lines:
        code_part = line.split(" /", 1)[0].strip()
        ns_match = NAMESPACE_RE.match(code_part)
        if ns_match:
            current_ns = ns_match.group(1)
        ns_by_line.append(current_ns)

    arities: dict[str, int] = {}
    for match in FUNC_DEF_RE.finditer(masked):
        brace_pos = match.end() - 1
        close_pos = _find_matching_bracket(masked, brace_pos)
        if close_pos is None:
            continue
        name = match.group(1)
        arity = _lambda_arity(masked[brace_pos : close_pos + 1])
        arities[name] = arity
        ns = ns_by_line[_line_number(masked, match.start()) - 1]
        if ns != "." and not name.startswith("."):
            arities[f"{ns}.{name}"] = arity
    return arities


def _resolve_callable_arity(func_expr: str, known_arities: dict[str, int]) -> int | None:
    """Establish arity of the callable passed to @[f; ...; h], or None if unknown."""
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
    return known_arities.get(expr)


def _is_multi_arg_tuple(arg: str) -> bool:
    stripped = arg.strip()
    if not stripped.startswith("(") or not stripped.endswith(")"):
        return False
    close_pos = _find_matching_bracket(stripped, 0)
    if close_pos != len(stripped) - 1:
        return False
    return len(_split_top_level_semicolons(stripped[1:-1])) > 1


def _find_top_level_eq(expr: str) -> int | None:
    """Return index of first standalone '=' at bracket depth 0, or None."""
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
                return idx
    return None


def _peel_boolean_lhs_prefix(lhs: str) -> str:
    """For '(pred) & col' on the LHS of '=', return 'col' while leaving arithmetic intact."""
    depth = 0
    split_pos: int | None = None
    for idx, ch in enumerate(lhs):
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS and depth > 0:
            depth -= 1
        elif ch in "&|" and depth == 0 and lhs[:idx].rstrip().endswith(")"):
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
    eq_idx = _find_top_level_eq(text)
    if eq_idx is not None:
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
    display_path: str, masked: str, orig_lines: list[str], known_arities: dict[str, int]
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
        arity = _resolve_callable_arity(parts[0], known_arities)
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


def _load_repo_qualified_arities() -> dict[str, int]:
    """Index qualified function definitions (.ns.fn) under src/q for cross-file lookup."""
    src_q = REPO_ROOT / DEFAULT_TARGET
    if not src_q.is_dir():
        return {}
    qualified: dict[str, int] = {}
    for child in sorted(src_q.rglob("*.q")):
        orig_lines = child.read_text(encoding="utf-8", errors="replace").splitlines()
        masked, _ = _mask_q_source(orig_lines)
        qualified.update(
            {
                name: arity
                for name, arity in _index_file_arities(orig_lines, masked).items()
                if name.startswith(".")
            }
        )
    return qualified


def lint_file(
    path: Path, display_path: str, extra_arities: dict[str, int] | None = None
) -> list[Finding]:
    orig_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    masked, unclosed_line = _mask_q_source(orig_lines)
    known_arities = dict(extra_arities) if extra_arities else {}
    known_arities.update(_index_file_arities(orig_lines, masked))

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
    findings.extend(_check_unary_protected_apply(display_path, masked, orig_lines, known_arities))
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
    shared_arities = _load_repo_qualified_arities()
    for file_path, _ in files:
        orig_lines = file_path.read_text(encoding="utf-8", errors="replace").splitlines()
        masked, _ = _mask_q_source(orig_lines)
        shared_arities.update(
            {
                name: arity
                for name, arity in _index_file_arities(orig_lines, masked).items()
                if name.startswith(".")
            }
        )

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

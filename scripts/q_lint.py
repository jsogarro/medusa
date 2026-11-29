#!/usr/bin/env python3
"""Static linter for recurring q/kdb+ defect patterns."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_TARGET = Path("src/q")
DEFAULT_BASELINE = Path("tests/tools/q_lint_baseline.txt")

WHERE_RE = re.compile(r"\bwhere\b")
SELF_EQ_RE = re.compile(
    r"(?<![A-Za-z0-9_.`:<>~!])([A-Za-z_][A-Za-z0-9_]*)\s*=\s*\1(?![A-Za-z0-9_.`:=])"
)
MINMAX_RE = re.compile(r"(?<![A-Za-z0-9_.`])(?:min|max)\s*\[")
AT_APPLY_RE = re.compile(r"@\s*\[")

OPEN_TO_CLOSE = {"(": ")", "[": "]", "{": "}"}
CLOSERS = frozenset(")]}")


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


def _split_top_level_semicolons(segment: str) -> list[str]:
    """Split segment on ';' characters at bracket depth 0."""
    parts: list[str] = []
    depth = 0
    start = 0
    for idx, ch in enumerate(segment):
        if ch in OPEN_TO_CLOSE:
            depth += 1
        elif ch in CLOSERS and depth > 0:
            depth -= 1
        elif ch == ";" and depth == 0:
            parts.append(segment[start:idx])
            start = idx + 1
    parts.append(segment[start:])
    return parts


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
        elif ch == ";" and depth == 0:
            return pos
    return len(text)


def _line_number(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


def _is_multi_arg_tuple(arg: str) -> bool:
    stripped = arg.strip()
    if not stripped.startswith("(") or not stripped.endswith(")"):
        return False
    close_pos = _find_matching_bracket(stripped, 0)
    if close_pos != len(stripped) - 1:
        return False
    return len(_split_top_level_semicolons(stripped[1:-1])) > 1


def _check_where_self_compare(
    display_path: str, masked: str, orig_lines: list[str]
) -> list[Finding]:
    seen_lines: set[int] = set()
    findings: list[Finding] = []
    for where_match in WHERE_RE.finditer(masked):
        clause_start = where_match.end()
        clause_end = _where_clause_end(masked, clause_start)
        clause = masked[clause_start:clause_end]
        for eq_match in SELF_EQ_RE.finditer(clause):
            line_no = _line_number(masked, clause_start + eq_match.start())
            if line_no not in seen_lines:
                seen_lines.add(line_no)
                findings.append(
                    Finding(display_path, line_no, "where-self-compare", orig_lines[line_no - 1].strip())
                )
    return findings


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
    display_path: str, masked: str, orig_lines: list[str]
) -> list[Finding]:
    seen_lines: set[int] = set()
    findings: list[Finding] = []
    for match in AT_APPLY_RE.finditer(masked):
        open_pos = match.end() - 1
        close_pos = _find_matching_bracket(masked, open_pos)
        if close_pos is None:
            continue
        parts = _split_top_level_semicolons(masked[open_pos + 1 : close_pos])
        if len(parts) == 3 and _is_multi_arg_tuple(parts[1]):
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


def lint_file(path: Path, display_path: str) -> list[Finding]:
    orig_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    masked, unclosed_line = _mask_q_source(orig_lines)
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
    findings.extend(_check_unary_protected_apply(display_path, masked, orig_lines))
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

    all_findings: list[Finding] = []
    for file_path, display_path in _collect_q_files(raw_paths, cwd):
        all_findings.extend(lint_file(file_path, display_path))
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

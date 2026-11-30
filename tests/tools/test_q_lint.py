"""Tests for scripts/q_lint.py."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "q_lint.py"
FIXTURES = Path(__file__).resolve().parent / "q_lint_fixtures"


def _run_linter(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    ("fixture_name", "expected_line", "expected_rule"),
    [
        ("unclosed_block_comment.q", 3, "unclosed-block-comment"),
        ("where_self_compare.q", 3, "where-self-compare"),
        ("two_arg_minmax.q", 3, "two-arg-minmax"),
        ("unary_protected_apply.q", 3, "unary-protected-apply"),
    ],
)
def test_banned_pattern_fixtures(
    fixture_name: str, expected_line: int, expected_rule: str
) -> None:
    fixture = FIXTURES / fixture_name
    rel = fixture.relative_to(REPO_ROOT).as_posix()
    proc = _run_linter(rel)
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [f"{rel}:{expected_line}:{expected_rule}"]


def test_clean_fixture_passes() -> None:
    fixture = FIXTURES / "clean.q"
    rel = fixture.relative_to(REPO_ROOT).as_posix()
    proc = _run_linter(rel)
    assert proc.returncode == 0
    assert proc.stdout.strip() == ""


def test_protected_apply_paired_unary_and_binary_fixture() -> None:
    fixture = FIXTURES / "protected_apply_pairs.q"
    rel = fixture.relative_to(REPO_ROOT).as_posix()
    proc = _run_linter(rel)
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{rel}:15:unary-protected-apply",
        f"{rel}:16:unary-protected-apply",
        f"{rel}:17:unary-protected-apply",
        f"{rel}:18:unary-protected-apply",
        f"{rel}:19:unary-protected-apply",
        f"{rel}:20:unary-protected-apply",
        f"{rel}:21:unary-protected-apply",
    ]


def test_protected_apply_lexical_scopes_fixture() -> None:
    fixture = FIXTURES / "protected_apply_scopes.q"
    rel = fixture.relative_to(REPO_ROOT).as_posix()
    proc = _run_linter(rel)
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{rel}:6:unary-protected-apply",
        f"{rel}:18:unary-protected-apply",
        f"{rel}:27:unary-protected-apply",
        f"{rel}:34:unary-protected-apply",
        f"{rel}:43:unary-protected-apply",
        f"{rel}:59:unary-protected-apply",
        f"{rel}:78:unary-protected-apply",
        f"{rel}:87:unary-protected-apply",
        f"{rel}:95:unary-protected-apply",
        f"{rel}:102:unary-protected-apply",
        f"{rel}:111:unary-protected-apply",
        f"{rel}:129:unary-protected-apply",
        f"{rel}:135:unary-protected-apply",
        f"{rel}:141:unary-protected-apply",
        f"{rel}:160:unary-protected-apply",
        f"{rel}:177:unary-protected-apply",
    ]


def test_where_operands_paired_fixture() -> None:
    fixture = FIXTURES / "where_operands.q"
    rel = fixture.relative_to(REPO_ROOT).as_posix()
    proc = _run_linter(rel)
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{rel}:11:where-self-compare",
        f"{rel}:12:where-self-compare",
        f"{rel}:13:where-self-compare",
        f"{rel}:14:where-self-compare",
        f"{rel}:15:where-self-compare",
        f"{rel}:16:where-self-compare",
        f"{rel}:17:where-self-compare",
        f"{rel}:18:where-self-compare",
        f"{rel}:19:where-self-compare",
        f"{rel}:20:where-self-compare",
        f"{rel}:21:where-self-compare",
    ]


def test_multiline_patterns_detected(tmp_path: Path) -> None:
    sample = tmp_path / "multiline.q"
    sample.write_text(
        "f:{[currency;a;b]\n"
        "  r:select from t\n"
        "    where status=`open,\n"
        "          currency=currency;\n"
        "  m:max[\n"
        "    a;\n"
        "    b\n"
        "  ];\n"
        "  @[{[x;y]\n"
        "    x + y\n"
        "  }; (a; b); {0}];\n"
        " };\n"
        "topLevel:select from t where pair=pair\n"
        "nextStmt:1\n",
        encoding="utf-8",
    )
    proc = _run_linter(str(sample))
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{sample.as_posix()}:4:where-self-compare",
        f"{sample.as_posix()}:5:two-arg-minmax",
        f"{sample.as_posix()}:9:unary-protected-apply",
        f"{sample.as_posix()}:13:where-self-compare",
    ]


def test_baseline_multiset_and_empty_baseline(tmp_path: Path) -> None:
    q_dir = tmp_path / "q"
    q_dir.mkdir()
    target = q_dir / "sample.q"
    baseline = tmp_path / "baseline.txt"

    # Empty baseline passes on a clean tree and fails when a defect is added.
    target.write_text("f:{[x] 0 | x};\n", encoding="utf-8")
    baseline.write_text("# empty baseline\n", encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 0

    target.write_text("f:{[x] max[0; x]};\n", encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 1

    # Exact baseline entry passes.
    entry = f"{target.as_posix()}:two-arg-minmax:f:{{[x] max[0; x]}};\n"
    baseline.write_text(entry, encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 0

    # Duplicating an identical offending line fails (multiset count increases from 1 to 2).
    target.write_text("f:{[x] max[0; x]};\nf:{[x] max[0; x]};\n", encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 1

    # Matching count of 2 passes, and deleting one baseline line fails.
    baseline.write_text(entry + entry, encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 0
    baseline.write_text(entry, encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 1

    # Fixing the offence while leaving a baseline entry fails as stale.
    target.write_text("f:{[x] 0 | x};\n", encoding="utf-8")
    assert _run_linter("--baseline", str(baseline), str(q_dir)).returncode == 1


def test_top_level_global_rebind_alias_and_lambda_global_resolution(tmp_path: Path) -> None:
    sample = tmp_path / "global_resolution.q"
    sample.write_text(
        "topBin:{[x;y] x + y};\n"
        "r1:@[topBin; (1; 2); {0}];\n"
        "topBin:sum;\n"
        "r2:@[topBin; (1; 2); {0}];\n"
        "condBin:{[x;y] x + y};\n"
        "if[1b; condBin:sum];\n"
        "r3:@[condBin; (1; 2); {0}];\n"
        "r4:@[lateBin; (1; 2); {0}];\n"
        "lateBin:{[x;y] x + y};\n"
        "\\d .nsAlias\n"
        "binFn:{[x;y] x + y};\n"
        "aliasFn:binFn;\n"
        "r5:@[aliasFn; (1; 2); {0}];\n"
        "defInLambda:{[] .nsAlias.fromLambda:{[x;y] x + y}; gFromLambda::{[x;y] x + y}};\n"
        "r6:@[.nsAlias.fromLambda; (1; 2); {0}];\n"
        "r7:@[gFromLambda; (1; 2); {0}];\n"
        "\\d .\n",
        encoding="utf-8",
    )
    proc = _run_linter(str(sample))
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{sample.as_posix()}:2:unary-protected-apply",
        f"{sample.as_posix()}:8:unary-protected-apply",
        f"{sample.as_posix()}:13:unary-protected-apply",
        f"{sample.as_posix()}:15:unary-protected-apply",
        f"{sample.as_posix()}:16:unary-protected-apply",
    ]


def test_local_alias_branch_and_post_call_shadow_resolution(tmp_path: Path) -> None:
    sample = tmp_path / "local_resolution.q"
    sample.write_text(
        "\\d .nsLocal\n"
        "nsBin:{[x;y] x + y};\n"
        "useAliases:{[]\n"
        "  a:{[x;y] x + y};\n"
        "  b:a;\n"
        "  r1:@[b; (1; 2); {0}];\n"
        "  c:.nsLocal.nsBin;\n"
        "  r2:@[c; (1; 2); {0}];\n"
        "  d:nsBin;\n"
        "  r3:@[d; (1; 2); {0}];\n"
        "  h:{[x;y] x + y};\n"
        "  if[1b; h:sum];\n"
        "  r4:@[h; (1; 2); {0}];\n"
        "  (r1; r2; r3; r4)\n"
        " };\n"
        "postCallLocalShadowsGlobal:{[]\n"
        "  r:@[nsBin; (1; 2); {0}];\n"
        "  nsBin:sum;\n"
        "  r\n"
        " };\n"
        "\\d .\n",
        encoding="utf-8",
    )
    proc = _run_linter(str(sample))
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{sample.as_posix()}:6:unary-protected-apply",
        f"{sample.as_posix()}:8:unary-protected-apply",
        f"{sample.as_posix()}:10:unary-protected-apply",
    ]


def test_lambda_uses_global_alias_captured_before_rebind(tmp_path: Path) -> None:
    sample = tmp_path / "global_alias_in_lambda.q"
    sample.write_text(
        "f:{[x;y] x + y};\n"
        "g:f;\n"
        "f:sum;\n"
        "callAlias:{[]\n"
        "  r1:@[g; (1; 2); {0}];\n"
        "  r2:@[f; (1; 2); {0}];\n"
        "  (r1; r2)\n"
        " };\n",
        encoding="utf-8",
    )
    proc = _run_linter(str(sample))
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{sample.as_posix()}:5:unary-protected-apply",
    ]


def test_repo_default_run_passes() -> None:
    """Default repo invocation passes whether the baseline still has debt or is empty."""
    proc = _run_linter()
    assert proc.returncode == 0, proc.stdout + proc.stderr

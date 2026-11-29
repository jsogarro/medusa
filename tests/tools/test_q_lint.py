"""Tests for scripts/q_lint.py."""

from __future__ import annotations

import shutil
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


def test_multiline_patterns_detected(tmp_path: Path) -> None:
    sample = tmp_path / "multiline.q"
    sample.write_text(
        "\n".join(
            [
                "f:{[currency;a;b]",
                "  r:select from t",
                "    where status=`open,",
                "          currency=currency;",
                "  m:max[",
                "    a;",
                "    b",
                "  ];",
                "  @[{[x;y]",
                "    x + y",
                "  }; (a; b); {0}];",
                " };",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    proc = _run_linter(str(sample))
    assert proc.returncode == 1
    assert proc.stdout.strip().splitlines() == [
        f"{sample.as_posix()}:4:where-self-compare",
        f"{sample.as_posix()}:5:two-arg-minmax",
        f"{sample.as_posix()}:9:unary-protected-apply",
    ]


def test_baseline_multiset_detects_duplicate_and_stale_and_missing(tmp_path: Path) -> None:
    q_dir = tmp_path / "q"
    q_dir.mkdir()
    target = q_dir / "sample.q"
    target.write_text("f:{[x] max[0; x]};\n", encoding="utf-8")

    baseline = tmp_path / "baseline.txt"
    baseline.write_text(
        f"{target.as_posix()}:two-arg-minmax:f:{{[x] max[0; x]}};\n",
        encoding="utf-8",
    )

    ok = _run_linter("--baseline", str(baseline), str(q_dir))
    assert ok.returncode == 0

    # Duplicating an identical offending line must fail (multiset count increases from 1 to 2).
    target.write_text("f:{[x] max[0; x]};\nf:{[x] max[0; x]};\n", encoding="utf-8")
    dup = _run_linter("--baseline", str(baseline), str(q_dir))
    assert dup.returncode == 1

    # Restoring the file and deleting the baseline line must fail.
    target.write_text("f:{[x] max[0; x]};\n", encoding="utf-8")
    baseline.write_text("", encoding="utf-8")
    missing = _run_linter("--baseline", str(baseline), str(q_dir))
    assert missing.returncode == 1

    # Fixing the offence while leaving the baseline entry must fail as stale.
    target.write_text("f:{[x] 0 | x};\n", encoding="utf-8")
    baseline.write_text(
        f"{target.as_posix()}:two-arg-minmax:f:{{[x] max[0; x]}};\n",
        encoding="utf-8",
    )
    stale = _run_linter("--baseline", str(baseline), str(q_dir))
    assert stale.returncode == 1


def test_repo_baseline_passes_and_guards_changes(tmp_path: Path) -> None:
    proc = _run_linter()
    assert proc.returncode == 0, proc.stdout + proc.stderr

    baseline_path = REPO_ROOT / "tests" / "tools" / "q_lint_baseline.txt"
    lines = [
        line
        for line in baseline_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert lines, "expected non-empty baseline for current src/q debt"

    shorter = tmp_path / "shorter_baseline.txt"
    shorter.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
    fail_proc = _run_linter("--baseline", str(shorter))
    assert fail_proc.returncode == 1

    # Copy one offending file and duplicate an offending line to prove count enforcement.
    copy_dir = tmp_path / "src_copy"
    shutil.copytree(REPO_ROOT / "src" / "q" / "risk", copy_dir)
    options_margin = copy_dir / "optionsMargin.q"
    original_text = options_margin.read_text(encoding="utf-8")
    duplicated = original_text.replace(
        "  otmAmount:max[0; strike - underlyingPrice];",
        "  otmAmount:max[0; strike - underlyingPrice];\n"
        "  otmAmount:max[0; strike - underlyingPrice];",
        1,
    )
    assert duplicated != original_text
    options_margin.write_text(duplicated, encoding="utf-8")

    # Build a baseline matching only the original copy_dir.
    orig_baseline_lines = [
        line.replace("src/q/risk/", f"{copy_dir.as_posix()}/", 1)
        for line in lines
        if line.startswith("src/q/risk/")
    ]
    orig_baseline = tmp_path / "orig_risk_baseline.txt"
    orig_baseline.write_text("\n".join(orig_baseline_lines) + "\n", encoding="utf-8")
    dup_proc = _run_linter("--baseline", str(orig_baseline), str(copy_dir))
    assert dup_proc.returncode == 1

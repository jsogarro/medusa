"""Regression tests for T1.11 boot smoke harness and q script root resolvers."""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BOOT_SCRIPT = REPO_ROOT / "tests" / "q" / "test_boot.sh"
KDB_QHOME = Path(os.environ.get("KDB_QHOME", str(Path.home() / "q")))
LICENSE_FILE = KDB_QHOME / "kc-linux.lic"
KDB_IMAGE = os.environ.get("MEDUSA_KDB_IMAGE", "kdb-l64")


def _require_kdb_docker() -> None:
    if not LICENSE_FILE.is_file():
        pytest.skip(f"Linux q license missing at {LICENSE_FILE}")


def _run_bash(script: str, env: dict[str, str] | None = None, timeout: float = 30.0) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        ["bash", "-euo", "pipefail", "-c", script],
        cwd=REPO_ROOT,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _run_kdb_container(shell_cmd: str, timeout: float = 45.0) -> subprocess.CompletedProcess[str]:
    _require_kdb_docker()
    return subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--platform",
            "linux/amd64",
            "-v",
            f"{LICENSE_FILE}:/opt/kdb/kc.lic:ro",
            "-v",
            f"{REPO_ROOT}:/work:ro",
            "-e",
            "QHOME=/opt/kdb",
            "-e",
            "QLIC=/opt/kdb",
            "--entrypoint",
            "sh",
            KDB_IMAGE,
            "-c",
            shell_cmd,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


# ---------------------------------------------------------------------------
# Finding (2): SIGPIPE false-pass, exit status preservation, init-state checks
# ---------------------------------------------------------------------------


def test_assert_q_output_fails_on_q_error_with_large_output(tmp_path: Path) -> None:
    """Large output with an early q error and late expected marker must FAIL, never false-PASS via SIGPIPE."""
    out_file = tmp_path / "large_error.log"
    padding = "normal output line with enough bytes to exceed pipe buffer\n" * 4000
    out_file.write_text("'rank\n" + padding + "BOOT_QUERY:2\n", encoding="utf-8")

    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        assert_q_output "large error regression" "{out_file}" 0 "BOOT_QUERY:2"
        """
    )
    assert proc.returncode != 0, (
        f"Expected failure on q error with large output, got rc=0.\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "error" in (proc.stdout + proc.stderr).lower()


def test_assert_q_output_passes_on_clean_large_output(tmp_path: Path) -> None:
    """Large clean output with early expected marker must PASS (no SIGPIPE false-fail)."""
    out_file = tmp_path / "large_clean.log"
    padding = "normal output line with enough bytes to exceed pipe buffer\n" * 4000
    out_file.write_text("BOOT_QUERY:2\nMedusa initialized successfully\n" + padding, encoding="utf-8")

    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        assert_q_output "large clean regression" "{out_file}" 0 "BOOT_QUERY:2" "Medusa initialized successfully"
        """
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"


def test_assert_q_output_fails_on_nonzero_exit_status(tmp_path: Path) -> None:
    """Non-zero process exit status must fail even when output looks clean."""
    out_file = tmp_path / "nonzero.log"
    out_file.write_text("BOOT_QUERY:2\nMedusa initialized successfully\n", encoding="utf-8")

    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        assert_q_output "nonzero exit regression" "{out_file}" 1 "BOOT_QUERY:2" "Medusa initialized successfully"
        """
    )
    assert proc.returncode != 0, (
        f"Expected failure on non-zero exit status, got rc=0.\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "exit" in (proc.stdout + proc.stderr).lower()


def test_assert_q_output_requires_all_markers_including_final_init(tmp_path: Path) -> None:
    """Trivial 1+1 output without final init marker / boot state must fail."""
    out_file = tmp_path / "partial.log"
    out_file.write_text("BOOT_QUERY:2\n", encoding="utf-8")

    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        assert_q_output "missing init marker" "{out_file}" 0 "BOOT_QUERY:2" "Medusa initialized successfully" "BOOT_STATE_OK:1"
        """
    )
    assert proc.returncode != 0
    assert "Medusa initialized successfully" in (proc.stdout + proc.stderr)


def test_assert_q_output_requires_full_line_match(tmp_path: Path) -> None:
    """Marker assertions must match full lines, rejecting prefixed or suffixed substrings."""
    bad_file = tmp_path / "partial_line.log"
    bad_file.write_text(
        "COMPOSE_TP_5010_SUBS_OK:10\nprefix COMPOSE_TP_5010_SUBS_OK:1\nCOMPOSE_TP_5010_SUBS_OK:1 suffix\n",
        encoding="utf-8",
    )
    bad_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        assert_q_output "partial line check" "{bad_file}" 0 "COMPOSE_TP_5010_SUBS_OK:1"
        """
    )
    assert bad_proc.returncode != 0, (
        f"Expected full-line mismatch failure, got rc=0.\nstdout={bad_proc.stdout}\nstderr={bad_proc.stderr}"
    )

    good_file = tmp_path / "exact_line.log"
    good_file.write_text("COMPOSE_TP_5010_SUBS_OK:1\n", encoding="utf-8")
    good_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        assert_q_output "exact line check" "{good_file}" 0 "COMPOSE_TP_5010_SUBS_OK:1"
        """
    )
    assert good_proc.returncode == 0, f"stdout={good_proc.stdout}\nstderr={good_proc.stderr}"


def test_boot_script_fails_when_docker_run_exits_42_with_valid_markers(tmp_path: Path) -> None:
    """test_boot.sh must fail if docker run emits all valid markers yet exits 42."""
    fake_bin, fake_qhome, _ = _setup_fake_boot_env(tmp_path, run_exit=42)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "KDB_QHOME": str(fake_qhome),
    }
    proc = _run_bash(f'bash "{BOOT_SCRIPT}"', env=env)
    assert proc.returncode != 0, (
        f"Expected failure when docker run exits 42 with valid markers.\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "42" in (proc.stdout + proc.stderr)


def test_boot_script_fails_when_compose_exec_exits_42_with_valid_markers(tmp_path: Path) -> None:
    """test_boot.sh must fail and still tear down if compose exec emits valid markers yet exits 42."""
    fake_bin, fake_qhome, docker_log = _setup_fake_boot_env(tmp_path, exec_exit=42)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "KDB_QHOME": str(fake_qhome),
    }
    proc = _run_bash(f'bash "{BOOT_SCRIPT}"', env=env)
    assert proc.returncode != 0, (
        f"Expected failure when compose exec exits 42 with valid markers.\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "42" in (proc.stdout + proc.stderr)
    assert any(" down" in line for line in docker_log.read_text(encoding="utf-8").splitlines())


# ---------------------------------------------------------------------------
# Finding (4): Compose readiness timeout, retry until expected value, close handles
# ---------------------------------------------------------------------------


def test_compose_probe_times_out_on_stalled_sync_ipc() -> None:
    """Readiness probe must fail within wall-clock timeout when sync IPC hangs."""
    _require_kdb_docker()
    probe_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        emit_compose_probe 15010 15011 15012 15013 2 1000
        """
    )
    assert probe_proc.returncode == 0, (
        f"emit_compose_probe unavailable or failed: {probe_proc.stderr}"
    )
    probe_code = probe_proc.stdout

    cmd_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        compose_probe_shell_cmd 3
        """
    )
    assert cmd_proc.returncode == 0, f"compose_probe_shell_cmd failed: {cmd_proc.stderr}"
    probe_shell_cmd = cmd_proc.stdout.strip()

    # Run inside kdb container: start stalled server on 15011, execute probe via compose_probe_shell_cmd.
    shell_cmd = f"""
cat <<'QSRV' > /tmp/stall_srv.q
.z.pg:{{[x] system "sleep 30"; 2}};
-1 "STALL_READY";
QSRV
cat <<'QPROBE' > /tmp/probe.q
{probe_code}
QPROBE
q /tmp/stall_srv.q -p 15011 -q >/tmp/srv.log 2>&1 &
SRV_PID=$!
i=0
while [ $i -lt 30 ]; do
  grep -q STALL_READY /tmp/srv.log 2>/dev/null && break
  sleep 0.1
  i=$((i+1))
done
sh -c '{probe_shell_cmd}' < /tmp/probe.q
RC=$?
kill $SRV_PID 2>/dev/null || true
exit $RC
"""
    start = time.monotonic()
    proc = _run_kdb_container(shell_cmd, timeout=20.0)
    elapsed = time.monotonic() - start
    assert proc.returncode == 124, (
        f"Expected GNU timeout exit code 124 on stalled sync IPC, got rc={proc.returncode}:\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "'type" not in proc.stderr
    assert elapsed < 10.0, f"Stalled IPC probe took too long ({elapsed:.1f}s)"


def test_compose_probe_retries_until_expected_value_and_closes_handles() -> None:
    """Readiness probe must retry TP count=2 and malformed engine replies until valid tuple, closing handles."""
    _require_kdb_docker()
    probe_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        emit_compose_probe 15010 15011 15012 15013 10 1000
        """
    )
    assert probe_proc.returncode == 0, (
        f"emit_compose_probe unavailable or failed: {probe_proc.stderr}"
    )
    probe_code = probe_proc.stdout

    shell_cmd = f"""
cat <<'QTP' > /tmp/mock_tp.q
calls:0;
maxHandles:0;
.u.subCount:{{[]
  calls+:1;
  maxHandles|:count key .z.W;
  if[calls=1; '"transient_err"];
  if[calls<3; :0];
  2
 }};
.z.pc:{{[h] -1 "CLOSED:",string h}};
-1 "TP_READY";
QTP

cat <<'QRDB' > /tmp/mock_rdb.q
orderbook:([] a:()); trade:([] a:()); gds_alert:([] a:());
-1 "RDB_READY";
QRDB

cat <<'QHDB' > /tmp/mock_hdb.q
-1 "HDB_READY";
QHDB

cat <<'QENG' > /tmp/mock_eng.q
engCalls:0;
.risk.validateOrder:{{[a;b;c;d;e;f]
  engCalls+:1;
  if[engCalls=1; :enlist[`approved]!enlist 1b];
  if[engCalls=2; :(1b;"reason_not_symbol")];
  (0b;`orderSizeExceeded)
 }};
-1 "ENG_READY";
QENG

cat <<'QPROBE' > /tmp/probe.q
{probe_code}
QPROBE

q /tmp/mock_tp.q -p 15010 -q >/tmp/tp.log 2>&1 &
P1=$!
q /tmp/mock_rdb.q -p 15011 -q >/tmp/rdb.log 2>&1 &
P2=$!
q /tmp/mock_hdb.q -p 15012 -q >/tmp/hdb.log 2>&1 &
P3=$!
q /tmp/mock_eng.q -p 15013 -q >/tmp/eng.log 2>&1 &
P4=$!

i=0
while [ $i -lt 50 ]; do
  if grep -q TP_READY /tmp/tp.log 2>/dev/null && \
     grep -q RDB_READY /tmp/rdb.log 2>/dev/null && \
     grep -q HDB_READY /tmp/hdb.log 2>/dev/null && \
     grep -q ENG_READY /tmp/eng.log 2>/dev/null; then
    break
  fi
  sleep 0.1
  i=$((i+1))
done

q -q < /tmp/probe.q
RC=$?
# Check server handle counts and retry counts after probe finishes
STATS=$(q -q <<'QCHK'
h:hopen (`$":127.0.0.1:15010";2000);
-1 "TP_CALLS:",string h "calls";
-1 "TP_MAX_HANDLES:",string h "maxHandles";
-1 "TP_OPEN_HANDLES:",string (h "count key .z.W") - 1;
hclose h;
he:hopen (`$":127.0.0.1:15013";2000);
-1 "ENG_CALLS:",string he "engCalls";
hclose he;
exit 0
QCHK
)
echo "$STATS"
kill $P1 $P2 $P3 $P4 2>/dev/null || true
exit $RC
"""
    proc = _run_kdb_container(shell_cmd, timeout=30.0)
    assert proc.returncode == 0, f"Probe should succeed after retries:\n{proc.stdout}\n{proc.stderr}"
    lines = proc.stdout.splitlines()
    assert "COMPOSE_TP_15010_SUBS_OK:1" in lines, f"Expected exact boolean TP marker:\n{proc.stdout}"
    assert "COMPOSE_ENGINE_15013_OK:1" in lines, f"Expected exact engine marker:\n{proc.stdout}"
    assert "TP_CALLS:3" in lines, (
        f"Expected probe to reject error and zero TP subCount before accepting positive count:\n{proc.stdout}"
    )
    assert "ENG_CALLS:3" in lines, f"Expected probe to reject 2 malformed engine replies and retry:\n{proc.stdout}"
    assert "TP_MAX_HANDLES:1" in lines, f"Handle leaked during retry:\n{proc.stdout}"
    assert "TP_OPEN_HANDLES:0" in lines, f"Open handle left behind:\n{proc.stdout}"


def test_compose_probe_rejects_permanently_malformed_engine_reply() -> None:
    """Engine readiness must time out and fail when validateOrder keeps returning a non-tuple reply."""
    _require_kdb_docker()
    probe_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        emit_compose_probe 15010 15011 15012 15013 2 1000
        """
    )
    assert probe_proc.returncode == 0, f"emit_compose_probe failed: {probe_proc.stderr}"
    probe_code = probe_proc.stdout

    shell_cmd = f"""
cat <<'QTP' > /tmp/mock_tp.q
.u.subCount:{{[] 2}};
-1 "TP_READY";
QTP

cat <<'QRDB' > /tmp/mock_rdb.q
orderbook:([] a:()); trade:([] a:()); gds_alert:([] a:());
-1 "RDB_READY";
QRDB

cat <<'QHDB' > /tmp/mock_hdb.q
-1 "HDB_READY";
QHDB

cat <<'QENG' > /tmp/mock_eng.q
.risk.validateOrder:{{[a;b;c;d;e;f] enlist[`approved]!enlist 1b}};
-1 "ENG_READY";
QENG

cat <<'QPROBE' > /tmp/probe.q
{probe_code}
QPROBE

q /tmp/mock_tp.q -p 15010 -q >/tmp/tp.log 2>&1 &
P1=$!
q /tmp/mock_rdb.q -p 15011 -q >/tmp/rdb.log 2>&1 &
P2=$!
q /tmp/mock_hdb.q -p 15012 -q >/tmp/hdb.log 2>&1 &
P3=$!
q /tmp/mock_eng.q -p 15013 -q >/tmp/eng.log 2>&1 &
P4=$!

i=0
while [ $i -lt 50 ]; do
  if grep -q TP_READY /tmp/tp.log 2>/dev/null && \
     grep -q RDB_READY /tmp/rdb.log 2>/dev/null && \
     grep -q HDB_READY /tmp/hdb.log 2>/dev/null && \
     grep -q ENG_READY /tmp/eng.log 2>/dev/null; then
    break
  fi
  sleep 0.1
  i=$((i+1))
done

q -q < /tmp/probe.q
RC=$?
kill $P1 $P2 $P3 $P4 2>/dev/null || true
exit $RC
"""
    proc = _run_kdb_container(shell_cmd, timeout=20.0)
    assert proc.returncode != 0, (
        f"Expected failure on permanently malformed engine reply, got rc=0.\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "TIMEOUT port 15013" in (proc.stdout + proc.stderr)


# ---------------------------------------------------------------------------
# Finding (5): Rendered Compose config port mappings & test-owned teardown failure
# ---------------------------------------------------------------------------


def _setup_fake_boot_env(
    tmp_path: Path,
    *,
    run_exit: int = 0,
    up_exit: int = 0,
    exec_exit: int = 0,
    tp_marker: str = "COMPOSE_TP_5010_SUBS_OK:1",
) -> tuple[Path, Path, Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)
    fake_qhome = tmp_path / "qhome"
    fake_qhome.mkdir(exist_ok=True)
    (fake_qhome / "kc-linux.lic").write_text("dummy-lic\n", encoding="utf-8")
    docker_log = tmp_path / "docker_calls.log"

    valid_config = json.dumps(
        {
            "services": {
                "kdb": {
                    "image": "kdb-l64",
                    "platform": "linux/amd64",
                    "ports": [
                        {"host_ip": "127.0.0.1", "published": str(p), "target": p, "protocol": "tcp"}
                        for p in (5010, 5011, 5012, 5013)
                    ],
                },
                "kdb-rdb": {"image": "kdb-l64", "platform": "linux/amd64", "network_mode": "service:kdb"},
                "kdb-hdb": {"image": "kdb-l64", "platform": "linux/amd64", "network_mode": "service:kdb"},
                "kdb-trading": {"image": "kdb-l64", "platform": "linux/amd64", "network_mode": "service:kdb"},
            }
        }
    )

    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        f"""#!/usr/bin/env bash
set -euo pipefail
printf 'ARGS:%s|COMPOSE_PROJECT_NAME=%s\\n' "$*" "${{COMPOSE_PROJECT_NAME:-}}" >> "{docker_log}"
if [ "${{1:-}}" = "run" ]; then
  cat <<'OUT'
Medusa initialized successfully
BOOT_ROOT:/work
BOOT_TABLES_OK:1
BOOT_STATE_OK:1
[2026-01-01] INFO: Schema validation passed
SCHEMA_ROOT:/work
SCHEMA_OK:9
  Risk management loaded: .risk namespace
RISK_ROOT:/work
RISK_OK:1
Medusa Tickerplant initialized on port 0
TP_ROOT:/work
TP_OK:3
TP_IPC_OK:1
OUT
  exit {run_exit}
fi
if [ "${{1:-}}" = "compose" ]; then
  case " $* " in
    *" config --format json "*)
      printf '%s\\n' '{valid_config}'
      exit 0
      ;;
    *" config --services "*)
      printf 'kdb\\nkdb-rdb\\nkdb-hdb\\nkdb-trading\\n'
      exit 0
      ;;
    *" up "*)
      exit {up_exit}
      ;;
    *" port kdb "*)
      port="${{@: -1}}"
      printf '127.0.0.1:%s\\n' "${{port}}"
      exit 0
      ;;
    *" exec "*)
      cat <<'OUT'
{tp_marker}
COMPOSE_RDB_5011_SUM:2
COMPOSE_RDB_5011_TABLES:1
COMPOSE_HDB_5012_SUM:2
COMPOSE_ENGINE_5013_OK:1
OUT
      exit {exec_exit}
      ;;
    *" logs "*)
      exit 0
      ;;
    *" down "*)
      exit 0
      ;;
  esac
fi
echo "unexpected docker invocation: $*" >&2
exit 99
""",
        encoding="utf-8",
    )
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IEXEC)
    return fake_bin, fake_qhome, docker_log


def test_ambient_compose_project_cannot_reach_up_or_down(tmp_path: Path) -> None:
    """Conflicting ambient COMPOSE_PROJECT and COMPOSE_PROJECT_NAME must never reach compose up/down."""
    fake_bin, fake_qhome, docker_log = _setup_fake_boot_env(tmp_path)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "KDB_QHOME": str(fake_qhome),
        "COMPOSE_PROJECT": "existing-prod-stack",
        "COMPOSE_PROJECT_NAME": "existing-prod-stack",
    }
    proc = _run_bash(f'bash "{BOOT_SCRIPT}"', env=env)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"

    lines = docker_log.read_text(encoding="utf-8").splitlines()
    assert all("existing-prod-stack" not in line for line in lines), (
        f"Ambient compose project leaked into docker call:\n{chr(10).join(lines)}"
    )
    up_lines = [line for line in lines if " up " in line]
    down_lines = [line for line in lines if " down" in line]
    assert len(up_lines) == 1 and len(down_lines) == 1, f"Expected up and down calls:\n{lines}"
    up_match = re.search(r"-p (medusa-boot-\S+)", up_lines[0])
    down_match = re.search(r"-p (medusa-boot-\S+)", down_lines[0])
    assert up_match and down_match, f"Expected internal medusa-boot-* project:\n{up_lines}\n{down_lines}"
    assert up_match.group(1) == down_match.group(1)

    run_lines = [line for line in lines if line.startswith("ARGS:run ")]
    expected_runs = [
        ("-w /work ", "q 'src/q/init.q'"),
        ("-w /work/src/q ", "q 'init.q'"),
        ("-w /tmp ", "q '/work/src/q/init.q'"),
        ("-w /work ", "q 'src/q/schema/init.q'"),
        ("-w /work/src/q ", "q 'schema/init.q'"),
        ("-w /tmp ", "q '/work/src/q/schema/init.q'"),
        ("-w /work ", "q 'src/q/risk/init.q'"),
        ("-w /work/src/q ", "q 'risk/init.q'"),
        ("-w /tmp ", "q '/work/src/q/risk/init.q'"),
        ("-w /work ", "q 'src/q/tick/tp.q'"),
        ("-w /work/src/q ", "q 'tick/tp.q'"),
        ("-w /tmp ", "q '/work/src/q/tick/tp.q'"),
    ]
    assert len(run_lines) == len(expected_runs)
    for workdir_flag, script_arg in expected_runs:
        assert any(workdir_flag in line and script_arg in line for line in run_lines), (
            f"Missing entrypoint matrix run ({workdir_flag}, {script_arg}) in:\n{chr(10).join(run_lines)}"
        )


def test_boot_script_cleans_up_partial_startup_on_compose_up_failure(tmp_path: Path) -> None:
    """When compose up exits 42, harness must exit 42 and tear down the same internal project once."""
    fake_bin, fake_qhome, docker_log = _setup_fake_boot_env(tmp_path, up_exit=42)
    env = {
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "KDB_QHOME": str(fake_qhome),
        "COMPOSE_PROJECT": "existing-prod-stack",
        "COMPOSE_PROJECT_NAME": "existing-prod-stack",
    }
    proc = _run_bash(f'bash "{BOOT_SCRIPT}"', env=env)
    assert proc.returncode == 42, (
        f"Expected harness to exit 42 when compose up exits 42, got rc={proc.returncode}.\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )

    lines = docker_log.read_text(encoding="utf-8").splitlines()
    assert all("existing-prod-stack" not in line for line in lines), (
        f"Ambient compose project leaked into docker call:\n{chr(10).join(lines)}"
    )
    up_lines = [line for line in lines if " up " in line]
    down_lines = [line for line in lines if " down" in line]
    assert len(up_lines) == 1, f"Expected exactly one compose up call:\n{lines}"
    assert len(down_lines) == 1, f"Expected exactly one compose down call after partial startup:\n{lines}"
    assert lines.index(up_lines[0]) < lines.index(down_lines[0]), (
        f"Expected compose up before compose down:\n{chr(10).join(lines)}"
    )
    up_match = re.search(r"-p (medusa-boot-\S+)", up_lines[0])
    down_match = re.search(r"-p (medusa-boot-\S+)", down_lines[0])
    assert up_match and down_match, f"Expected internal medusa-boot-* project:\n{up_lines}\n{down_lines}"
    assert up_match.group(1) == down_match.group(1)
    assert not any(" exec " in line for line in lines), (
        f"Compose exec should not run after compose up fails:\n{chr(10).join(lines)}"
    )


def test_sourcing_boot_script_ignores_ambient_compose_project() -> None:
    """Sourcing test_boot.sh must overwrite ambient COMPOSE_PROJECT with an internal test project."""
    proc = _run_bash(
        f'source "{BOOT_SCRIPT}" && printf "%s\\n" "${{COMPOSE_PROJECT}}"',
        env={"COMPOSE_PROJECT": "existing-prod-stack", "COMPOSE_PROJECT_NAME": "existing-prod-stack"},
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}"
    project = proc.stdout.strip()
    assert project.startswith("medusa-boot-"), f"Expected medusa-boot-* project, got {project!r}"
    assert project != "existing-prod-stack"


@pytest.mark.parametrize("order", ["public_first", "loopback_first"])
def test_verify_compose_config_rejects_duplicate_target_port_both_orders(tmp_path: Path, order: str) -> None:
    """Duplicate mappings for a protected target (e.g. 0.0.0.0:6013->5013 + 127.0.0.1:5013->5013) must fail in both orders."""
    bad_compose = tmp_path / f"docker-compose.dup-{order}.yml"
    orig = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    loopback = '      - "127.0.0.1:5013:5013"'
    public = '      - "0.0.0.0:6013:5013"'
    assert loopback in orig
    replacement = f"{public}\n{loopback}" if order == "public_first" else f"{loopback}\n{public}"
    bad_compose.write_text(orig.replace(loopback, replacement, 1), encoding="utf-8")

    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        verify_compose_config "{bad_compose}"
        """
    )
    assert proc.returncode != 0, (
        f"Expected failure for duplicate target 5013 ({order}), got rc=0.\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "5013" in proc.stderr


def test_verify_compose_config_passes_on_repo_compose() -> None:
    """Rendered Compose config check must verify 127.0.0.1:5010-5013 mappings."""
    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        verify_compose_config "{REPO_ROOT}/docker-compose.yml"
        """
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"


def test_verify_compose_config_rejects_missing_or_non_loopback_host_port(tmp_path: Path) -> None:
    """Rendered Compose config check must fail when advertised host mapping is missing or non-loopback."""
    bad_compose = tmp_path / "docker-compose.bad.yml"
    orig = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    # Mutate 5013 to bind 0.0.0.0 instead of 127.0.0.1
    bad_compose.write_text(
        orig.replace('"127.0.0.1:5013:5013"', '"5013:5013"'),
        encoding="utf-8",
    )
    proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        verify_compose_config "{bad_compose}"
        """
    )
    assert proc.returncode != 0, (
        f"Expected failure when 5013 is not loopback-bound.\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )


def test_cleanup_reports_teardown_failure_and_scopes_to_test_project(tmp_path: Path) -> None:
    """Teardown must only target test-owned COMPOSE_PROJECT and report/fail when down fails."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    docker_log = tmp_path / "docker_calls.log"
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> "{docker_log}"
echo "simulated compose down failure" >&2
exit 42
""",
        encoding="utf-8",
    )
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IEXEC)

    proc = _run_bash(
        f"""
        export PATH="{fake_bin}:$PATH"
        source "{BOOT_SCRIPT}"
        COMPOSE_PROJECT="medusa-boot-test-owned"
        COMPOSE_STARTED=1
        cleanup
        """,
    )
    assert proc.returncode != 0, (
        f"Teardown failure was swallowed! stdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "simulated compose down failure" in proc.stderr or "teardown" in proc.stderr.lower()
    calls = docker_log.read_text(encoding="utf-8")
    assert "-p medusa-boot-test-owned" in calls
    assert "down" in calls


# ---------------------------------------------------------------------------
# Finding (6): Script root resolvers must prefer explicit override / .z.f over wrong-worktree CWD,
#              and RDB absolute launch from /tmp must work
# ---------------------------------------------------------------------------


def test_q_root_resolvers_ignore_decoy_worktree_cwd() -> None:
    """Launching /work/src/q/{init,schema/init,risk/init,tick/tp}.q from a decoy worktree CWD must resolve /work."""
    shell_cmd = r"""
set -eu
mkdir -p /tmp/decoy/src/q/schema /tmp/decoy/src/q/risk /tmp/decoy/src/q/tick
printf "'WRONG_WORKTREE_INIT\n" > /tmp/decoy/src/q/init.q
printf "'WRONG_WORKTREE_SCHEMA\n" > /tmp/decoy/src/q/schema/types.q
printf "'WRONG_WORKTREE_RISK\n" > /tmp/decoy/src/q/risk/schema.q
printf "'WRONG_WORKTREE_TP\n" > /tmp/decoy/src/q/tick/u.q
printf "'WRONG_WORKTREE_SYM\n" > /tmp/decoy/src/q/tick/sym.q

cd /tmp/decoy
unset MEDUSA_ROOT

echo "--- init.q ---"
q /work/src/q/init.q -q <<'Q'
-1 "ROOT_INIT:",.medusa.root;
exit 0
Q

echo "--- schema/init.q ---"
q /work/src/q/schema/init.q -q <<'Q'
-1 "ROOT_SCHEMA:",.qg.schemaRoot;
exit 0
Q

echo "--- risk/init.q ---"
q /work/src/q/risk/init.q -q <<'Q'
-1 "ROOT_RISK:",.risk.loaderRoot;
exit 0
Q

echo "--- tick/tp.q ---"
q /work/src/q/tick/tp.q -q <<'Q'
-1 "ROOT_TP:",.tp.root;
exit 0
Q
"""
    proc = _run_kdb_container(shell_cmd, timeout=45.0)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "WRONG_WORKTREE" not in proc.stdout + proc.stderr
    assert "ROOT_INIT:/work" in proc.stdout
    assert "ROOT_SCHEMA:/work" in proc.stdout
    assert "ROOT_RISK:/work" in proc.stdout
    assert "ROOT_TP:/work" in proc.stdout


def test_rdb_absolute_launch_from_tmp_and_decoy_cwd() -> None:
    """Launching /work/src/q/tick/r.q from /tmp (and from decoy CWD) must load /work/src/q/tick/sym.q and subscribe."""
    shell_cmd = r"""
set -eu
mkdir -p /tmp/decoy/src/q/tick /tmp/hdb_test
printf "'WRONG_WORKTREE_SYM\n" > /tmp/decoy/src/q/tick/sym.q
unset MEDUSA_ROOT

# Start real TP on 15020
cd /tmp
q /work/src/q/tick/tp.q -p 15020 -q >/tmp/tp_rdb_test.log 2>&1 &
TP_PID=$!
i=0
while [ $i -lt 50 ]; do
  grep -q "Medusa Tickerplant initialized" /tmp/tp_rdb_test.log 2>/dev/null && break
  sleep 0.1
  i=$((i+1))
done

# Launch RDB via absolute path from /tmp
cd /tmp
q /work/src/q/tick/r.q localhost:15020 /tmp/hdb_test -p 15021 -q <<'Q'
-1 "RDB_TMP_TABLES:",string all `orderbook`trade`gds_alert in tables `.;
-1 "RDB_TMP_CONNECTED:",string not 0Ni~.rdb.tpHandle;
exit 0
Q

# Launch RDB via absolute path from decoy worktree CWD
cd /tmp/decoy
q /work/src/q/tick/r.q localhost:15020 /tmp/hdb_test -p 15022 -q <<'Q'
-1 "RDB_DECOY_TABLES:",string all `orderbook`trade`gds_alert in tables `.;
-1 "RDB_DECOY_CONNECTED:",string not 0Ni~.rdb.tpHandle;
exit 0
Q

kill $TP_PID 2>/dev/null || true
"""
    proc = _run_kdb_container(shell_cmd, timeout=45.0)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "WRONG_WORKTREE" not in proc.stdout + proc.stderr
    assert "Failed to load schema" not in proc.stdout + proc.stderr
    assert "RDB_TMP_TABLES:1" in proc.stdout
    assert "RDB_TMP_CONNECTED:1" in proc.stdout
    assert "RDB_DECOY_TABLES:1" in proc.stdout
    assert "RDB_DECOY_CONNECTED:1" in proc.stdout


def test_on_exit_propagates_teardown_failure_when_main_succeeded(tmp_path: Path) -> None:
    """trap on_exit EXIT must exit non-zero if Compose teardown fails after tests pass."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(
        """#!/usr/bin/env bash
echo "simulated trap teardown failure" >&2
exit 42
""",
        encoding="utf-8",
    )
    fake_docker.chmod(fake_docker.stat().st_mode | stat.S_IEXEC)

    proc = _run_bash(
        f"""
        export PATH="{fake_bin}:$PATH"
        source "{BOOT_SCRIPT}"
        COMPOSE_PROJECT="medusa-boot-trap-owned"
        COMPOSE_STARTED=1
        trap on_exit EXIT
        exit 0
        """
    )
    assert proc.returncode == 42, (
        f"Expected trap exit code 42, got {proc.returncode}.\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    assert "simulated trap teardown failure" in proc.stderr


def test_medusa_root_override_and_relative_script_path() -> None:
    """Explicit MEDUSA_ROOT override and relative script path must beat decoy CWD."""
    shell_cmd = r"""
set -eu
mkdir -p /tmp/decoy/src/q
printf "'WRONG_WORKTREE_INIT\n" > /tmp/decoy/src/q/init.q

# Relative path from decoy CWD pointing to /work
cd /tmp/decoy
unset MEDUSA_ROOT
q ../../work/src/q/init.q -q <<'Q'
-1 "REL_TABLES_OK:",string all `exchange`balance`position`target`order`trade`transaction`datum`flag in tables `.;
exit 0
Q

# Explicit MEDUSA_ROOT override when launched from decoy CWD with relative script
cd /tmp/decoy
MEDUSA_ROOT=/work q /work/src/q/init.q -q <<'Q'
-1 "ENV_ROOT:",.medusa.root;
exit 0
Q
"""
    proc = _run_kdb_container(shell_cmd, timeout=45.0)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
    assert "WRONG_WORKTREE" not in proc.stdout + proc.stderr
    assert "REL_TABLES_OK:1" in proc.stdout
    assert "ENV_ROOT:/work" in proc.stdout

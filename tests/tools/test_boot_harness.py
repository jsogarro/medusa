"""Regression tests for T1.11 boot smoke harness and q script root resolvers."""

from __future__ import annotations

import os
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


def test_boot_script_does_not_discard_q_exit_status() -> None:
    """tests/q/test_boot.sh must not swallow q launch exit statuses with || true."""
    text = BOOT_SCRIPT.read_text(encoding="utf-8")
    assert "run_q_in_dir" in text
    for line in text.splitlines():
        if "run_q_in_dir" in line:
            assert "|| true" not in line, f"Launch line discards exit status: {line}"
    assert "Medusa initialized successfully" in text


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
    """Readiness probe must retry until predicate passes and close handles on error."""
    _require_kdb_docker()
    probe_proc = _run_bash(
        f"""
        source "{BOOT_SCRIPT}"
        emit_compose_probe 15010 15011 15012 15013 8 1000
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
  1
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
# Check server handle count right after probe finishes (must be 0 leaked handles)
LEAKED=$(q -q <<'QCHK'
h:hopen (`$":127.0.0.1:15010";2000);
-1 "TP_MAX_HANDLES:",string h "maxHandles";
-1 "TP_OPEN_HANDLES:",string (h "count key .z.W") - 1;
hclose h;
exit 0
QCHK
)
echo "$LEAKED"
kill $P1 $P2 $P3 $P4 2>/dev/null || true
exit $RC
"""
    proc = _run_kdb_container(shell_cmd, timeout=30.0)
    assert proc.returncode == 0, f"Probe should succeed after retries:\n{proc.stdout}\n{proc.stderr}"
    assert "COMPOSE_TP_15010_SUBS:1" in proc.stdout
    assert "TP_MAX_HANDLES:1" in proc.stdout, f"Handle leaked during retry:\n{proc.stdout}"
    assert "TP_OPEN_HANDLES:0" in proc.stdout, f"Open handle left behind:\n{proc.stdout}"


# ---------------------------------------------------------------------------
# Finding (5): Rendered Compose config port mappings & test-owned teardown failure
# ---------------------------------------------------------------------------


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

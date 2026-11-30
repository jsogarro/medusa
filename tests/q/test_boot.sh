#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
KDB_QHOME="${KDB_QHOME:-${HOME}/q}"
LICENSE_FILE="${KDB_QHOME}/kc-linux.lic"
IMAGE="${MEDUSA_KDB_IMAGE:-kdb-l64}"
COMPOSE_FILE="${COMPOSE_FILE:-${ROOT_DIR}/docker-compose.yml}"
COMPOSE_PROJECT="${COMPOSE_PROJECT:-medusa-boot-$$}"
COMPOSE_STARTED=0
TMP_DIR=""
PROBE_TIMEOUT_SEC="${PROBE_TIMEOUT_SEC:-30}"
COMPOSE_PROBE_TIMEOUT_SEC="${COMPOSE_PROBE_TIMEOUT_SEC:-45}"
IPC_CONNECT_TIMEOUT_MS="${IPC_CONNECT_TIMEOUT_MS:-2000}"

cleanup() {
  local teardown_rc=0
  local teardown_log=""

  if [ "${COMPOSE_STARTED}" -eq 1 ]; then
    teardown_log="$(mktemp)"
    QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" down >"${teardown_log}" 2>&1 || teardown_rc=$?
    if [ "${teardown_rc}" -ne 0 ]; then
      echo "FAIL: test-owned Compose teardown failed for project '${COMPOSE_PROJECT}' (exit ${teardown_rc})" >&2
      cat "${teardown_log}" >&2
    fi
    rm -f "${teardown_log}"
    COMPOSE_STARTED=0
  fi

  if [ -n "${TMP_DIR}" ] && [ -d "${TMP_DIR}" ]; then
    rm -rf "${TMP_DIR}"
  fi

  return "${teardown_rc}"
}

on_exit() {
  local script_rc=$?
  local cleanup_rc=0
  cleanup || cleanup_rc=$?
  if [ "${script_rc}" -ne 0 ]; then
    exit "${script_rc}"
  fi
  exit "${cleanup_rc}"
}

run_q_in_dir() {
  local workdir="$1"
  local script="$2"
  local probe="$3"
  local out_file="$4"
  local rc=0

  docker run --rm -i --platform linux/amd64 \
    -v "${LICENSE_FILE}:/opt/kdb/kc.lic:ro" \
    -v "${ROOT_DIR}:/work:ro" \
    -w "${workdir}" \
    -e QHOME=/opt/kdb \
    -e QLIC=/opt/kdb \
    --entrypoint sh \
    "${IMAGE}" -c "q '${script}' -q" >"${out_file}" 2>&1 <<EOF || rc=$?
${probe}
exit 0
EOF
  return "${rc}"
}

assert_q_output() {
  local label="$1"
  local out_file="$2"
  local status="$3"
  shift 3

  if [ "${status}" -ne 0 ]; then
    echo "FAIL: ${label} — process exited with status ${status}" >&2
    cat "${out_file}" >&2
    return 1
  fi

  # Scan the captured file directly (no producer pipe) to avoid pipefail+SIGPIPE.
  if grep -Eq "^'" "${out_file}"; then
    echo "FAIL: ${label} — q raised an error during boot" >&2
    cat "${out_file}" >&2
    return 1
  fi

  local expected
  for expected in "$@"; do
    if ! grep -Fq -- "${expected}" "${out_file}"; then
      echo "FAIL: ${label} — expected '${expected}'" >&2
      cat "${out_file}" >&2
      return 1
    fi
  done

  echo "PASS: ${label}"
}

emit_compose_probe() {
  local tp_port="${1:-5010}"
  local rdb_port="${2:-5011}"
  local hdb_port="${3:-5012}"
  local eng_port="${4:-5013}"
  local timeout_sec="${5:-${PROBE_TIMEOUT_SEC}}"
  local conn_timeout_ms="${6:-${IPC_CONNECT_TIMEOUT_MS}}"

  cat <<EOF
waitReady:{[p;fn;pred;timeoutSec;connMs] deadline:.z.p + "n"\$1000000000j * timeoutSec; lastState:\`not_attempted; while[.z.p < deadline; hRes:@[{[pt;ms;dummy] (\`ok; hopen (\`\$":127.0.0.1:",string pt; ms))}[p;connMs];::;{ (\`connect_err;x) }]; if[\`ok~first hRes; h:last hRes; r:@[{[handle;f;dummy] (\`ok; f handle)}[h;fn];::;{ (\`ipc_err;x) }]; @[hclose;h;{::}]; if[\`ok~first r; if[pred last r; :last r]; lastState:(\`unexpected; last r)]; if[not \`ok~first r; lastState:r]]; if[not \`ok~first hRes; lastState:hRes]; if[.z.p < deadline; system "sleep 1"]]; -2 "TIMEOUT port ",string[p],": ",.Q.s1 lastState; exit 1};
rdbSum:waitReady[${rdb_port};{x "1+1"};{2~x};${timeout_sec};${conn_timeout_ms}];
-1 "COMPOSE_RDB_${rdb_port}_SUM:",string rdbSum;
rdbTabs:waitReady[${rdb_port};{all \`orderbook\`trade\`gds_alert in x "tables \`."};{1b~x};${timeout_sec};${conn_timeout_ms}];
-1 "COMPOSE_RDB_${rdb_port}_TABLES:",string rdbTabs;
tpSubs:waitReady[${tp_port};{x (\`.u.subCount;::)};{1<=x};${timeout_sec};${conn_timeout_ms}];
-1 "COMPOSE_TP_${tp_port}_SUBS:",string tpSubs;
hdbSum:waitReady[${hdb_port};{x "1+1"};{2~x};${timeout_sec};${conn_timeout_ms}];
-1 "COMPOSE_HDB_${hdb_port}_SUM:",string hdbSum;
engRes:waitReady[${eng_port};{x (\`.risk.validateOrder;\`momentum;\`BTCUSD;\`binance;\`buy;1000000j;50000000000j)};{0<count x};${timeout_sec};${conn_timeout_ms}];
-1 "COMPOSE_ENGINE_${eng_port}_OK:",string 0<count engRes;
exit 0
EOF
}

compose_probe_shell_cmd() {
  local wall_timeout_sec="${1:-${COMPOSE_PROBE_TIMEOUT_SEC}}"
  printf 'timeout -k 2 %s q -q' "${wall_timeout_sec}"
}

run_compose_probe() {
  local probe_file="$1"
  local out_file="$2"
  local wall_timeout_sec="${3:-${COMPOSE_PROBE_TIMEOUT_SEC}}"
  local rc=0
  local probe_cmd
  probe_cmd="$(compose_probe_shell_cmd "${wall_timeout_sec}")"

  QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" \
    exec -T kdb sh -c "${probe_cmd}" < "${probe_file}" >"${out_file}" 2>&1 || rc=$?
  return "${rc}"
}

verify_compose_config() {
  local compose_file="${1:-${COMPOSE_FILE}}"
  local config_file
  config_file="$(mktemp)"
  local rc=0

  QHOME="${KDB_QHOME}" docker compose -f "${compose_file}" config --format json >"${config_file}" 2>&1 || rc=$?
  if [ "${rc}" -ne 0 ]; then
    echo "FAIL: docker compose config failed for ${compose_file}" >&2
    cat "${config_file}" >&2
    rm -f "${config_file}"
    return 1
  fi

  python3 - "${config_file}" <<'PY' || rc=$?
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    cfg = json.load(fh)

services = cfg.get("services") or {}
kdb_services = {
    name: svc
    for name, svc in services.items()
    if name == "kdb" or name.startswith("kdb-")
}
if not kdb_services:
    print("FAIL: no kdb services found in rendered Compose config", file=sys.stderr)
    sys.exit(1)

for name, svc in sorted(kdb_services.items()):
    image = svc.get("image") or ""
    platform = svc.get("platform") or ""
    if "kdb-l32" in image or platform == "linux/386":
        print(f"FAIL: service {name} uses 32-bit image/platform ({image}, {platform})", file=sys.stderr)
        sys.exit(1)
    if "kdb-l64" not in image or platform != "linux/amd64":
        print(
            f"FAIL: service {name} must use kdb-l64 on linux/amd64 (got image={image!r}, platform={platform!r})",
            file=sys.stderr,
        )
        sys.exit(1)

kdb_svc = services.get("kdb") or {}
ports = kdb_svc.get("ports") or []
expected_targets = {5010, 5011, 5012, 5013}
found_targets = {}
for entry in ports:
    target = int(entry.get("target", 0))
    if target in expected_targets:
        found_targets[target] = entry

missing = sorted(expected_targets - set(found_targets))
if missing:
    print(f"FAIL: rendered Compose kdb service missing advertised ports: {missing}", file=sys.stderr)
    sys.exit(1)

for target in sorted(expected_targets):
    mapping = found_targets[target]
    host_ip = mapping.get("host_ip")
    published = str(mapping.get("published") or "")
    protocol = mapping.get("protocol", "tcp")
    if host_ip != "127.0.0.1":
        print(f"FAIL: port {target} must bind 127.0.0.1 (got host_ip={host_ip!r})", file=sys.stderr)
        sys.exit(1)
    if published != str(target):
        print(f"FAIL: port {target} expected host port {target} (got {published!r})", file=sys.stderr)
        sys.exit(1)
    if protocol != "tcp":
        print(f"FAIL: port {target} expected tcp protocol (got {protocol!r})", file=sys.stderr)
        sys.exit(1)

for sibling in ("kdb-rdb", "kdb-hdb", "kdb-trading"):
    if sibling not in services:
        print(f"FAIL: rendered Compose config missing service {sibling}", file=sys.stderr)
        sys.exit(1)
    if services[sibling].get("network_mode") != "service:kdb":
        print(f"FAIL: service {sibling} must use network_mode service:kdb", file=sys.stderr)
        sys.exit(1)

print("PASS: rendered Compose config verifies kdb-l64 (linux/amd64) and 127.0.0.1:5010-5013 host mappings")
PY
  rm -f "${config_file}"
  return "${rc}"
}

main() {
  if [ ! -f "${LICENSE_FILE}" ]; then
    echo "FAIL: missing Linux q license at ${LICENSE_FILE}" >&2
    exit 1
  fi

  TMP_DIR="$(mktemp -d)"
  trap on_exit EXIT

  local init_probe
  init_probe="$(cat <<'Q'
-1 "BOOT_ROOT:",.medusa.root; -1 "BOOT_TABLES_OK:",string all `exchange`balance`position`target`order`trade`transaction`datum`flag in tables `.; -1 "BOOT_STATE_OK:",string (0<count .ipc.syncAllow) and (0<count .config.risk.limits) and (100h=type .risk.validateOrder) and (100h=type .tca.initTCASchema) and (100h=type .z.pg);
Q
)"

  local out_file rc

  echo "=== 1. Boot init.q from repo root ==="
  out_file="${TMP_DIR}/init_root.log"
  rc=0
  run_q_in_dir "/work" "src/q/init.q" "${init_probe}" "${out_file}" || rc=$?
  assert_q_output "init.q from repo root" "${out_file}" "${rc}" \
    "Medusa initialized successfully" \
    "BOOT_ROOT:/work" \
    "BOOT_TABLES_OK:1" \
    "BOOT_STATE_OK:1"

  echo "=== 2. Boot init.q from src/q and arbitrary directory ==="
  out_file="${TMP_DIR}/init_srcq.log"
  rc=0
  run_q_in_dir "/work/src/q" "init.q" "${init_probe}" "${out_file}" || rc=$?
  assert_q_output "init.q from src/q" "${out_file}" "${rc}" \
    "Medusa initialized successfully" \
    "BOOT_ROOT:/work" \
    "BOOT_TABLES_OK:1" \
    "BOOT_STATE_OK:1"

  out_file="${TMP_DIR}/init_tmp.log"
  rc=0
  run_q_in_dir "/tmp" "/work/src/q/init.q" "${init_probe}" "${out_file}" || rc=$?
  assert_q_output "init.q from /tmp" "${out_file}" "${rc}" \
    "Medusa initialized successfully" \
    "BOOT_ROOT:/work" \
    "BOOT_TABLES_OK:1" \
    "BOOT_STATE_OK:1"

  echo "=== 3. Nested loaders and tickerplant from repo root, src/q, and /tmp ==="
  local schema_probe risk_probe tp_probe
  schema_probe='.qg.initAllTables[]; .qg.validateSchema[]; -1 "SCHEMA_ROOT:",.qg.schemaRoot; -1 "SCHEMA_OK:",string count tables `.;'
  risk_probe="$(cat <<'Q'
.risk.init[]; -1 "RISK_ROOT:",.risk.loaderRoot; -1 "RISK_OK:",string (100h=type .risk.validateOrder) and 0<count .risk.validateOrder[`momentum;`BTCUSD;`binance;`buy;1000000j;50000000000j];
Q
)"
  tp_probe='-1 "TP_ROOT:",.tp.root; -1 "TP_OK:",string count .u.t; -1 "TP_IPC_OK:",string 100h=type .z.pg;'

  out_file="${TMP_DIR}/schema_root.log"
  rc=0
  run_q_in_dir "/work" "src/q/schema/init.q" "${schema_probe}" "${out_file}" || rc=$?
  assert_q_output "schema/init.q from repo root" "${out_file}" "${rc}" \
    "Schema validation passed" \
    "SCHEMA_ROOT:/work" \
    "SCHEMA_OK:9"

  out_file="${TMP_DIR}/schema_srcq.log"
  rc=0
  run_q_in_dir "/work/src/q" "schema/init.q" "${schema_probe}" "${out_file}" || rc=$?
  assert_q_output "schema/init.q from src/q" "${out_file}" "${rc}" \
    "Schema validation passed" \
    "SCHEMA_ROOT:/work" \
    "SCHEMA_OK:9"

  out_file="${TMP_DIR}/schema_tmp.log"
  rc=0
  run_q_in_dir "/tmp" "/work/src/q/schema/init.q" "${schema_probe}" "${out_file}" || rc=$?
  assert_q_output "schema/init.q from /tmp" "${out_file}" "${rc}" \
    "Schema validation passed" \
    "SCHEMA_ROOT:/work" \
    "SCHEMA_OK:9"

  out_file="${TMP_DIR}/risk_root.log"
  rc=0
  run_q_in_dir "/work" "src/q/risk/init.q" "${risk_probe}" "${out_file}" || rc=$?
  assert_q_output "risk/init.q from repo root" "${out_file}" "${rc}" \
    "Risk management loaded: .risk namespace" \
    "RISK_ROOT:/work" \
    "RISK_OK:1"

  out_file="${TMP_DIR}/risk_srcq.log"
  rc=0
  run_q_in_dir "/work/src/q" "risk/init.q" "${risk_probe}" "${out_file}" || rc=$?
  assert_q_output "risk/init.q from src/q" "${out_file}" "${rc}" \
    "Risk management loaded: .risk namespace" \
    "RISK_ROOT:/work" \
    "RISK_OK:1"

  out_file="${TMP_DIR}/risk_tmp.log"
  rc=0
  run_q_in_dir "/tmp" "/work/src/q/risk/init.q" "${risk_probe}" "${out_file}" || rc=$?
  assert_q_output "risk/init.q from /tmp" "${out_file}" "${rc}" \
    "Risk management loaded: .risk namespace" \
    "RISK_ROOT:/work" \
    "RISK_OK:1"

  out_file="${TMP_DIR}/tp_root.log"
  rc=0
  run_q_in_dir "/work" "src/q/tick/tp.q" "${tp_probe}" "${out_file}" || rc=$?
  assert_q_output "tick/tp.q from repo root" "${out_file}" "${rc}" \
    "Medusa Tickerplant initialized on port" \
    "TP_ROOT:/work" \
    "TP_OK:3" \
    "TP_IPC_OK:1"

  out_file="${TMP_DIR}/tp_srcq.log"
  rc=0
  run_q_in_dir "/work/src/q" "tick/tp.q" "${tp_probe}" "${out_file}" || rc=$?
  assert_q_output "tick/tp.q from src/q" "${out_file}" "${rc}" \
    "Medusa Tickerplant initialized on port" \
    "TP_ROOT:/work" \
    "TP_OK:3" \
    "TP_IPC_OK:1"

  out_file="${TMP_DIR}/tp_tmp.log"
  rc=0
  run_q_in_dir "/tmp" "/work/src/q/tick/tp.q" "${tp_probe}" "${out_file}" || rc=$?
  assert_q_output "tick/tp.q from /tmp" "${out_file}" "${rc}" \
    "Medusa Tickerplant initialized on port" \
    "TP_ROOT:/work" \
    "TP_OK:3" \
    "TP_IPC_OK:1"

  echo "=== 4. Rendered Compose configuration verifies 64-bit image and advertised host ports ==="
  verify_compose_config "${COMPOSE_FILE}"

  echo "=== 5. Compose starts advertised kdb processes and ports ==="
  local kdb_services=()
  local svc
  while IFS= read -r svc; do
    [ -n "${svc}" ] && kdb_services+=("${svc}")
  done < <(QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" config --services | grep -E '^kdb' || true)
  if [ "${#kdb_services[@]}" -eq 0 ]; then
    echo "FAIL: no kdb services found in ${COMPOSE_FILE}" >&2
    exit 1
  fi

  COMPOSE_STARTED=1
  QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" up -d "${kdb_services[@]}"

  local port bound
  for port in 5010 5011 5012 5013; do
    bound="$(QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" port kdb "${port}")"
    if [ "${bound}" != "127.0.0.1:${port}" ]; then
      echo "FAIL: Compose kdb port ${port} bound to '${bound}', expected '127.0.0.1:${port}'" >&2
      exit 1
    fi
  done
  echo "PASS: Compose published loopback host ports 127.0.0.1:5010-5013"

  local probe_file="${TMP_DIR}/compose_probe.q"
  local compose_out="${TMP_DIR}/compose_out.log"
  emit_compose_probe 5010 5011 5012 5013 "${PROBE_TIMEOUT_SEC}" "${IPC_CONNECT_TIMEOUT_MS}" > "${probe_file}"

  rc=0
  run_compose_probe "${probe_file}" "${compose_out}" "${COMPOSE_PROBE_TIMEOUT_SEC}" || rc=$?
  if [ "${rc}" -ne 0 ] || ! grep -Fq -- "COMPOSE_ENGINE_5013_OK:1" "${compose_out}"; then
    echo "--- Compose logs ---" >&2
    QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${COMPOSE_FILE}" logs --no-color >&2 || true
  fi

  assert_q_output "Compose TP/RDB/HDB/Engine readiness" "${compose_out}" "${rc}" \
    "COMPOSE_TP_5010_SUBS:1" \
    "COMPOSE_RDB_5011_SUM:2" \
    "COMPOSE_RDB_5011_TABLES:1" \
    "COMPOSE_HDB_5012_SUM:2" \
    "COMPOSE_ENGINE_5013_OK:1"

  echo "ALL BOOT TESTS PASSED"
}

if [ "${BASH_SOURCE[0]}" = "$0" ]; then
  main "$@"
fi

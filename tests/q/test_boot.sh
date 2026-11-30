#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
KDB_QHOME="${KDB_QHOME:-${HOME}/q}"
LICENSE_FILE="${KDB_QHOME}/kc-linux.lic"
IMAGE="${MEDUSA_KDB_IMAGE:-kdb-l64}"
COMPOSE_PROJECT="medusa-boot-$$"
COMPOSE_STARTED=0
PROBE_FILE="$(mktemp)"

if [ ! -f "${LICENSE_FILE}" ]; then
  echo "FAIL: missing Linux q license at ${LICENSE_FILE}" >&2
  exit 1
fi

cleanup() {
  rm -f "${PROBE_FILE}"
  if [ "${COMPOSE_STARTED}" -eq 1 ]; then
    QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${ROOT_DIR}/docker-compose.yml" down --remove-orphans >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

run_q_in_dir() {
  local workdir="$1"
  local script="$2"
  local probe="$3"
  docker run --rm -i --platform linux/amd64 \
    -v "${LICENSE_FILE}:/opt/kdb/kc.lic:ro" \
    -v "${ROOT_DIR}:/work:ro" \
    -w "${workdir}" \
    -e QHOME=/opt/kdb \
    -e QLIC=/opt/kdb \
    --entrypoint sh \
    "${IMAGE}" -c "q '${script}' -q" <<EOF
${probe}
exit 0
EOF
}

assert_contains() {
  local label="$1"
  local output="$2"
  local expected="$3"
  if ! printf '%s\n' "${output}" | grep -Fq "${expected}"; then
    echo "FAIL: ${label} — expected '${expected}'" >&2
    printf '%s\n' "${output}" >&2
    exit 1
  fi
  if printf '%s\n' "${output}" | grep -Eq "^'"; then
    echo "FAIL: ${label} — q raised an error during boot" >&2
    printf '%s\n' "${output}" >&2
    exit 1
  fi
  echo "PASS: ${label}"
}

echo "=== 1. Boot init.q from repo root ==="
OUT_ROOT="$(run_q_in_dir "/work" "src/q/init.q" '-1 "BOOT_QUERY:",string 1+1; -1 "BOOT_TABLES:",string count tables `.;' 2>&1 || true)"
assert_contains "init.q from repo root answers trivial query" "${OUT_ROOT}" "BOOT_QUERY:2"

echo "=== 2. Boot init.q from src/q and arbitrary directory ==="
OUT_SRCQ="$(run_q_in_dir "/work/src/q" "init.q" '-1 "BOOT_QUERY:",string 1+1; -1 "BOOT_TABLES:",string count tables `.;' 2>&1 || true)"
assert_contains "init.q from src/q answers trivial query" "${OUT_SRCQ}" "BOOT_QUERY:2"

OUT_TMP="$(run_q_in_dir "/tmp" "/work/src/q/init.q" '-1 "BOOT_QUERY:",string 1+1; -1 "BOOT_TABLES:",string count tables `.;' 2>&1 || true)"
assert_contains "init.q from /tmp answers trivial query" "${OUT_TMP}" "BOOT_QUERY:2"

echo "=== 3. Nested loaders and tickerplant from repo root and src/q ==="
OUT_SCHEMA_ROOT="$(run_q_in_dir "/work" "src/q/schema/init.q" '.qg.initAllTables[]; .qg.validateSchema[]; -1 "SCHEMA_OK:",string count tables `.;' 2>&1 || true)"
assert_contains "schema/init.q from repo root" "${OUT_SCHEMA_ROOT}" "SCHEMA_OK:9"

OUT_SCHEMA_SRCQ="$(run_q_in_dir "/work/src/q" "schema/init.q" '.qg.initAllTables[]; .qg.validateSchema[]; -1 "SCHEMA_OK:",string count tables `.;' 2>&1 || true)"
assert_contains "schema/init.q from src/q" "${OUT_SCHEMA_SRCQ}" "SCHEMA_OK:9"

OUT_RISK_ROOT="$(run_q_in_dir "/work" "src/q/risk/init.q" '.risk.init[]; -1 "RISK_OK:",string 1+1;' 2>&1 || true)"
assert_contains "risk/init.q from repo root" "${OUT_RISK_ROOT}" "RISK_OK:2"

OUT_RISK_SRCQ="$(run_q_in_dir "/work/src/q" "risk/init.q" '.risk.init[]; -1 "RISK_OK:",string 1+1;' 2>&1 || true)"
assert_contains "risk/init.q from src/q" "${OUT_RISK_SRCQ}" "RISK_OK:2"

OUT_TP_ROOT="$(run_q_in_dir "/work" "src/q/tick/tp.q" '-1 "TP_OK:",string count .u.t;' 2>&1 || true)"
assert_contains "tick/tp.q initializes tickerplant from repo root" "${OUT_TP_ROOT}" "TP_OK:3"

OUT_TP_SRCQ="$(run_q_in_dir "/work/src/q" "tick/tp.q" '-1 "TP_OK:",string count .u.t;' 2>&1 || true)"
assert_contains "tick/tp.q initializes tickerplant from src/q" "${OUT_TP_SRCQ}" "TP_OK:3"

echo "=== 4. Compose configuration uses licensed 64-bit image ==="
if grep -Eq 'kdb-l32|linux/386' "${ROOT_DIR}/docker-compose.yml"; then
  echo "FAIL: docker-compose.yml still references kdb-l32 or linux/386" >&2
  exit 1
fi
if ! grep -Fq 'kdb-l64' "${ROOT_DIR}/docker-compose.yml"; then
  echo "FAIL: docker-compose.yml does not reference kdb-l64" >&2
  exit 1
fi
echo "PASS: docker-compose.yml references licensed 64-bit kdb-l64 image"

echo "=== 5. Compose starts advertised kdb processes and ports ==="
KDB_SERVICES=()
while IFS= read -r svc; do
  [ -n "${svc}" ] && KDB_SERVICES+=("${svc}")
done < <(QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${ROOT_DIR}/docker-compose.yml" config --services | grep -E '^kdb' || true)
if [ "${#KDB_SERVICES[@]}" -eq 0 ]; then
  echo "FAIL: no kdb services found in docker-compose.yml" >&2
  exit 1
fi

COMPOSE_STARTED=1
QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${ROOT_DIR}/docker-compose.yml" up -d "${KDB_SERVICES[@]}"

cat <<'EOF' > "${PROBE_FILE}"
waitPort:{[p;fn] i:0; while[i<20; r:@[{[pt;f;dummy] h:hopen pt; res:f h; hclose h; (`ok;res)}[p;fn];::;{(`err;x)}]; if[`ok~first r; :last r]; system "sleep 1"; i+:1]; -2 "TIMEOUT port ",string[p],": ",.Q.s1 last r; exit 1};
rdbSum:waitPort[5011;{x "1+1"}];
-1 "COMPOSE_RDB_5011_SUM:",string rdbSum;
rdbTabs:waitPort[5011;{all `orderbook`trade`gds_alert in x "tables `."}];
-1 "COMPOSE_RDB_5011_TABLES:",string rdbTabs;
tpSubs:waitPort[5010;{x (`.u.subCount;::)}];
-1 "COMPOSE_TP_5010_SUBS:",string tpSubs;
hdbSum:waitPort[5012;{x "1+1"}];
-1 "COMPOSE_HDB_5012_SUM:",string hdbSum;
engRes:waitPort[5013;{x (`.risk.validateOrder;`momentum;`BTCUSD;`binance;`buy;1000000j;50000000000j)}];
-1 "COMPOSE_ENGINE_5013_OK:",string 0<count engRes;
exit 0
EOF

OUT_COMPOSE="$(QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${ROOT_DIR}/docker-compose.yml" exec -T kdb q -q < "${PROBE_FILE}" 2>&1 || true)"
if ! printf '%s\n' "${OUT_COMPOSE}" | grep -Fq "COMPOSE_ENGINE_5013_OK:1"; then
  echo "--- Compose logs ---" >&2
  QHOME="${KDB_QHOME}" docker compose -p "${COMPOSE_PROJECT}" -f "${ROOT_DIR}/docker-compose.yml" logs --no-color >&2 || true
fi
assert_contains "Compose TP on 5010 has subscribed RDB" "${OUT_COMPOSE}" "COMPOSE_TP_5010_SUBS:1"
assert_contains "Compose RDB on 5011 answers trivial query" "${OUT_COMPOSE}" "COMPOSE_RDB_5011_SUM:2"
assert_contains "Compose RDB on 5011 holds tick tables" "${OUT_COMPOSE}" "COMPOSE_RDB_5011_TABLES:1"
assert_contains "Compose HDB on 5012 answers trivial query" "${OUT_COMPOSE}" "COMPOSE_HDB_5012_SUM:2"
assert_contains "Compose Trading Engine on 5013 answers allow-listed IPC call" "${OUT_COMPOSE}" "COMPOSE_ENGINE_5013_OK:1"

echo "ALL BOOT TESTS PASSED"

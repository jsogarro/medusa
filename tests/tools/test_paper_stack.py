"""Static and Compose config checks for the local Alpaca paper MVP stack."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DOCKERFILE_RUST = REPO_ROOT / "Dockerfile.rust"
DOCKERIGNORE_RUST = REPO_ROOT / "src" / "rust" / ".dockerignore"
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"
ALPACA_CONFIG = REPO_ROOT / "configs" / "alpaca.toml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
RUST_CONTEXT = REPO_ROOT / "src" / "rust"

DEFAULT_Q_SERVICES = {"kdb", "kdb-rdb", "kdb-hdb", "kdb-trading"}
CRYPTO_NAMES = ("binance", "bitstamp", "coinbase", "kraken")


def _dockerfile_copy_sources(dockerfile: Path) -> list[tuple[str, list[str]]]:
    results: list[tuple[str, list[str]]] = []
    for raw_line in dockerfile.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or not line.upper().startswith("COPY "):
            continue
        tokens = line.split()[1:]
        if any(tok.startswith("--from=") for tok in tokens):
            continue
        non_flags = [tok for tok in tokens if not tok.startswith("--")]
        if len(non_flags) >= 2:
            results.append((line, non_flags[:-1]))
    return results


def _ci_rust_toolchain() -> str:
    text = CI_WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r'toolchain:\s*"([0-9]+\.[0-9]+\.[0-9]+)"', text)
    assert match is not None, (
        "Pinned Rust toolchain missing from .github/workflows/ci.yml"
    )
    return match.group(1)


def _dockerignore_includes(rules: list[str], rel_path: str) -> bool:
    """Evaluate Docker .dockerignore rules (last matching rule wins)."""
    ignored = False
    for raw in rules:
        rule = raw.strip()
        if not rule or rule.startswith("#"):
            continue
        negated = rule.startswith("!")
        pattern = rule[1:] if negated else rule
        if pattern.endswith("/**"):
            prefix = pattern[:-3]
            matched = rel_path == prefix or rel_path.startswith(prefix + "/")
        elif pattern.startswith("**/"):
            tail = pattern[3:]
            matched = fnmatch.fnmatch(rel_path, tail) or any(
                fnmatch.fnmatch(part, tail) for part in rel_path.split("/")
            )
        else:
            matched = fnmatch.fnmatch(rel_path, pattern)
        if matched:
            ignored = not negated
    return not ignored


def _render_compose_json(*extra_args: str) -> dict[str, object]:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI not installed")

    env = os.environ.copy()
    env.pop("COMPOSE_PROJECT_NAME", None)
    rendered = subprocess.run(
        [
            docker,
            "compose",
            "-f",
            str(COMPOSE_FILE),
            *extra_args,
            "config",
            "--format",
            "json",
        ],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert rendered.returncode == 0, f"docker compose config failed:\n{rendered.stderr}"
    return json.loads(rendered.stdout)


def test_dockerfile_rust_matches_ci_toolchain_and_locked_build() -> None:
    text = DOCKERFILE_RUST.read_text(encoding="utf-8")
    toolchain = _ci_rust_toolchain()
    assert f"FROM rust:{toolchain}-bookworm AS builder" in text
    assert "cargo build --workspace --release --locked" in text
    assert "ca-certificates.crt" in text
    assert "libssl.so.3" in text and "libcrypto.so.3" in text
    assert "ldconfig" in text
    for binary in (
        "exchange-daemon",
        "gds-trade-subscriber",
        "gds-orderbook-subscriber",
    ):
        assert f"/usr/src/medusa/target/release/{binary}" in text


def test_dockerfile_rust_copies_only_explicit_workspace_paths() -> None:
    copies = _dockerfile_copy_sources(DOCKERFILE_RUST)
    assert copies

    copied: list[str] = []
    for raw_line, sources in copies:
        for src in sources:
            assert src not in {".", "./", "src/rust", "src/rust/"}, (
                f"Broad COPY forbidden: {raw_line}"
            )
            assert "*" not in src and "?" not in src, f"Glob COPY forbidden: {raw_line}"
            resolved = (RUST_CONTEXT / src).resolve()
            assert resolved.is_relative_to(RUST_CONTEXT.resolve())
            assert resolved.exists(), (
                f"Missing COPY source {src!r} under {RUST_CONTEXT}"
            )
            copied.append(src)

    assert "Cargo.toml" in copied and "Cargo.lock" in copied
    workspace = tomllib.loads((RUST_CONTEXT / "Cargo.toml").read_text(encoding="utf-8"))
    for member in workspace["workspace"]["members"]:
        assert f"{member}/Cargo.toml" in copied
        assert f"{member}/src" in copied


def test_rust_dockerignore_allowlists_sources_and_excludes_secrets() -> None:
    assert DOCKERIGNORE_RUST.is_file(), "src/rust/.dockerignore allowlist is required"
    rules = DOCKERIGNORE_RUST.read_text(encoding="utf-8").splitlines()
    workspace = tomllib.loads((RUST_CONTEXT / "Cargo.toml").read_text(encoding="utf-8"))

    assert _dockerignore_includes(rules, "Cargo.toml")
    assert _dockerignore_includes(rules, "Cargo.lock")
    for member in workspace["workspace"]["members"]:
        assert _dockerignore_includes(rules, f"{member}/Cargo.toml")
        assert _dockerignore_includes(rules, f"{member}/src/lib.rs")

    for forbidden in (
        ".env",
        ".env.local",
        "kc-linux.lic",
        "secrets.key",
        "cert.pem",
        "target/release/exchange-daemon",
        "exchange-connector/.env",
        "exchange-connector/src/.env",
        "exchange-daemon/src/secret.pem",
    ):
        assert not _dockerignore_includes(rules, forbidden), f"Must exclude {forbidden}"


def test_compose_disables_jupyter_crypto_and_env_files() -> None:
    lowered = COMPOSE_FILE.read_text(encoding="utf-8").lower()
    assert "jupyter" not in lowered
    assert "8888" not in lowered
    assert "--allow-root" not in lowered
    assert "env_file" not in lowered
    assert "stub_mode" not in lowered
    for crypto in CRYPTO_NAMES:
        assert crypto not in lowered


def test_compose_default_has_only_four_q_services_and_opt_in_rust() -> None:
    default_cfg = _render_compose_json()
    default_services = default_cfg["services"]
    assert isinstance(default_services, dict)
    assert set(default_services.keys()) == DEFAULT_Q_SERVICES

    ports = default_services["kdb"].get("ports") or []
    published = {
        (p.get("host_ip"), int(p.get("target", 0)), str(p.get("published")))
        for p in ports
    }
    assert published == {
        ("127.0.0.1", 5010, "5010"),
        ("127.0.0.1", 5011, "5011"),
        ("127.0.0.1", 5012, "5012"),
        ("127.0.0.1", 5013, "5013"),
    }

    rust_cfg = _render_compose_json("--profile", "rust-container")
    rust_services = rust_cfg["services"]
    assert isinstance(rust_services, dict)
    assert set(rust_services.keys()) == DEFAULT_Q_SERVICES | {"rust-daemon"}

    daemon = rust_services["rust-daemon"]
    context_dir = Path(daemon["build"]["context"]).resolve()
    dockerfile_path = (context_dir / daemon["build"]["dockerfile"]).resolve()
    assert context_dir == RUST_CONTEXT.resolve()
    assert dockerfile_path == DOCKERFILE_RUST.resolve()
    assert daemon.get("network_mode") == "service:kdb"
    assert not daemon.get("networks")
    assert "kdb" in (daemon.get("depends_on") or {})
    assert daemon["environment"]["KDB_HOST"] == "localhost"
    assert str(daemon["environment"]["KDB_PORT"]) == "5010"


def test_alpaca_toml_is_paper_only_and_credential_free() -> None:
    raw = ALPACA_CONFIG.read_text(encoding="utf-8")
    assert "api.alpaca.markets" not in raw
    parsed = tomllib.loads(raw)
    alpaca = parsed["alpaca"]
    assert alpaca["paper_mode"] is True
    assert "api_key" not in alpaca and "secret_key" not in alpaca
    assert alpaca["kdb"]["tp_port"] == 5010
    assert not alpaca["kdb"].get("tp_password")

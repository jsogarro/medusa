.PHONY: all rust python q test test-rust test-python test-q test-q-docker test-q-boot test-electron docker-up docker-down docker-logs clean lint lint-rust lint-python lint-q lint-electron

RUST_DIR := src/rust
PYTHON_DIR := src/python
Q_DIR := src/q
ELECTRON_DIR := src/electron
KDB_QHOME ?= $(HOME)/q

# ─── Build ────────────────────────────────────────────────────────────────────

all: rust python q
	@echo "✓ All components built successfully"

rust:
	@echo "Building Rust workspace..."
	cd $(RUST_DIR) && cargo build --workspace
	@echo "✓ Rust build complete"

python:
	@echo "Setting up Python package..."
	cd $(PYTHON_DIR) && pip install -e ".[dev]" --quiet
	@echo "✓ Python package installed"

q:
	@echo "Validating q source..."
	@test -f $(Q_DIR)/init.q || (echo "✗ init.q not found" && exit 1)
	@test -f $(Q_DIR)/schema/tables.q || (echo "✗ schema/tables.q not found" && exit 1)
	@echo "✓ q source validated"

# ─── Test ─────────────────────────────────────────────────────────────────────

test: test-rust test-python test-q test-electron
	@echo "✓ All tests passed"

test-rust:
	@echo "Running Rust tests..."
	cd $(RUST_DIR) && cargo test --workspace
	@echo "✓ Rust tests passed"

test-python:
	@echo "Running Python tests..."
	cd $(PYTHON_DIR) && pytest -rs tests/
	@echo "✓ Python tests passed"

test-electron:
	@echo "Running Electron tests..."
	cd $(ELECTRON_DIR) && npm test
	@echo "✓ Electron tests passed"

test-q:
	@echo "Running q tests..."
	@if [ -f tests/q/run_all_tests.q ]; then \
		if command -v q >/dev/null 2>&1; then \
			probe_dir=$$(mktemp -d); \
			printf 'exit 0\n' > "$$probe_dir/probe.q"; \
			if q "$$probe_dir/probe.q" >/dev/null 2>&1; then \
				rm -rf "$$probe_dir"; \
				q tests/q/run_all_tests.q; \
			else \
				rm -rf "$$probe_dir"; \
				echo "  host q probe failed — running in Docker..."; \
				$(MAKE) test-q-docker; \
			fi; \
		else \
			echo "  host q not found — running in Docker..."; \
			$(MAKE) test-q-docker; \
		fi; \
	else \
		echo "✗ Missing q test runner: tests/q/run_all_tests.q" >&2; \
		exit 1; \
	fi
	@echo "✓ q tests complete"

test-q-docker:
	@echo "Running q tests in Docker..."
	@test -f tests/q/run_all_tests.q || (echo "✗ Missing q test runner: tests/q/run_all_tests.q" >&2; exit 1)
	@test -f "$(KDB_QHOME)/kc-linux.lic" || (echo "Missing Linux q license: $(KDB_QHOME)/kc-linux.lic"; exit 1)
	@docker run --rm --platform linux/amd64 \
		-v "$(KDB_QHOME)":/opt/kdb:ro \
		-v "$(KDB_QHOME)/kc-linux.lic":/opt/kdb/kc.lic:ro \
		-v "$$(pwd)":/work \
		-w /work \
		-e QHOME=/opt/kdb \
		-e QLIC=/opt/kdb \
			kdb-l64 tests/q/run_all_tests.q
	@$(MAKE) test-q-boot
	@echo "✓ Docker q tests passed"

test-q-boot:
	@echo "Running q boot smoke tests..."
	@test -x tests/q/test_boot.sh || (echo "✗ Missing executable boot test: tests/q/test_boot.sh" >&2; exit 1)
	@KDB_QHOME="$(KDB_QHOME)" bash tests/q/test_boot.sh
	@echo "✓ q boot smoke tests passed"

# ─── Lint ─────────────────────────────────────────────────────────────────────

lint: lint-rust lint-python lint-q lint-electron
	@echo "✓ All linting passed"

lint-rust:
	@echo "Linting Rust..."
	cd $(RUST_DIR) && cargo clippy --workspace -- -D warnings
	cd $(RUST_DIR) && cargo fmt --check
	@echo "✓ Rust lint passed"

lint-python:
	@echo "Linting Python..."
	cd $(PYTHON_DIR) && ruff check .
	@echo "✓ Python lint passed"

lint-q:
	@echo "Linting q..."
	python3 scripts/q_lint.py
	@echo "✓ q lint passed"

lint-electron:
	@echo "Linting Electron..."
	cd $(ELECTRON_DIR) && npm run typecheck
	@echo "✓ Electron lint passed"

# ─── Docker ───────────────────────────────────────────────────────────────────

docker-up:
	docker compose up -d
	@echo "✓ Docker services started"

docker-down:
	docker compose down
	@echo "✓ Docker services stopped"

docker-logs:
	docker compose logs -f

# ─── Clean ────────────────────────────────────────────────────────────────────

clean:
	@echo "Cleaning build artifacts..."
	cd $(RUST_DIR) && cargo clean
	rm -rf $(PYTHON_DIR)/.venv
	rm -rf $(PYTHON_DIR)/*.egg-info
	rm -rf $(PYTHON_DIR)/.pytest_cache
	rm -rf $(PYTHON_DIR)/.mypy_cache
	rm -rf $(PYTHON_DIR)/.ruff_cache
	rm -rf $(PYTHON_DIR)/htmlcov
	@echo "✓ Clean complete"

# exchange-daemon

Long-running process that holds a kdb+ Tickerplant IPC session and handles graceful shutdown.

## Purpose

Connects to the kdb+ Tickerplant via `kdb-ipc` on startup and keeps the connection open until `SIGTERM` or `SIGINT` arrives. Market data ingestion runs in `gds-trade-subscriber` and `gds-orderbook-subscriber`, and table schemas are defined on the q side.

## Architecture

```
exchange-daemon → kdb-ipc → Tickerplant (port 5010)
```

## Features

- Connects to the kdb+ Tickerplant on startup (default `localhost:5010`)
- Retries initial IPC connections with exponential backoff in `kdb-ipc`
- Defines no tables and publishes no data after handshake
- Handles `SIGTERM` and `SIGINT` for clean shutdown

## Command Line Interface

```bash
exchange-daemon \
  --kdb-host localhost \
  --kdb-port 5010 \
  --kdb-user myuser
```

### Arguments

| Flag | Env | Default | Description |
|------|-----|---------|-------------|
| `--kdb-host` | `KDB_HOST` | `localhost` | kdb+ Tickerplant host |
| `--kdb-port` | `KDB_PORT` | `5010` | kdb+ Tickerplant port |
| `--kdb-user` | `KDB_USER` | `""` | kdb+ username (empty for no auth) |

CLI flags override the matching environment variables when both are set.

### Environment Variables

- `KDB_HOST`, `KDB_PORT`, `KDB_USER` — connection settings backed by `clap` environment fallbacks
- `KDB_PASSWORD` — kdb+ password (read from the environment only; defaults to empty and is never passed via CLI)
- `RUST_LOG` — `tracing` filter (defaults to `exchange_daemon=info,kdb_ipc=info`)

## Running

### Development

```bash
export KDB_PASSWORD="secret"
cargo run -p exchange-daemon -- --kdb-port 5010
```

### Production

```bash
export KDB_PASSWORD="secret"
./target/release/exchange-daemon \
  --kdb-host production-tp \
  --kdb-port 5010 \
  --kdb-user readonly
```

Or via environment variables (matching the opt-in `rust-container` Compose service):

```bash
KDB_HOST=localhost KDB_PORT=5010 RUST_LOG=exchange_daemon=info ./target/release/exchange-daemon
```

## Build

```bash
cargo build -p exchange-daemon
cargo build --release -p exchange-daemon
cargo test -p exchange-daemon
```

## Shutdown

Send `SIGTERM` or `SIGINT` (`Ctrl+C`) to stop the daemon:

1. Exit the shutdown signal wait
2. Drop the `KdbClient` IPC connection
3. Exit with status `0`

## Dependencies

- `kdb-ipc` — kdb+ IPC client
- `exchange-connector` — workspace exchange connector crate
- `tokio` — async runtime and signal handling
- `clap` — CLI argument and environment parsing
- `tracing` / `tracing-subscriber` — structured logging
- `anyhow` — error context and propagation

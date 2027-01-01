//! Configuration types for GDS subscribers
//!
//! Defines shared configuration for exchange connections and TP publishing.

use serde::Deserialize;
use std::time::Duration;

/// Top-level GDS subscriber configuration.
#[derive(Clone, Deserialize)]
pub struct GdsConfig {
    /// Tickerplant host
    pub tp_host: String,
    /// Tickerplant port
    pub tp_port: u16,
    /// kdb+ username (empty for no auth)
    pub tp_user: String,
    /// kdb+ password (from env var, not config file)
    pub tp_password: String,
    /// Exchange configurations
    pub exchanges: Vec<ExchangeConfig>,
    /// Health check timeout in seconds
    pub health_timeout_secs: u64,
}

// Hand-written so `{:?}` can never print the Tickerplant password.
impl std::fmt::Debug for GdsConfig {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("GdsConfig")
            .field("tp_host", &self.tp_host)
            .field("tp_port", &self.tp_port)
            .field("tp_user", &self.tp_user)
            .field("tp_password", &"<redacted>")
            .field("exchanges", &self.exchanges)
            .field("health_timeout_secs", &self.health_timeout_secs)
            .finish()
    }
}

impl GdsConfig {
    /// Returns the health timeout as a Duration.
    pub fn health_timeout(&self) -> Duration {
        Duration::from_secs(self.health_timeout_secs)
    }
}

impl Default for GdsConfig {
    fn default() -> Self {
        Self {
            tp_host: "localhost".to_string(),
            tp_port: 5010,
            tp_user: String::new(),
            tp_password: String::new(),
            exchanges: vec![
                ExchangeConfig::alpaca(),
                ExchangeConfig::binance(),
                ExchangeConfig::bitstamp(),
                ExchangeConfig::coinbase(),
                ExchangeConfig::kraken(),
            ],
            health_timeout_secs: 30,
        }
    }
}

/// Configuration for a single exchange connection.
#[derive(Debug, Clone, Deserialize)]
pub struct ExchangeConfig {
    /// Exchange name (bitstamp, coinbase, kraken)
    pub name: String,
    /// WebSocket URL
    pub ws_url: String,
    /// REST API base URL (for bootstrap/backfill only)
    pub rest_url: String,
    /// Trading pairs to subscribe to
    pub symbols: Vec<String>,
    /// Whether this exchange is enabled
    pub enabled: bool,
}

impl ExchangeConfig {
    pub fn binance() -> Self {
        Self {
            name: "binance".to_string(),
            ws_url: "wss://stream.binance.com:9443/ws".to_string(),
            rest_url: "https://api.binance.com".to_string(),
            symbols: vec!["BTC/USDT".to_string(), "ETH/USDT".to_string()],
            enabled: false,
        }
    }

    pub fn bitstamp() -> Self {
        Self {
            name: "bitstamp".to_string(),
            ws_url: "wss://ws.bitstamp.net".to_string(),
            rest_url: "https://www.bitstamp.net/api/v2".to_string(),
            symbols: vec!["btcusd".to_string(), "ethusd".to_string()],
            enabled: false,
        }
    }

    pub fn coinbase() -> Self {
        Self {
            name: "coinbase".to_string(),
            ws_url: "wss://ws-feed.exchange.coinbase.com".to_string(),
            rest_url: "https://api.exchange.coinbase.com".to_string(),
            symbols: vec!["BTC-USD".to_string(), "ETH-USD".to_string()],
            enabled: false,
        }
    }

    pub fn kraken() -> Self {
        Self {
            name: "kraken".to_string(),
            ws_url: "wss://ws.kraken.com/v2".to_string(),
            rest_url: "https://api.kraken.com/0/public".to_string(),
            symbols: vec!["BTC/USD".to_string(), "ETH/USD".to_string()],
            enabled: false,
        }
    }

    fn alpaca_enabled_from<F: Fn(&str) -> Option<std::ffi::OsString>>(get: F) -> bool {
        let has_keys = get("ALPACA_API_KEY")
            .and_then(|v| v.into_string().ok())
            .is_some()
            && get("ALPACA_SECRET_KEY")
                .and_then(|v| v.into_string().ok())
                .is_some();
        let paper_ok = get("ALPACA_PAPER").is_none_or(|v| {
            v.to_str()
                .is_some_and(|s| s.trim().eq_ignore_ascii_case("true"))
        });
        let base_urls_ok = ["APCA_API_BASE_URL", "ALPACA_BASE_URL"]
            .into_iter()
            .all(|k| {
                get(k).is_none_or(|v| {
                    v.to_str().is_some_and(|s| {
                        let normalized = s.trim().to_ascii_lowercase();
                        normalized == "https://paper-api.alpaca.markets"
                            || normalized == "https://paper-api.alpaca.markets/"
                    })
                })
            });
        has_keys && paper_ok && base_urls_ok
    }

    pub fn alpaca() -> Self {
        Self {
            name: "alpaca".to_string(),
            ws_url: "wss://stream.data.alpaca.markets/v2/iex".to_string(),
            rest_url: "https://data.alpaca.markets".to_string(),
            symbols: vec!["AAPL".to_string(), "TSLA".to_string()],
            enabled: Self::alpaca_enabled_from(|k| std::env::var_os(k)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn debug_output_does_not_leak_the_tickerplant_password() {
        let config = GdsConfig {
            tp_password: "hunter2-secret".to_string(),
            ..GdsConfig::default()
        };
        let shown = format!("{:?}", config);
        assert!(!shown.contains("hunter2-secret"), "{}", shown);
        assert!(shown.contains("tp_host"));
    }

    #[test]
    fn crypto_exchanges_are_disabled_by_default() {
        for cfg in [
            ExchangeConfig::binance(),
            ExchangeConfig::bitstamp(),
            ExchangeConfig::coinbase(),
            ExchangeConfig::kraken(),
        ] {
            assert!(
                !cfg.enabled,
                "crypto venue {} must be disabled by default in paper equities MVP",
                cfg.name
            );
        }

        let default_cfg = GdsConfig::default();
        let enabled_crypto: Vec<_> = default_cfg
            .exchanges
            .iter()
            .filter(|e| e.name != "alpaca" && e.enabled)
            .map(|e| e.name.as_str())
            .collect();
        assert!(
            enabled_crypto.is_empty(),
            "no crypto exchanges may be enabled in GdsConfig::default(), found {enabled_crypto:?}"
        );
    }

    #[test]
    fn alpaca_config_rejects_non_paper_env() {
        assert!(ExchangeConfig::alpaca_enabled_from(|k| match k {
            "ALPACA_API_KEY" | "ALPACA_SECRET_KEY" => Some("x".into()),
            _ => None,
        }));
        assert!(ExchangeConfig::alpaca_enabled_from(|k| match k {
            "ALPACA_API_KEY" | "ALPACA_SECRET_KEY" => Some("x".into()),
            "ALPACA_PAPER" => Some("true".into()),
            "APCA_API_BASE_URL" => Some("https://paper-api.alpaca.markets/".into()),
            _ => None,
        }));
        assert!(!ExchangeConfig::alpaca_enabled_from(|k| match k {
            "ALPACA_API_KEY" | "ALPACA_SECRET_KEY" => Some("x".into()),
            "ALPACA_PAPER" => Some("false".into()),
            _ => None,
        }));
        assert!(!ExchangeConfig::alpaca_enabled_from(|k| match k {
            "ALPACA_API_KEY" | "ALPACA_SECRET_KEY" => Some("x".into()),
            "APCA_API_BASE_URL" => Some("https://paper-api.alpaca.markets.evil.example".into()),
            _ => None,
        }));
        assert!(!ExchangeConfig::alpaca_enabled_from(|k| match k {
            "ALPACA_API_KEY" | "ALPACA_SECRET_KEY" => Some("x".into()),
            "ALPACA_BASE_URL" => Some("http://paper-api.alpaca.markets".into()),
            _ => None,
        }));
        assert!(!ExchangeConfig::alpaca_enabled_from(|_| None));
    }

    #[cfg(unix)]
    #[test]
    fn alpaca_config_rejects_non_unicode_paper_env() {
        use std::ffi::OsStr;
        use std::os::unix::ffi::OsStrExt;
        use std::sync::Mutex;

        static ENV_LOCK: Mutex<()> = Mutex::new(());
        let _lock = ENV_LOCK.lock().unwrap_or_else(|e| e.into_inner());

        let keys = [
            "ALPACA_API_KEY",
            "ALPACA_SECRET_KEY",
            "ALPACA_PAPER",
            "APCA_API_BASE_URL",
            "ALPACA_BASE_URL",
        ];
        let saved: Vec<(&str, Option<std::ffi::OsString>)> =
            keys.into_iter().map(|k| (k, std::env::var_os(k))).collect();

        let bad_val = OsStr::from_bytes(b"true\xff");
        let mut failures = Vec::new();
        for env_key in ["ALPACA_PAPER", "APCA_API_BASE_URL", "ALPACA_BASE_URL"] {
            std::env::set_var("ALPACA_API_KEY", "test-key");
            std::env::set_var("ALPACA_SECRET_KEY", "test-secret");
            std::env::remove_var("ALPACA_PAPER");
            std::env::remove_var("APCA_API_BASE_URL");
            std::env::remove_var("ALPACA_BASE_URL");
            std::env::set_var(env_key, bad_val);

            if ExchangeConfig::alpaca().enabled {
                failures.push(env_key);
            }
        }

        for (k, prev) in saved {
            match prev {
                Some(v) => std::env::set_var(k, v),
                None => std::env::remove_var(k),
            }
        }

        assert!(
            failures.is_empty(),
            "non-UTF-8 overrides must keep Alpaca disabled, still enabled for: {failures:?}"
        );
    }
}

//! Exchange client trait and error types

use crate::types::{Balance, Order, OrderBook, OrderType, Side};
use async_trait::async_trait;
use std::time::Duration;
use thiserror::Error;

// Security: validation bounds shared by every venue.
pub(crate) const MAX_PRICE: f64 = 1_000_000_000.0;
pub(crate) const MAX_QUANTITY: f64 = 1_000_000_000.0;
pub(crate) const MIN_POSITIVE: f64 = 1e-18;

/// Total time allowed for one REST request (connect + send + response).
const REQUEST_TIMEOUT: Duration = Duration::from_secs(30);
const CONNECT_TIMEOUT: Duration = Duration::from_secs(10);

/// Build the HTTP client used by every REST venue, with bounded timeouts so a
/// stalled exchange cannot hang a caller (or a held rate-limit slot) forever,
/// and with redirects disabled so requests cannot be steered to another host.
pub(crate) fn build_http_client(request_timeout: Duration) -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(request_timeout)
        .connect_timeout(CONNECT_TIMEOUT.min(request_timeout))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .expect("failed to build timeout-bounded HTTP client")
}

pub(crate) fn http_client() -> reqwest::Client {
    build_http_client(REQUEST_TIMEOUT)
}

/// Parse a venue's side string (case-insensitive); anything else is an error
/// rather than a guess.
pub(crate) fn parse_side(s: &str) -> Result<Side, ExchangeError> {
    match s.to_ascii_lowercase().as_str() {
        "buy" => Ok(Side::Buy),
        "sell" => Ok(Side::Sell),
        _ => Err(ExchangeError::Other(format!(
            "Unrecognized order side '{s}'"
        ))),
    }
}

/// Parse a venue's order type string (case-insensitive, `-` and `_` alike).
/// Conditional types venues report for resting orders are modelled; anything
/// else is an error rather than being reported as a limit order.
pub(crate) fn parse_order_type(s: &str) -> Result<OrderType, ExchangeError> {
    match s.to_ascii_lowercase().replace('-', "_").as_str() {
        "limit" | "limit_maker" => Ok(OrderType::Limit),
        "market" => Ok(OrderType::Market),
        "stop" | "stop_loss" => Ok(OrderType::StopLoss),
        "stop_limit" | "stop_loss_limit" => Ok(OrderType::StopLossLimit),
        "take_profit" => Ok(OrderType::TakeProfit),
        "take_profit_limit" => Ok(OrderType::TakeProfitLimit),
        "trailing_stop" => Ok(OrderType::TrailingStop),
        _ => Err(ExchangeError::Other(format!(
            "Unrecognized order type '{s}'"
        ))),
    }
}

/// One resting order as listed by a venue: its id and symbol are read without
/// a full parse, so it can be cancelled even when `parsed` is an error.
pub(crate) struct OpenRow {
    pub id: String,
    pub symbol: Option<String>,
    pub parsed: Result<Order, ExchangeError>,
}

/// Build rows from raw JSON entries. A row whose id cannot be read cannot be
/// cancelled by anyone, so it is logged and dropped.
pub(crate) fn open_rows(
    values: Vec<serde_json::Value>,
    id_key: &str,
    symbol_key: &str,
    parse: impl Fn(serde_json::Value) -> Result<Order, ExchangeError>,
) -> Vec<OpenRow> {
    let text = |v: &serde_json::Value, k: &str| match v.get(k)? {
        serde_json::Value::String(s) => Some(s.clone()),
        serde_json::Value::Number(n) => Some(n.to_string()),
        _ => None,
    };
    values
        .into_iter()
        .filter_map(|v| {
            let Some(id) = text(&v, id_key) else {
                tracing::error!("open order without a readable '{id_key}' dropped: {v}");
                return None;
            };
            let symbol = text(&v, symbol_key);
            Some(OpenRow {
                id,
                symbol,
                parsed: parse(v),
            })
        })
        .collect()
}

/// The parseable orders of `rows`. Each unparseable one is logged at error
/// level (id and reason) rather than failing the whole listing, which would
/// leave `cancel_all_orders` unable to see the other resting orders.
pub(crate) fn parsed_orders(venue: &str, rows: Vec<OpenRow>) -> Vec<Order> {
    rows.into_iter()
        .filter_map(|r| match r.parsed {
            Ok(o) => Some(o),
            Err(e) => {
                tracing::error!("{venue} open order {} could not be parsed: {e}", r.id);
                None
            }
        })
        .collect()
}

/// Percent-encode one form/query value so it cannot add or alter parameters.
pub(crate) fn url_encode(value: &str) -> String {
    url::form_urlencoded::byte_serialize(value.as_bytes()).collect()
}

/// Encode `key=value` pairs as `application/x-www-form-urlencoded`. The one
/// place venues build a body or a signed query string, so every value is
/// escaped the same way it is sent.
pub(crate) fn form_encode(fields: &[(&str, String)]) -> String {
    fields
        .iter()
        .map(|(k, v)| format!("{}={}", url_encode(k), url_encode(v)))
        .collect::<Vec<_>>()
        .join("&")
}

/// A venue order status we do not recognise is an error, never a guess.
pub(crate) fn unknown_status(s: &str) -> ExchangeError {
    ExchangeError::Other(format!("Unrecognized order status '{s}'"))
}

/// Reject orders that must never reach a venue: non-finite, non-positive or
/// absurdly large quantity/price, and limit orders without a price.
///
/// Called first thing in every venue's `place_order` so no venue can forget it.
pub(crate) fn validate_order(order: &Order) -> Result<(), ExchangeError> {
    let bad = |what: &str, v: f64| {
        Err(ExchangeError::InvalidRequest(format!(
            "{what} {v} out of range"
        )))
    };
    let q = order.quantity;
    if !q.is_finite() || !(MIN_POSITIVE..=MAX_QUANTITY).contains(&q) {
        return bad("quantity", q);
    }
    if let Some(id) = &order.client_order_id {
        let ok = (1..=36).contains(&id.len())
            && id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
        if !ok {
            return Err(ExchangeError::InvalidRequest(
                "client_order_id must be 1-36 chars of [A-Za-z0-9_-]".into(),
            ));
        }
    }
    match order.price {
        Some(p) if !p.is_finite() || !(MIN_POSITIVE..=MAX_PRICE).contains(&p) => bad("price", p),
        None if order.order_type == OrderType::Limit => Err(ExchangeError::InvalidRequest(
            "Limit order requires price".into(),
        )),
        _ => Ok(()),
    }
}

/// Exchange-specific errors for fine-grained error handling
#[derive(Debug, Error)]
pub enum ExchangeError {
    /// Network error (retryable)
    #[error("Network error: {0}")]
    Network(#[from] reqwest::Error),

    /// Rate limit exceeded (retryable with backoff)
    #[error("Rate limit exceeded: {0}")]
    RateLimit(String),

    /// Invalid request parameters (not retryable)
    #[error("Invalid request: {0}")]
    InvalidRequest(String),

    /// Authentication error (not retryable)
    #[error("Authentication failed: {0}")]
    Authentication(String),

    /// Insufficient balance (not retryable)
    #[error("Insufficient balance: {0}")]
    InsufficientBalance(String),

    /// Order not found (not retryable)
    #[error("Order not found: {0}")]
    OrderNotFound(String),

    /// Exchange unavailable (retryable)
    #[error("Exchange unavailable: {0}")]
    Unavailable(String),

    /// JSON parsing error
    #[error("JSON parsing error: {0}")]
    JsonParse(#[from] serde_json::Error),

    /// Generic error
    #[error("Exchange error: {0}")]
    Other(String),
}

impl ExchangeError {
    /// Returns true if this error is retryable
    pub fn is_retryable(&self) -> bool {
        matches!(
            self,
            ExchangeError::Network(_) | ExchangeError::RateLimit(_) | ExchangeError::Unavailable(_)
        )
    }
}

/// Common interface for exchange clients
///
/// # Design Notes
/// - Uses thiserror for library error types (better than anyhow for public APIs)
/// - All methods return Result<T, ExchangeError> for fine-grained error handling
/// - Trait is Send + Sync for use across async tasks
/// - WebSocket subscription methods will be added in Wave 2
#[async_trait]
pub trait ExchangeClient: Send + Sync {
    /// Get orderbook snapshot for a trading pair
    async fn get_orderbook(&self, pair: &str) -> Result<OrderBook, ExchangeError>;

    /// Get account balance for a specific asset or all assets
    async fn get_balance(&self, asset: Option<&str>) -> Result<Vec<Balance>, ExchangeError>;

    /// Get all open orders for a trading pair or all pairs
    async fn get_open_orders(&self, pair: Option<&str>) -> Result<Vec<Order>, ExchangeError>;

    /// Get order status by ID
    async fn get_order(&self, order_id: &str) -> Result<Order, ExchangeError>;

    /// Place a new order
    ///
    /// Returns the exchange-assigned order ID
    async fn place_order(&self, order: &Order) -> Result<String, ExchangeError>;

    /// Cancel an order by ID
    async fn cancel_order(&self, order_id: &str) -> Result<(), ExchangeError>;

    /// Cancel all open orders for a trading pair or all pairs
    async fn cancel_all_orders(&self, pair: Option<&str>) -> Result<u32, ExchangeError>;

    // WebSocket subscription methods to be added in Wave 2:
    // - subscribe_orderbook
    // - subscribe_trades
    // - subscribe_orders (private channel)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::types::OrderStatus;
    use chrono::Utc;

    #[test]
    fn parse_side_and_type_reject_unknown_values() {
        assert_eq!(parse_side("BUY").unwrap(), Side::Buy);
        assert_eq!(parse_side("sell").unwrap(), Side::Sell);
        assert_eq!(parse_order_type("Limit").unwrap(), OrderType::Limit);
        assert_eq!(parse_order_type("MARKET").unwrap(), OrderType::Market);
        for bad in ["", "short", "0", "BUY ", "stop_limit", "stop"] {
            assert!(parse_side(bad).is_err(), "side {bad:?}");
        }
        for bad in ["", "short", "0", "BUY ", "iceberg", "settle-position"] {
            assert!(parse_order_type(bad).is_err(), "type {bad:?}");
        }
    }

    #[test]
    fn parse_order_type_models_resting_conditional_orders() {
        use OrderType::*;
        for (raw, want) in [
            ("LIMIT_MAKER", Limit),
            ("STOP_LOSS", StopLoss),
            ("stop-loss", StopLoss),
            ("stop", StopLoss),
            ("STOP_LOSS_LIMIT", StopLossLimit),
            ("stop-loss-limit", StopLossLimit),
            ("stop_limit", StopLossLimit),
            ("TAKE_PROFIT", TakeProfit),
            ("take-profit", TakeProfit),
            ("TAKE_PROFIT_LIMIT", TakeProfitLimit),
            ("take-profit-limit", TakeProfitLimit),
            ("trailing_stop", TrailingStop),
            ("trailing-stop", TrailingStop),
        ] {
            assert_eq!(parse_order_type(raw).unwrap(), want, "{raw}");
        }
    }

    /// Every venue client must be built with the timeout-bounded HTTP client.
    /// reqwest exposes no getter, but its Debug output names a configured
    /// total timeout (a plain `Client::new()` has none).
    pub(crate) fn assert_bounded_http_client(client: &reqwest::Client) {
        let shown = format!("{client:?}");
        assert!(
            shown.contains("TotalTimeout"),
            "client has no request timeout: {shown}"
        );
    }

    #[test]
    fn form_encode_escapes_every_value() {
        let enc = form_encode(&[("a", "x&b=2".to_string()), ("c", "d e#".to_string())]);
        assert_eq!(enc, "a=x%26b%3D2&c=d+e%23");
        let back: Vec<_> = url::form_urlencoded::parse(enc.as_bytes())
            .into_owned()
            .collect();
        assert_eq!(back.len(), 2);
        assert_eq!(back[0], ("a".to_string(), "x&b=2".to_string()));
    }

    fn row(id: &str, ok: bool) -> OpenRow {
        OpenRow {
            id: id.into(),
            symbol: None,
            parsed: if ok {
                Ok(Order {
                    id: Some(id.into()),
                    ..sample_order()
                })
            } else {
                Err(unknown_status("weird"))
            },
        }
    }

    #[test]
    fn parsed_orders_keeps_parseable_rows_and_drops_unparseable_ones() {
        let rows = vec![row("1", true), row("2", false), row("3", true)];
        let ids: Vec<_> = parsed_orders("test", rows)
            .into_iter()
            .filter_map(|o| o.id)
            .collect();
        assert_eq!(ids, ["1", "3"]);
    }

    #[test]
    fn open_rows_reads_ids_without_a_full_parse() {
        let vals = vec![
            serde_json::json!({"orderId": 1, "symbol": "BTCUSDT", "status": "NEW"}),
            serde_json::json!({"orderId": "x2", "symbol": "ETHUSDT"}),
            serde_json::json!({"nothing": true}),
        ];
        let rows = open_rows(vals, "orderId", "symbol", |v| {
            if v.get("status").is_some() {
                Ok(sample_order())
            } else {
                Err(unknown_status("?"))
            }
        });
        // The row with no readable id cannot be cancelled by anyone; dropped.
        assert_eq!(rows.len(), 2);
        assert_eq!(
            (rows[0].id.as_str(), rows[0].symbol.as_deref()),
            ("1", Some("BTCUSDT"))
        );
        assert!(rows[0].parsed.is_ok());
        assert_eq!(rows[1].id, "x2");
        assert!(rows[1].parsed.is_err());
    }

    pub(crate) fn sample_order() -> Order {
        Order {
            id: None,
            pair: "BTC/USD".to_string(),
            exchange: "test".to_string(),
            side: Side::Buy,
            price: Some(50_000.0),
            quantity: 1.0,
            order_type: OrderType::Limit,
            status: OrderStatus::Pending,
            client_order_id: None,
            filled_quantity: 0.0,
            average_price: None,
            created_at: Utc::now(),
            updated_at: Utc::now(),
        }
    }

    /// Every venue's `place_order` must reject these before any network I/O.
    pub(crate) async fn assert_place_order_rejects_bad_orders(client: &dyn ExchangeClient) {
        // Everything except the field under test is valid for every venue
        // (Coinbase also demands a client order id), so only `validate_order`
        // can be what rejects it.
        let valid_base = || Order {
            client_order_id: Some("cid-1".into()),
            ..sample_order()
        };
        let mut bad = Vec::new();
        for q in [f64::NAN, f64::INFINITY, -1.0, 0.0, MAX_QUANTITY * 2.0] {
            bad.push(Order {
                quantity: q,
                ..valid_base()
            });
        }
        for p in [f64::NAN, f64::INFINITY, -1.0, 0.0, MAX_PRICE * 2.0] {
            bad.push(Order {
                price: Some(p),
                ..valid_base()
            });
        }
        bad.push(Order {
            price: None,
            ..valid_base()
        });
        for order in bad {
            let r = client.place_order(&order).await;
            assert!(
                matches!(r, Err(ExchangeError::InvalidRequest(_))),
                "qty={} price={:?} must be InvalidRequest, got {:?}",
                order.quantity,
                order.price,
                r
            );
        }
    }

    #[test]
    fn validate_order_accepts_sane_orders() {
        assert!(validate_order(&sample_order()).is_ok());
        let market = Order {
            order_type: OrderType::Market,
            price: None,
            ..sample_order()
        };
        assert!(validate_order(&market).is_ok());
    }

    #[test]
    fn validate_order_checks_client_order_id() {
        for ok in ["a", "abc-123_X", &"x".repeat(36)] {
            let o = Order {
                client_order_id: Some(ok.to_string()),
                ..sample_order()
            };
            assert!(validate_order(&o).is_ok(), "{ok}");
        }
        for bad in ["", "has space", "a&b=c", "semi;colon", &"x".repeat(37)] {
            let o = Order {
                client_order_id: Some(bad.to_string()),
                ..sample_order()
            };
            assert!(
                matches!(validate_order(&o), Err(ExchangeError::InvalidRequest(_))),
                "{bad:?}"
            );
        }
    }

    #[test]
    fn validate_order_rejects_bad_values() {
        for q in [f64::NAN, f64::INFINITY, -1.0, 0.0, MAX_QUANTITY * 2.0] {
            let o = Order {
                quantity: q,
                ..sample_order()
            };
            assert!(
                matches!(validate_order(&o), Err(ExchangeError::InvalidRequest(_))),
                "qty {q}"
            );
        }
        for p in [f64::NAN, f64::NEG_INFINITY, -5.0, 0.0, MAX_PRICE * 2.0] {
            let o = Order {
                price: Some(p),
                ..sample_order()
            };
            assert!(
                matches!(validate_order(&o), Err(ExchangeError::InvalidRequest(_))),
                "price {p}"
            );
        }
        let no_price = Order {
            price: None,
            ..sample_order()
        };
        assert!(matches!(
            validate_order(&no_price),
            Err(ExchangeError::InvalidRequest(_))
        ));
    }

    #[tokio::test]
    async fn http_client_enforces_request_timeout() {
        // A server that accepts but never answers must not hang the client.
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let _held = listener.accept().await;
            std::future::pending::<()>().await;
        });
        let client = build_http_client(Duration::from_millis(200));
        let err = tokio::time::timeout(
            Duration::from_secs(5),
            client.get(format!("http://{addr}/")).send(),
        )
        .await
        .expect("client hung: no request timeout configured")
        .unwrap_err();
        assert!(err.is_timeout(), "expected timeout, got {err}");
    }

    #[tokio::test]
    async fn http_client_does_not_follow_redirects() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use std::sync::Arc;
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        let target_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let target_addr = target_listener.local_addr().unwrap();
        let target_hits = Arc::new(AtomicUsize::new(0));
        let target_hits_srv = Arc::clone(&target_hits);

        tokio::spawn(async move {
            while let Ok((mut stream, _)) = target_listener.accept().await {
                target_hits_srv.fetch_add(1, Ordering::SeqCst);
                let mut buf = [0u8; 1024];
                let _ = stream.read(&mut buf).await;
                let resp = "HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}";
                let _ = stream.write_all(resp.as_bytes()).await;
            }
        });

        let redirect_listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let redirect_addr = redirect_listener.local_addr().unwrap();

        tokio::spawn(async move {
            if let Ok((mut stream, _)) = redirect_listener.accept().await {
                let mut buf = [0u8; 1024];
                let _ = stream.read(&mut buf).await;
                let resp = format!(
                    "HTTP/1.1 302 Found\r\nLocation: http://{target_addr}/v2/account\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                );
                let _ = stream.write_all(resp.as_bytes()).await;
            }
        });

        let resp = http_client()
            .get(format!("http://{redirect_addr}/v2/account"))
            .send()
            .await
            .unwrap();
        assert_eq!(resp.status(), reqwest::StatusCode::FOUND);
        assert_eq!(
            target_hits.load(Ordering::SeqCst),
            0,
            "HTTP client followed redirect to target server"
        );
    }

    // ====================================================================
    // ERROR HANDLING TESTS
    // ====================================================================

    #[test]
    fn test_error_is_retryable() {
        // Test retryable errors
        assert!(ExchangeError::RateLimit("Too many requests".to_string()).is_retryable());
        assert!(ExchangeError::Unavailable("Service down".to_string()).is_retryable());

        // Test non-retryable errors
        assert!(!ExchangeError::InvalidRequest("Bad params".to_string()).is_retryable());
        assert!(!ExchangeError::Authentication("Invalid key".to_string()).is_retryable());
        assert!(!ExchangeError::InsufficientBalance("Not enough funds".to_string()).is_retryable());
        assert!(!ExchangeError::OrderNotFound("Order 123".to_string()).is_retryable());
        assert!(!ExchangeError::Other("Unknown".to_string()).is_retryable());
    }

    #[test]
    fn test_error_display() {
        let err = ExchangeError::RateLimit("Exceeded 10/sec".to_string());
        let display = format!("{}", err);
        assert!(display.contains("Rate limit exceeded"));
        assert!(display.contains("10/sec"));
    }

    #[test]
    fn test_error_from_json() {
        let json_err = serde_json::from_str::<serde_json::Value>("invalid json").unwrap_err();
        let exchange_err: ExchangeError = json_err.into();
        assert!(matches!(exchange_err, ExchangeError::JsonParse(_)));
    }

    #[test]
    fn test_error_insufficient_balance() {
        let err = ExchangeError::InsufficientBalance("Need 100 USD, have 50 USD".to_string());
        assert!(!err.is_retryable());
        let display = format!("{}", err);
        assert!(display.contains("Insufficient balance"));
    }

    #[test]
    fn test_error_order_not_found() {
        let err = ExchangeError::OrderNotFound("Order ID abc123 not found".to_string());
        assert!(!err.is_retryable());
    }

    #[test]
    fn test_error_authentication() {
        let err = ExchangeError::Authentication("Invalid API key".to_string());
        assert!(!err.is_retryable());
    }

    #[test]
    fn test_error_invalid_request() {
        let err = ExchangeError::InvalidRequest("Quantity must be positive".to_string());
        assert!(!err.is_retryable());
    }

    #[test]
    fn test_error_other() {
        let err = ExchangeError::Other("Unknown error occurred".to_string());
        assert!(!err.is_retryable());
    }
}

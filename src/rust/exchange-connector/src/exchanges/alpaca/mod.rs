//! Alpaca paper-only exchange client implementation
//!
//! REST API documentation: https://docs.alpaca.markets/
//!
//! # Environment Variables
//! - `ALPACA_API_KEY` - API key ID (required)
//! - `ALPACA_SECRET_KEY` - API secret key (required)
//! - `ALPACA_PAPER` - Optional; when set must be `"true"` (non-paper values are rejected)

pub mod bridge;
pub mod types;
pub mod ws;

use crate::client::{open_rows, ExchangeClient, ExchangeError, OpenRow};
use crate::rate_limiter::RateLimiter;
use crate::types::{Balance, Order, OrderBook, OrderStatus, OrderType, PriceLevel, Side};
use async_trait::async_trait;
use chrono::Utc;
use reqwest::Client;
use serde_json::Value;
use std::sync::Arc;
use tracing::{debug, trace, warn};

use types::*;

/// Alpaca paper-only base URLs (live trading endpoint removed)
const PAPER_BASE_URL: &str = "https://paper-api.alpaca.markets";
const MARKET_DATA_URL: &str = "https://data.alpaca.markets";

/// Validate that environment overrides cannot steer Alpaca off paper trading.
pub(crate) fn validate_paper_env() -> Result<(), ExchangeError> {
    match std::env::var("ALPACA_PAPER") {
        Ok(paper) => {
            if !paper.trim().eq_ignore_ascii_case("true") {
                return Err(ExchangeError::InvalidRequest(
                    "Non-paper Alpaca configuration rejected: ALPACA_PAPER must be \"true\""
                        .to_string(),
                ));
            }
        }
        Err(std::env::VarError::NotPresent) => {}
        Err(std::env::VarError::NotUnicode(_)) => {
            return Err(ExchangeError::InvalidRequest(
                "Non-paper Alpaca configuration rejected: ALPACA_PAPER must be \"true\""
                    .to_string(),
            ));
        }
    }

    for env_key in ["APCA_API_BASE_URL", "ALPACA_BASE_URL"] {
        match std::env::var(env_key) {
            Ok(raw_url) => validate_paper_base_url(&raw_url)?,
            Err(std::env::VarError::NotPresent) => {}
            Err(std::env::VarError::NotUnicode(_)) => {
                return Err(ExchangeError::InvalidRequest(format!(
                    "Non-paper Alpaca base URL rejected: {env_key} must equal {PAPER_BASE_URL}"
                )));
            }
        }
    }

    Ok(())
}

/// Ensure a trading base URL strictly equals the canonical Alpaca paper endpoint.
pub(crate) fn validate_paper_base_url(raw: &str) -> Result<(), ExchangeError> {
    let expected = url::Url::parse(PAPER_BASE_URL).expect("static paper URL is valid");
    let parsed = url::Url::parse(raw.trim()).map_err(|_| {
        ExchangeError::InvalidRequest(format!(
            "Invalid Alpaca paper base URL: only {PAPER_BASE_URL} is allowed"
        ))
    })?;

    if parsed != expected {
        return Err(ExchangeError::InvalidRequest(format!(
            "Non-paper Alpaca base URL rejected: only {PAPER_BASE_URL} is allowed"
        )));
    }
    Ok(())
}

/// Alpaca REST client
///
/// # Security
/// API credentials are held in memory. For production, consider using
/// secure credential managers or environment-based key rotation.
#[derive(Clone)]
pub struct AlpacaClient {
    client: Client,
    base_url: String,
    data_url: String,
    api_key: String,
    secret_key: String,
    rate_limiter: Arc<RateLimiter>,
    #[cfg(test)]
    loopback_transport: Option<std::net::SocketAddr>,
}

// Prevent debug output from leaking credentials
impl std::fmt::Debug for AlpacaClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("AlpacaClient")
            .field("base_url", &self.base_url)
            .field("data_url", &self.data_url)
            .field("api_key", &"<redacted>")
            .field("secret_key", &"<redacted>")
            .field("rate_limiter", &self.rate_limiter)
            .finish()
    }
}

impl AlpacaClient {
    /// Create a new paper-locked Alpaca client from environment variables.
    ///
    /// # Environment Variables
    /// - `ALPACA_API_KEY` - API key ID (required)
    /// - `ALPACA_SECRET_KEY` - API secret key (required)
    /// - `ALPACA_PAPER` - Optional; when set must be `"true"` (non-paper values are rejected)
    ///
    /// # Rate Limits
    /// Alpaca rate limits: 200 requests per minute = ~3.3 req/sec
    pub fn from_env() -> Result<Self, ExchangeError> {
        validate_paper_env()?;

        let api_key = std::env::var("ALPACA_API_KEY").map_err(|_| {
            ExchangeError::Authentication(
                "ALPACA_API_KEY environment variable must be set".to_string(),
            )
        })?;

        let secret_key = std::env::var("ALPACA_SECRET_KEY").map_err(|_| {
            ExchangeError::Authentication(
                "ALPACA_SECRET_KEY environment variable must be set".to_string(),
            )
        })?;

        Ok(Self::new(api_key, secret_key))
    }

    /// Create a new paper-locked Alpaca client.
    ///
    /// # Arguments
    /// * `api_key` - Alpaca API key ID
    /// * `secret_key` - Alpaca API secret key
    pub fn new(api_key: String, secret_key: String) -> Self {
        Self {
            client: crate::client::http_client(),
            base_url: PAPER_BASE_URL.to_string(),
            data_url: MARKET_DATA_URL.to_string(),
            api_key,
            secret_key,
            // Alpaca: 200 req/min = ~3 req/sec
            rate_limiter: Arc::new(RateLimiter::new(3, Some(200))),
            #[cfg(test)]
            loopback_transport: None,
        }
    }

    #[cfg(test)]
    fn with_loopback_transport(mut self, addr: std::net::SocketAddr) -> Self {
        assert!(
            addr.ip().is_loopback(),
            "mock transport address must be loopback"
        );
        self.loopback_transport = Some(addr);
        self
    }

    fn trading_url(&self, path: &str) -> Result<url::Url, ExchangeError> {
        if !path.starts_with('/') || path.starts_with("//") {
            return Err(ExchangeError::InvalidRequest(format!(
                "Invalid Alpaca API path: {path}"
            )));
        }
        validate_paper_base_url(&self.base_url)?;
        let expected = url::Url::parse(PAPER_BASE_URL).expect("static paper URL is valid");
        let parsed = url::Url::parse(&format!("{}{}", self.base_url, path)).map_err(|_| {
            ExchangeError::InvalidRequest(format!(
                "Invalid Alpaca request URL: only {PAPER_BASE_URL} is allowed"
            ))
        })?;
        if parsed.origin() != expected.origin() {
            return Err(ExchangeError::InvalidRequest(format!(
                "Non-paper Alpaca base URL rejected: only {PAPER_BASE_URL} is allowed"
            )));
        }
        Ok(parsed)
    }

    fn dispatch_url(&self, path: &str) -> Result<String, ExchangeError> {
        let validated = self.trading_url(path)?;
        #[cfg(test)]
        if let Some(addr) = self.loopback_transport {
            assert!(
                addr.ip().is_loopback(),
                "mock transport address must be loopback"
            );
            let mut mock_url = validated;
            mock_url.set_scheme("http").expect("http scheme is valid");
            mock_url
                .set_ip_host(addr.ip())
                .expect("loopback IP host is valid");
            mock_url
                .set_port(Some(addr.port()))
                .expect("loopback port is valid");
            return Ok(mock_url.into());
        }
        Ok(validated.into())
    }

    /// Make an authenticated GET request to trading API
    async fn get(&self, path: &str) -> Result<Value, ExchangeError> {
        self.rate_limiter.acquire(None, 1).await;

        let url = self.dispatch_url(path)?;
        trace!("GET {}", url);

        let response = self
            .client
            .get(&url)
            .header("APCA-API-KEY-ID", &self.api_key)
            .header("APCA-API-SECRET-KEY", &self.secret_key)
            .send()
            .await?;

        self.handle_response(response).await
    }

    /// Make an authenticated DELETE request to trading API
    async fn delete(&self, path: &str) -> Result<Value, ExchangeError> {
        self.rate_limiter.acquire(None, 1).await;

        let url = self.dispatch_url(path)?;
        trace!("DELETE {}", url);

        let response = self
            .client
            .delete(&url)
            .header("APCA-API-KEY-ID", &self.api_key)
            .header("APCA-API-SECRET-KEY", &self.secret_key)
            .send()
            .await?;

        self.handle_response(response).await
    }

    /// Make an authenticated GET request to market data API
    async fn get_market_data(&self, path: &str) -> Result<Value, ExchangeError> {
        self.rate_limiter.acquire(None, 1).await;

        let url = format!("{}{}", self.data_url, path);
        trace!("GET {}", url);

        let response = self
            .client
            .get(&url)
            .header("APCA-API-KEY-ID", &self.api_key)
            .header("APCA-API-SECRET-KEY", &self.secret_key)
            .send()
            .await?;

        self.handle_response(response).await
    }

    /// Handle HTTP response and convert to Result<Value>
    async fn handle_response(&self, response: reqwest::Response) -> Result<Value, ExchangeError> {
        let status = response.status();

        if status.is_redirection() {
            return Err(ExchangeError::InvalidRequest(format!(
                "HTTP redirect {} rejected by paper-locked Alpaca client",
                status.as_u16()
            )));
        }

        if status.is_success() {
            let json = response.json::<Value>().await?;
            Ok(json)
        } else {
            // Parse error response
            let error_text = response.text().await.unwrap_or_default();
            debug!("HTTP {} error: {}", status.as_u16(), error_text);

            // Map HTTP status codes to ExchangeError variants
            match status.as_u16() {
                401 | 403 => Err(ExchangeError::Authentication(format!(
                    "Authentication failed: {}",
                    error_text
                ))),
                429 => {
                    // Extract retry-after header if present
                    let retry_after = "60"; // Default to 60 seconds
                    Err(ExchangeError::RateLimit(format!(
                        "Rate limit exceeded, retry after {} seconds",
                        retry_after
                    )))
                }
                400 | 422 => Err(ExchangeError::InvalidRequest(error_text)),
                404 => Err(ExchangeError::OrderNotFound(error_text)),
                503 => Err(ExchangeError::Unavailable(format!(
                    "Service unavailable: {}",
                    error_text
                ))),
                _ => Err(ExchangeError::Other(format!(
                    "HTTP {}: {}",
                    status.as_u16(),
                    error_text
                ))),
            }
        }
    }

    // ====================================================================
    // ACCOUNT ENDPOINTS
    // ====================================================================

    /// Get account information
    ///
    /// GET /v2/account
    pub async fn get_account(&self) -> Result<Account, ExchangeError> {
        let json = self.get("/v2/account").await?;
        serde_json::from_value(json).map_err(ExchangeError::from)
    }

    // ====================================================================
    // ORDER ENDPOINTS
    // ====================================================================

    /// Order submission is disabled until Wave 3 adds pinned paper account
    /// verification and crash-safe client-order-ID reconciliation.
    pub fn submit_order(
        &self,
        _req: OrderRequest,
    ) -> impl std::future::Future<Output = Result<types::Order, ExchangeError>> + Send {
        std::future::ready(Err(ExchangeError::Other(
            "Alpaca order submission is disabled until account pin and reconciliation gateway are enabled"
                .to_string(),
        )))
    }

    /// Get order by ID
    ///
    /// GET /v2/orders/{order_id}
    pub async fn get_order_by_id(&self, order_id: &str) -> Result<types::Order, ExchangeError> {
        let path = format!("/v2/orders/{}", order_id);
        let json = self.get(&path).await?;
        serde_json::from_value(json).map_err(ExchangeError::from)
    }

    /// Cancel order by ID
    ///
    /// DELETE /v2/orders/{order_id}
    pub async fn cancel_order_by_id(&self, order_id: &str) -> Result<(), ExchangeError> {
        let path = format!("/v2/orders/{}", order_id);
        self.delete(&path).await?;
        Ok(())
    }

    /// List orders with optional status filter
    ///
    /// GET /v2/orders?status={status}
    /// Status: "open", "closed", "all"
    pub async fn list_orders(&self, status: &str) -> Result<Vec<types::Order>, ExchangeError> {
        let path = format!("/v2/orders?status={}", status);
        let json = self.get(&path).await?;
        serde_json::from_value(json).map_err(ExchangeError::from)
    }

    // ====================================================================
    // POSITION ENDPOINTS
    // ====================================================================

    /// List all positions
    ///
    /// GET /v2/positions
    pub async fn list_positions(&self) -> Result<Vec<Position>, ExchangeError> {
        let json = self.get("/v2/positions").await?;
        serde_json::from_value(json).map_err(ExchangeError::from)
    }

    /// Get position for specific symbol
    ///
    /// GET /v2/positions/{symbol}
    pub async fn get_position(&self, symbol: &str) -> Result<Position, ExchangeError> {
        let path = format!("/v2/positions/{}", symbol);
        let json = self.get(&path).await?;
        serde_json::from_value(json).map_err(ExchangeError::from)
    }

    // ====================================================================
    // MARKET DATA ENDPOINTS (Historical)
    // ====================================================================

    /// Get historical bars (OHLCV candles)
    ///
    /// GET /v2/stocks/{symbol}/bars?timeframe={}&start={}&end={}
    ///
    /// # Arguments
    /// * `symbol` - Stock symbol (e.g., "AAPL")
    /// * `timeframe` - "1Min", "5Min", "1Hour", "1Day", etc.
    /// * `start` - Start time (RFC3339 format)
    /// * `end` - End time (RFC3339 format)
    pub async fn get_bars(
        &self,
        symbol: &str,
        timeframe: &str,
        start: &str,
        end: &str,
    ) -> Result<Vec<Bar>, ExchangeError> {
        let path = format!(
            "/v2/stocks/{}/bars?timeframe={}&start={}&end={}",
            symbol, timeframe, start, end
        );
        let json = self.get_market_data(&path).await?;

        // Parse bars array from response
        let response: BarsResponse = serde_json::from_value(json)?;
        Ok(response.bars)
    }

    /// Get historical trades
    ///
    /// GET /v2/stocks/{symbol}/trades?start={}&end={}
    pub async fn get_trades(
        &self,
        symbol: &str,
        start: &str,
        end: &str,
    ) -> Result<Vec<AlpacaTrade>, ExchangeError> {
        let path = format!("/v2/stocks/{}/trades?start={}&end={}", symbol, start, end);
        let json = self.get_market_data(&path).await?;

        let response: TradesResponse = serde_json::from_value(json)?;
        Ok(response.trades)
    }

    /// Get historical quotes
    ///
    /// GET /v2/stocks/{symbol}/quotes?start={}&end={}
    pub async fn get_quotes(
        &self,
        symbol: &str,
        start: &str,
        end: &str,
    ) -> Result<Vec<Quote>, ExchangeError> {
        let path = format!("/v2/stocks/{}/quotes?start={}&end={}", symbol, start, end);
        let json = self.get_market_data(&path).await?;

        let response: QuotesResponse = serde_json::from_value(json)?;
        Ok(response.quotes)
    }

    /// Get latest snapshot (combines latest trade, quote, bars)
    ///
    /// GET /v2/stocks/{symbol}/snapshot
    pub async fn get_snapshot(&self, symbol: &str) -> Result<SnapshotResponse, ExchangeError> {
        let path = format!("/v2/stocks/{}/snapshot", symbol);
        let json = self.get_market_data(&path).await?;
        serde_json::from_value(json).map_err(ExchangeError::from)
    }
}

// ====================================================================
// EXCHANGE CLIENT TRAIT IMPLEMENTATION
// ====================================================================

#[async_trait]
impl ExchangeClient for AlpacaClient {
    async fn get_orderbook(&self, pair: &str) -> Result<OrderBook, ExchangeError> {
        // Alpaca doesn't provide orderbook data via REST API
        // Use snapshot to get best bid/ask only
        let snapshot = self.get_snapshot(pair).await?;

        let mut bids = Vec::new();
        let mut asks = Vec::new();

        if let Some(quote) = &snapshot.latest_quote {
            bids.push(PriceLevel {
                price: quote.bid_price,
                quantity: quote.bid_size as f64,
            });
            asks.push(PriceLevel {
                price: quote.ask_price,
                quantity: quote.ask_size as f64,
            });
        }

        Ok(OrderBook {
            pair: pair.to_string(),
            exchange: "alpaca".to_string(),
            bids,
            asks,
            timestamp: Utc::now(),
            sequence: None,
        })
    }

    async fn get_balance(&self, asset: Option<&str>) -> Result<Vec<Balance>, ExchangeError> {
        let account = self.get_account().await?;

        // Parse cash balance
        let cash_value: f64 = account.cash.parse().unwrap_or_else(|_| {
            warn!("Failed to parse cash value: {}", account.cash);
            0.0
        });

        let buying_power_value: f64 = account.buying_power.parse().unwrap_or_else(|_| {
            warn!("Failed to parse buying power: {}", account.buying_power);
            0.0
        });

        // If specific asset requested, filter
        if let Some(asset_filter) = asset {
            if asset_filter.eq_ignore_ascii_case("USD") {
                return Ok(vec![Balance {
                    asset: "USD".to_string(),
                    exchange: "alpaca".to_string(),
                    total: cash_value,
                    available: buying_power_value,
                    locked: 0.0, // Alpaca doesn't expose locked cash separately
                }]);
            }

            // For equity positions, get the specific position
            let position = self.get_position(asset_filter).await?;
            let market_value: f64 = position.market_value.parse().unwrap_or(0.0);

            return Ok(vec![Balance {
                asset: asset_filter.to_string(),
                exchange: "alpaca".to_string(),
                total: market_value,
                available: market_value,
                locked: 0.0,
            }]);
        }

        // Return all balances (cash + all positions)
        let mut balances = vec![Balance {
            asset: "USD".to_string(),
            exchange: "alpaca".to_string(),
            total: cash_value,
            available: buying_power_value,
            locked: 0.0,
        }];

        // Add all equity positions
        let positions = self.list_positions().await?;
        for position in positions {
            let market_value: f64 = position.market_value.parse().unwrap_or(0.0);
            balances.push(Balance {
                asset: position.symbol,
                exchange: "alpaca".to_string(),
                total: market_value,
                available: market_value,
                locked: 0.0,
            });
        }

        Ok(balances)
    }

    async fn get_open_orders(&self, pair: Option<&str>) -> Result<Vec<Order>, ExchangeError> {
        let json = self.get("/v2/orders?status=open").await?;
        Self::parse_open_orders(json, pair)
    }

    async fn get_order(&self, order_id: &str) -> Result<Order, ExchangeError> {
        let alpaca_order = self.get_order_by_id(order_id).await?;
        Self::convert_order(alpaca_order)
    }

    async fn place_order(&self, order: &Order) -> Result<String, ExchangeError> {
        crate::client::validate_order(order)?;
        let req = Self::build_order_request(order)?;
        let alpaca_order = self.submit_order(req).await?;
        Ok(alpaca_order.id)
    }

    async fn cancel_order(&self, order_id: &str) -> Result<(), ExchangeError> {
        self.cancel_order_by_id(order_id).await
    }

    async fn cancel_all_orders(&self, pair: Option<&str>) -> Result<u32, ExchangeError> {
        // Ids come from the raw rows so an order we cannot parse is still cancelled.
        let open_orders = self.fetch_open_rows(pair).await?;
        let mut cancelled_count = 0u32;

        for row in open_orders {
            if self.cancel_order(&row.id).await.is_ok() {
                cancelled_count += 1;
            }
        }

        Ok(cancelled_count)
    }
}

impl AlpacaClient {
    async fn fetch_open_rows(&self, pair: Option<&str>) -> Result<Vec<OpenRow>, ExchangeError> {
        let json = self.get("/v2/orders?status=open").await?;
        Self::parse_open_rows(json, pair)
    }

    /// Strict open-order listing, optionally filtered to one symbol.
    /// Fails if any row is missing required fields or cannot be parsed.
    fn parse_open_orders(json: Value, pair: Option<&str>) -> Result<Vec<Order>, ExchangeError> {
        let Value::Array(values) = json else {
            return Err(ExchangeError::Other("Expected an array of orders".into()));
        };
        let mut orders = Vec::with_capacity(values.len());
        for value in values {
            let order = Self::convert_order(serde_json::from_value(value)?)?;
            if pair.is_none_or(|symbol| order.pair.eq_ignore_ascii_case(symbol)) {
                orders.push(order);
            }
        }
        Ok(orders)
    }

    /// Rows for a `status=open` listing, optionally filtered to one symbol.
    /// Id and symbol are read from the raw JSON so an unparseable order can
    /// still be cancelled.
    fn parse_open_rows(json: Value, pair: Option<&str>) -> Result<Vec<OpenRow>, ExchangeError> {
        let Value::Array(values) = json else {
            return Err(ExchangeError::Other("Expected an array of orders".into()));
        };
        let mut rows = open_rows(values, "id", "symbol", |v| {
            Self::convert_order(serde_json::from_value(v)?)
        });
        rows.retain(|r| !r.id.trim().is_empty());
        if let Some(symbol) = pair {
            rows.retain(|r| {
                r.symbol
                    .as_deref()
                    .is_some_and(|s| s.eq_ignore_ascii_case(symbol))
            });
        }
        Ok(rows)
    }

    /// Build the `POST /v2/orders` body.
    fn build_order_request(order: &Order) -> Result<OrderRequest, ExchangeError> {
        Ok(OrderRequest {
            symbol: order.pair.clone(),
            qty: Some(order.quantity.to_string()),
            notional: None,
            side: match order.side {
                Side::Buy => "buy".to_string(),
                Side::Sell => "sell".to_string(),
            },
            order_type: match order.order_type {
                OrderType::Market => "market".to_string(),
                OrderType::Limit => "limit".to_string(),
                _ => {
                    return Err(ExchangeError::InvalidRequest(
                        "Unsupported order type for Alpaca".to_string(),
                    ))
                }
            },
            time_in_force: "day".to_string(),
            limit_price: order.price.map(|p| p.to_string()),
            stop_price: None,
            extended_hours: Some(false),
            client_order_id: order.client_order_id.clone(),
        })
    }
}

impl AlpacaClient {
    /// Convert Alpaca Order to common Order type
    fn convert_order(alpaca_order: types::Order) -> Result<Order, ExchangeError> {
        if alpaca_order.id.trim().is_empty() {
            return Err(ExchangeError::Other("Alpaca order missing id".into()));
        }
        if alpaca_order.symbol.trim().is_empty() {
            return Err(ExchangeError::Other("Alpaca order missing symbol".into()));
        }

        let status = match alpaca_order.status.as_str() {
            "accepted" | "new" => OrderStatus::Open,
            "pending_new" | "held" => OrderStatus::Pending,
            // Still resting while the cancel or replace is in flight.
            "pending_cancel" | "pending_replace" => OrderStatus::Open,
            "partially_filled" => OrderStatus::PartiallyFilled,
            "filled" => OrderStatus::Filled,
            "canceled" => OrderStatus::Cancelled,
            "rejected" => OrderStatus::Rejected,
            "expired" => OrderStatus::Expired,
            other => return Err(crate::client::unknown_status(other)),
        };

        let order_type = crate::client::parse_order_type(&alpaca_order.order_type)?;
        let side = crate::client::parse_side(&alpaca_order.side)?;

        let filled_qty: f64 = alpaca_order.filled_qty.parse().unwrap_or(0.0);
        let avg_price: Option<f64> = alpaca_order
            .filled_avg_price
            .and_then(|p: String| p.parse::<f64>().ok());

        Ok(Order {
            id: Some(alpaca_order.id),
            pair: alpaca_order.symbol,
            exchange: "alpaca".to_string(),
            side,
            price: alpaca_order
                .limit_price
                .and_then(|p: String| p.parse::<f64>().ok()),
            quantity: alpaca_order
                .qty
                .and_then(|q: String| q.parse::<f64>().ok())
                .unwrap_or(0.0),
            order_type,
            status,
            client_order_id: Some(alpaca_order.client_order_id),
            filled_quantity: filled_qty,
            average_price: avg_price,
            created_at: Utc::now(), // TODO: Parse alpaca_order.created_at
            updated_at: Utc::now(), // TODO: Parse alpaca_order.updated_at
        })
    }
}

#[cfg(test)]
pub(crate) mod test_env {
    use std::ffi::{OsStr, OsString};
    use std::sync::{Mutex, MutexGuard};

    static LOCK: Mutex<()> = Mutex::new(());

    pub(crate) struct EnvGuard {
        _lock: MutexGuard<'static, ()>,
        saved: Vec<(String, Option<OsString>)>,
    }

    impl EnvGuard {
        pub(crate) fn new(vars: &[(&str, Option<&str>)]) -> Self {
            let os_vars: Vec<(&str, Option<&OsStr>)> =
                vars.iter().map(|(k, v)| (*k, v.map(OsStr::new))).collect();
            Self::new_os(&os_vars)
        }

        pub(crate) fn new_os(vars: &[(&str, Option<&OsStr>)]) -> Self {
            let lock = LOCK.lock().unwrap_or_else(|e| e.into_inner());
            let mut saved = Vec::with_capacity(vars.len());
            for (key, val) in vars {
                saved.push(((*key).to_string(), std::env::var_os(key)));
                match val {
                    Some(v) => std::env::set_var(key, v),
                    None => std::env::remove_var(key),
                }
            }
            Self { _lock: lock, saved }
        }
    }

    impl Drop for EnvGuard {
        fn drop(&mut self) {
            for (key, prev) in &self.saved {
                match prev {
                    Some(v) => std::env::set_var(key, v),
                    None => std::env::remove_var(key),
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::test_env::EnvGuard;
    use super::*;

    #[test]
    fn test_client_creation() {
        let client = AlpacaClient::new("test-key".to_string(), "test-secret".to_string());
        assert_eq!(client.base_url, PAPER_BASE_URL);
        assert_eq!(client.data_url, MARKET_DATA_URL);
    }

    #[test]
    fn test_from_env_rejects_non_paper_config() {
        for bad_paper in [
            "false",
            "FALSE",
            "0",
            "no",
            "live",
            "",
            "true1",
            "secret-val",
        ] {
            let _guard = EnvGuard::new(&[
                ("ALPACA_API_KEY", Some("test-key")),
                ("ALPACA_SECRET_KEY", Some("test-secret")),
                ("ALPACA_PAPER", Some(bad_paper)),
                ("APCA_API_BASE_URL", None),
                ("ALPACA_BASE_URL", None),
            ]);
            let err = AlpacaClient::from_env().unwrap_err();
            assert!(
                matches!(err, ExchangeError::InvalidRequest(_)),
                "ALPACA_PAPER={bad_paper:?} must be rejected as InvalidRequest, got {err:?}"
            );
            assert!(!err.is_retryable());
            if !bad_paper.is_empty() {
                assert!(
                    !err.to_string().contains(bad_paper),
                    "error must not echo ALPACA_PAPER value: {err}"
                );
            }
        }

        let live_host = format!("https://api.{}", "alpaca.markets");
        for env_key in ["APCA_API_BASE_URL", "ALPACA_BASE_URL"] {
            for bad_url in [
                live_host.as_str(),
                "http://paper-api.alpaca.markets",
                "https://paper-api.alpaca.markets@evil.example",
                "https://paper-api.alpaca.markets.evil.example",
                "https://paper-api.alpaca.markets:8443",
                "https://paper-api.alpaca.markets/v2",
                "https://paper-api.alpaca.markets/?x=1",
                "https://paper-api.alpaca.markets/#frag",
                "not-a-url",
            ] {
                let _guard = EnvGuard::new(&[
                    ("ALPACA_API_KEY", Some("test-key")),
                    ("ALPACA_SECRET_KEY", Some("test-secret")),
                    ("ALPACA_PAPER", Some("true")),
                    ("APCA_API_BASE_URL", None),
                    ("ALPACA_BASE_URL", None),
                    (env_key, Some(bad_url)),
                ]);
                let err = AlpacaClient::from_env().unwrap_err();
                assert!(
                    matches!(err, ExchangeError::InvalidRequest(_)),
                    "{env_key}={bad_url:?} must be rejected, got {err:?}"
                );
                assert!(!err.is_retryable());
                assert!(
                    !err.to_string().contains(bad_url),
                    "error must not echo {env_key} value: {err}"
                );
            }
        }

        for good_paper in [None, Some("true"), Some("TRUE"), Some(" true ")] {
            let _guard = EnvGuard::new(&[
                ("ALPACA_API_KEY", Some("test-key")),
                ("ALPACA_SECRET_KEY", Some("test-secret")),
                ("ALPACA_PAPER", good_paper),
                (
                    "APCA_API_BASE_URL",
                    Some("https://paper-api.alpaca.markets/"),
                ),
                ("ALPACA_BASE_URL", None),
            ]);
            let client = AlpacaClient::from_env().unwrap();
            assert_eq!(client.base_url, PAPER_BASE_URL);
        }
    }

    #[cfg(unix)]
    #[test]
    fn test_from_env_rejects_non_unicode_legacy_overrides_without_echoing() {
        use std::ffi::OsStr;
        use std::os::unix::ffi::OsStrExt;

        let bad_val = OsStr::from_bytes(b"secret-nonutf8-\xff");
        for env_key in ["ALPACA_PAPER", "APCA_API_BASE_URL", "ALPACA_BASE_URL"] {
            let _guard = EnvGuard::new_os(&[
                ("ALPACA_API_KEY", Some(OsStr::new("test-key"))),
                ("ALPACA_SECRET_KEY", Some(OsStr::new("test-secret"))),
                ("ALPACA_PAPER", None),
                ("APCA_API_BASE_URL", None),
                ("ALPACA_BASE_URL", None),
                (env_key, Some(bad_val)),
            ]);

            let err = AlpacaClient::from_env().unwrap_err();
            assert!(
                matches!(err, ExchangeError::InvalidRequest(_)),
                "non-UTF-8 {env_key} must be rejected as InvalidRequest, got {err:?}"
            );
            assert!(!err.is_retryable());
            assert!(
                !err.to_string().contains("secret-nonutf8"),
                "error must not echo non-UTF-8 {env_key} value: {err}"
            );
        }
    }

    #[tokio::test]
    async fn dispatch_rejects_non_paper_base_url_before_network_io() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let hits = Arc::new(AtomicUsize::new(0));
        let hits_srv = Arc::clone(&hits);

        tokio::spawn(async move {
            while let Ok((mut stream, _)) = listener.accept().await {
                hits_srv.fetch_add(1, Ordering::SeqCst);
                let mut buf = [0u8; 1024];
                let _ = stream.read(&mut buf).await;
                let resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}";
                let _ = stream.write_all(resp.as_bytes()).await;
            }
        });

        let live_host = format!("https://api.{}", "alpaca.markets");
        for bad_base in [
            format!("http://{addr}"),
            live_host,
            "https://paper-api.alpaca.markets.evil.example".to_string(),
        ] {
            let mut client =
                AlpacaClient::new("k".into(), "s".into()).with_loopback_transport(addr);
            client.base_url = bad_base.clone();
            client.rate_limiter = Arc::new(RateLimiter::new(1000, None));

            let get_err = client.get_account().await.unwrap_err();
            assert!(
                matches!(get_err, ExchangeError::InvalidRequest(_)),
                "GET with base_url={bad_base:?} must fail validation, got {get_err:?}"
            );
            assert!(!get_err.is_retryable());

            let del_err = client.cancel_order_by_id("ord-1").await.unwrap_err();
            assert!(
                matches!(del_err, ExchangeError::InvalidRequest(_)),
                "DELETE with base_url={bad_base:?} must fail validation, got {del_err:?}"
            );
            assert!(!del_err.is_retryable());
        }

        let valid_client = AlpacaClient::new("k".into(), "s".into());
        for bad_path in [
            "//evil.example/v2/account",
            "v2/account",
            "https://api.example/v2/account",
        ] {
            let err = valid_client.trading_url(bad_path).unwrap_err();
            assert!(
                matches!(err, ExchangeError::InvalidRequest(_)),
                "path={bad_path:?} must fail validation, got {err:?}"
            );
        }

        assert_eq!(
            hits.load(Ordering::SeqCst),
            0,
            "invalid trading origin must be rejected before any network I/O"
        );
    }

    #[test]
    fn test_from_env_missing_keys() {
        let _guard = EnvGuard::new(&[
            ("ALPACA_API_KEY", None),
            ("ALPACA_SECRET_KEY", None),
            ("ALPACA_PAPER", None),
            ("APCA_API_BASE_URL", None),
            ("ALPACA_BASE_URL", None),
        ]);

        let result = AlpacaClient::from_env();
        assert!(result.is_err());
        assert!(matches!(
            result.unwrap_err(),
            ExchangeError::Authentication(_)
        ));
    }

    #[tokio::test]
    async fn alpaca_client_rejects_redirects_without_following() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        let target = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let target_addr = target.local_addr().unwrap();
        let target_hits = Arc::new(AtomicUsize::new(0));
        let target_hits_srv = Arc::clone(&target_hits);

        tokio::spawn(async move {
            while let Ok((mut stream, _)) = target.accept().await {
                target_hits_srv.fetch_add(1, Ordering::SeqCst);
                let mut buf = [0u8; 1024];
                let _ = stream.read(&mut buf).await;
                let resp = "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}";
                let _ = stream.write_all(resp.as_bytes()).await;
            }
        });

        for code in [301u16, 302, 307, 308] {
            let redirector = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let redirect_addr = redirector.local_addr().unwrap();
            tokio::spawn(async move {
                if let Ok((mut stream, _)) = redirector.accept().await {
                    let mut buf = [0u8; 1024];
                    let _ = stream.read(&mut buf).await;
                    let resp = format!(
                        "HTTP/1.1 {code} Redirect\r\nLocation: http://{target_addr}/v2/account\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                    );
                    let _ = stream.write_all(resp.as_bytes()).await;
                }
            });

            let mut client =
                AlpacaClient::new("k".into(), "s".into()).with_loopback_transport(redirect_addr);
            client.rate_limiter = Arc::new(RateLimiter::new(1000, None));

            let err = client.get_account().await.unwrap_err();
            assert!(
                matches!(err, ExchangeError::InvalidRequest(ref msg) if msg.to_lowercase().contains("redirect")),
                "status {code} must be rejected as redirect InvalidRequest, got {err:?}"
            );
            assert!(!err.is_retryable());
        }

        assert_eq!(
            target_hits.load(Ordering::SeqCst),
            0,
            "redirect target server must never receive a request"
        );
    }

    #[tokio::test]
    async fn alpaca_production_order_submission_is_disabled() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let hits = Arc::new(AtomicUsize::new(0));
        let hits_srv = Arc::clone(&hits);

        tokio::spawn(async move {
            while let Ok((mut stream, _)) = listener.accept().await {
                hits_srv.fetch_add(1, Ordering::SeqCst);
                let mut buf = [0u8; 4096];
                let _ = stream.read(&mut buf).await;
                let body = raw_alpaca_order("ord-1", "AAPL", "accepted").to_string();
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                let _ = stream.write_all(resp.as_bytes()).await;
            }
        });

        let mut client = AlpacaClient::new("k".into(), "s".into()).with_loopback_transport(addr);
        client.rate_limiter = Arc::new(RateLimiter::new(1000, None));

        let valid_order = Order {
            pair: "AAPL".to_string(),
            client_order_id: Some("cid-wave0-1".to_string()),
            ..crate::client::tests::sample_order()
        };
        let req = AlpacaClient::build_order_request(&valid_order).unwrap();

        let submit_err = client.submit_order(req).await.unwrap_err();
        assert!(
            !submit_err.is_retryable(),
            "disabled order submission must not be retryable"
        );
        assert!(
            submit_err.to_string().to_lowercase().contains("disabled"),
            "unexpected submit_order error: {submit_err}"
        );

        let place_err = client.place_order(&valid_order).await.unwrap_err();
        assert!(!place_err.is_retryable());
        assert!(
            place_err.to_string().to_lowercase().contains("disabled"),
            "unexpected place_order error: {place_err}"
        );

        assert_eq!(
            hits.load(Ordering::SeqCst),
            0,
            "disabled order submission must never send an HTTP request"
        );
    }

    #[test]
    fn client_uses_the_timeout_bounded_http_client() {
        let client = AlpacaClient::new("k".into(), "s".into());
        crate::client::tests::assert_bounded_http_client(&client.client);
    }

    #[tokio::test]
    async fn place_order_rejects_invalid_orders_alpaca() {
        let client = AlpacaClient::new("k".into(), "s".into());
        crate::client::tests::assert_place_order_rejects_bad_orders(&client).await;
    }

    #[test]
    fn build_order_request_forwards_client_order_id() {
        let order = Order {
            client_order_id: Some("my-id-1".into()),
            ..crate::client::tests::sample_order()
        };
        let req = AlpacaClient::build_order_request(&order).unwrap();
        assert_eq!(req.client_order_id.as_deref(), Some("my-id-1"));
        assert_eq!(req.limit_price.as_deref(), Some("50000"));
    }

    fn alpaca_order(status: &str, side: &str, order_type: &str) -> types::Order {
        serde_json::from_value(serde_json::json!({
            "id": "abc123",
            "client_order_id": "c1",
            "created_at": "2026-01-15T10:30:00Z",
            "asset_id": "asset123",
            "symbol": "AAPL",
            "asset_class": "us_equity",
            "qty": "100",
            "filled_qty": "0",
            "type": order_type,
            "side": side,
            "time_in_force": "day",
            "status": status,
            "extended_hours": false
        }))
        .unwrap()
    }

    #[test]
    fn convert_order_does_not_default_unknown_fields() {
        let ok = AlpacaClient::convert_order(alpaca_order("filled", "sell", "limit")).unwrap();
        assert_eq!(ok.status, OrderStatus::Filled);
        assert_eq!(ok.side, Side::Sell);

        assert!(AlpacaClient::convert_order(alpaca_order("mystery", "buy", "market")).is_err());

        assert!(AlpacaClient::convert_order(alpaca_order("new", "short", "limit")).is_err());
        assert!(AlpacaClient::convert_order(alpaca_order("new", "buy", "iceberg")).is_err());
    }

    #[test]
    fn resting_statuses_and_conditional_types_are_modelled() {
        for (raw, want) in [
            ("accepted", OrderStatus::Open),
            ("held", OrderStatus::Pending),
            ("pending_new", OrderStatus::Pending),
            ("pending_cancel", OrderStatus::Open),
            ("pending_replace", OrderStatus::Open),
        ] {
            let o = AlpacaClient::convert_order(alpaca_order(raw, "buy", "limit")).unwrap();
            assert_eq!(o.status, want, "{raw}");
        }
        for (raw, want) in [
            ("stop", OrderType::StopLoss),
            ("stop_limit", OrderType::StopLossLimit),
            ("trailing_stop", OrderType::TrailingStop),
        ] {
            let o = AlpacaClient::convert_order(alpaca_order("new", "sell", raw)).unwrap();
            assert_eq!(o.order_type, want, "{raw}");
        }
    }

    #[test]
    fn one_unparseable_open_order_does_not_hide_the_others() {
        let raw = |id: &str, status: &str| {
            serde_json::json!({
                "id": id, "client_order_id": "c", "created_at": "2026-01-15T10:30:00Z",
                "asset_id": "a", "symbol": "AAPL", "asset_class": "us_equity", "qty": "1",
                "filled_qty": "0", "type": "limit", "side": "buy", "time_in_force": "day",
                "status": status, "extended_hours": false
            })
        };
        let body = serde_json::json!([raw("o1", "new"), raw("o2", "mystery"), {"id": "o3"}]);
        let rows = AlpacaClient::parse_open_rows(body, None).unwrap();
        let ids: Vec<_> = rows.iter().map(|r| r.id.as_str()).collect();
        assert_eq!(ids, ["o1", "o2", "o3"]);
        let parsed = crate::client::parsed_orders("alpaca", rows);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id.as_deref(), Some("o1"));
    }

    fn raw_alpaca_order(id: &str, symbol: &str, status: &str) -> Value {
        serde_json::json!({
            "id": id,
            "client_order_id": format!("cid-{id}"),
            "created_at": "2026-01-15T10:30:00Z",
            "asset_id": "asset123",
            "symbol": symbol,
            "asset_class": "us_equity",
            "qty": "10",
            "filled_qty": "0",
            "type": "limit",
            "side": "buy",
            "time_in_force": "day",
            "limit_price": "150.0",
            "status": status,
            "extended_hours": false
        })
    }

    async fn spawn_mock_alpaca(
        orders_body: Value,
    ) -> (AlpacaClient, Arc<std::sync::Mutex<Vec<String>>>) {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let body_str = orders_body.to_string();
        let deletes = Arc::new(std::sync::Mutex::new(Vec::<String>::new()));
        let deletes_srv = Arc::clone(&deletes);

        tokio::spawn(async move {
            while let Ok((mut stream, _)) = listener.accept().await {
                let mut buf = vec![0u8; 4096];
                let n = stream.read(&mut buf).await.unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]);
                let first_line = req.lines().next().unwrap_or("");
                let mut parts = first_line.split_whitespace();
                let method = parts.next().unwrap_or("");
                let path = parts.next().unwrap_or("");

                let resp_body = if method == "GET" && path == "/v2/orders?status=open" {
                    body_str.clone()
                } else if method == "DELETE" {
                    deletes_srv.lock().unwrap().push(path.to_string());
                    "{}".to_string()
                } else {
                    "{}".to_string()
                };

                let response = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    resp_body.len(),
                    resp_body
                );
                let _ = stream.write_all(response.as_bytes()).await;
            }
        });

        let mut client = AlpacaClient::new("k".into(), "s".into()).with_loopback_transport(addr);
        client.rate_limiter = Arc::new(RateLimiter::new(1000, None));
        (client, deletes)
    }

    #[tokio::test]
    async fn get_open_orders_fails_on_missing_id_or_malformed_rows() {
        let missing_id = serde_json::json!([
            raw_alpaca_order("o1", "AAPL", "new"),
            {"symbol": "AAPL", "status": "new"}
        ]);
        let (client, _) = spawn_mock_alpaca(missing_id).await;
        assert!(
            client.get_open_orders(None).await.is_err(),
            "missing id row must fail strict listing"
        );

        let bad_status = serde_json::json!([
            raw_alpaca_order("o1", "AAPL", "new"),
            raw_alpaca_order("o2", "AAPL", "mystery")
        ]);
        let (client, _) = spawn_mock_alpaca(bad_status).await;
        assert!(
            client.get_open_orders(None).await.is_err(),
            "malformed status row must fail strict listing"
        );

        let incomplete_with_pair_filter = serde_json::json!([
            raw_alpaca_order("o1", "AAPL", "new"),
            {"id": "o3"}
        ]);
        let (client, _) = spawn_mock_alpaca(incomplete_with_pair_filter).await;
        assert!(
            client.get_open_orders(Some("AAPL")).await.is_err(),
            "malformed row without symbol must fail filtered listing"
        );

        let empty_id = serde_json::json!([raw_alpaca_order("", "AAPL", "new")]);
        let (client, _) = spawn_mock_alpaca(empty_id).await;
        assert!(
            client.get_open_orders(None).await.is_err(),
            "empty id row must fail strict listing"
        );

        let valid = serde_json::json!([
            raw_alpaca_order("o1", "AAPL", "new"),
            raw_alpaca_order("o2", "MSFT", "accepted")
        ]);
        let (client, _) = spawn_mock_alpaca(valid).await;
        let all = client.get_open_orders(None).await.unwrap();
        assert_eq!(all.len(), 2);
        let aapl = client.get_open_orders(Some("aapl")).await.unwrap();
        assert_eq!(aapl.len(), 1);
        assert_eq!(aapl[0].id.as_deref(), Some("o1"));
    }

    #[tokio::test]
    async fn cancel_all_orders_still_cancels_all_readable_ids_despite_malformed_rows() {
        let mixed = serde_json::json!([
            raw_alpaca_order("o1", "AAPL", "new"),
            raw_alpaca_order("o2", "AAPL", "mystery"),
            {"id": "o3", "symbol": "AAPL"},
            {"symbol": "AAPL"},
            {"id": "", "symbol": "AAPL"},
            raw_alpaca_order("o4", "MSFT", "new")
        ]);
        let (client, deletes) = spawn_mock_alpaca(mixed.clone()).await;
        let cancelled = client.cancel_all_orders(None).await.unwrap();
        assert_eq!(cancelled, 4);
        assert_eq!(
            *deletes.lock().unwrap(),
            vec![
                "/v2/orders/o1",
                "/v2/orders/o2",
                "/v2/orders/o3",
                "/v2/orders/o4"
            ]
        );

        let (client, deletes) = spawn_mock_alpaca(mixed).await;
        let cancelled_aapl = client.cancel_all_orders(Some("AAPL")).await.unwrap();
        assert_eq!(cancelled_aapl, 3);
        assert_eq!(
            *deletes.lock().unwrap(),
            vec!["/v2/orders/o1", "/v2/orders/o2", "/v2/orders/o3"]
        );
    }
}

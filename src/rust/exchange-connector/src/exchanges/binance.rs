//! Binance exchange client implementation
//!
//! REST API documentation: https://binance-docs.github.io/apidocs/spot/en/

use crate::client::{
    http_client, open_rows, parse_order_type, parse_side, parsed_orders, unknown_status,
    ExchangeClient, ExchangeError, OpenRow, MAX_PRICE, MAX_QUANTITY, MIN_POSITIVE,
};
use crate::rate_limiter::RateLimiter;
use crate::types::{Balance, Order, OrderBook, OrderStatus, OrderType, PriceLevel, Side};
use async_trait::async_trait;
use chrono::{DateTime, Utc};
use hmac::{Hmac, Mac};
use reqwest::{header, Client};
use serde::{Deserialize, Serialize};
use sha2::Sha256;
use std::sync::Arc;
use tracing::{debug, trace};

type HmacSha256 = Hmac<Sha256>;

const BASE_URL: &str = "https://api.binance.com";

#[cfg(test)]
thread_local! {
    /// Signing timestamps taken on this thread, so tests can prove a request
    /// queued behind the rate limiter has not read the clock yet.
    static CLOCK_READS: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
}

/// Binance exchange client
///
/// # Security
/// API credentials are held in memory as String. For production use,
/// consider using secure memory or credential managers.
///
/// # Rate Limits
/// Binance uses a request weight system:
/// - 1200 weight per minute for most endpoints
/// - 100 orders per 10 seconds
/// - Uses IP-based + account-based limits
#[derive(Clone)]
pub struct BinanceClient {
    client: Client,
    api_key: String,
    secret_key: String,
    rate_limiter: Arc<RateLimiter>,
}

// Prevent debug output from leaking credentials
impl std::fmt::Debug for BinanceClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BinanceClient")
            .field("api_key", &"<redacted>")
            .field("secret_key", &"<redacted>")
            .field("rate_limiter", &self.rate_limiter)
            .finish()
    }
}

impl BinanceClient {
    /// Create a new Binance client
    ///
    /// # Arguments
    /// * `api_key` - Binance API key
    /// * `secret_key` - Binance secret key (used for HMAC-SHA256 signing)
    ///
    /// # Rate Limits
    /// Binance: 1200 weight/minute (using conservative 15 req/sec = 900/min)
    pub fn new(api_key: String, secret_key: String) -> Self {
        Self {
            client: http_client(),
            api_key,
            secret_key,
            rate_limiter: Arc::new(RateLimiter::new(15, None)),
        }
    }

    /// Create a new Binance client from environment variables
    ///
    /// # Environment Variables
    /// - `BINANCE_API_KEY` - API key (optional, trading disabled if not set)
    /// - `BINANCE_SECRET_KEY` - Secret key (optional, trading disabled if not set)
    pub fn from_env() -> Self {
        let api_key = std::env::var("BINANCE_API_KEY").unwrap_or_else(|_| {
            eprintln!("WARNING: BINANCE_API_KEY not set — trading disabled");
            String::new()
        });

        let secret_key = std::env::var("BINANCE_SECRET_KEY").unwrap_or_else(|_| {
            eprintln!("WARNING: BINANCE_SECRET_KEY not set — trading disabled");
            String::new()
        });

        Self::new(api_key, secret_key)
    }

    /// Generate authentication signature for Binance API
    ///
    /// HMAC-SHA256 signature of the query string using the secret key.
    fn generate_signature(&self, query_string: &str) -> String {
        let mut mac = HmacSha256::new_from_slice(self.secret_key.as_bytes())
            .expect("HMAC can take key of any size");
        mac.update(query_string.as_bytes());
        let result = mac.finalize();
        hex::encode(result.into_bytes())
    }

    /// Convert one open-order row; an unknown side or type is an error.
    fn open_order_from(o: &BinanceOrder) -> Result<Order, ExchangeError> {
        let side = parse_side(&o.side)?;
        let order_type = parse_order_type(&o.order_type)?;
        let status = match o.status.as_str() {
            // PENDING_CANCEL is still resting while the cancel is in flight.
            "NEW" | "PENDING_CANCEL" => OrderStatus::Open,
            "PARTIALLY_FILLED" => OrderStatus::PartiallyFilled,
            "PENDING_NEW" => OrderStatus::Pending,
            other => return Err(unknown_status(other)),
        };
        let parse_ms = |field: &str, ms: u64| -> Result<DateTime<Utc>, ExchangeError> {
            i64::try_from(ms)
                .ok()
                .and_then(DateTime::from_timestamp_millis)
                .ok_or_else(|| {
                    ExchangeError::Other(format!("Invalid Binance {field} timestamp '{ms}'"))
                })
        };
        let created_at = parse_ms("time", o.time)?;
        let updated_at = parse_ms("updateTime", o.update_time)?;

        Ok(Order {
            id: Some(o.order_id.to_string()),
            pair: Self::denormalize_pair(&o.symbol),
            exchange: "binance".to_string(),
            side,
            price: o.price.parse().ok(),
            quantity: o.orig_qty.parse().unwrap_or(0.0),
            order_type,
            status,
            client_order_id: None,
            filled_quantity: o.executed_qty.parse().unwrap_or(0.0),
            average_price: None,
            created_at,
            updated_at,
        })
    }

    /// Parse an `openOrders` body into rows. Id and symbol are read from the
    /// raw JSON so an order we cannot parse can still be cancelled.
    fn parse_open_rows(body: &str) -> Result<Vec<OpenRow>, ExchangeError> {
        let values: Vec<serde_json::Value> = serde_json::from_str(body)?;
        Ok(open_rows(values, "orderId", "symbol", |v| {
            let order: BinanceOrder = serde_json::from_value(v)?;
            Self::open_order_from(&order)
        }))
    }

    /// Fetch every resting order, parseable or not.
    async fn fetch_open_rows(&self, pair: Option<&str>) -> Result<Vec<OpenRow>, ExchangeError> {
        if !self.has_credentials() {
            return Err(ExchangeError::Authentication(
                "API credentials not configured".into(),
            ));
        }

        let url = format!("{BASE_URL}/api/v3/openOrders");
        // Wait for the limiter before taking the timestamp that gets signed.
        self.rate_limiter.acquire(Some("/openOrders"), 1).await;
        let timestamp = Self::get_timestamp_ms();

        let mut query_params = vec![("timestamp", timestamp.to_string())];
        if let Some(p) = pair {
            query_params.push(("symbol", Self::normalize_pair(p)));
        }

        let query_string = crate::client::form_encode(&query_params);
        let signature = self.generate_signature(&query_string);
        query_params.push(("signature", signature));

        trace!("Fetching Binance open orders");

        let response = self
            .client
            .get(&url)
            .header("X-MBX-APIKEY", &self.api_key)
            .query(&query_params)
            .send()
            .await?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        Self::parse_open_rows(&response.text().await?)
    }

    /// Build the unsigned `POST /api/v3/order` parameters.
    fn build_order_params(
        order: &Order,
        timestamp_ms: u64,
    ) -> Result<Vec<(&'static str, String)>, ExchangeError> {
        let order_type = match order.order_type {
            OrderType::Limit => "LIMIT",
            OrderType::Market => "MARKET",
            _ => {
                return Err(ExchangeError::InvalidRequest(
                    "Unsupported order type".into(),
                ))
            }
        };
        let side = match order.side {
            Side::Buy => "BUY",
            Side::Sell => "SELL",
        };

        let mut params = vec![
            ("symbol", Self::normalize_pair(&order.pair)),
            ("side", side.to_string()),
            ("type", order_type.to_string()),
            ("quantity", order.quantity.to_string()),
            ("timestamp", timestamp_ms.to_string()),
        ];

        if order.order_type == OrderType::Limit {
            let price = order.price.ok_or_else(|| {
                ExchangeError::InvalidRequest("Limit order requires price".into())
            })?;
            params.push(("price", price.to_string()));
            params.push(("timeInForce", "GTC".to_string()));
        }
        if let Some(id) = &order.client_order_id {
            params.push(("newClientOrderId", id.clone()));
        }

        Ok(params)
    }

    /// Get current timestamp in milliseconds
    fn get_timestamp_ms() -> u64 {
        #[cfg(test)]
        CLOCK_READS.with(|c| c.set(c.get() + 1));
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_millis() as u64
    }

    /// Normalize pair format (e.g., "BTC/USD" -> "BTCUSDT", "BTC/USDT" -> "BTCUSDT")
    /// Binance uses no separator and USDT instead of USD
    fn normalize_pair(pair: &str) -> String {
        let normalized = pair.replace('/', "").to_uppercase();

        // Only replace trailing USD with USDT if it doesn't already end with USDT
        if normalized.ends_with("USD") && !normalized.ends_with("USDT") {
            // Replace only the trailing USD, not all occurrences
            format!("{}T", normalized)
        } else {
            normalized
        }
    }

    /// Denormalize pair format (e.g., "BTCUSDT" -> "BTC/USDT")
    fn denormalize_pair(pair: &str) -> String {
        // Simple heuristic: if ends with USDT, split before it
        if let Some(base) = pair.strip_suffix("USDT") {
            format!("{}/USDT", base)
        } else if let Some(base) = pair.strip_suffix("BTC") {
            format!("{}/BTC", base)
        } else if let Some(base) = pair.strip_suffix("ETH") {
            format!("{}/ETH", base)
        } else if let Some(base) = pair.strip_suffix("BNB") {
            format!("{}/BNB", base)
        } else {
            // Fallback: assume first 3 chars are base, rest is quote
            if pair.len() > 3 {
                format!("{}/{}", &pair[..3], &pair[3..])
            } else {
                pair.to_string()
            }
        }
    }

    /// Parse Binance error response
    fn parse_error(status: u16, body: &str) -> ExchangeError {
        #[derive(Deserialize)]
        struct BinanceError {
            #[allow(dead_code)]
            code: Option<i32>,
            msg: String,
        }

        if let Ok(err) = serde_json::from_str::<BinanceError>(body) {
            let msg = err.msg.clone();
            return match status {
                429 => ExchangeError::RateLimit(msg),
                401 | 403 => ExchangeError::Authentication(msg),
                400 if msg.to_lowercase().contains("insufficient") => {
                    ExchangeError::InsufficientBalance(msg)
                }
                400 => ExchangeError::InvalidRequest(msg),
                _ => ExchangeError::Other(format!("Binance error: {}", msg)),
            };
        }

        ExchangeError::Other(format!("Binance error {}: {}", status, body))
    }

    /// Check if credentials are configured
    fn has_credentials(&self) -> bool {
        !self.api_key.is_empty() && !self.secret_key.is_empty()
    }
}

// Binance API response types
#[derive(Debug, Deserialize)]
struct BinanceOrderBook {
    #[serde(rename = "lastUpdateId")]
    #[allow(dead_code)]
    last_update_id: u64,
    bids: Vec<Vec<String>>, // [price, quantity]
    asks: Vec<Vec<String>>,
}

#[derive(Debug, Deserialize)]
struct BinanceBalance {
    asset: String,
    free: String,
    locked: String,
}

#[derive(Debug, Deserialize)]
struct BinanceAccountInfo {
    balances: Vec<BinanceBalance>,
}

#[allow(dead_code)]
#[derive(Debug, Serialize)]
struct BinanceOrderRequest {
    symbol: String,
    side: String, // "BUY" or "SELL"
    #[serde(rename = "type")]
    order_type: String, // "LIMIT" or "MARKET"
    #[serde(rename = "timeInForce")]
    #[serde(skip_serializing_if = "Option::is_none")]
    time_in_force: Option<String>, // "GTC" for limit orders
    #[serde(skip_serializing_if = "Option::is_none")]
    quantity: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    price: Option<String>,
    timestamp: String,
    signature: String,
}

#[derive(Debug, Deserialize)]
struct BinanceOrderResponse {
    #[serde(rename = "orderId")]
    order_id: u64,
    #[allow(dead_code)]
    symbol: String,
    #[allow(dead_code)]
    status: String,
    #[allow(dead_code)]
    side: String,
    #[allow(dead_code)]
    #[serde(rename = "type")]
    order_type: String,
    #[allow(dead_code)]
    price: String,
    #[allow(dead_code)]
    #[serde(rename = "origQty")]
    orig_qty: String,
    #[allow(dead_code)]
    #[serde(rename = "executedQty")]
    executed_qty: String,
    #[allow(dead_code)]
    #[serde(rename = "transactTime")]
    trans_time: Option<u64>,
    #[allow(dead_code)]
    #[serde(rename = "updateTime")]
    update_time: Option<u64>,
}

#[derive(Debug, Deserialize)]
struct BinanceOrder {
    #[serde(rename = "orderId")]
    order_id: u64,
    symbol: String,
    status: String,
    side: String,
    #[serde(rename = "type")]
    order_type: String,
    price: String,
    #[serde(rename = "origQty")]
    orig_qty: String,
    #[serde(rename = "executedQty")]
    executed_qty: String,
    time: u64,
    #[serde(rename = "updateTime")]
    update_time: u64,
}

#[allow(dead_code)]
#[derive(Debug, Deserialize)]
struct BinanceTrade {
    id: u64,
    price: String,
    qty: String,
    time: u64,
    #[serde(rename = "isBuyerMaker")]
    is_buyer_maker: bool,
}

#[async_trait]
impl ExchangeClient for BinanceClient {
    async fn get_orderbook(&self, pair: &str) -> Result<OrderBook, ExchangeError> {
        let normalized_pair = Self::normalize_pair(pair);
        let url = format!("{}/api/v3/depth", BASE_URL);

        trace!("Fetching Binance orderbook for {}", pair);
        self.rate_limiter.acquire(Some("/depth"), 1).await;

        let response = self
            .client
            .get(&url)
            .query(&[("symbol", &normalized_pair), ("limit", &"50".to_string())])
            .send()
            .await?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        let body = response.text().await?;
        let data: BinanceOrderBook = serde_json::from_str(&body)?;

        // Parse price levels with validation
        let parse_level = |level: &[String]| -> Result<PriceLevel, ExchangeError> {
            if level.len() < 2 {
                return Err(ExchangeError::Other("Invalid price level format".into()));
            }

            let price: f64 = level[0]
                .parse()
                .map_err(|_| ExchangeError::Other(format!("Invalid price: {}", level[0])))?;

            let quantity: f64 = level[1]
                .parse()
                .map_err(|_| ExchangeError::Other(format!("Invalid quantity: {}", level[1])))?;

            // Security: Validate numeric bounds
            if !price.is_finite() || !(MIN_POSITIVE..=MAX_PRICE).contains(&price) {
                return Err(ExchangeError::Other(format!(
                    "Price out of range: {}",
                    price
                )));
            }
            if !quantity.is_finite() || !(0.0..=MAX_QUANTITY).contains(&quantity) {
                return Err(ExchangeError::Other(format!(
                    "Quantity out of range: {}",
                    quantity
                )));
            }

            Ok(PriceLevel { price, quantity })
        };

        let bids: Result<Vec<_>, _> = data.bids.iter().map(|b| parse_level(b)).collect();
        let asks: Result<Vec<_>, _> = data.asks.iter().map(|a| parse_level(a)).collect();

        Ok(OrderBook {
            pair: pair.to_string(),
            exchange: "binance".to_string(),
            bids: bids?,
            asks: asks?,
            timestamp: Utc::now(),
            sequence: None,
        })
    }

    async fn get_balance(&self, asset: Option<&str>) -> Result<Vec<Balance>, ExchangeError> {
        if !self.has_credentials() {
            return Err(ExchangeError::Authentication(
                "API credentials not configured".into(),
            ));
        }

        let url = format!("{}/api/v3/account", BASE_URL);
        trace!("Fetching Binance balance");
        // Wait for the limiter before taking the timestamp that gets signed.
        self.rate_limiter.acquire(Some("/account"), 1).await;
        let timestamp = Self::get_timestamp_ms();
        let query_string = format!("timestamp={}", timestamp);
        let signature = self.generate_signature(&query_string);

        let response = self
            .client
            .get(&url)
            .header("X-MBX-APIKEY", &self.api_key)
            .query(&[
                ("timestamp", timestamp.to_string()),
                ("signature", signature),
            ])
            .send()
            .await?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        let body = response.text().await?;
        let data: BinanceAccountInfo = serde_json::from_str(&body)?;

        let mut balances = Vec::new();
        for balance in data.balances {
            if let Some(filter_asset) = asset {
                if !balance.asset.eq_ignore_ascii_case(filter_asset) {
                    continue;
                }
            }

            let free: f64 = balance.free.parse().unwrap_or(0.0);
            let locked: f64 = balance.locked.parse().unwrap_or(0.0);
            let total = free + locked;

            // Only include non-zero balances
            if total > 0.0 {
                balances.push(Balance {
                    asset: balance.asset,
                    exchange: "binance".to_string(),
                    total,
                    available: free,
                    locked,
                });
            }
        }

        Ok(balances)
    }

    async fn get_open_orders(&self, pair: Option<&str>) -> Result<Vec<Order>, ExchangeError> {
        Ok(parsed_orders("binance", self.fetch_open_rows(pair).await?))
    }

    async fn get_order(&self, order_id: &str) -> Result<Order, ExchangeError> {
        // Binance requires symbol for querying orders, so we search through open orders
        self.fetch_open_rows(None)
            .await?
            .into_iter()
            .find(|r| r.id == order_id)
            .map_or_else(
                || Err(ExchangeError::OrderNotFound(order_id.to_string())),
                |r| r.parsed,
            )
    }

    async fn place_order(&self, order: &Order) -> Result<String, ExchangeError> {
        crate::client::validate_order(order)?;
        if !self.has_credentials() {
            return Err(ExchangeError::Authentication(
                "API credentials not configured".into(),
            ));
        }

        let url = format!("{}/api/v3/order", BASE_URL);

        // Wait for the limiter before taking the timestamp that gets signed.
        self.rate_limiter.acquire(Some("/order"), 1).await;
        let mut params = Self::build_order_params(order, Self::get_timestamp_ms())?;

        let query_string = crate::client::form_encode(&params);
        let signature = self.generate_signature(&query_string);
        params.push(("signature", signature));

        debug!(
            "Placing Binance order: {:?} {} {} @ {:?}",
            order.side, order.quantity, order.pair, order.price
        );

        let response = self
            .client
            .post(&url)
            .header("X-MBX-APIKEY", &self.api_key)
            .header(header::CONTENT_TYPE, "application/x-www-form-urlencoded")
            .query(&params)
            .send()
            .await?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        let body = response.text().await?;
        let data: BinanceOrderResponse = serde_json::from_str(&body)?;

        Ok(data.order_id.to_string())
    }

    async fn cancel_order(&self, order_id: &str) -> Result<(), ExchangeError> {
        if !self.has_credentials() {
            return Err(ExchangeError::Authentication(
                "API credentials not configured".into(),
            ));
        }

        // First, find the order to get its symbol
        let rows = self.fetch_open_rows(None).await?;
        let symbol = rows
            .into_iter()
            .find(|r| r.id == order_id)
            .and_then(|r| r.symbol)
            .ok_or_else(|| ExchangeError::OrderNotFound(order_id.to_string()))?;
        self.cancel_symbol_order(&symbol, order_id).await
    }

    async fn cancel_all_orders(&self, pair: Option<&str>) -> Result<u32, ExchangeError> {
        if !self.has_credentials() {
            return Err(ExchangeError::Authentication(
                "API credentials not configured".into(),
            ));
        }

        // Binance supports bulk cancel per symbol, but we'll cancel one by one for consistency.
        // Ids and symbols come from the raw rows so an order we cannot parse is still cancelled.
        let rows = self.fetch_open_rows(pair).await?;
        let mut count = 0;
        for row in rows {
            let Some(symbol) = row.symbol else { continue };
            if self.cancel_symbol_order(&symbol, &row.id).await.is_ok() {
                count += 1;
            }
        }
        Ok(count)
    }
}

impl BinanceClient {
    async fn cancel_symbol_order(&self, symbol: &str, order_id: &str) -> Result<(), ExchangeError> {
        let url = format!("{}/api/v3/order", BASE_URL);
        debug!("Cancelling Binance order: {}", order_id);
        // Wait for the limiter before taking the timestamp that gets signed.
        self.rate_limiter.acquire(Some("/order"), 1).await;
        let timestamp = Self::get_timestamp_ms();
        let symbol = symbol.to_string();

        let params = vec![
            ("symbol", symbol),
            ("orderId", order_id.to_string()),
            ("timestamp", timestamp.to_string()),
        ];

        let query_string = crate::client::form_encode(&params);
        let signature = self.generate_signature(&query_string);

        let response = self
            .client
            .delete(&url)
            .header("X-MBX-APIKEY", &self.api_key)
            .query(&params)
            .query(&[("signature", signature)])
            .send()
            .await?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // === Pair Normalization Tests ===

    #[test]
    fn test_normalize_pair_btcusd() {
        assert_eq!(BinanceClient::normalize_pair("BTC/USD"), "BTCUSDT");
    }

    #[test]
    fn test_normalize_pair_ethusdt() {
        // Already USDT, should remain unchanged (except case)
        assert_eq!(BinanceClient::normalize_pair("ETH/USDT"), "ETHUSDT");
    }

    #[test]
    fn test_normalize_pair_usdcusd() {
        // Edge case: USDC/USD → USDCUSDT (not USDCUSD)
        assert_eq!(BinanceClient::normalize_pair("USDC/USD"), "USDCUSDT");
    }

    #[test]
    fn test_normalize_pair_case_insensitive() {
        assert_eq!(BinanceClient::normalize_pair("btc/usd"), "BTCUSDT");
        assert_eq!(BinanceClient::normalize_pair("Eth/Usd"), "ETHUSDT");
    }

    #[test]
    fn test_normalize_pair_stablecoins() {
        // USDC/USD should not double-append T
        assert_eq!(BinanceClient::normalize_pair("USDC/USD"), "USDCUSDT");
        // USDT pairs should remain USDT
        assert_eq!(BinanceClient::normalize_pair("BTC/USDT"), "BTCUSDT");
        assert_eq!(BinanceClient::normalize_pair("ETH/USDT"), "ETHUSDT");
        // DAI/USD edge case
        assert_eq!(BinanceClient::normalize_pair("DAI/USD"), "DAIUSDT");
    }

    #[test]
    fn test_normalize_pair_btc_quote() {
        // BTC as quote currency
        assert_eq!(BinanceClient::normalize_pair("ETH/BTC"), "ETHBTC");
        assert_eq!(BinanceClient::normalize_pair("XRP/BTC"), "XRPBTC");
    }

    #[test]
    fn test_normalize_pair_unusual_pairs() {
        // EUR quote
        assert_eq!(BinanceClient::normalize_pair("BTC/EUR"), "BTCEUR");
        // GBP quote
        assert_eq!(BinanceClient::normalize_pair("ETH/GBP"), "ETHGBP");
        // BNB quote
        assert_eq!(BinanceClient::normalize_pair("XRP/BNB"), "XRPBNB");
    }

    #[test]
    fn test_denormalize_pair() {
        assert_eq!(BinanceClient::denormalize_pair("BTCUSDT"), "BTC/USDT");
        assert_eq!(BinanceClient::denormalize_pair("ETHUSDT"), "ETH/USDT");
        assert_eq!(BinanceClient::denormalize_pair("SOLUSDT"), "SOL/USDT");
    }

    #[test]
    fn test_denormalize_pair_btc_quote() {
        assert_eq!(BinanceClient::denormalize_pair("ETHBTC"), "ETH/BTC");
    }

    // === HMAC Signature Tests ===

    #[test]
    fn test_hmac_signature_known_vector() {
        // Test HMAC-SHA256 with known input/output (verified against independent implementation)
        let client = BinanceClient::new("test_key".to_string(), "test_secret".to_string());
        let query = "symbol=BTCUSDT&timestamp=1234567890";
        let signature = client.generate_signature(query);

        // Signature should be 64-character hex string (SHA256 = 32 bytes = 64 hex chars)
        assert_eq!(signature.len(), 64);
        assert!(signature.chars().all(|c| c.is_ascii_hexdigit()));

        // Verify exact signature value (computed with HMAC-SHA256("test_secret", query))
        // This is a known cryptographic test vector
        assert_eq!(
            signature, "0c87db1e95fcf098ba03f5db382607bf937bcc8c1da02cf29875d67f6229d76e",
            "HMAC signature mismatch - expected consistent cryptographic output"
        );
    }

    #[test]
    fn test_hmac_signature_deterministic() {
        let client = BinanceClient::new("test_key".to_string(), "test_secret".to_string());
        let query = "symbol=BTCUSDT&timestamp=1234567890";

        let sig1 = client.generate_signature(query);
        let sig2 = client.generate_signature(query);

        // Same input should produce same signature
        assert_eq!(sig1, sig2);
    }

    // === Response Parsing Tests ===

    #[test]
    fn test_parse_account_response() {
        let json = r#"{
            "balances": [
                {"asset": "BTC", "free": "1.5", "locked": "0.5"},
                {"asset": "ETH", "free": "10.0", "locked": "0.0"},
                {"asset": "USDT", "free": "0.0", "locked": "0.0"}
            ]
        }"#;

        let account: BinanceAccountInfo =
            serde_json::from_str(json).expect("Valid account JSON should parse successfully");

        assert_eq!(account.balances.len(), 3);
        assert_eq!(account.balances[0].asset, "BTC");
        assert_eq!(account.balances[0].free, "1.5");
        assert_eq!(account.balances[0].locked, "0.5");
    }

    #[test]
    fn test_parse_account_response_missing_balances() {
        let json = r#"{"other_field": "value"}"#;

        let result: Result<BinanceAccountInfo, _> = serde_json::from_str(json);
        assert!(
            result.is_err(),
            "Account response without balances field should fail to parse"
        );
    }

    #[test]
    fn test_parse_account_response_invalid_balance_structure() {
        let json = r#"{
            "balances": [
                {"asset": "BTC"}
            ]
        }"#;

        let result: Result<BinanceAccountInfo, _> = serde_json::from_str(json);
        assert!(
            result.is_err(),
            "Balance without free/locked fields should fail to parse"
        );
    }

    #[test]
    fn test_parse_order_response() {
        let json = r#"{
            "orderId": 12345,
            "symbol": "BTCUSDT",
            "status": "NEW",
            "side": "BUY",
            "type": "LIMIT",
            "price": "67000.00",
            "origQty": "0.1",
            "executedQty": "0.0",
            "transactTime": 1640000000000,
            "updateTime": 1640000000000
        }"#;

        let order: BinanceOrderResponse = serde_json::from_str(json)
            .expect("Valid order response JSON should parse successfully");

        assert_eq!(order.order_id, 12345);
        assert_eq!(order.symbol, "BTCUSDT");
        assert_eq!(order.status, "NEW");
        assert_eq!(order.side, "BUY");
        assert_eq!(order.order_type, "LIMIT");
        assert_eq!(order.price, "67000.00");
    }

    #[test]
    fn test_parse_order_response_missing_order_id() {
        let json = r#"{
            "symbol": "BTCUSDT",
            "status": "NEW",
            "side": "BUY",
            "type": "LIMIT",
            "price": "67000.00",
            "origQty": "0.1",
            "executedQty": "0.0"
        }"#;

        let result: Result<BinanceOrderResponse, _> = serde_json::from_str(json);
        assert!(
            result.is_err(),
            "Order response without orderId should fail to parse"
        );
    }

    #[test]
    fn test_parse_order_response_invalid_side() {
        let json = r#"{
            "orderId": 12345,
            "symbol": "BTCUSDT",
            "status": "NEW",
            "side": 123,
            "type": "LIMIT",
            "price": "67000.00",
            "origQty": "0.1",
            "executedQty": "0.0"
        }"#;

        let result: Result<BinanceOrderResponse, _> = serde_json::from_str(json);
        assert!(
            result.is_err(),
            "Order response with invalid side type should fail to parse"
        );
    }

    #[test]
    fn test_parse_orderbook_response() {
        let json = r#"{
            "lastUpdateId": 1234567890,
            "bids": [
                ["67000.00", "0.5"],
                ["66999.00", "1.0"]
            ],
            "asks": [
                ["67001.00", "0.3"],
                ["67002.00", "0.7"]
            ]
        }"#;

        let orderbook: BinanceOrderBook =
            serde_json::from_str(json).expect("Valid orderbook JSON should parse successfully");

        assert_eq!(orderbook.last_update_id, 1234567890);
        assert_eq!(orderbook.bids.len(), 2);
        assert_eq!(orderbook.asks.len(), 2);
        assert_eq!(orderbook.bids[0][0], "67000.00");
        assert_eq!(orderbook.bids[0][1], "0.5");
    }

    #[test]
    fn test_parse_orderbook_response_missing_field() {
        // Missing lastUpdateId
        let json = r#"{
            "bids": [["67000.00", "0.5"]],
            "asks": [["67001.00", "0.3"]]
        }"#;

        let result: Result<BinanceOrderBook, _> = serde_json::from_str(json);
        assert!(
            result.is_err(),
            "Orderbook with missing lastUpdateId should fail to parse"
        );
    }

    #[test]
    fn test_parse_orderbook_response_invalid_bid_format() {
        // Bid with wrong type (number instead of string array)
        let json = r#"{
            "lastUpdateId": 1234567890,
            "bids": [67000.00],
            "asks": [["67001.00", "0.3"]]
        }"#;

        let result: Result<BinanceOrderBook, _> = serde_json::from_str(json);
        assert!(
            result.is_err(),
            "Orderbook with invalid bid format should fail to parse"
        );
    }

    // === Error Handling Tests ===

    #[test]
    fn test_error_rate_limit() {
        let err = BinanceClient::parse_error(429, r#"{"code": -1003, "msg": "Too many requests"}"#);
        assert!(matches!(err, ExchangeError::RateLimit(_)));
    }

    #[test]
    fn test_error_authentication() {
        let err = BinanceClient::parse_error(
            401,
            r#"{"code": -2015, "msg": "Invalid API-key, IP, or permissions"}"#,
        );
        assert!(matches!(err, ExchangeError::Authentication(_)));
    }

    #[test]
    fn test_error_insufficient_balance() {
        let err = BinanceClient::parse_error(
            400,
            r#"{"code": -2010, "msg": "Account has insufficient balance for requested action"}"#,
        );
        assert!(matches!(err, ExchangeError::InsufficientBalance(_)));
    }

    #[test]
    fn test_error_invalid_request() {
        let err = BinanceClient::parse_error(
            400,
            r#"{"code": -1102, "msg": "Mandatory parameter 'symbol' was not sent"}"#,
        );
        assert!(matches!(err, ExchangeError::InvalidRequest(_)));
    }

    #[test]
    fn test_error_malformed_json() {
        let err = BinanceClient::parse_error(500, r#"Not JSON response"#);
        assert!(matches!(err, ExchangeError::Other(_)));
    }

    // === Credential Validation Tests ===

    #[test]
    fn test_has_credentials_true() {
        let client = BinanceClient::new("valid_key".to_string(), "valid_secret".to_string());
        assert!(client.has_credentials());
    }

    #[test]
    fn test_has_credentials_false_empty_key() {
        let client = BinanceClient::new("".to_string(), "valid_secret".to_string());
        assert!(!client.has_credentials());
    }

    #[test]
    fn test_has_credentials_false_empty_secret() {
        let client = BinanceClient::new("valid_key".to_string(), "".to_string());
        assert!(!client.has_credentials());
    }

    // === Debug Implementation Test ===

    #[test]
    fn test_debug_redacts_credentials() {
        let client = BinanceClient::new(
            "super_secret_key".to_string(),
            "super_secret_secret".to_string(),
        );
        let debug_str = format!("{:?}", client);

        assert!(!debug_str.contains("super_secret_key"));
        assert!(!debug_str.contains("super_secret_secret"));
        assert!(debug_str.contains("<redacted>"));
    }

    #[test]
    fn client_uses_the_timeout_bounded_http_client() {
        let client = BinanceClient::new("k".into(), "s".into());
        crate::client::tests::assert_bounded_http_client(&client.client);
    }

    #[tokio::test]
    async fn place_order_rejects_invalid_orders_binance() {
        let client = BinanceClient::new("k".into(), "s".into());
        crate::client::tests::assert_place_order_rejects_bad_orders(&client).await;
    }

    fn find<'a>(p: &'a [(&'static str, String)], k: &str) -> Option<&'a str> {
        p.iter().find(|(n, _)| *n == k).map(|(_, v)| v.as_str())
    }

    #[test]
    fn build_order_params_limit_carries_client_order_id() {
        let order = Order {
            client_order_id: Some("my-id-1".into()),
            ..crate::client::tests::sample_order()
        };
        let p = BinanceClient::build_order_params(&order, 123).unwrap();
        assert_eq!(find(&p, "newClientOrderId"), Some("my-id-1"));
        assert_eq!(find(&p, "type"), Some("LIMIT"));
        assert_eq!(find(&p, "price"), Some("50000"));
        assert_eq!(find(&p, "timeInForce"), Some("GTC"));
        assert_eq!(find(&p, "timestamp"), Some("123"));
    }

    #[test]
    fn signed_query_string_is_encoded_like_the_request() {
        // The signature must cover the bytes reqwest sends, and a hostile
        // symbol must stay one parameter value.
        let order = Order {
            pair: "A&side=SELL/USD".into(),
            ..crate::client::tests::sample_order()
        };
        let params = BinanceClient::build_order_params(&order, 1).unwrap();
        let qs = crate::client::form_encode(&params);
        let sides = url::form_urlencoded::parse(qs.as_bytes())
            .filter(|(k, _)| k == "side")
            .count();
        assert_eq!(sides, 1, "{qs}");
        assert!(qs.contains("symbol=A%26SIDE%3DSELLUSDT"), "{qs}");
    }

    #[test]
    fn build_order_params_without_client_id_or_market_price() {
        let order = Order {
            order_type: OrderType::Market,
            price: None,
            ..crate::client::tests::sample_order()
        };
        let p = BinanceClient::build_order_params(&order, 1).unwrap();
        assert_eq!(find(&p, "newClientOrderId"), None);
        assert_eq!(find(&p, "price"), None);
        assert_eq!(find(&p, "type"), Some("MARKET"));
    }

    fn open_row(side: &str, ty: &str) -> BinanceOrder {
        open_row_with_status(side, ty, "NEW")
    }

    fn open_row_with_status(side: &str, ty: &str, status: &str) -> BinanceOrder {
        serde_json::from_value(serde_json::json!({
            "orderId": 7, "symbol": "BTCUSDT", "status": status, "side": side,
            "type": ty, "price": "50000", "origQty": "1", "executedQty": "0",
            "time": 1_700_000_000_000u64, "updateTime": 1_700_000_000_000u64
        }))
        .unwrap()
    }

    #[test]
    fn open_order_from_rejects_invalid_or_overflowing_timestamps() {
        let normal = BinanceClient::open_order_from(&open_row("BUY", "LIMIT")).unwrap();
        let expected = DateTime::from_timestamp_millis(1_700_000_000_000).unwrap();
        assert_eq!(normal.created_at, expected);
        assert_eq!(normal.updated_at, expected);

        for (time, update_time) in [
            (u64::MAX, 1_700_000_000_000),
            (1_700_000_000_000, u64::MAX),
            (i64::MAX as u64, 1_700_000_000_000),
            (1_700_000_000_000, i64::MAX as u64),
        ] {
            let bad: BinanceOrder = serde_json::from_value(serde_json::json!({
                "orderId": 9,
                "symbol": "BTCUSDT",
                "status": "NEW",
                "side": "BUY",
                "type": "LIMIT",
                "price": "50000",
                "origQty": "1",
                "executedQty": "0",
                "time": time,
                "updateTime": update_time
            }))
            .unwrap();
            assert!(
                BinanceClient::open_order_from(&bad).is_err(),
                "expected invalid timestamp ({time}, {update_time}) to be rejected, not replaced with Utc::now()"
            );
        }
    }

    #[test]
    fn invalid_timestamp_row_stays_cancellable_and_retains_valid_rows() {
        let body = format!(
            r#"[
                {{"orderId":1,"symbol":"BTCUSDT","status":"NEW","side":"BUY","type":"LIMIT",
                  "price":"1","origQty":"1","executedQty":"0","time":1700000000000,"updateTime":1700000000000}},
                {{"orderId":2,"symbol":"ETHUSDT","status":"NEW","side":"BUY","type":"LIMIT",
                  "price":"1","origQty":"1","executedQty":"0","time":{},"updateTime":1700000000000}},
                {{"orderId":3,"symbol":"SOLUSDT","status":"NEW","side":"BUY","type":"LIMIT",
                  "price":"1","origQty":"1","executedQty":"0","time":1700000000000,"updateTime":{}}}
            ]"#,
            u64::MAX,
            i64::MAX as u64
        );
        let rows = BinanceClient::parse_open_rows(&body).unwrap();
        let ids: Vec<_> = rows
            .iter()
            .map(|r| (r.id.as_str(), r.symbol.as_deref().unwrap()))
            .collect();
        assert_eq!(ids, [("1", "BTCUSDT"), ("2", "ETHUSDT"), ("3", "SOLUSDT")]);
        assert!(rows[0].parsed.is_ok());
        assert!(rows[1].parsed.is_err());
        assert!(rows[2].parsed.is_err());

        let parsed = crate::client::parsed_orders("binance", rows);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id.as_deref(), Some("1"));
    }

    #[test]
    fn open_order_from_rejects_unknown_side_or_type() {
        let ok = BinanceClient::open_order_from(&open_row("SELL", "MARKET")).unwrap();
        assert_eq!((ok.side, ok.order_type), (Side::Sell, OrderType::Market));
        assert!(BinanceClient::open_order_from(&open_row("SHORT", "LIMIT")).is_err());
        assert!(BinanceClient::open_order_from(&open_row("BUY", "ICEBERG")).is_err());
        let stop = BinanceClient::open_order_from(&open_row("BUY", "STOP_LOSS_LIMIT")).unwrap();
        assert_eq!(stop.order_type, OrderType::StopLossLimit);
        let maker = BinanceClient::open_order_from(&open_row("BUY", "LIMIT_MAKER")).unwrap();
        assert_eq!(maker.order_type, OrderType::Limit);
    }

    #[test]
    fn open_order_from_maps_status_and_rejects_unknown() {
        let part = BinanceClient::open_order_from(&open_row_with_status(
            "BUY",
            "LIMIT",
            "PARTIALLY_FILLED",
        ))
        .unwrap();
        assert_eq!(part.status, OrderStatus::PartiallyFilled);
        assert!(
            BinanceClient::open_order_from(&open_row_with_status("BUY", "LIMIT", "FILLED"))
                .is_err()
        );
    }

    #[test]
    fn resting_pending_statuses_are_modelled() {
        for (raw, want) in [
            ("PENDING_NEW", OrderStatus::Pending),
            ("PENDING_CANCEL", OrderStatus::Open),
        ] {
            let o =
                BinanceClient::open_order_from(&open_row_with_status("BUY", "LIMIT", raw)).unwrap();
            assert_eq!(o.status, want, "{raw}");
        }
    }

    #[test]
    fn one_unparseable_open_order_does_not_hide_the_others() {
        let body = r#"[
            {"orderId":1,"symbol":"BTCUSDT","status":"NEW","side":"BUY","type":"LIMIT",
             "price":"1","origQty":"1","executedQty":"0","time":1,"updateTime":1},
            {"orderId":2,"symbol":"ETHUSDT","status":"WEIRD","side":"BUY","type":"LIMIT",
             "price":"1","origQty":"1","executedQty":"0","time":1,"updateTime":1},
            {"orderId":3,"symbol":"SOLUSDT"}
        ]"#;
        let rows = BinanceClient::parse_open_rows(body).unwrap();
        let ids: Vec<_> = rows
            .iter()
            .map(|r| (r.id.as_str(), r.symbol.as_deref().unwrap()))
            .collect();
        assert_eq!(ids, [("1", "BTCUSDT"), ("2", "ETHUSDT"), ("3", "SOLUSDT")]);
        let parsed = crate::client::parsed_orders("binance", rows);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id.as_deref(), Some("1"));
    }

    /// A request queued behind the rate limiter must not have read the clock
    /// yet, or its signed timestamp goes stale while it waits.
    #[tokio::test]
    async fn queued_signed_requests_read_no_clock_until_released() {
        use std::time::Duration;
        let c = BinanceClient::new("k".into(), "s".into());
        for ep in ["/account", "/openOrders", "/order"] {
            c.rate_limiter.set_endpoint_limit(ep, 1).await;
            while c.rate_limiter.try_acquire(Some(ep), 1).await {}
        }
        let reads = || CLOCK_READS.with(|r| r.get());
        let before = reads();
        let wait = Duration::from_millis(50);
        assert!(tokio::time::timeout(wait, c.get_balance(None))
            .await
            .is_err());
        assert_eq!(reads(), before, "get_balance read the clock early");
        assert!(tokio::time::timeout(wait, c.fetch_open_rows(None))
            .await
            .is_err());
        assert_eq!(reads(), before, "open orders read the clock early");
        assert!(
            tokio::time::timeout(wait, c.cancel_symbol_order("BTCUSDT", "1"))
                .await
                .is_err()
        );
        assert_eq!(reads(), before, "cancel read the clock early");
        let order = crate::client::tests::sample_order();
        assert!(tokio::time::timeout(wait, c.place_order(&order))
            .await
            .is_err());
        assert_eq!(reads(), before, "place_order read the clock early");
    }
}

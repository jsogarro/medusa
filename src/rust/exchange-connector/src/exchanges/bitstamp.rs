//! Bitstamp exchange client implementation
//!
//! REST API documentation: https://www.bitstamp.net/api/

use crate::client::{
    http_client, open_rows, parsed_orders, ExchangeClient, ExchangeError, MAX_PRICE, MAX_QUANTITY,
    MIN_POSITIVE,
};
use crate::rate_limiter::RateLimiter;
use crate::types::{Balance, Order, OrderBook, OrderStatus, OrderType, PriceLevel, Side};
use async_trait::async_trait;
use chrono::{DateTime, Utc};
use hmac::{Hmac, Mac};
use reqwest::Client;
use serde::Deserialize;
use sha2::Sha256;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use tracing::{debug, trace};

type HmacSha256 = Hmac<Sha256>;

const BASE_URL: &str = "https://www.bitstamp.net/api/v2";

// Security: Atomic counter for nonce uniqueness
static NONCE_COUNTER: AtomicU64 = AtomicU64::new(0);

#[cfg(test)]
thread_local! {
    /// Nonces minted on this thread; tests assert on it because the global
    /// counter is shared with every concurrently running test.
    static MINTED: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
}

/// Bitstamp REST client
///
/// # Security
/// API credentials are held in memory as String. For production use,
/// consider using secure memory or credential managers.
#[derive(Clone)]
pub struct BitstampClient {
    client: Client,
    api_key: String,
    api_secret: String,
    customer_id: String,
    rate_limiter: Arc<RateLimiter>,
    /// Held from nonce minting until the response arrives.
    send_lock: Arc<tokio::sync::Mutex<()>>,
}

// Prevent debug output from leaking credentials
impl std::fmt::Debug for BitstampClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BitstampClient")
            .field("api_key", &"<redacted>")
            .field("api_secret", &"<redacted>")
            .field("customer_id", &"<redacted>")
            .field("rate_limiter", &self.rate_limiter)
            .finish()
    }
}

/// Order endpoint path and its unauthenticated form fields.
type OrderEndpoint = (String, Vec<(&'static str, String)>);

impl BitstampClient {
    /// Create a new Bitstamp client
    ///
    /// # Arguments
    /// * `api_key` - Bitstamp API key
    /// * `api_secret` - Bitstamp API secret
    /// * `customer_id` - Bitstamp customer ID
    ///
    /// # Rate Limits
    /// Bitstamp rate limits: 8000 requests per 10 minutes = ~13 req/sec
    pub fn new(api_key: String, api_secret: String, customer_id: String) -> Self {
        Self {
            client: http_client(),
            api_key,
            api_secret,
            customer_id,
            rate_limiter: Arc::new(RateLimiter::new(13, Some(8000 / 10))), // 13/sec, 800/min
            send_lock: Arc::default(),
        }
    }

    /// Generate HMAC signature for authenticated requests
    ///
    /// HMAC operations are inherently constant-time safe.
    fn generate_signature(&self, nonce: u64, message: &str) -> String {
        let signature_input = format!("{}{}{}", nonce, self.customer_id, self.api_key);
        let mut mac = HmacSha256::new_from_slice(self.api_secret.as_bytes())
            .expect("HMAC can take key of any size");
        mac.update(signature_input.as_bytes());
        mac.update(message.as_bytes());
        hex::encode(mac.finalize().into_bytes()).to_uppercase()
    }

    /// Build the order endpoint and its (unauthenticated) form fields.
    fn build_order_request(order: &Order) -> Result<OrderEndpoint, ExchangeError> {
        let pair = Self::normalize_pair(&order.pair);
        let endpoint = match (order.side, order.order_type) {
            (Side::Buy, OrderType::Limit) => format!("/buy/{pair}/"),
            (Side::Sell, OrderType::Limit) => format!("/sell/{pair}/"),
            (Side::Buy, OrderType::Market) => format!("/buy/market/{pair}/"),
            (Side::Sell, OrderType::Market) => format!("/sell/market/{pair}/"),
            _ => {
                return Err(ExchangeError::InvalidRequest(format!(
                    "Unsupported order type: {:?}",
                    order.order_type
                )))
            }
        };

        let mut fields = vec![("amount", order.quantity.to_string())];
        if order.order_type == OrderType::Limit {
            let price = order.price.ok_or_else(|| {
                ExchangeError::InvalidRequest("Limit order requires price".into())
            })?;
            fields.push(("price", price.to_string()));
        }
        if let Some(id) = &order.client_order_id {
            fields.push(("client_order_id", id.clone()));
        }
        Ok((endpoint, fields))
    }

    /// Convert one `open_orders` row. Bitstamp encodes side as "0" (buy) or
    /// "1" (sell); anything else is an error, not a sell.
    fn open_order_from(
        o: BitstampOrderResponse,
        pair: Option<&str>,
    ) -> Result<Order, ExchangeError> {
        let side = match o.side.as_str() {
            "0" => Side::Buy,
            "1" => Side::Sell,
            other => {
                return Err(ExchangeError::Other(format!(
                    "Unrecognized Bitstamp order side '{other}'"
                )))
            }
        };
        let price: f64 = o.price.parse().unwrap_or(0.0);
        let quantity: f64 = o.amount.parse().unwrap_or(0.0);
        let created_at = o
            .datetime
            .as_ref()
            .and_then(|dt| DateTime::parse_from_rfc3339(dt).ok())
            .map_or_else(Utc::now, |dt| dt.with_timezone(&Utc));

        Ok(Order {
            id: Some(o.id),
            pair: pair.map(String::from).unwrap_or_default(),
            exchange: "bitstamp".to_string(),
            side,
            price: Some(price),
            quantity,
            order_type: OrderType::Limit,
            status: OrderStatus::Open,
            client_order_id: None,
            filled_quantity: 0.0,
            average_price: None,
            created_at,
            updated_at: created_at,
        })
    }

    /// Parse an `open_orders` body into rows; ids are read without a full
    /// parse so one bad order does not hide the rest.
    fn parse_open_rows(
        body: &str,
        pair: Option<&str>,
    ) -> Result<Vec<crate::client::OpenRow>, ExchangeError> {
        let values: Vec<serde_json::Value> = serde_json::from_str(body)?;
        Ok(open_rows(values, "id", "currency_pair", |v| {
            Self::open_order_from(serde_json::from_value(v)?, pair)
        }))
    }

    /// Send one signed private request and return the response body.
    async fn post_signed(
        &self,
        endpoint: &str,
        url: &str,
        extra: Vec<(&'static str, String)>,
    ) -> Result<String, ExchangeError> {
        self.signed_post(endpoint, extra, |form| async move {
            let response = self.client.post(url).form(&form).send().await?;
            let status = response.status();
            let body = response.text().await?;
            if status.is_success() {
                Ok(body)
            } else {
                Err(Self::parse_error(status.as_u16(), &body))
            }
        })
        .await
    }

    /// Wait for the limiter, then mint the nonce, sign and send as one
    /// uninterrupted step, so nonces reach Bitstamp in the order they were issued.
    ///
    /// ponytail: one lock per client holds the nonce across the whole round
    /// trip, so a client's private calls run one at a time (throughput is
    /// 1 / request latency); the nonce counter is process-wide, so two
    /// clients on the same API key are not ordered against each other.
    async fn signed_post<Fut>(
        &self,
        endpoint: &str,
        extra: Vec<(&'static str, String)>,
        send: impl FnOnce(Vec<(&'static str, String)>) -> Fut,
    ) -> Result<String, ExchangeError>
    where
        Fut: std::future::Future<Output = Result<String, ExchangeError>>,
    {
        self.rate_limiter.acquire(Some(endpoint), 1).await;
        let _turn = self.send_lock.lock().await;
        let nonce = Self::get_nonce();
        let mut form = vec![
            ("key", self.api_key.clone()),
            ("signature", self.generate_signature(nonce, "")),
            ("nonce", nonce.to_string()),
        ];
        form.extend(extra);
        send(form).await
    }

    /// Get current nonce with microsecond precision and uniqueness guarantee
    ///
    /// # Security
    /// Uses microsecond timestamps with atomic counter to prevent nonce collisions
    /// even under high-frequency trading conditions. Guarantees strictly increasing
    /// nonces even if called multiple times within the same microsecond.
    fn get_nonce() -> u64 {
        #[cfg(test)]
        MINTED.with(|c| c.set(c.get() + 1));
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_micros() as u64;

        // Ensure strictly increasing nonces using compare-exchange
        loop {
            let prev = NONCE_COUNTER.load(Ordering::Acquire);
            let next = now.max(prev + 1);
            if NONCE_COUNTER
                .compare_exchange(prev, next, Ordering::Release, Ordering::Acquire)
                .is_ok()
            {
                return next;
            }
        }
    }

    /// Normalize pair format (e.g., "BTC/USD" -> "btcusd")
    fn normalize_pair(pair: &str) -> String {
        pair.replace('/', "").to_lowercase()
    }

    /// Parse Bitstamp error response
    ///
    /// # Security
    /// Error messages are returned as-is from the API. In production,
    /// sanitize error messages before logging to prevent credential leaks.
    fn parse_error(status: u16, body: &str) -> ExchangeError {
        #[derive(Deserialize)]
        struct ErrorResponse {
            #[serde(default)]
            error: Option<String>,
            #[serde(default)]
            reason: Option<serde_json::Value>,
        }

        if let Ok(err_resp) = serde_json::from_str::<ErrorResponse>(body) {
            let message = err_resp
                .error
                .or_else(|| {
                    err_resp
                        .reason
                        .as_ref()
                        .and_then(|r| r.as_str().map(String::from))
                })
                .unwrap_or_else(|| body.to_string());

            return match status {
                429 => ExchangeError::RateLimit(message),
                401 | 403 => ExchangeError::Authentication(message),
                400 if message.contains("insufficient") => {
                    ExchangeError::InsufficientBalance(message)
                }
                404 => ExchangeError::OrderNotFound(message),
                _ => ExchangeError::Other(format!("Bitstamp error {}: {}", status, message)),
            };
        }

        ExchangeError::Other(format!("Bitstamp error {}: {}", status, body))
    }
}

// Bitstamp API response types
#[derive(Debug, Deserialize)]
struct BitstampOrderBook {
    timestamp: String,
    bids: Vec<Vec<String>>, // [price, amount]
    asks: Vec<Vec<String>>,
}

#[derive(Debug, Deserialize)]
struct BitstampBalance {
    #[serde(flatten)]
    balances: std::collections::HashMap<String, String>,
}

#[derive(Debug, Deserialize)]
struct BitstampOrderResponse {
    id: String,
    #[serde(default)]
    datetime: Option<String>,
    #[serde(rename = "type")]
    side: String, // "0" = buy, "1" = sell
    price: String,
    amount: String,
}

#[async_trait]
impl ExchangeClient for BitstampClient {
    async fn get_orderbook(&self, pair: &str) -> Result<OrderBook, ExchangeError> {
        let normalized_pair = Self::normalize_pair(pair);
        let url = format!("{}/order_book/{}/", BASE_URL, normalized_pair);

        trace!("Fetching Bitstamp orderbook for {}", pair);
        self.rate_limiter.acquire(Some("/order_book"), 1).await;

        let response = self.client.get(&url).send().await?;
        let status = response.status();

        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        let body = response.text().await?;
        let data: BitstampOrderBook = serde_json::from_str(&body)?;

        // Parse timestamp
        let timestamp = data
            .timestamp
            .parse::<i64>()
            .map(|ts| DateTime::from_timestamp(ts, 0).unwrap_or_else(Utc::now))
            .unwrap_or_else(|_| Utc::now());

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

            // Security: Validate numeric bounds to prevent overflow/manipulation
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
            exchange: "bitstamp".to_string(),
            bids: bids?,
            asks: asks?,
            timestamp,
            sequence: None, // REST API doesn't provide sequence numbers
        })
    }

    async fn get_balance(&self, asset: Option<&str>) -> Result<Vec<Balance>, ExchangeError> {
        let url = format!("{}/balance/", BASE_URL);
        trace!("Fetching Bitstamp balance");
        let body = self.post_signed("/balance", &url, vec![]).await?;
        let data: BitstampBalance = serde_json::from_str(&body)?;

        // Parse balance data (Bitstamp returns fields like "btc_balance", "btc_available", "btc_reserved")
        let mut balances = Vec::new();
        let mut assets = std::collections::HashSet::new();

        for (key, _value) in data.balances.iter() {
            if let Some(asset_suffix) = key.strip_suffix("_balance") {
                assets.insert(asset_suffix.to_uppercase());
            }
        }

        for asset_name in assets {
            let asset_lower = asset_name.to_lowercase();
            let total = data
                .balances
                .get(&format!("{}_balance", asset_lower))
                .and_then(|v| v.parse::<f64>().ok())
                .unwrap_or(0.0);
            let available = data
                .balances
                .get(&format!("{}_available", asset_lower))
                .and_then(|v| v.parse::<f64>().ok())
                .unwrap_or(0.0);
            let locked = data
                .balances
                .get(&format!("{}_reserved", asset_lower))
                .and_then(|v| v.parse::<f64>().ok())
                .unwrap_or(0.0);

            if let Some(filter_asset) = asset {
                if asset_name != filter_asset.to_uppercase() {
                    continue;
                }
            }

            balances.push(Balance {
                asset: asset_name,
                exchange: "bitstamp".to_string(),
                total,
                available,
                locked,
            });
        }

        Ok(balances)
    }

    async fn get_open_orders(&self, pair: Option<&str>) -> Result<Vec<Order>, ExchangeError> {
        let url = if let Some(p) = pair {
            format!("{}/open_orders/{}/", BASE_URL, Self::normalize_pair(p))
        } else {
            format!("{}/open_orders/all/", BASE_URL)
        };

        trace!("Fetching Bitstamp open orders");
        let body = self.post_signed("/open_orders", &url, vec![]).await?;
        Ok(parsed_orders(
            "bitstamp",
            Self::parse_open_rows(&body, pair)?,
        ))
    }

    async fn get_order(&self, order_id: &str) -> Result<Order, ExchangeError> {
        // Bitstamp doesn't have a direct "get order by ID" endpoint
        // We need to fetch all open orders and filter
        let orders = self.get_open_orders(None).await?;
        orders
            .into_iter()
            .find(|o| o.id.as_ref() == Some(&order_id.to_string()))
            .ok_or_else(|| ExchangeError::OrderNotFound(order_id.to_string()))
    }

    async fn place_order(&self, order: &Order) -> Result<String, ExchangeError> {
        crate::client::validate_order(order)?;
        let (endpoint, order_fields) = Self::build_order_request(order)?;
        let url = format!("{}{}", BASE_URL, endpoint);

        debug!(
            "Placing Bitstamp order: {:?} {} {} @ {:?}",
            order.side, order.quantity, order.pair, order.price
        );
        let body = self.post_signed(&endpoint, &url, order_fields).await?;
        let data: BitstampOrderResponse = serde_json::from_str(&body)?;

        Ok(data.id)
    }

    async fn cancel_order(&self, order_id: &str) -> Result<(), ExchangeError> {
        let url = format!("{}/cancel_order/", BASE_URL);
        debug!("Cancelling Bitstamp order: {}", order_id);
        self.post_signed("/cancel_order", &url, vec![("id", order_id.to_string())])
            .await?;
        Ok(())
    }

    async fn cancel_all_orders(&self, pair: Option<&str>) -> Result<u32, ExchangeError> {
        let url = if let Some(p) = pair {
            format!(
                "{}/cancel_all_orders/{}/",
                BASE_URL,
                Self::normalize_pair(p)
            )
        } else {
            format!("{}/cancel_all_orders/", BASE_URL)
        };

        debug!("Cancelling all Bitstamp orders for {:?}", pair);
        let body = self.post_signed("/cancel_all_orders", &url, vec![]).await?;

        if let Ok(resp) = serde_json::from_str::<serde_json::Value>(&body) {
            if let Some(canceled) = resp.get("canceled").and_then(|v| v.as_array()) {
                return Ok(canceled.len() as u32);
            }
        }

        // If no count available, return 0 (success but unknown count)
        Ok(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_normalize_pair() {
        assert_eq!(BitstampClient::normalize_pair("BTC/USD"), "btcusd");
        assert_eq!(BitstampClient::normalize_pair("ETH/EUR"), "etheur");
        assert_eq!(BitstampClient::normalize_pair("btcusd"), "btcusd");
    }

    #[test]
    fn test_parse_error() {
        let err = BitstampClient::parse_error(429, r#"{"error": "Rate limit exceeded"}"#);
        assert!(matches!(err, ExchangeError::RateLimit(_)));

        let err = BitstampClient::parse_error(401, r#"{"error": "Invalid API key"}"#);
        assert!(matches!(err, ExchangeError::Authentication(_)));

        let err = BitstampClient::parse_error(400, r#"{"error": "insufficient funds"}"#);
        assert!(matches!(err, ExchangeError::InsufficientBalance(_)));
    }

    // Note: Real API tests require credentials and should be run manually or in CI with test credentials

    #[test]
    fn client_uses_the_timeout_bounded_http_client() {
        let client = BitstampClient::new("k".into(), "s".into(), "c".into());
        crate::client::tests::assert_bounded_http_client(&client.client);
    }

    #[tokio::test]
    async fn place_order_rejects_invalid_orders_bitstamp() {
        let client = BitstampClient::new("k".into(), "s".into(), "c".into());
        crate::client::tests::assert_place_order_rejects_bad_orders(&client).await;
    }

    fn find<'a>(p: &'a [(&'static str, String)], k: &str) -> Option<&'a str> {
        p.iter().find(|(n, _)| *n == k).map(|(_, v)| v.as_str())
    }

    #[test]
    fn build_order_request_carries_client_order_id() {
        let order = Order {
            client_order_id: Some("my-id-1".into()),
            ..crate::client::tests::sample_order()
        };
        let (endpoint, f) = BitstampClient::build_order_request(&order).unwrap();
        assert_eq!(endpoint, "/buy/btcusd/");
        assert_eq!(find(&f, "client_order_id"), Some("my-id-1"));
        assert_eq!(find(&f, "amount"), Some("1"));
        assert_eq!(find(&f, "price"), Some("50000"));
    }

    #[test]
    fn build_order_request_market_has_no_price_or_client_id() {
        let order = Order {
            order_type: OrderType::Market,
            side: Side::Sell,
            ..crate::client::tests::sample_order()
        };
        let (endpoint, f) = BitstampClient::build_order_request(&order).unwrap();
        assert_eq!(endpoint, "/sell/market/btcusd/");
        assert_eq!(find(&f, "price"), None);
        assert_eq!(find(&f, "client_order_id"), None);
    }

    fn open_row(side: &str) -> BitstampOrderResponse {
        serde_json::from_value(serde_json::json!({
            "id": "1", "type": side, "price": "50000", "amount": "1"
        }))
        .unwrap()
    }

    #[test]
    fn one_unparseable_open_order_does_not_hide_the_others() {
        let body = r#"[
            {"id":"1","type":"0","price":"5","amount":"1"},
            {"id":"2","type":"9","price":"5","amount":"1"}
        ]"#;
        let rows = BitstampClient::parse_open_rows(body, None).unwrap();
        assert_eq!(rows.len(), 2);
        let parsed = crate::client::parsed_orders("bitstamp", rows);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id.as_deref(), Some("1"));
    }

    #[test]
    fn build_order_request_formats_all_side_and_type_endpoints() {
        for (side, order_type, want) in [
            (Side::Buy, OrderType::Limit, "/buy/btcusd/"),
            (Side::Sell, OrderType::Limit, "/sell/btcusd/"),
            (Side::Buy, OrderType::Market, "/buy/market/btcusd/"),
            (Side::Sell, OrderType::Market, "/sell/market/btcusd/"),
        ] {
            let order = Order {
                side,
                order_type,
                ..crate::client::tests::sample_order()
            };
            let (endpoint, _) = BitstampClient::build_order_request(&order).unwrap();
            assert_eq!(endpoint, want);
        }
    }

    #[test]
    fn open_order_from_parses_rfc3339_datetime_and_falls_back_on_invalid() {
        let valid: BitstampOrderResponse = serde_json::from_value(serde_json::json!({
            "id": "10",
            "type": "0",
            "price": "50000",
            "amount": "1",
            "datetime": "2026-02-03T04:05:06+00:00"
        }))
        .unwrap();
        let parsed = BitstampClient::open_order_from(valid, Some("BTC/USD")).unwrap();
        assert_eq!(
            parsed.created_at,
            DateTime::parse_from_rfc3339("2026-02-03T04:05:06Z")
                .unwrap()
                .with_timezone(&Utc)
        );
        assert_eq!(parsed.updated_at, parsed.created_at);

        let invalid: BitstampOrderResponse = serde_json::from_value(serde_json::json!({
            "id": "11",
            "type": "1",
            "price": "50000",
            "amount": "1",
            "datetime": "not-a-timestamp"
        }))
        .unwrap();
        let before = Utc::now();
        let fallback = BitstampClient::open_order_from(invalid, None).unwrap();
        let after = Utc::now();
        assert!(fallback.created_at >= before && fallback.created_at <= after);
    }

    #[test]
    fn open_order_from_rejects_unknown_side() {
        let buy = BitstampClient::open_order_from(open_row("0"), None).unwrap();
        let sell = BitstampClient::open_order_from(open_row("1"), None).unwrap();
        assert_eq!((buy.side, sell.side), (Side::Buy, Side::Sell));
        assert!(BitstampClient::open_order_from(open_row("2"), None).is_err());
        assert!(BitstampClient::open_order_from(open_row(""), None).is_err());
    }

    fn minted() -> u64 {
        MINTED.with(|c| c.get())
    }

    /// A request queued behind the rate limiter must not have taken (and
    /// signed) its nonce yet, or it would reach the venue out of order.
    #[tokio::test]
    async fn queued_signed_requests_take_no_nonce_until_released() {
        use std::time::Duration;
        let c = BitstampClient::new("k".into(), "s".into(), "c".into());
        for ep in [
            "/balance",
            "/open_orders",
            "/cancel_order",
            "/cancel_all_orders",
            "/buy/btcusd/",
        ] {
            c.rate_limiter.set_endpoint_limit(ep, 1).await;
            while c.rate_limiter.try_acquire(Some(ep), 1).await {}
        }
        let before = minted();
        let wait = Duration::from_millis(50);
        assert!(tokio::time::timeout(wait, c.get_balance(None))
            .await
            .is_err());
        assert!(tokio::time::timeout(wait, c.get_open_orders(None))
            .await
            .is_err());
        assert!(tokio::time::timeout(wait, c.cancel_order("1"))
            .await
            .is_err());
        assert!(tokio::time::timeout(wait, c.cancel_all_orders(None))
            .await
            .is_err());
        assert!(
            tokio::time::timeout(wait, c.place_order(&crate::client::tests::sample_order()))
                .await
                .is_err()
        );
        assert_eq!(minted(), before);
    }

    /// Two tasks must not mint nonces while another is still sending, or the
    /// later nonce can overtake the earlier one on the wire.
    #[tokio::test]
    async fn nonce_mint_and_send_are_serialised_per_client() {
        use std::sync::Mutex as StdMutex;
        let c = BitstampClient::new("k".into(), "s".into(), "c".into());
        let gate = Arc::new(tokio::sync::Notify::new());
        let sent = Arc::new(StdMutex::new(Vec::<u64>::new()));
        let before = minted();

        let call = |gate: Option<Arc<tokio::sync::Notify>>| {
            let c = c.clone();
            let sent = sent.clone();
            async move {
                c.signed_post("/balance", vec![], |form| async move {
                    let n: u64 = find(&form, "nonce").unwrap().parse().unwrap();
                    sent.lock().unwrap().push(n);
                    if let Some(g) = gate {
                        g.notified().await;
                    }
                    Ok(String::new())
                })
                .await
                .unwrap();
            }
        };

        let first = call(Some(gate.clone()));
        let second = call(None);
        let driver = async {
            for _ in 0..20 {
                tokio::task::yield_now().await;
            }
            assert_eq!(
                minted() - before,
                1,
                "second call minted while first was sending"
            );
            gate.notify_one();
        };
        tokio::join!(first, second, driver);

        let sent = sent.lock().unwrap();
        assert_eq!(sent.len(), 2);
        assert!(
            sent[0] < sent[1],
            "nonces reached the wire out of order: {sent:?}"
        );
    }
}

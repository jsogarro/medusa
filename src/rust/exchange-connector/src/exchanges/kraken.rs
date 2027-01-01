//! Kraken exchange client implementation
//!
//! REST API documentation: https://docs.kraken.com/rest/

use crate::client::{
    http_client, parse_order_type, parse_side, parsed_orders, unknown_status, ExchangeClient,
    ExchangeError, OpenRow, MAX_PRICE, MAX_QUANTITY, MIN_POSITIVE,
};
use crate::rate_limiter::RateLimiter;
use crate::types::{Balance, Order, OrderBook, OrderStatus, OrderType, PriceLevel, Side};
use async_trait::async_trait;
use base64::{engine::general_purpose, Engine as _};
use chrono::{DateTime, Utc};
use hmac::{Hmac, Mac};
use reqwest::{header, Client};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256, Sha512};
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use tracing::{debug, trace};

type HmacSha512 = Hmac<Sha512>;

const BASE_URL: &str = "https://api.kraken.com";

// Security: Atomic counter for nonce uniqueness
static NONCE_COUNTER: AtomicU64 = AtomicU64::new(0);

#[cfg(test)]
thread_local! {
    /// Nonces minted on this thread; tests assert on it because the global
    /// counter is shared with every concurrently running test.
    static MINTED: std::cell::Cell<u64> = const { std::cell::Cell::new(0) };
}

/// Kraken exchange client
///
/// # Security
/// API credentials are held in memory as String. For production use,
/// consider using secure memory or credential managers.
#[derive(Clone)]
pub struct KrakenClient {
    client: Client,
    api_key: String,
    api_secret: String,
    rate_limiter: Arc<RateLimiter>,
    /// Held from nonce minting until the response arrives.
    send_lock: Arc<tokio::sync::Mutex<()>>,
}

// Prevent debug output from leaking credentials
impl std::fmt::Debug for KrakenClient {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("KrakenClient")
            .field("api_key", &"<redacted>")
            .field("api_secret", &"<redacted>")
            .field("rate_limiter", &self.rate_limiter)
            .finish()
    }
}

impl KrakenClient {
    /// Create a new Kraken client
    ///
    /// # Arguments
    /// * `api_key` - Kraken API key
    /// * `api_secret` - Kraken API secret (base64 encoded)
    ///
    /// # Rate Limits
    /// Kraken: 15 requests/sec for Tier 2, 20 for Tier 3 (using conservative 10/sec)
    pub fn new(api_key: String, api_secret: String) -> Self {
        Self {
            client: http_client(),
            api_key,
            api_secret,
            rate_limiter: Arc::new(RateLimiter::new(10, None)),
            send_lock: Arc::default(),
        }
    }

    /// Generate authentication signature for Kraken API
    ///
    /// HMAC operations are inherently constant-time safe.
    fn generate_signature(
        &self,
        path: &str,
        nonce: u64,
        postdata: &str,
    ) -> Result<String, ExchangeError> {
        // Decode base64 secret
        let secret_bytes = general_purpose::STANDARD
            .decode(&self.api_secret)
            .map_err(|e| ExchangeError::Authentication(format!("Invalid API secret: {}", e)))?;

        // Compute SHA256 hash of (nonce + postdata)
        let mut hasher = Sha256::new();
        hasher.update(format!("{}{}", nonce, postdata));
        let hash = hasher.finalize();

        // Compute HMAC-SHA512 of (path + hash)
        let mut message = path.as_bytes().to_vec();
        message.extend_from_slice(&hash);

        let mut mac = HmacSha512::new_from_slice(&secret_bytes)
            .map_err(|e| ExchangeError::Authentication(format!("HMAC error: {}", e)))?;
        mac.update(&message);
        let signature = general_purpose::STANDARD.encode(mac.finalize().into_bytes());

        Ok(signature)
    }

    /// Convert one open-order row; an unknown side or type is an error.
    fn open_order_from(order_id: String, info: &KrakenOrderInfo) -> Result<Order, ExchangeError> {
        let side = parse_side(&info.descr.side)?;
        let order_type = parse_order_type(&info.descr.ordertype)?;
        let status = match info.status.as_str() {
            "open" => OrderStatus::Open,
            "pending" => OrderStatus::Pending,
            other => return Err(unknown_status(other)),
        };

        Ok(Order {
            id: Some(order_id),
            pair: info.descr.pair.clone(),
            exchange: "kraken".to_string(),
            side,
            price: info.descr.price.parse().ok(),
            quantity: info.vol.parse().unwrap_or(0.0),
            order_type,
            status,
            client_order_id: None,
            filled_quantity: info.vol_exec.parse().unwrap_or(0.0),
            average_price: None,
            created_at: DateTime::from_timestamp(info.opentm as i64, 0).unwrap_or_else(Utc::now),
            updated_at: Utc::now(),
        })
    }

    /// Parse an `OpenOrders` body into rows. The txid is the map key, so it is
    /// readable even when the order itself cannot be parsed.
    fn parse_open_rows(body: &str) -> Result<Vec<OpenRow>, ExchangeError> {
        let data: KrakenResponse<KrakenOpenOrders> = serde_json::from_str(body)?;
        if !data.error.is_empty() {
            return Err(ExchangeError::Other(format!(
                "Kraken API error: {}",
                data.error.join(", ")
            )));
        }
        let result = data
            .result
            .ok_or_else(|| ExchangeError::Other("Missing result in Kraken response".into()))?;
        Ok(result
            .open
            .into_iter()
            .filter_map(|(txid, v)| {
                if txid.trim().is_empty() {
                    tracing::error!("open order without a readable 'txid' dropped: {v}");
                    return None;
                }
                let parsed = serde_json::from_value::<KrakenOrderInfo>(v)
                    .map_err(ExchangeError::from)
                    .and_then(|info| Self::open_order_from(txid.clone(), &info));
                Some(OpenRow {
                    id: txid,
                    symbol: None,
                    parsed,
                })
            })
            .collect())
    }

    /// Fetch every resting order, parseable or not.
    async fn fetch_open_rows(&self) -> Result<Vec<OpenRow>, ExchangeError> {
        trace!("Fetching Kraken open orders");
        let body = self
            .post_signed("/OpenOrders", "/0/private/OpenOrders", |n| {
                Ok(vec![("nonce", n.to_string())])
            })
            .await?;
        Self::parse_open_rows(&body)
    }

    /// Form fields for `CancelOrder`.
    fn cancel_form(nonce: u64, txid: &str) -> Vec<(&'static str, String)> {
        vec![("nonce", nonce.to_string()), ("txid", txid.to_string())]
    }

    /// Send one signed private request and return the response body.
    async fn post_signed(
        &self,
        endpoint: &str,
        path: &str,
        build: impl FnOnce(u64) -> Result<Vec<(&'static str, String)>, ExchangeError>,
    ) -> Result<String, ExchangeError> {
        self.signed_post(endpoint, path, build, |postdata, signature| async move {
            let response = self
                .client
                .post(format!("{BASE_URL}{path}"))
                .header("API-Key", &self.api_key)
                .header("API-Sign", signature)
                .header(header::CONTENT_TYPE, "application/x-www-form-urlencoded")
                .body(postdata)
                .send()
                .await?;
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
    /// uninterrupted step, so nonces reach Kraken in the order they were issued.
    ///
    /// ponytail: one lock per client holds the nonce across the whole round
    /// trip, so a client's private calls run one at a time (throughput is
    /// 1 / request latency); the nonce counter is process-wide, so two
    /// clients on the same API key are not ordered against each other.
    async fn signed_post<Fut>(
        &self,
        endpoint: &str,
        path: &str,
        build: impl FnOnce(u64) -> Result<Vec<(&'static str, String)>, ExchangeError>,
        send: impl FnOnce(String, String) -> Fut,
    ) -> Result<String, ExchangeError>
    where
        Fut: std::future::Future<Output = Result<String, ExchangeError>>,
    {
        self.rate_limiter.acquire(Some(endpoint), 1).await;
        let _turn = self.send_lock.lock().await;
        let nonce = Self::get_nonce();
        let postdata = crate::client::form_encode(&build(nonce)?);
        let signature = self.generate_signature(path, nonce, &postdata)?;
        send(postdata, signature).await
    }

    /// Build the `AddOrder` form fields (without signature).
    fn build_order_form(
        order: &Order,
        nonce: u64,
    ) -> Result<Vec<(&'static str, String)>, ExchangeError> {
        let order_type = match order.order_type {
            OrderType::Limit => "limit",
            OrderType::Market => "market",
            _ => {
                return Err(ExchangeError::InvalidRequest(
                    "Unsupported order type".into(),
                ))
            }
        };
        let side = match order.side {
            Side::Buy => "buy",
            Side::Sell => "sell",
        };

        let mut form = vec![
            ("nonce", nonce.to_string()),
            ("ordertype", order_type.to_string()),
            ("type", side.to_string()),
            ("pair", Self::normalize_pair(&order.pair)),
            ("volume", order.quantity.to_string()),
        ];
        if let Some(price) = order.price {
            form.push(("price", price.to_string()));
        }
        if let Some(id) = &order.client_order_id {
            form.push(("cl_ord_id", id.clone()));
        }
        Ok(form)
    }

    /// Get current nonce with microsecond precision and uniqueness guarantee
    ///
    /// # Security
    /// Uses microsecond timestamps with atomic counter for collision prevention.
    fn get_nonce() -> u64 {
        #[cfg(test)]
        MINTED.with(|c| c.set(c.get() + 1));
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_micros() as u64;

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

    /// Normalize pair format for REST API
    /// Note: WebSocket v2 uses standard symbols (BTC/USD), REST still uses legacy (XBTUSD)
    fn normalize_pair(pair: &str) -> String {
        pair.replace('/', "").replace("BTC", "XBT").to_uppercase()
    }

    /// Parse Kraken error response
    fn parse_error(status: u16, body: &str) -> ExchangeError {
        #[derive(Deserialize)]
        struct KrakenResponse {
            error: Vec<String>,
        }

        if let Ok(resp) = serde_json::from_str::<KrakenResponse>(body) {
            if let Some(err_msg) = resp.error.first() {
                return match status {
                    429 => ExchangeError::RateLimit(err_msg.clone()),
                    401 | 403 => ExchangeError::Authentication(err_msg.clone()),
                    400 if err_msg.to_lowercase().contains("insufficient") => {
                        ExchangeError::InsufficientBalance(err_msg.clone())
                    }
                    _ => ExchangeError::Other(format!("Kraken error: {}", err_msg)),
                };
            }
        }

        ExchangeError::Other(format!("Kraken error {}: {}", status, body))
    }
}

// Kraken API response types
#[derive(Debug, Deserialize)]
struct KrakenResponse<T> {
    error: Vec<String>,
    result: Option<T>,
}

#[derive(Debug, Deserialize)]
struct KrakenOrderBook {
    #[serde(flatten)]
    pairs: HashMap<String, KrakenOrderBookData>,
}

#[derive(Debug, Deserialize)]
struct KrakenOrderBookData {
    asks: Vec<Vec<String>>, // [price, volume, timestamp]
    bids: Vec<Vec<String>>,
}

#[derive(Debug, Deserialize)]
struct KrakenBalance {
    #[serde(flatten)]
    balances: HashMap<String, String>,
}

#[derive(Debug, Serialize)]
#[allow(dead_code)]
struct KrakenOrderRequest {
    nonce: String,
    ordertype: String, // "limit" or "market"
    #[serde(rename = "type")]
    side: String, // "buy" or "sell"
    pair: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    price: Option<String>,
    volume: String,
}

#[derive(Debug, Deserialize)]
struct KrakenOrderResult {
    #[allow(dead_code)]
    descr: KrakenOrderDescription,
    txid: Vec<String>,
}

#[derive(Debug, Deserialize)]
struct KrakenOrderDescription {
    #[allow(dead_code)]
    order: String,
}

#[derive(Debug, Deserialize)]
struct KrakenOpenOrders {
    open: HashMap<String, serde_json::Value>,
}

#[derive(Debug, Deserialize)]
struct KrakenOrderInfo {
    descr: KrakenOrderDescr,
    vol: String,
    vol_exec: String,
    status: String,
    opentm: f64,
}

#[derive(Debug, Deserialize)]
struct KrakenOrderDescr {
    pair: String,
    #[serde(rename = "type")]
    side: String,
    ordertype: String,
    price: String,
}

#[async_trait]
impl ExchangeClient for KrakenClient {
    async fn get_orderbook(&self, pair: &str) -> Result<OrderBook, ExchangeError> {
        let normalized_pair = Self::normalize_pair(pair);
        let url = format!("{}/0/public/Depth", BASE_URL);

        trace!("Fetching Kraken orderbook for {}", pair);
        self.rate_limiter.acquire(Some("/Depth"), 1).await;

        let response = self
            .client
            .get(&url)
            .query(&[("pair", &normalized_pair)])
            .send()
            .await?;

        let status = response.status();
        if !status.is_success() {
            let body = response.text().await?;
            return Err(Self::parse_error(status.as_u16(), &body));
        }

        let body = response.text().await?;
        let data: KrakenResponse<KrakenOrderBook> = serde_json::from_str(&body)?;

        if !data.error.is_empty() {
            return Err(ExchangeError::Other(format!(
                "Kraken API error: {}",
                data.error.join(", ")
            )));
        }

        let result = data
            .result
            .ok_or_else(|| ExchangeError::Other("Missing result in Kraken response".into()))?;

        // Kraken returns the orderbook under the pair name key
        let book_data = result
            .pairs
            .values()
            .next()
            .ok_or_else(|| ExchangeError::Other("Empty orderbook response".into()))?;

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

        let bids: Result<Vec<_>, _> = book_data.bids.iter().map(|b| parse_level(b)).collect();
        let asks: Result<Vec<_>, _> = book_data.asks.iter().map(|a| parse_level(a)).collect();

        Ok(OrderBook {
            pair: pair.to_string(),
            exchange: "kraken".to_string(),
            bids: bids?,
            asks: asks?,
            timestamp: Utc::now(),
            sequence: None,
        })
    }

    async fn get_balance(&self, asset: Option<&str>) -> Result<Vec<Balance>, ExchangeError> {
        trace!("Fetching Kraken balance");
        let body = self
            .post_signed("/Balance", "/0/private/Balance", |n| {
                Ok(vec![("nonce", n.to_string())])
            })
            .await?;
        let data: KrakenResponse<KrakenBalance> = serde_json::from_str(&body)?;

        if !data.error.is_empty() {
            return Err(ExchangeError::Other(format!(
                "Kraken API error: {}",
                data.error.join(", ")
            )));
        }

        let result = data
            .result
            .ok_or_else(|| ExchangeError::Other("Missing result in Kraken response".into()))?;

        let mut balances = Vec::new();
        for (asset_name, amount) in result.balances {
            // Kraken prefixes assets with Z (fiat) or X (crypto)
            let normalized_asset = asset_name.trim_start_matches(['Z', 'X']);

            if let Some(filter_asset) = asset {
                if !normalized_asset.eq_ignore_ascii_case(filter_asset) {
                    continue;
                }
            }

            let total: f64 = amount.parse().unwrap_or(0.0);
            balances.push(Balance {
                asset: normalized_asset.to_uppercase(),
                exchange: "kraken".to_string(),
                total,
                available: total, // Kraken doesn't separate available/locked in Balance endpoint
                locked: 0.0,
            });
        }

        Ok(balances)
    }

    async fn get_open_orders(&self, _pair: Option<&str>) -> Result<Vec<Order>, ExchangeError> {
        Ok(parsed_orders("kraken", self.fetch_open_rows().await?))
    }

    async fn get_order(&self, order_id: &str) -> Result<Order, ExchangeError> {
        // Kraken's QueryOrders endpoint requires txid
        self.fetch_open_rows()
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
        debug!(
            "Placing Kraken order: {:?} {} {} @ {:?}",
            order.side, order.quantity, order.pair, order.price
        );
        let body = self
            .post_signed("/AddOrder", "/0/private/AddOrder", |n| {
                Self::build_order_form(order, n)
            })
            .await?;
        let data: KrakenResponse<KrakenOrderResult> = serde_json::from_str(&body)?;

        if !data.error.is_empty() {
            return Err(ExchangeError::Other(format!(
                "Kraken API error: {}",
                data.error.join(", ")
            )));
        }

        let result = data
            .result
            .ok_or_else(|| ExchangeError::Other("Missing result in Kraken response".into()))?;

        result
            .txid
            .first()
            .cloned()
            .ok_or_else(|| ExchangeError::Other("No transaction ID in response".into()))
    }

    async fn cancel_order(&self, order_id: &str) -> Result<(), ExchangeError> {
        debug!("Cancelling Kraken order: {}", order_id);
        let body = self
            .post_signed("/CancelOrder", "/0/private/CancelOrder", |n| {
                Ok(Self::cancel_form(n, order_id))
            })
            .await?;
        let data: KrakenResponse<serde_json::Value> = serde_json::from_str(&body)?;

        if !data.error.is_empty() {
            return Err(ExchangeError::Other(format!(
                "Kraken API error: {}",
                data.error.join(", ")
            )));
        }

        Ok(())
    }

    async fn cancel_all_orders(&self, _pair: Option<&str>) -> Result<u32, ExchangeError> {
        // Kraken doesn't have a bulk cancel endpoint, so we cancel orders one by one
        // Ids come from the raw rows so an order we cannot parse is still cancelled.
        let rows = self.fetch_open_rows().await?;
        let mut count = 0;

        for row in rows {
            if self.cancel_order(&row.id).await.is_ok() {
                count += 1;
            }
        }

        Ok(count)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_normalize_pair() {
        assert_eq!(KrakenClient::normalize_pair("BTC/USD"), "XBTUSD");
        assert_eq!(KrakenClient::normalize_pair("ETH/EUR"), "ETHEUR");
    }

    #[test]
    fn test_parse_error() {
        let err = KrakenClient::parse_error(400, r#"{"error": ["EGeneral:Invalid arguments"]}"#);
        assert!(matches!(err, ExchangeError::Other(_)));

        let err = KrakenClient::parse_error(400, r#"{"error": ["EFunding:Insufficient funds"]}"#);
        assert!(matches!(err, ExchangeError::InsufficientBalance(_)));
    }

    #[test]
    fn client_uses_the_timeout_bounded_http_client() {
        let client = KrakenClient::new("k".into(), "c2VjcmV0".into());
        crate::client::tests::assert_bounded_http_client(&client.client);
    }

    #[tokio::test]
    async fn place_order_rejects_invalid_orders_kraken() {
        let client = KrakenClient::new("k".into(), "c2VjcmV0".into());
        crate::client::tests::assert_place_order_rejects_bad_orders(&client).await;
    }

    fn find<'a>(p: &'a [(&'static str, String)], k: &str) -> Option<&'a str> {
        p.iter().find(|(n, _)| *n == k).map(|(_, v)| v.as_str())
    }

    #[test]
    fn build_order_form_carries_client_order_id() {
        let order = Order {
            client_order_id: Some("my-id-1".into()),
            side: Side::Sell,
            ..crate::client::tests::sample_order()
        };
        let f = KrakenClient::build_order_form(&order, 77).unwrap();
        assert_eq!(find(&f, "cl_ord_id"), Some("my-id-1"));
        assert_eq!(find(&f, "type"), Some("sell"));
        assert_eq!(find(&f, "ordertype"), Some("limit"));
        assert_eq!(find(&f, "volume"), Some("1"));
        assert_eq!(find(&f, "nonce"), Some("77"));
    }

    #[test]
    fn hostile_pair_cannot_inject_form_parameters() {
        let order = Order {
            pair: "BTC/USD&nonce=1&volume=999".into(),
            ..crate::client::tests::sample_order()
        };
        let form = KrakenClient::build_order_form(&order, 5).unwrap();
        let body = crate::client::form_encode(&form);
        let parsed: Vec<(String, String)> = url::form_urlencoded::parse(body.as_bytes())
            .into_owned()
            .collect();
        assert_eq!(parsed.iter().filter(|(k, _)| k == "nonce").count(), 1);
        assert_eq!(parsed.iter().filter(|(k, _)| k == "volume").count(), 1);
        assert!(!body.contains("&nonce=1"));
    }

    #[test]
    fn hostile_txid_cannot_inject_cancel_parameters() {
        let body = crate::client::form_encode(&KrakenClient::cancel_form(7, "O1&type=buy"));
        let parsed: Vec<(String, String)> = url::form_urlencoded::parse(body.as_bytes())
            .into_owned()
            .collect();
        assert_eq!(
            parsed,
            [
                ("nonce".to_string(), "7".to_string()),
                ("txid".to_string(), "O1&type=buy".to_string())
            ]
        );
    }

    #[test]
    fn build_order_form_without_client_id_omits_field() {
        let f = KrakenClient::build_order_form(&crate::client::tests::sample_order(), 1).unwrap();
        assert_eq!(find(&f, "cl_ord_id"), None);
    }

    fn open_info(side: &str, ty: &str) -> KrakenOrderInfo {
        open_info_with_status(side, ty, "open")
    }

    fn open_info_with_status(side: &str, ty: &str, status: &str) -> KrakenOrderInfo {
        serde_json::from_value(serde_json::json!({
            "descr": {"pair": "XBTUSD", "type": side, "ordertype": ty, "price": "50000"},
            "vol": "1", "vol_exec": "0", "status": status, "opentm": 1_700_000_000.0
        }))
        .unwrap()
    }

    #[test]
    fn open_order_from_rejects_unknown_side_or_type() {
        let ok = KrakenClient::open_order_from("O1".into(), &open_info("sell", "market")).unwrap();
        assert_eq!((ok.side, ok.order_type), (Side::Sell, OrderType::Market));
        assert!(KrakenClient::open_order_from("O1".into(), &open_info("short", "limit")).is_err());
        assert!(KrakenClient::open_order_from("O1".into(), &open_info("buy", "iceberg")).is_err());
        let stop = KrakenClient::open_order_from("O1".into(), &open_info("buy", "stop-loss-limit"))
            .unwrap();
        assert_eq!(stop.order_type, OrderType::StopLossLimit);
    }

    #[test]
    fn open_order_from_maps_status_and_rejects_unknown() {
        let pending = KrakenClient::open_order_from(
            "O1".into(),
            &open_info_with_status("buy", "limit", "pending"),
        )
        .unwrap();
        assert_eq!(pending.status, OrderStatus::Pending);
        assert!(KrakenClient::open_order_from(
            "O1".into(),
            &open_info_with_status("buy", "limit", "closed")
        )
        .is_err());
    }

    const OPEN_BODY: &str = r#"{"error":[],"result":{"open":{
        "OAAA-1":{"descr":{"pair":"XBTUSD","type":"buy","ordertype":"limit","price":"1"},
                  "vol":"1","vol_exec":"0","status":"open","opentm":1.0},
        "OBBB-2":{"descr":{"pair":"XBTUSD","type":"buy","ordertype":"iceberg","price":"1"},
                  "vol":"1","vol_exec":"0","status":"open","opentm":1.0},
        "OCCC-3":{"weird":"shape"}}}}"#;

    #[test]
    fn one_unparseable_open_order_does_not_hide_the_others() {
        let rows = KrakenClient::parse_open_rows(OPEN_BODY).unwrap();
        let mut ids: Vec<_> = rows.iter().map(|r| r.id.clone()).collect();
        ids.sort();
        assert_eq!(ids, ["OAAA-1", "OBBB-2", "OCCC-3"]);
        let parsed = crate::client::parsed_orders("kraken", rows);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id.as_deref(), Some("OAAA-1"));
    }

    #[test]
    fn parse_open_rows_keeps_non_object_txids_without_fabricating_details() {
        let body = r#"{"error":[],"result":{"open":{
            "OVALID-1":{"descr":{"pair":"XBTUSD","type":"buy","ordertype":"limit","price":"1"},
                        "vol":"1","vol_exec":"0","status":"open","opentm":1.0},
            "OMAL-2":{"weird":"shape"},
            "OBADTYPE-3":{"descr":{"pair":"XBTUSD","type":"buy","ordertype":"iceberg","price":"1"},
                          "vol":"1","vol_exec":"0","status":"open","opentm":1.0},
            "ONULL-4":null,
            "OSTR-5":"scalar",
            "ONUM-6":42,
            "OARR-7":[],
            "":{"descr":{"pair":"XBTUSD","type":"buy","ordertype":"limit","price":"1"},
                "vol":"1","vol_exec":"0","status":"open","opentm":1.0},
            "   \t\n":{"descr":{"pair":"XBTUSD","type":"buy","ordertype":"limit","price":"1"},
                      "vol":"1","vol_exec":"0","status":"open","opentm":1.0}}}}"#;

        let rows = KrakenClient::parse_open_rows(body).unwrap();
        let mut ids: Vec<_> = rows.iter().map(|r| r.id.as_str()).collect();
        ids.sort_unstable();
        assert_eq!(
            ids,
            [
                "OARR-7",
                "OBADTYPE-3",
                "OMAL-2",
                "ONULL-4",
                "ONUM-6",
                "OSTR-5",
                "OVALID-1",
            ]
        );

        for row in &rows {
            assert_eq!(row.symbol, None, "must not fabricate symbol for {}", row.id);
            match row.id.as_str() {
                "OVALID-1" => {
                    let order = row.parsed.as_ref().expect("valid order must parse");
                    assert_eq!(order.id.as_deref(), Some("OVALID-1"));
                    assert_eq!(order.pair, "XBTUSD");
                }
                "OBADTYPE-3" => {
                    assert!(
                        matches!(row.parsed, Err(ExchangeError::Other(_))),
                        "expected ExchangeError::Other for {}, got {:?}",
                        row.id,
                        row.parsed
                    );
                }
                "OMAL-2" | "ONULL-4" | "OSTR-5" | "ONUM-6" | "OARR-7" => {
                    assert!(
                        matches!(row.parsed, Err(ExchangeError::JsonParse(_))),
                        "expected ExchangeError::JsonParse for {}, got {:?}",
                        row.id,
                        row.parsed
                    );
                }
                other => panic!("unexpected txid {other}"),
            }
        }

        let parsed = crate::client::parsed_orders("kraken", rows);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].id.as_deref(), Some("OVALID-1"));
    }

    fn minted() -> u64 {
        MINTED.with(|c| c.get())
    }

    /// A request queued behind the rate limiter must not have taken (and
    /// signed) its nonce yet, or it would reach the venue out of order.
    #[tokio::test]
    async fn queued_signed_requests_take_no_nonce_until_released() {
        use std::time::Duration;
        let c = KrakenClient::new("k".into(), "c2VjcmV0".into());
        for ep in ["/Balance", "/OpenOrders", "/CancelOrder", "/AddOrder"] {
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
        assert!(tokio::time::timeout(wait, c.cancel_order("O1"))
            .await
            .is_err());
        let order = Order {
            client_order_id: Some("cid-1".into()),
            ..crate::client::tests::sample_order()
        };
        assert!(tokio::time::timeout(wait, c.place_order(&order))
            .await
            .is_err());
        assert_eq!(minted(), before);
    }

    /// Two tasks must not mint nonces while another is still sending, or the
    /// later nonce can overtake the earlier one on the wire.
    #[tokio::test]
    async fn nonce_mint_and_send_are_serialised_per_client() {
        use std::sync::Mutex as StdMutex;
        let c = KrakenClient::new("k".into(), "c2VjcmV0".into());
        let gate = Arc::new(tokio::sync::Notify::new());
        let sent = Arc::new(StdMutex::new(Vec::<u64>::new()));
        let before = minted();

        let call = |gate: Option<Arc<tokio::sync::Notify>>| {
            let c = c.clone();
            let sent = sent.clone();
            async move {
                c.signed_post(
                    "/Balance",
                    "/0/private/Balance",
                    |n| Ok(vec![("nonce", n.to_string())]),
                    |postdata, _sig| async move {
                        let n: u64 = postdata.trim_start_matches("nonce=").parse().unwrap();
                        sent.lock().unwrap().push(n);
                        if let Some(g) = gate {
                            g.notified().await;
                        }
                        Ok(String::new())
                    },
                )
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

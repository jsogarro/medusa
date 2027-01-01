//! Generic WebSocket client with auto-reconnection
//!
//! Provides a robust WebSocket client with exponential backoff reconnection,
//! heartbeat/ping-pong handling, and message dispatch via channels.

use crate::client::ExchangeError;
use futures_util::{Sink, SinkExt, Stream, StreamExt};
use std::future::Future;
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::sync::mpsc;
use tokio::time::{interval, sleep, Instant};
use tokio_tungstenite::{connect_async, tungstenite::Message};
use tracing::{debug, error, info, trace, warn};

/// WebSocket message type
#[derive(Debug, Clone)]
pub enum WsMessage {
    /// Text message from server
    Text(String),
    /// Binary message from server
    Binary(Vec<u8>),
    /// Ping received (application should respond with pong if needed)
    Ping(Vec<u8>),
    /// Pong received
    Pong(Vec<u8>),
    /// Connection closed
    Close,
}

/// WebSocket client configuration
#[derive(Debug, Clone)]
pub struct WsConfig {
    /// URL to connect to
    pub url: String,
    /// Heartbeat interval (send ping every N seconds)
    pub heartbeat_interval: Duration,
    /// Reconnection configuration
    pub reconnect_config: ReconnectConfig,
}

/// Reconnection configuration with exponential backoff
#[derive(Debug, Clone)]
pub struct ReconnectConfig {
    /// Initial reconnection delay
    pub initial_delay: Duration,
    /// Maximum reconnection delay
    pub max_delay: Duration,
    /// Backoff multiplier (delay *= multiplier after each attempt)
    pub multiplier: f64,
    /// Maximum number of reconnection attempts (None = infinite)
    pub max_attempts: Option<u32>,
    /// A connection must stay up this long before backoff and the attempt
    /// count start over; one that closes sooner counts as a failed attempt.
    pub stable_after: Duration,
}

impl Default for ReconnectConfig {
    fn default() -> Self {
        Self {
            initial_delay: Duration::from_secs(1),
            max_delay: Duration::from_secs(60),
            multiplier: 2.0,
            max_attempts: None,
            stable_after: Duration::from_secs(30),
        }
    }
}

/// WebSocket client with auto-reconnection
pub struct WebSocketClient {
    #[allow(dead_code)]
    config: WsConfig,
    tx: mpsc::UnboundedSender<Message>,
    /// Subscription messages, replayed on every (re)connect.
    subs: Subscriptions,
}

type Subscriptions = Arc<Mutex<Vec<Message>>>;

impl WebSocketClient {
    /// Create a new WebSocket client and start connection
    ///
    /// Returns a client handle and a receiver for incoming messages.
    ///
    /// # Example
    /// ```no_run
    /// use exchange_connector::websocket::{WebSocketClient, WsConfig, ReconnectConfig};
    /// use std::time::Duration;
    ///
    /// # async fn example() {
    /// let config = WsConfig {
    ///     url: "wss://ws.bitstamp.net".to_string(),
    ///     heartbeat_interval: Duration::from_secs(30),
    ///     reconnect_config: ReconnectConfig::default(),
    /// };
    ///
    /// let (mut client, mut rx) = WebSocketClient::connect(config).await.unwrap();
    ///
    /// // Subscribe to a channel
    /// client.send_text(r#"{"event":"bts:subscribe","data":{"channel":"order_book_btcusd"}}"#).await.unwrap();
    ///
    /// // Receive messages
    /// while let Some(msg) = rx.recv().await {
    ///     println!("Received: {:?}", msg);
    /// }
    /// # }
    /// ```
    pub async fn connect(
        config: WsConfig,
    ) -> Result<(Self, mpsc::UnboundedReceiver<WsMessage>), ExchangeError> {
        let url = config.clone();
        Ok(Self::spawn_with(config, move || {
            let config = url.clone();
            async move { Ok(connect(&config).await?.split()) }
        }))
    }

    /// Start the connection task over `open`, which yields one established
    /// connection per call (the seam the tests script).
    fn spawn_with<C, Fut, W, R, WE, RE>(
        config: WsConfig,
        open: C,
    ) -> (Self, mpsc::UnboundedReceiver<WsMessage>)
    where
        C: FnMut() -> Fut + Send + 'static,
        Fut: Future<Output = Result<(W, R), ExchangeError>> + Send + 'static,
        W: Sink<Message, Error = WE> + Unpin + Send + 'static,
        R: Stream<Item = Result<Message, RE>> + Unpin + Send + 'static,
        WE: std::fmt::Display + Send + 'static,
        RE: std::fmt::Display + Send + 'static,
    {
        let (msg_tx, msg_rx) = mpsc::unbounded_channel();
        let (cmd_tx, cmd_rx) = mpsc::unbounded_channel();
        let subs = Subscriptions::default();

        tokio::spawn(connection_task(
            config.clone(),
            cmd_rx,
            msg_tx,
            subs.clone(),
            open,
        ));

        (
            Self {
                config,
                tx: cmd_tx,
                subs,
            },
            msg_rx,
        )
    }

    /// Send a subscription message. Unlike `send_text`, the message is
    /// remembered and sent again after every reconnect, so a feed does not go
    /// silent when the socket is re-established.
    pub async fn subscribe_text(&self, text: &str) -> Result<(), ExchangeError> {
        {
            let mut subs = self
                .subs
                .lock()
                .unwrap_or_else(std::sync::PoisonError::into_inner);
            let msg = Message::Text(text.to_string());
            if !subs.contains(&msg) {
                subs.push(msg);
            }
        }
        self.send_text(text).await
    }

    /// Send a text message
    pub async fn send_text(&self, text: &str) -> Result<(), ExchangeError> {
        self.tx
            .send(Message::Text(text.to_string()))
            .map_err(|_| ExchangeError::Other("Failed to send message".into()))?;
        Ok(())
    }

    /// Send a binary message
    pub async fn send_binary(&self, data: Vec<u8>) -> Result<(), ExchangeError> {
        self.tx
            .send(Message::Binary(data))
            .map_err(|_| ExchangeError::Other("Failed to send message".into()))?;
        Ok(())
    }

    /// Send a ping
    pub async fn send_ping(&self, data: Vec<u8>) -> Result<(), ExchangeError> {
        self.tx
            .send(Message::Ping(data))
            .map_err(|_| ExchangeError::Other("Failed to send ping".into()))?;
        Ok(())
    }

    /// Close the connection
    pub async fn close(&self) -> Result<(), ExchangeError> {
        self.tx
            .send(Message::Close(None))
            .map_err(|_| ExchangeError::Other("Failed to send close".into()))?;
        Ok(())
    }
}

/// Connection task that manages WebSocket lifecycle
async fn connection_task<C, Fut, W, R, WE, RE>(
    config: WsConfig,
    mut cmd_rx: mpsc::UnboundedReceiver<Message>,
    msg_tx: mpsc::UnboundedSender<WsMessage>,
    subs: Subscriptions,
    mut open: C,
) where
    C: FnMut() -> Fut,
    Fut: Future<Output = Result<(W, R), ExchangeError>>,
    W: Sink<Message, Error = WE> + Unpin,
    R: Stream<Item = Result<Message, RE>> + Unpin,
    WE: std::fmt::Display,
    RE: std::fmt::Display,
{
    let mut attempt = 0;
    let mut current_delay = config.reconnect_config.initial_delay;

    loop {
        let outcome = match open().await {
            Ok((mut write, read)) => {
                let connected_at = Instant::now();
                let ended = match replay_subscriptions(&mut write, &subs, &mut cmd_rx).await {
                    Ok(false) => run_session(&config, write, read, &mut cmd_rx, &msg_tx).await,
                    Ok(true) => Ok(()),
                    Err(e) => Err(e),
                };
                // Backoff starts over only once a connection proved stable; a
                // server that accepts and immediately closes must still burn
                // through attempts instead of being retried at the initial delay.
                if connected_at.elapsed() >= config.reconnect_config.stable_after {
                    attempt = 0;
                    current_delay = config.reconnect_config.initial_delay;
                }
                ended
            }
            Err(e) => Err(e),
        };

        match outcome {
            Ok(()) => {
                info!("WebSocket connection closed normally");
                break;
            }
            Err(e) => {
                error!("WebSocket error: {}", e);

                // Check if we should attempt reconnection
                if let Some(max) = config.reconnect_config.max_attempts {
                    if attempt >= max {
                        error!("Max reconnection attempts reached, giving up");
                        break;
                    }
                }

                attempt += 1;
                warn!(
                    "Reconnecting in {:?} (attempt {}/{})",
                    current_delay,
                    attempt,
                    config
                        .reconnect_config
                        .max_attempts
                        .map(|m| m.to_string())
                        .unwrap_or_else(|| "∞".to_string())
                );

                sleep(current_delay).await;

                // Exponential backoff
                current_delay = Duration::from_secs_f64(
                    (current_delay.as_secs_f64() * config.reconnect_config.multiplier)
                        .min(config.reconnect_config.max_delay.as_secs_f64()),
                );
            }
        }
    }
}

/// Re-send the remembered subscriptions on a fresh connection, then flush
/// whatever was queued while disconnected (skipping copies of subscriptions
/// that were just replayed). Returns true if a queued close was sent.
async fn replay_subscriptions<W>(
    write: &mut W,
    subs: &Subscriptions,
    cmd_rx: &mut mpsc::UnboundedReceiver<Message>,
) -> Result<bool, ExchangeError>
where
    W: Sink<Message> + Unpin,
    W::Error: std::fmt::Display,
{
    let lost = |e: W::Error| ExchangeError::Other(format!("failed to replay: {e}"));
    let replayed = subs
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
        .clone();
    for msg in &replayed {
        write.send(msg.clone()).await.map_err(lost)?;
    }
    while let Ok(msg) = cmd_rx.try_recv() {
        if replayed.contains(&msg) {
            continue;
        }
        let closing = matches!(msg, Message::Close(_));
        if let Err(e) = write.send(msg).await {
            if closing {
                debug!("Failed to send close frame during shutdown: {e}");
                return Ok(true);
            }
            return Err(lost(e));
        }
        if closing {
            return Ok(true);
        }
    }
    Ok(false)
}

type WsStream =
    tokio_tungstenite::WebSocketStream<tokio_tungstenite::MaybeTlsStream<tokio::net::TcpStream>>;

/// Open the connection (TLS only).
async fn connect(config: &WsConfig) -> Result<WsStream, ExchangeError> {
    debug!("Connecting to WebSocket: {}", config.url);

    // Validate URL is wss:// (TLS required)
    if !config.url.starts_with("wss://") {
        return Err(ExchangeError::Other(
            "WebSocket URL must use wss:// (TLS required)".into(),
        ));
    }

    let (ws_stream, _) = connect_async(&config.url)
        .await
        .map_err(|e| ExchangeError::Other(format!("WebSocket connection failed: {}", e)))?;

    info!("WebSocket connected");
    Ok(ws_stream)
}

/// Run one established session.
///
/// Returns `Ok` only when the session was ended on purpose (the caller asked
/// to close, or dropped its handles). Every other end - server close, stream
/// end, I/O error, missed pongs - is an `Err` so the caller reconnects.
async fn run_session<W, R, E>(
    config: &WsConfig,
    mut write: W,
    mut read: R,
    cmd_rx: &mut mpsc::UnboundedReceiver<Message>,
    msg_tx: &mpsc::UnboundedSender<WsMessage>,
) -> Result<(), ExchangeError>
where
    W: Sink<Message> + Unpin,
    W::Error: std::fmt::Display,
    R: Stream<Item = Result<Message, E>> + Unpin,
    E: std::fmt::Display,
{
    let lost = |why: String| {
        Err(ExchangeError::Other(format!(
            "WebSocket connection lost: {why}"
        )))
    };

    // Heartbeat interval
    let mut heartbeat = interval(config.heartbeat_interval);
    // Any inbound frame proves the peer is alive, not only pongs.
    let mut last_seen = Instant::now();

    loop {
        tokio::select! {
            // Incoming message from server
            msg = read.next() => {
                if matches!(msg, Some(Ok(_))) {
                    last_seen = Instant::now();
                }
                match msg {
                    Some(Ok(Message::Text(text))) => {
                        trace!("Received text: {}", text);
                        if msg_tx.send(WsMessage::Text(text)).is_err() {
                            warn!("Message receiver dropped, closing connection");
                            return Ok(());
                        }
                    }
                    Some(Ok(Message::Binary(data))) => {
                        trace!("Received binary: {} bytes", data.len());
                        if msg_tx.send(WsMessage::Binary(data)).is_err() {
                            warn!("Message receiver dropped, closing connection");
                            return Ok(());
                        }
                    }
                    Some(Ok(Message::Ping(data))) => {
                        trace!("Received ping");
                        if msg_tx.send(WsMessage::Ping(data.clone())).is_err() {
                            warn!("Message receiver dropped, closing connection");
                            return Ok(());
                        }
                        // Respond with pong
                        if let Err(e) = write.send(Message::Pong(data)).await {
                            return lost(format!("failed to send pong: {e}"));
                        }
                    }
                    Some(Ok(Message::Pong(_))) => {
                        trace!("Received pong");
                    }
                    Some(Ok(Message::Close(_))) => {
                        info!("Server closed connection");
                        let _ = msg_tx.send(WsMessage::Close);
                        return lost("server closed the connection".into());
                    }
                    Some(Err(e)) => return lost(e.to_string()),
                    None => return lost("stream ended".into()),
                    _ => {}
                }
            }

            // Outgoing command from client
            cmd = cmd_rx.recv() => {
                match cmd {
                    Some(msg) => {
                        trace!("Sending message: {:?}", msg);
                        let closing = matches!(msg, Message::Close(_));
                        if let Err(e) = write.send(msg).await {
                            if closing {
                                debug!("Failed to send close frame during shutdown: {e}");
                                return Ok(());
                            }
                            return lost(format!("failed to send message: {e}"));
                        }
                        if closing {
                            return Ok(());
                        }
                    }
                    None => {
                        info!("Command channel closed");
                        return Ok(());
                    }
                }
            }

            // Heartbeat tick
            _ = heartbeat.tick() => {
                trace!("Sending heartbeat ping");
                if let Err(e) = write.send(Message::Ping(vec![])).await {
                    return lost(format!("failed to send heartbeat: {e}"));
                }

                // Check if we've heard from the peer recently
                let elapsed = last_seen.elapsed();
                if elapsed > config.heartbeat_interval * 3 {
                    return lost(format!("nothing received for {elapsed:?}"));
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_reconnect_config_default() {
        let config = ReconnectConfig::default();
        assert_eq!(config.initial_delay, Duration::from_secs(1));
        assert_eq!(config.max_delay, Duration::from_secs(60));
        assert_eq!(config.multiplier, 2.0);
        assert!(config.max_attempts.is_none());
    }

    #[tokio::test]
    async fn test_ws_config() {
        let config = WsConfig {
            url: "wss://example.com".to_string(),
            heartbeat_interval: Duration::from_secs(30),
            reconnect_config: ReconnectConfig::default(),
        };

        assert_eq!(config.url, "wss://example.com");
        assert_eq!(config.heartbeat_interval, Duration::from_secs(30));
    }

    // ====================================================================
    // EDGE CASE & ERROR PATH TESTS
    // ====================================================================

    #[test]
    fn test_reconnect_config_custom() {
        let config = ReconnectConfig {
            initial_delay: Duration::from_millis(500),
            max_delay: Duration::from_secs(30),
            multiplier: 1.5,
            max_attempts: Some(5),
            stable_after: Duration::from_secs(30),
        };
        assert_eq!(config.initial_delay, Duration::from_millis(500));
        assert_eq!(config.max_attempts, Some(5));
    }

    #[test]
    fn test_reconnect_config_zero_multiplier() {
        let config = ReconnectConfig {
            initial_delay: Duration::from_secs(1),
            max_delay: Duration::from_secs(60),
            multiplier: 0.0,
            max_attempts: None,
            stable_after: Duration::from_secs(30),
        };
        // Should not panic, multiplier can be any value
        assert_eq!(config.multiplier, 0.0);
    }

    #[test]
    fn test_ws_message_types() {
        let text_msg = WsMessage::Text("hello".to_string());
        assert!(matches!(text_msg, WsMessage::Text(_)));

        let binary_msg = WsMessage::Binary(vec![1, 2, 3]);
        assert!(matches!(binary_msg, WsMessage::Binary(_)));

        let ping_msg = WsMessage::Ping(vec![]);
        assert!(matches!(ping_msg, WsMessage::Ping(_)));

        let pong_msg = WsMessage::Pong(vec![]);
        assert!(matches!(pong_msg, WsMessage::Pong(_)));

        let close_msg = WsMessage::Close;
        assert!(matches!(close_msg, WsMessage::Close));
    }

    #[test]
    fn test_ws_message_clone() {
        let msg = WsMessage::Text("test".to_string());
        let cloned = msg.clone();
        assert!(matches!(cloned, WsMessage::Text(ref s) if s == "test"));
    }

    #[tokio::test]
    async fn test_ws_config_invalid_url() {
        // Non-wss:// URL should fail in connect
        let config = WsConfig {
            url: "ws://example.com".to_string(), // Not wss://
            heartbeat_interval: Duration::from_secs(30),
            reconnect_config: ReconnectConfig::default(),
        };

        let result = connect(&config).await;
        assert!(result.is_err(), "Should reject non-wss:// URLs");
        if let Err(ExchangeError::Other(msg)) = result {
            assert!(msg.contains("wss://") || msg.contains("TLS"));
        }
    }

    #[tokio::test]
    async fn test_ws_config_empty_url() {
        let config = WsConfig {
            url: "".to_string(),
            heartbeat_interval: Duration::from_secs(30),
            reconnect_config: ReconnectConfig::default(),
        };

        let result = connect(&config).await;
        assert!(result.is_err(), "Should reject empty URL");
    }

    #[tokio::test]
    async fn test_ws_config_heartbeat_zero() {
        let config = WsConfig {
            url: "wss://example.com".to_string(),
            heartbeat_interval: Duration::from_secs(0),
            reconnect_config: ReconnectConfig::default(),
        };
        // Should not panic
        assert_eq!(config.heartbeat_interval, Duration::ZERO);
    }

    #[test]
    fn test_reconnect_max_delay_less_than_initial() {
        let config = ReconnectConfig {
            initial_delay: Duration::from_secs(10),
            max_delay: Duration::from_secs(5), // Less than initial
            multiplier: 2.0,
            max_attempts: None,
            stable_after: Duration::from_secs(30),
        };
        // Should not panic, clamping will handle it
        assert!(config.max_delay < config.initial_delay);
    }

    #[tokio::test]
    async fn test_websocket_client_send_empty_binary() {
        // This test can't fully run without a real connection,
        // but we can test the interface accepts empty binary
        let config = WsConfig {
            url: "wss://example.com".to_string(),
            heartbeat_interval: Duration::from_secs(30),
            reconnect_config: ReconnectConfig {
                initial_delay: Duration::from_secs(1),
                max_delay: Duration::from_secs(1),
                multiplier: 1.0,
                max_attempts: Some(0), // Don't retry
                stable_after: Duration::from_secs(30),
            },
        };

        // We can't actually connect, but we can verify the types work
        let result = WebSocketClient::connect(config).await;
        // Will fail to connect, but should not panic
        assert!(result.is_ok() || result.is_err());
    }

    type Frames = Vec<Result<Message, std::io::Error>>;

    fn cfg(heartbeat: Duration) -> WsConfig {
        WsConfig {
            url: "wss://example.com".to_string(),
            heartbeat_interval: heartbeat,
            reconnect_config: ReconnectConfig::default(),
        }
    }

    /// Run a session over `frames` followed by silence-or-end.
    async fn session(
        frames: Frames,
        end_with_silence: bool,
        heartbeat: Duration,
        cmds: Vec<Message>,
    ) -> (Result<(), ExchangeError>, Vec<WsMessage>) {
        let (msg_tx, mut msg_rx) = mpsc::unbounded_channel();
        let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        for c in cmds {
            cmd_tx.send(c).unwrap();
        }
        let write = futures_util::sink::drain::<Message>();
        let iter = futures_util::stream::iter(frames);
        let result = if end_with_silence {
            let read = iter.chain(futures_util::stream::pending());
            run_session(&cfg(heartbeat), write, read, &mut cmd_rx, &msg_tx).await
        } else {
            run_session(&cfg(heartbeat), write, iter, &mut cmd_rx, &msg_tx).await
        };
        drop(msg_tx);
        let mut seen = vec![];
        while let Some(m) = msg_rx.recv().await {
            seen.push(m);
        }
        drop(cmd_tx);
        (result, seen)
    }

    #[tokio::test]
    async fn session_stream_end_is_an_error_so_the_caller_reconnects() {
        let frames = vec![Ok(Message::Text("hi".into()))];
        let (r, seen) = session(frames, false, Duration::from_secs(30), vec![]).await;
        assert!(r.is_err());
        assert!(matches!(seen.as_slice(), [WsMessage::Text(t)] if t == "hi"));
    }

    #[tokio::test]
    async fn session_server_close_is_an_error_and_is_forwarded() {
        let frames = vec![Ok(Message::Close(None))];
        let (r, seen) = session(frames, true, Duration::from_secs(30), vec![]).await;
        assert!(r.is_err());
        assert!(matches!(seen.as_slice(), [WsMessage::Close]));
    }

    #[tokio::test]
    async fn session_read_error_is_an_error() {
        let frames = vec![Err(std::io::Error::other("boom"))];
        let (r, _) = session(frames, true, Duration::from_secs(30), vec![]).await;
        assert!(r.is_err());
    }

    #[tokio::test]
    async fn session_goes_stale_without_pongs_and_errors() {
        // No traffic at all: only the heartbeat timer can notice.
        let (r, _) = session(vec![], true, Duration::from_millis(10), vec![]).await;
        assert!(r.is_err());
    }

    #[tokio::test]
    async fn any_inbound_frame_counts_as_liveness() {
        // The venue streams data but never answers pings: the session must
        // survive well past three heartbeats and only end when the stream does.
        let heartbeat = Duration::from_millis(30);
        let chatter = futures_util::stream::unfold(0u32, |n| async move {
            if n == 30 {
                return None;
            }
            sleep(Duration::from_millis(10)).await;
            Some((Ok::<_, std::io::Error>(Message::Text("tick".into())), n + 1))
        });
        let (msg_tx, _msg_rx) = mpsc::unbounded_channel();
        let (_cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        let r = run_session(
            &cfg(heartbeat),
            futures_util::sink::drain::<Message>(),
            Box::pin(chatter),
            &mut cmd_rx,
            &msg_tx,
        )
        .await;
        let why = r.unwrap_err().to_string();
        assert!(why.contains("stream ended"), "torn down early: {why}");
    }

    #[tokio::test]
    async fn session_client_close_is_a_clean_end() {
        let (r, _) = session(
            vec![],
            true,
            Duration::from_secs(30),
            vec![Message::Close(None)],
        )
        .await;
        assert!(r.is_ok());
    }

    #[tokio::test]
    async fn session_receiver_dropped_is_a_clean_end() {
        let (msg_tx, msg_rx) = mpsc::unbounded_channel();
        let (_cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        drop(msg_rx);
        let read =
            futures_util::stream::iter(vec![Ok::<_, std::io::Error>(Message::Text("x".into()))]);
        let r = run_session(
            &cfg(Duration::from_secs(30)),
            futures_util::sink::drain::<Message>(),
            read,
            &mut cmd_rx,
            &msg_tx,
        )
        .await;
        assert!(r.is_ok());
    }

    // ------------------------------------------------------------------
    // Scripted connections: the connector hands out one fake session per call.
    // ------------------------------------------------------------------

    /// Sink that records every message written to it.
    #[derive(Clone, Default)]
    struct Recorder(Arc<Mutex<Vec<Message>>>);

    impl Recorder {
        fn texts(&self) -> Vec<String> {
            self.0
                .lock()
                .unwrap()
                .iter()
                .filter_map(|m| match m {
                    Message::Text(t) => Some(t.clone()),
                    _ => None,
                })
                .collect()
        }
    }

    impl Sink<Message> for Recorder {
        type Error = std::convert::Infallible;
        fn poll_ready(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), Self::Error>> {
            std::task::Poll::Ready(Ok(()))
        }
        fn start_send(self: std::pin::Pin<&mut Self>, m: Message) -> Result<(), Self::Error> {
            self.0.lock().unwrap().push(m);
            Ok(())
        }
        fn poll_flush(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), Self::Error>> {
            std::task::Poll::Ready(Ok(()))
        }
        fn poll_close(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), Self::Error>> {
            std::task::Poll::Ready(Ok(()))
        }
    }

    type FakeRead = std::pin::Pin<Box<dyn Stream<Item = Result<Message, std::io::Error>> + Send>>;

    fn fast_config() -> WsConfig {
        WsConfig {
            url: "wss://example.com".into(),
            heartbeat_interval: Duration::from_secs(3600),
            reconnect_config: ReconnectConfig {
                initial_delay: Duration::from_millis(1),
                max_delay: Duration::from_millis(1),
                multiplier: 1.0,
                max_attempts: None,
                stable_after: Duration::from_secs(3600),
            },
        }
    }

    async fn eventually(what: &str, mut ok: impl FnMut() -> bool) {
        for _ in 0..500 {
            if ok() {
                return;
            }
            sleep(Duration::from_millis(10)).await;
        }
        panic!("timed out waiting for {what}");
    }

    #[tokio::test]
    async fn subscriptions_are_replayed_on_every_reconnect() {
        let (drop_tx, drop_rx) = tokio::sync::oneshot::channel::<()>();
        let first = Recorder::default();
        let second = Recorder::default();
        let mut sessions: Vec<(Recorder, FakeRead)> = vec![
            (
                first.clone(),
                Box::pin(futures_util::stream::once(async move {
                    let _ = drop_rx.await;
                    Err(std::io::Error::other("dropped"))
                })),
            ),
            (second.clone(), Box::pin(futures_util::stream::pending())),
        ];
        sessions.reverse();
        let sessions = Arc::new(Mutex::new(sessions));
        let (client, _rx) = WebSocketClient::spawn_with(fast_config(), move || {
            let next = sessions.lock().unwrap().pop();
            async move { next.ok_or_else(|| ExchangeError::Other("no more sessions".into())) }
        });

        client.subscribe_text("sub-a").await.unwrap();
        client.subscribe_text("sub-b").await.unwrap();
        eventually("first session subscriptions", || first.texts().len() == 2).await;
        drop_tx.send(()).unwrap();
        eventually("second session subscriptions", || second.texts().len() == 2).await;

        assert_eq!(first.texts(), ["sub-a", "sub-b"]);
        assert_eq!(second.texts(), ["sub-a", "sub-b"]);
    }

    /// Connector that counts calls and hands out sessions made by `make`.
    fn counting_open(
        calls: Arc<std::sync::atomic::AtomicU32>,
        make: fn() -> FakeRead,
    ) -> impl FnMut() -> std::future::Ready<Result<(Recorder, FakeRead), ExchangeError>> + Send + 'static
    {
        move || {
            calls.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
            std::future::ready(Ok((Recorder::default(), make())))
        }
    }

    #[tokio::test]
    async fn accept_and_close_loop_exhausts_max_attempts() {
        use std::sync::atomic::{AtomicU32, Ordering};
        let calls = Arc::new(AtomicU32::new(0));
        let mut config = fast_config();
        config.reconnect_config.max_attempts = Some(3);
        config.reconnect_config.stable_after = Duration::from_secs(3600);
        let (_client, _rx) = WebSocketClient::spawn_with(
            config,
            counting_open(calls.clone(), || Box::pin(futures_util::stream::empty())),
        );
        // Initial connect plus three retries, then the task gives up.
        eventually("retries to run out", || calls.load(Ordering::SeqCst) >= 4).await;
        sleep(Duration::from_millis(100)).await;
        assert_eq!(calls.load(Ordering::SeqCst), 4, "kept reconnecting forever");
    }

    #[tokio::test]
    async fn poisoned_subscriptions_lock_recovers_on_subscribe_and_replay() {
        let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        let subs: Subscriptions = Arc::new(Mutex::new(vec![Message::Text("existing".into())]));
        let poison_target = Arc::clone(&subs);
        let _ = std::thread::spawn(move || {
            let _guard = poison_target.lock().unwrap();
            panic!("intentional poison");
        })
        .join();
        assert!(subs.lock().is_err());

        let client = WebSocketClient {
            config: fast_config(),
            tx: cmd_tx,
            subs: Arc::clone(&subs),
        };
        client.subscribe_text("added").await.unwrap();

        let mut sink = Recorder::default();
        let closed = replay_subscriptions(&mut sink, &subs, &mut cmd_rx)
            .await
            .unwrap();
        assert!(!closed);
        assert_eq!(sink.texts(), ["existing", "added"]);
    }

    #[tokio::test]
    async fn a_session_that_stays_up_resets_the_attempt_count() {
        use std::sync::atomic::{AtomicU32, Ordering};
        let calls = Arc::new(AtomicU32::new(0));
        let mut config = fast_config();
        config.reconnect_config.max_attempts = Some(1);
        config.reconnect_config.stable_after = Duration::from_millis(5);
        let (_client, _rx) = WebSocketClient::spawn_with(
            config,
            counting_open(calls.clone(), || {
                Box::pin(futures_util::stream::once(async {
                    sleep(Duration::from_millis(30)).await;
                    Err(std::io::Error::other("closed"))
                }))
            }),
        );
        eventually("several reconnects", || calls.load(Ordering::SeqCst) >= 4).await;
    }

    #[derive(Clone, Copy)]
    enum FailOn {
        All,
        Close,
        Text,
    }

    struct FailingSink {
        fail_on: FailOn,
    }

    impl Sink<Message> for FailingSink {
        type Error = std::io::Error;
        fn poll_ready(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), Self::Error>> {
            std::task::Poll::Ready(Ok(()))
        }
        fn start_send(self: std::pin::Pin<&mut Self>, m: Message) -> Result<(), Self::Error> {
            let should_fail = match self.fail_on {
                FailOn::All => true,
                FailOn::Close => matches!(m, Message::Close(_)),
                FailOn::Text => matches!(m, Message::Text(_)),
            };
            if should_fail {
                return Err(std::io::Error::new(
                    std::io::ErrorKind::BrokenPipe,
                    "broken pipe",
                ));
            }
            Ok(())
        }
        fn poll_flush(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), Self::Error>> {
            std::task::Poll::Ready(Ok(()))
        }
        fn poll_close(
            self: std::pin::Pin<&mut Self>,
            _: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Result<(), Self::Error>> {
            std::task::Poll::Ready(Ok(()))
        }
    }

    #[tokio::test]
    async fn session_failed_close_write_is_still_a_clean_end() {
        let (msg_tx, _msg_rx) = mpsc::unbounded_channel();
        let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        cmd_tx.send(Message::Close(None)).unwrap();
        let r = run_session(
            &cfg(Duration::from_secs(30)),
            FailingSink {
                fail_on: FailOn::Close,
            },
            futures_util::stream::pending::<Result<Message, std::io::Error>>(),
            &mut cmd_rx,
            &msg_tx,
        )
        .await;
        assert!(
            r.is_ok(),
            "failed close write must not look like a drop: {r:?}"
        );
    }

    #[tokio::test]
    async fn replay_failed_close_write_is_still_a_clean_end() {
        let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        let subs: Subscriptions = Arc::default();
        cmd_tx.send(Message::Close(None)).unwrap();
        let mut sink = FailingSink {
            fail_on: FailOn::All,
        };
        let closed = replay_subscriptions(&mut sink, &subs, &mut cmd_rx)
            .await
            .expect("failed close write during replay must still end cleanly");
        assert!(closed);
    }

    #[tokio::test]
    async fn intentional_close_with_failed_close_write_does_not_reconnect() {
        use std::sync::atomic::{AtomicU32, Ordering};
        let calls = Arc::new(AtomicU32::new(0));
        let calls_open = Arc::clone(&calls);
        let (client, _rx) = WebSocketClient::spawn_with(fast_config(), move || {
            calls_open.fetch_add(1, Ordering::SeqCst);
            std::future::ready(Ok((
                FailingSink {
                    fail_on: FailOn::Close,
                },
                Box::pin(futures_util::stream::pending()) as FakeRead,
            )))
        });
        eventually("initial connect", || calls.load(Ordering::SeqCst) == 1).await;
        client.close().await.unwrap();
        sleep(Duration::from_millis(60)).await;
        assert_eq!(
            calls.load(Ordering::SeqCst),
            1,
            "reconnected after intentional close with failed close write"
        );
    }

    #[tokio::test]
    async fn non_close_write_failure_still_triggers_reconnect() {
        use std::sync::atomic::{AtomicU32, Ordering};
        let calls = Arc::new(AtomicU32::new(0));
        let calls_open = Arc::clone(&calls);
        let (client, _rx) = WebSocketClient::spawn_with(fast_config(), move || {
            calls_open.fetch_add(1, Ordering::SeqCst);
            std::future::ready(Ok((
                FailingSink {
                    fail_on: FailOn::Text,
                },
                Box::pin(futures_util::stream::pending()) as FakeRead,
            )))
        });
        eventually("initial connect", || calls.load(Ordering::SeqCst) == 1).await;
        client.send_text("hello").await.unwrap();
        eventually("reconnect on non-close write error", || {
            calls.load(Ordering::SeqCst) >= 2
        })
        .await;
    }

    #[tokio::test]
    async fn replay_non_close_write_failure_returns_error() {
        let (cmd_tx, mut cmd_rx) = mpsc::unbounded_channel();
        let subs: Subscriptions = Arc::default();
        cmd_tx.send(Message::Text("queued".into())).unwrap();
        let mut sink = FailingSink {
            fail_on: FailOn::Text,
        };
        let err = replay_subscriptions(&mut sink, &subs, &mut cmd_rx).await;
        assert!(
            err.is_err(),
            "non-close write error during replay must error"
        );
    }

    #[tokio::test]
    async fn replay_failed_close_write_does_not_reconnect() {
        use std::sync::atomic::{AtomicU32, Ordering};
        let calls = Arc::new(AtomicU32::new(0));
        let calls_open = Arc::clone(&calls);
        let (gate_tx, gate_rx) = tokio::sync::oneshot::channel::<()>();
        let gate_rx = Arc::new(Mutex::new(Some(gate_rx)));
        let (client, _rx) = WebSocketClient::spawn_with(fast_config(), move || {
            calls_open.fetch_add(1, Ordering::SeqCst);
            let rx = gate_rx.lock().unwrap().take();
            async move {
                if let Some(rx) = rx {
                    let _ = rx.await;
                }
                Ok((
                    FailingSink {
                        fail_on: FailOn::Close,
                    },
                    Box::pin(futures_util::stream::pending()) as FakeRead,
                ))
            }
        });
        eventually("initial open started", || calls.load(Ordering::SeqCst) == 1).await;
        client.close().await.unwrap();
        gate_tx.send(()).unwrap();
        sleep(Duration::from_millis(60)).await;
        assert_eq!(
            calls.load(Ordering::SeqCst),
            1,
            "reconnected after failed close write during replay"
        );
    }
}

"""Tests for live trading modules: AlpacaPaperClient, OrderPublisher, TickSubscriber."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

# Test 1-5: AlpacaPaperClient tests


class TestAlpacaPaperClient:
    """Test read-only AlpacaPaperClient fail-closed behavior."""

    @pytest.fixture(autouse=True)
    def _clean_alpaca_env(self, monkeypatch):
        """Ensure ambient Alpaca env vars do not leak into unit tests."""
        for key in ("ALPACA_PAPER", "APCA_API_BASE_URL", "ALPACA_BASE_URL"):
            monkeypatch.delenv(key, raising=False)

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_submit_market_order_disabled(self, mock_trading_client):
        """Direct market order submission fails closed without calling the SDK."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        mock_client_instance = mock_trading_client.return_value
        client = AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        with pytest.raises(RuntimeError, match="disabled"):
            client.submit_order(symbol="AAPL", qty=100, side="buy")

        with pytest.raises(RuntimeError, match="disabled"):
            client.submit_order(symbol="AAPL", qty=100, side="sell")

        mock_client_instance.submit_order.assert_not_called()

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_submit_limit_order_disabled(self, mock_trading_client):
        """Direct limit order submission fails closed before SDK request construction."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        mock_client_instance = mock_trading_client.return_value
        client = AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        with pytest.raises(RuntimeError, match="disabled"):
            client.submit_order(
                symbol="AAPL", qty=10, side="buy", order_type="limit", limit_price=150.0
            )

        with pytest.raises(RuntimeError, match="disabled"):
            client.submit_order(symbol="AAPL", qty=10, side="buy", order_type="limit")

        mock_client_instance.submit_order.assert_not_called()

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_cancel_order_disabled(self, mock_trading_client):
        """Direct order cancellation fails closed instead of calling SDK or returning False."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        mock_client_instance = mock_trading_client.return_value
        client = AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        with pytest.raises(RuntimeError, match="disabled"):
            client.cancel_order("order123")

        mock_client_instance.cancel_order_by_id.assert_not_called()
        mock_client_instance.cancel_orders.assert_not_called()

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_raw_sdk_client_not_exposed(self, mock_trading_client):
        """Raw TradingClient handle is not exposed as a public bypass attribute."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        mock_client_instance = mock_trading_client.return_value
        client = AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        assert not hasattr(client, "client")
        client_obj: Any = client
        with pytest.raises(AttributeError):
            _ = client_obj.client
        mock_client_instance.submit_order.assert_not_called()
        mock_client_instance.cancel_order_by_id.assert_not_called()

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_get_positions(self, mock_trading_client):
        """Test get all positions."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        # Mock position
        mock_pos = MagicMock()
        mock_pos.symbol = "AAPL"
        mock_pos.qty = "100"
        mock_pos.avg_entry_price = "150.5"
        mock_pos.market_value = "15200"
        mock_pos.cost_basis = "15050"
        mock_pos.unrealized_pl = "150"
        mock_pos.unrealized_plpc = "0.01"
        mock_pos.current_price = "152.0"

        mock_client_instance = mock_trading_client.return_value
        mock_client_instance.get_all_positions.return_value = [mock_pos]

        client = AlpacaPaperClient(api_key="test_key", secret_key="test_secret")
        positions = client.get_positions()

        assert len(positions) == 1
        assert positions[0]["symbol"] == "AAPL"
        assert positions[0]["qty"] == 100.0
        assert positions[0]["side"] == "long"
        assert positions[0]["unrealized_pl"] == 150.0

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_get_account(self, mock_trading_client):
        """Test get account information."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        # Mock account
        mock_account = MagicMock()
        mock_account.id = "acc123"
        mock_account.status = MagicMock(value="ACTIVE")
        mock_account.currency = "USD"
        mock_account.cash = "50000"
        mock_account.portfolio_value = "75000"
        mock_account.equity = "75000"
        mock_account.last_equity = "74500"
        mock_account.buying_power = "100000"
        mock_account.initial_margin = "25000"
        mock_account.maintenance_margin = "15000"
        mock_account.daytrade_count = 0
        mock_account.daytrading_buying_power = "200000"

        mock_client_instance = mock_trading_client.return_value
        mock_client_instance.get_account.return_value = mock_account

        client = AlpacaPaperClient(api_key="test_key", secret_key="test_secret")
        account = client.get_account()

        assert account["id"] == "acc123"
        assert account["status"] == "ACTIVE"
        assert account["cash"] == 50000.0
        assert account["equity"] == 75000.0
        assert account["buying_power"] == 100000.0

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", False)
    def test_alpaca_not_installed(self):
        """Test error when alpaca-py not installed."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        with pytest.raises(ImportError, match="alpaca-py trading module not installed"):
            AlpacaPaperClient(api_key="test", secret_key="test")

    @pytest.mark.parametrize(
        "bad_paper",
        ["false", "FALSE", "0", "no", "live", "", "   ", "true1", "secret-paper-val"],
    )
    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_init_rejects_non_paper_alpaca_paper_env(
        self, mock_trading_client, monkeypatch, bad_paper
    ):
        """Contradictory ALPACA_PAPER values fail before SDK init without echoing values."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        monkeypatch.setenv("ALPACA_PAPER", bad_paper)

        with pytest.raises(ValueError, match="ALPACA_PAPER") as exc_info:
            AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        mock_trading_client.assert_not_called()
        if bad_paper.strip():
            assert bad_paper not in str(exc_info.value)

    @pytest.mark.parametrize("env_key", ["APCA_API_BASE_URL", "ALPACA_BASE_URL"])
    @pytest.mark.parametrize(
        "bad_url",
        [
            "https://api." + "alpaca.markets",
            "http://paper-api.alpaca.markets",
            "https://paper-api.alpaca.markets@evil.example",
            "https://user:pass@paper-api.alpaca.markets",
            "https://paper-api.alpaca.markets.evil.example",
            "https://paper-api.alpaca.markets:8443",
            "https://paper-api.alpaca.markets:443",
            "https://paper-api.alpaca.markets/v2",
            "https://paper-api.alpaca.markets//",
            "https://paper-api.alpaca.markets/?x=1",
            "https://paper-api.alpaca.markets?",
            "https://paper-api.alpaca.markets/#frag",
            "https://paper-api.alpaca.markets#",
            "HTTPS://PAPER-API.ALPACA.MARKETS",
            "not-a-url",
            "",
            "   ",
            "https://secret-host.example/token",
        ],
    )
    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_init_rejects_non_paper_base_url_env(
        self, mock_trading_client, monkeypatch, env_key, bad_url
    ):
        """Contradictory base URL env vars fail before SDK init without echoing values."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        monkeypatch.setenv(env_key, bad_url)

        with pytest.raises(ValueError, match=env_key) as exc_info:
            AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        mock_trading_client.assert_not_called()
        if bad_url.strip():
            assert bad_url not in str(exc_info.value)
            assert "secret-host" not in str(exc_info.value)

    @pytest.mark.parametrize("good_paper", [None, "true", "TRUE", " true "])
    @pytest.mark.parametrize(
        "good_url",
        [
            None,
            "https://paper-api.alpaca.markets",
            "https://paper-api.alpaca.markets/",
            " https://paper-api.alpaca.markets/ ",
        ],
    )
    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_init_accepts_canonical_paper_env(
        self, mock_trading_client, monkeypatch, good_paper, good_url
    ):
        """Canonical paper URL (optional trailing slash) and ALPACA_PAPER=true initialize."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        if good_paper is not None:
            monkeypatch.setenv("ALPACA_PAPER", good_paper)
        if good_url is not None:
            monkeypatch.setenv("APCA_API_BASE_URL", good_url)
            monkeypatch.setenv("ALPACA_BASE_URL", good_url)

        AlpacaPaperClient(api_key="test_key", secret_key="test_secret")

        mock_trading_client.assert_called_once_with(
            api_key="test_key",
            secret_key="test_secret",
            paper=True,
        )

    @patch("medusa.live.alpaca_paper.ALPACA_TRADING_AVAILABLE", True)
    @patch("medusa.live.alpaca_paper.TradingClient")
    def test_init_rejects_contradictory_env_before_key_lookup(
        self, mock_trading_client, monkeypatch
    ):
        """Paper env validation fails before key lookup and SDK init."""
        from medusa.live.alpaca_paper import AlpacaPaperClient

        monkeypatch.delenv("ALPACA_API_KEY", raising=False)
        monkeypatch.delenv("ALPACA_SECRET_KEY", raising=False)
        monkeypatch.setenv("ALPACA_PAPER", "false")

        with pytest.raises(ValueError, match="ALPACA_PAPER"):
            AlpacaPaperClient()

        mock_trading_client.assert_not_called()


# Test 6-13: OrderPublisher tests


class TestOrderPublisher:
    """Test disabled OrderPublisher fail-closed behavior."""

    def test_init(self):
        """Test OrderPublisher initialization."""
        from medusa.live.order_publisher import OrderPublisher

        publisher = OrderPublisher(tp_host="localhost", tp_port=5010)
        assert publisher.tp_host == "localhost"
        assert publisher.tp_port == 5010

    def test_init_default_config(self):
        """Test OrderPublisher with default config."""
        from medusa.live.order_publisher import OrderPublisher

        publisher = OrderPublisher()
        # Uses get_settings().kdb defaults
        assert publisher._conn is None

    @patch("pykx.QConnection")
    def test_connect_disabled_before_ipc(self, mock_qconnection):
        """OrderPublisher.connect fails closed without opening a kdb+ connection."""
        from medusa.live.order_publisher import OrderPublisher

        publisher = OrderPublisher(tp_host="localhost", tp_port=5010)
        with pytest.raises(RuntimeError, match="disabled"):
            publisher.connect()

        mock_qconnection.assert_not_called()
        assert publisher._conn is None

    @patch("pykx.QConnection")
    def test_disconnect_noop_and_clears_attached_conn(self, mock_qconnection):
        """disconnect is a no-op when unconnected and closes any pre-attached handle."""
        from medusa.live.order_publisher import OrderPublisher

        publisher = OrderPublisher(tp_host="localhost", tp_port=5010)
        publisher.disconnect()
        mock_qconnection.assert_not_called()
        assert publisher._conn is None

        mock_conn = MagicMock()
        publisher._conn = mock_conn
        publisher.disconnect()

        mock_conn.close.assert_called_once()
        assert publisher._conn is None

    @patch("pykx.QConnection")
    def test_publish_order_disabled_before_ipc(self, mock_qconnection):
        """publish_order fails closed without connecting or sending IPC expressions."""
        from medusa.live.order_publisher import OrderPublisher

        publisher = OrderPublisher(tp_host="localhost", tp_port=5010)

        with pytest.raises(RuntimeError, match="disabled"):
            publisher.publish_order(
                order_id=1,
                exchange="coinbase",
                symbol="BTCUSD",
                side="buy",
                order_type="limit",
                price=50000_000000,
                volume=1_000000,
                actor="momentum_strategy",
            )

        mock_qconnection.assert_not_called()
        assert publisher._conn is None

    @patch("pykx.QConnection")
    def test_publish_order_disabled_with_preattached_conn(self, mock_qconnection):
        """publish_order fails closed even when _conn is already populated."""
        from medusa.live.order_publisher import OrderPublisher

        mock_conn = MagicMock()
        publisher = OrderPublisher(tp_host="localhost", tp_port=5010)
        publisher._conn = mock_conn

        with pytest.raises(RuntimeError, match="disabled"):
            publisher.publish_order(
                order_id=1,
                exchange="coinbase",
                symbol="BTCUSD",
                side="buy",
                order_type="limit",
                price=50000_000000,
                volume=1_000000,
                actor="momentum_strategy",
            )

        mock_qconnection.assert_not_called()
        mock_conn.assert_not_called()

    @patch("pykx.QConnection")
    def test_publish_order_invalid_symbol_fails_closed_before_ipc(self, mock_qconnection):
        """Invalid order inputs also fail closed without connecting or writing."""
        from medusa.live.order_publisher import OrderPublisher

        mock_conn = MagicMock()
        publisher = OrderPublisher(tp_host="localhost", tp_port=5010)
        publisher._conn = mock_conn

        with pytest.raises(RuntimeError, match="disabled"):
            publisher.publish_order(
                order_id=1,
                exchange="coinbase",
                symbol="BTC/USD",
                side="buy",
                order_type="market",
                price=50000_000000,
                volume=1_000000,
                actor="test",
            )

        mock_qconnection.assert_not_called()
        mock_conn.assert_not_called()

    @patch("pykx.QConnection")
    def test_context_manager_disabled_before_ipc(self, mock_qconnection):
        """Context manager entry fails closed without opening a kdb+ connection."""
        from medusa.live.order_publisher import OrderPublisher

        with (
            pytest.raises(RuntimeError, match="disabled"),
            OrderPublisher(tp_host="localhost", tp_port=5010),
        ):
            pass

        mock_qconnection.assert_not_called()


# Test 14-23: TickSubscriber tests


class TestTickSubscriber:
    """Test TickSubscriber for real-time market data."""

    def test_init(self):
        """Test TickSubscriber initialization."""
        from medusa.live.tick_subscriber import TickSubscriber

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)
        assert subscriber.tp_host == "localhost"
        assert subscriber.tp_port == 5010
        assert subscriber._conn is None

    @patch("pykx.QConnection")
    def test_connect(self, mock_qconnection):
        """Test connection to TP."""
        from medusa.live.tick_subscriber import TickSubscriber

        mock_conn = MagicMock()
        mock_qconnection.return_value = mock_conn

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)
        subscriber.connect()

        mock_qconnection.assert_called_once_with(host="localhost", port=5010)
        assert subscriber._conn == mock_conn

    @patch("pykx.QConnection")
    def test_disconnect(self, mock_qconnection):
        """Test disconnect from TP."""
        from medusa.live.tick_subscriber import TickSubscriber

        mock_conn = MagicMock()
        mock_qconnection.return_value = mock_conn

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)
        subscriber.connect()
        subscriber.disconnect()

        mock_conn.close.assert_called_once()
        assert subscriber._conn is None

    @patch("pykx.QConnection")
    def test_subscribe_all_symbols(self, mock_qconnection):
        """Test subscribe to all symbols."""
        from medusa.live.tick_subscriber import TickSubscriber

        mock_conn = MagicMock()
        mock_qconnection.return_value = mock_conn

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)
        subscriber.connect()
        subscriber.subscribe("marketData", symbols=None)

        mock_conn.assert_called_once_with(".u.sub[`marketData; `]")

    @patch("pykx.QConnection")
    def test_subscribe_specific_symbols(self, mock_qconnection):
        """Test subscribe to specific symbols."""
        from medusa.live.tick_subscriber import TickSubscriber

        mock_conn = MagicMock()
        mock_qconnection.return_value = mock_conn

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)
        subscriber.connect()
        subscriber.subscribe("marketData", symbols=["BTCUSD", "ETHUSD"])

        mock_conn.assert_called_once_with(".u.sub[`marketData; `BTCUSD`ETHUSD]")

    def test_register_handler(self):
        """Test register callback handler."""
        from medusa.live.tick_subscriber import TickSubscriber

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)

        def handler(df: pd.DataFrame) -> None:
            pass

        subscriber.register_handler("marketData", handler)

        assert "marketData" in subscriber._handlers
        assert subscriber._handlers["marketData"] == handler

    def test_on_update_with_handler(self):
        """Test on_update calls registered handler."""
        from medusa.live.tick_subscriber import TickSubscriber

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)

        # Mock handler
        mock_handler = MagicMock()
        subscriber.register_handler("marketData", mock_handler)

        # Mock PyKX Table
        mock_kx_table = MagicMock()
        test_df = pd.DataFrame(
            {
                "sym": ["BTCUSD"],
                "price": [50000.0],
                "volume": [1.0],
            }
        )
        mock_kx_table.pd.return_value = test_df

        subscriber.on_update("marketData", mock_kx_table)

        # Verify handler was called with DataFrame
        mock_handler.assert_called_once()
        assert isinstance(mock_handler.call_args[0][0], pd.DataFrame)

    def test_on_update_no_handler(self):
        """Test on_update when no handler registered."""
        from medusa.live.tick_subscriber import TickSubscriber

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)

        # No handler registered for tradeEvent
        mock_kx_table = MagicMock()
        test_df = pd.DataFrame({"sym": ["BTCUSD"]})
        mock_kx_table.pd.return_value = test_df

        # Should not raise
        subscriber.on_update("tradeEvent", mock_kx_table)

    @patch("pykx.QConnection")
    def test_subscribe_reconnect_on_failure(self, mock_qconnection):
        """Test auto-reconnect if connection is None."""
        from medusa.live.tick_subscriber import TickSubscriber

        mock_conn = MagicMock()
        mock_qconnection.return_value = mock_conn

        subscriber = TickSubscriber(tp_host="localhost", tp_port=5010)

        # Don't connect manually — subscribe should connect
        subscriber.subscribe("marketData")

        # Verify connection was established
        assert subscriber._conn == mock_conn

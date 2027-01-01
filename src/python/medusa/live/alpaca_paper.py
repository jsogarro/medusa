"""Read-only Alpaca paper account client for strategy validation."""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any, NoReturn

import pandas as pd
from loguru import logger

TradingClient: Any
GetOrdersRequest: Any
GetPortfolioHistoryRequest: Any

try:
    from alpaca.trading import TradingClient
    from alpaca.trading.requests import (
        GetOrdersRequest,
        GetPortfolioHistoryRequest,
    )

    ALPACA_TRADING_AVAILABLE = True
except ImportError:
    TradingClient = None
    GetOrdersRequest = None
    GetPortfolioHistoryRequest = None
    ALPACA_TRADING_AVAILABLE = False
    logger.warning("alpaca-py trading module not installed - AlpacaPaperClient unavailable")


_ORDER_EXECUTION_DISABLED = (
    "Direct Alpaca order submission and cancellation are disabled in Python; "
    "route paper orders through the Medusa q/Rust gateway."
)

_PAPER_BASE_URL = "https://paper-api.alpaca.markets"
_PAPER_BASE_URL_ENV_VARS = ("APCA_API_BASE_URL", "ALPACA_BASE_URL")


def _validate_paper_env() -> None:
    """Reject env overrides that contradict paper-only mode without echoing values."""
    paper = os.environ.get("ALPACA_PAPER")
    if paper is not None and paper.strip().lower() != "true":
        raise ValueError('Non-paper Alpaca configuration rejected: ALPACA_PAPER must be "true".')

    for env_key in _PAPER_BASE_URL_ENV_VARS:
        raw_url = os.environ.get(env_key)
        if raw_url is not None and raw_url.strip() not in (
            _PAPER_BASE_URL,
            f"{_PAPER_BASE_URL}/",
        ):
            raise ValueError(
                f"Non-paper Alpaca configuration rejected: {env_key} must be {_PAPER_BASE_URL}."
            )


# Alpaca's period tokens are number + D/W/M/A (A = year); "1Y" is accepted as an alias.
_PERIODS = ("1D", "1W", "1M", "3M", "1Y", "1A")


def _normalize_period(period: str) -> str:
    if period not in _PERIODS:
        raise ValueError(f"Unsupported period: {period!r}. Use one of: {list(_PERIODS)}")
    return period


class AlpacaPaperClient:
    """Read-only Alpaca paper client; order submission and cancellation fail closed."""

    def __init__(self, api_key: str | None = None, secret_key: str | None = None) -> None:
        """Initialize read-only Alpaca paper client.

        Args:
            api_key: Alpaca API key (defaults to ALPACA_API_KEY env var)
            secret_key: Alpaca secret key (defaults to ALPACA_SECRET_KEY env var)

        Raises:
            ImportError: If alpaca-py is not installed
            ValueError: If paper env overrides contradict paper mode or API keys are missing
        """
        if not ALPACA_TRADING_AVAILABLE:
            raise ImportError(
                "alpaca-py trading module not installed. Install with: pip install alpaca-py"
            )

        _validate_paper_env()

        self.api_key = api_key or os.getenv("ALPACA_API_KEY")
        self.secret_key = secret_key or os.getenv("ALPACA_SECRET_KEY")

        if not self.api_key or not self.secret_key:
            raise ValueError(
                "Alpaca API keys not found. Set ALPACA_API_KEY and ALPACA_SECRET_KEY "
                "environment variables or pass them to constructor."
            )

        # Private handle prevents callers from bypassing disabled write methods.
        self._client: Any = TradingClient(
            api_key=self.api_key,
            secret_key=self.secret_key,
            paper=True,
        )
        logger.info("Alpaca read-only paper client initialized")

    def submit_order(
        self,
        symbol: str,
        qty: float,
        side: str,
        order_type: str = "market",
        time_in_force: str = "day",
        limit_price: float | None = None,
    ) -> NoReturn:
        """Fail closed before any Alpaca SDK call; Python order placement is disabled."""
        del symbol, qty, side, order_type, time_in_force, limit_price
        raise RuntimeError(_ORDER_EXECUTION_DISABLED)

    def cancel_order(self, order_id: str) -> NoReturn:
        """Fail closed before any Alpaca SDK call; Python order cancellation is disabled."""
        del order_id
        raise RuntimeError(_ORDER_EXECUTION_DISABLED)

    def get_positions(self) -> list[dict[str, Any]]:
        """Get all open positions.

        Returns:
            List of position dictionaries
        """
        positions = self._client.get_all_positions()

        position_list = []
        for pos in positions:
            position_list.append(
                {
                    "symbol": pos.symbol,
                    "qty": float(pos.qty) if pos.qty else 0.0,
                    "side": "long" if float(pos.qty or 0) > 0 else "short",
                    "avg_entry_price": float(pos.avg_entry_price) if pos.avg_entry_price else 0.0,
                    "market_value": float(pos.market_value) if pos.market_value else 0.0,
                    "cost_basis": float(pos.cost_basis) if pos.cost_basis else 0.0,
                    "unrealized_pl": (float(pos.unrealized_pl) if pos.unrealized_pl else 0.0),
                    "unrealized_plpc": (float(pos.unrealized_plpc) if pos.unrealized_plpc else 0.0),
                    "current_price": float(pos.current_price) if pos.current_price else 0.0,
                }
            )

        logger.info(f"Retrieved {len(position_list)} positions")
        return position_list

    def get_account(self) -> dict[str, Any]:
        """Get account information.

        Returns:
            Dictionary with account details (equity, cash, buying_power, etc.)
        """
        account = self._client.get_account()

        account_dict = {
            "id": account.id,
            "status": account.status.value if account.status else None,
            "currency": account.currency,
            "cash": float(account.cash) if account.cash else 0.0,
            "portfolio_value": (float(account.portfolio_value) if account.portfolio_value else 0.0),
            "equity": float(account.equity) if account.equity else 0.0,
            "last_equity": float(account.last_equity) if account.last_equity else 0.0,
            "buying_power": float(account.buying_power) if account.buying_power else 0.0,
            "initial_margin": (float(account.initial_margin) if account.initial_margin else 0.0),
            "maintenance_margin": (
                float(account.maintenance_margin) if account.maintenance_margin else 0.0
            ),
            "daytrade_count": account.daytrade_count,
            "daytrading_buying_power": (
                float(account.daytrading_buying_power) if account.daytrading_buying_power else 0.0
            ),
        }

        logger.info(f"Account equity: ${account_dict['equity']:.2f}")
        return account_dict

    def get_portfolio_history(
        self,
        period: str = "1M",
        timeframe: str = "1D",
    ) -> pd.DataFrame:
        """Get portfolio equity history.

        Args:
            period: Time period ("1D", "1W", "1M", "3M", "1Y" or "1A")
            timeframe: Sampling interval ("1Min", "5Min", "15Min", "1H", "1D")

        Returns:
            DataFrame with columns: timestamp, equity, profit_loss, profit_loss_pct
        """
        token = _normalize_period(period).replace("1Y", "1A")
        history = self._client.get_portfolio_history(
            history_filter=GetPortfolioHistoryRequest(period=token, timeframe=timeframe)
        )

        # Convert to DataFrame
        df = pd.DataFrame(
            {
                "timestamp": [datetime.fromtimestamp(ts) for ts in history.timestamp],
                "equity": history.equity,
                "profit_loss": history.profit_loss,
                "profit_loss_pct": history.profit_loss_pct,
            }
        )

        df = df.set_index("timestamp")

        logger.info(f"Retrieved portfolio history ({period}, {len(df)} points)")
        return df

    def get_orders(
        self,
        status: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Get orders (optionally filtered by status).

        Args:
            status: Filter by status ("open", "closed", "all")
            limit: Maximum number of orders to return

        Returns:
            List of order dictionaries
        """
        from alpaca.trading.enums import QueryOrderStatus

        status_map = {
            "open": QueryOrderStatus.OPEN,
            "closed": QueryOrderStatus.CLOSED,
            "all": QueryOrderStatus.ALL,
        }

        status_enum = (
            status_map.get(status, QueryOrderStatus.ALL) if status else QueryOrderStatus.ALL
        )

        request = GetOrdersRequest(
            status=status_enum,
            limit=limit,
        )

        orders = self._client.get_orders(request)

        order_list = []
        for order in orders:
            order_list.append(
                {
                    "id": str(order.id),
                    "symbol": order.symbol,
                    "qty": float(order.qty) if order.qty else 0.0,
                    "filled_qty": float(order.filled_qty) if order.filled_qty else 0.0,
                    "side": order.side.value if order.side else None,
                    "order_type": order.order_type.value if order.order_type else None,
                    "status": order.status.value if order.status else None,
                    "created_at": order.created_at.isoformat() if order.created_at else None,
                    "filled_at": order.filled_at.isoformat() if order.filled_at else None,
                }
            )

        logger.info(f"Retrieved {len(order_list)} orders")
        return order_list

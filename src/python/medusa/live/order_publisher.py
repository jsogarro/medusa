"""Disabled Medusa tickerplant order publisher; order writes fail closed."""

from __future__ import annotations

from typing import Any, NoReturn

from loguru import logger

from medusa.utils.config import get_settings

_ORDER_PUBLISHING_DISABLED = (
    "Direct kdb+ tickerplant order writes via OrderPublisher are disabled; "
    "route paper orders through the Medusa q/Rust gateway."
)


class OrderPublisher:
    """Disabled kdb+ tickerplant order publisher; write and connect paths fail closed."""

    def __init__(
        self,
        tp_host: str | None = None,
        tp_port: int | None = None,
    ) -> None:
        config = get_settings().kdb
        self.tp_host = tp_host or config.host
        self.tp_port = tp_port or config.tp_port
        self._conn: Any = None

    def connect(self) -> NoReturn:
        """Fail closed before opening any PyKX IPC connection."""
        raise RuntimeError(_ORDER_PUBLISHING_DISABLED)

    def disconnect(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None
            logger.info("OrderPublisher disconnected from TP")

    def publish_order(
        self,
        order_id: int,
        exchange: str,
        symbol: str,
        side: str,
        order_type: str,
        price: int,
        volume: int,
        actor: str,
    ) -> NoReturn:
        """Fail closed before connecting or sending any q IPC order write."""
        del order_id, exchange, symbol, side, order_type, price, volume, actor
        raise RuntimeError(_ORDER_PUBLISHING_DISABLED)

    def __enter__(self) -> NoReturn:
        self.connect()

    def __exit__(self, *args: Any) -> None:
        self.disconnect()

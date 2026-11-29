/ Fixture with unary protected apply on a two-argument tuple.
safeCancel:{[ex;oid]
  @[.exchange.coordinator.cancelOrder; (ex; oid); {0b}]
 };

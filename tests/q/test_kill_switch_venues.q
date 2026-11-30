/ The kill switch must reach every order that may still be live, whatever id type the
/ venue uses, and must not claim success otherwise.

\l tests/q/test_framework.q
\l src/q/lib/logger.q
\l src/q/schema/types.q
\l src/q/exchange/base.q
\l src/q/exchange/registry.q
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q

/ Venue stubs: binance issues long ids, coinbase symbol ids (as Alpaca does).
/ Each records the id it is asked to cancel; cancel fails for ids in kvFail.
kvCancelled:();
kvFail:();
kvNext:100j;
kvThrowAfterAccept:0b;
kvPlaceLong:{[pair;ot;side;price;qty] kvNext+:1; `orderId`status`filled`price!(kvNext;`open;0j;price)};
kvPlaceSym:{[pair;ot;side;price;qty]
  kvNext+:1;
  if[kvThrowAfterAccept; '"timeout after accept"];
  `orderId`status`filled`price!(`$"ALP_",string kvNext;`open;0j;price)};
kvCancel:{[oid] kvCancelled::kvCancelled,enlist oid; if[any oid~/:kvFail; '"venue rejected cancel"]; `status`orderId!(`cancelled;oid)};
kvImpl:{[pl] `placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(pl;kvCancel;{x};{x};{x};{x})};

kvOrigValidate:.risk.validateOrder;
kvSetup:{
  .exchange.coordinator.init[];
  .exchange.coordinator.coordinatorMode:`live;
  .exchange.coordinator.connections:.exchange.coordinator.connections;
  `.exchange.coordinator.connections upsert ([] exchange:`binance`coinbase; connected:11b; lastHeartbeat:2#.z.p; errorCount:2#0j; lastError:(();()));
  .exchange.registry.implementations:`binance`coinbase!(kvImpl kvPlaceLong;kvImpl kvPlaceSym);
  .risk.validateOrder:{[s;p;e;sd;q;pr] (1b;`)};
  kvCancelled::(); kvFail::(); kvThrowAfterAccept::0b;
  .risk.deactivateEmergencyStop[`test];
  .risk.riskEvents:0#.risk.riskEvents;
 };
kvTeardown:{
  .risk.validateOrder:kvOrigValidate;
  .risk.deactivateEmergencyStop[`test];
  .exchange.registry.implementations:()!();
  .exchange.coordinator.init[];
 };
kvPlace:{[ex] .exchange.coordinator.placeOrderAs[`strat;ex;`BTCUSD;`limit;`buy;50000000000j;1000000j]};
kvStatus:{[oid] first exec status from .exchange.coordinator.orderRouting where orderId=oid};
kvSummary:{last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary};

/ (a) mixed id types
test_kv_mixed_id_venues_both_place:{
  kvSetup[];
  r1:kvPlace`binance;
  r2:kvPlace`coinbase;
  .test.assertEqual["binance public coordinator id is a symbol";-11h;type r1`orderId];
  .test.assertEqual["coinbase public coordinator id is a symbol";-11h;type r2`orderId];
  .test.assertEqual["long venue order id kept";-7h;type r1`exchangeOrderId];
  .test.assertEqual["symbol venue order id kept";-11h;type r2`exchangeOrderId];
  .test.assertEqual["both routing rows are open";`open`open;kvStatus each exec orderId from .exchange.coordinator.orderRouting];
  kvTeardown[];
 };

test_kv_cancel_uses_each_venues_own_id:{
  kvSetup[];
  r1:kvPlace`binance; r2:kvPlace`coinbase;
  .exchange.coordinator.cancelOrder[`binance;r1`orderId];
  .exchange.coordinator.cancelOrder[`coinbase;r2`orderId];
  .test.assertEqual["each venue received its own id, long and symbol";(r1`exchangeOrderId;r2`exchangeOrderId);kvCancelled];
  kvTeardown[];
 };

test_kv_killswitch_cancels_long_and_symbol_venues:{
  kvSetup[];
  kvPlace`binance; kvPlace`coinbase;
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["both venues cancelled";2;count kvCancelled];
  .test.assertEqual["summary: none failed";0;kvSummary[]`failed];
  .test.assertEqual["nothing left live";`symbol$();kvSummary[]`stillLive];
  kvTeardown[];
 };

/ the venue accepts and then the call throws: the pending row must still be swept
test_kv_killswitch_attempts_pending_order_after_venue_throws:{
  kvSetup[];
  kvPlace`binance;
  kvThrowAfterAccept::1b;
  r:@[kvPlace;`coinbase;{(enlist `err)!enlist x}];
  .test.assert["the placement reported its failure";`err in key r];
  .test.assertEqual["the failed placement left a pending routing row";1;count select from .exchange.coordinator.orderRouting where status=`pending];
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["the pending order was attempted too";2;kvSummary[]`attempted];
  kvTeardown[];
 };

/ (b) base cancel with a symbol id
test_kv_base_cancel_accepts_symbol_order_id:{
  kvSetup[];
  r:.exchange.cancelOrder[`coinbase;`ALP_7];
  .test.assertEqual["symbol id reached the venue";enlist `ALP_7;kvCancelled];
  .test.assertError["a non-positive long id is still rejected";{.exchange.cancelOrder[`binance;0j]}];
  kvTeardown[];
 };

/ (c) success only when everything is cancelled
test_kv_killswitch_reports_which_orders_are_still_live:{
  kvSetup[];
  r1:kvPlace`binance; r2:kvPlace`coinbase;
  kvFail::enlist r2`exchangeOrderId;
  out:.risk.activateEmergencyStop[`drawdown;`system];
  s:kvSummary[];
  .test.assertEqual["summary: one failed";1;s`failed];
  coidOf:{[ex] first exec orderId from .exchange.coordinator.orderRouting where exchange=ex};
  .test.assertEqual["the symbol-venue order is reported as still live";enlist coidOf`coinbase;s`stillLive];
  .test.assertEqual["the long-venue order is cancelled";`cancelled;kvStatus coidOf`binance];
  .test.assertEqual["the failed order is not marked cancelled";`open;kvStatus coidOf`coinbase];
  kvTeardown[];
 };

test_kv_killswitch_reports_live_orders_on_unreachable_exchange:{
  kvSetup[];
  kvPlace`binance;
  update connected:0b from `.exchange.coordinator.connections where exchange=`binance;
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["nothing could be attempted";0;kvSummary[]`attempted];
  .test.assertEqual["the order on the unreachable exchange is reported as live";1;count kvSummary[]`stillLive];
  .test.assertEqual["stillLive is a symbol list";11h;type kvSummary[]`stillLive];
  kvTeardown[];
 };

/ scope: partially_filled is cancelled, terminal states are not touched
test_kv_killswitch_cancels_partially_filled:{
  kvSetup[];
  kvPlace`binance;
  update status:`partially_filled from `.exchange.coordinator.orderRouting;
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["partially filled order cancelled";1;count kvCancelled];
  kvTeardown[];
 };

test_kv_killswitch_ignores_terminal_orders:{
  kvSetup[];
  kvPlace`binance; kvPlace`binance; kvPlace`binance;
  update status:`filled`cancelled`rejected from `.exchange.coordinator.orderRouting;
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["no cancel sent for filled/cancelled/rejected";0;count kvCancelled];
  .test.assertEqual["nothing reported live";`symbol$();kvSummary[]`stillLive];
  kvTeardown[];
 };

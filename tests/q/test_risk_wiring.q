/ Regression for #9: pre-trade risk ran only on the algo path and the post-fill hook
/ was never called, so an order placed through the exchange coordinator was neither
/ checked nor reflected in position, exposure or volume state.

\l tests/q/test_framework.q
\l src/q/schema/types.q
\l src/q/lib/logger.q
\l src/q/exchange/base.q
\l src/q/exchange/registry.q
\l src/q/exchange/stub.q
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q
\l src/q/algo/schema.q
\l src/q/algo/engine.q

rsWiringSetup:{
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[`USD`BTC!(1e9;1000.0)];
  .exchange.registry.implementations:()!();
  .exchange.registry.register[`kraken;`placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(
    .exchange.stub.placeOrder;.exchange.stub.cancel;.exchange.stub.getBalance;.exchange.stub.getOrderbook;.exchange.stub.getOpenOrders;.exchange.stub.getPosition)];
  .exchange.coordinator.init[];
  .exchange.coordinator.setMode[`paper];
  .exchange.coordinator.connect[`kraken];

  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  delete from `.risk.positionLimits;
  delete from `.risk.globalPositionLimits;
  delete from `.risk.orderSizeLimits;
  delete from `.risk.exposureLimits;
  delete from `.risk.correlationGroups;
  .risk.initRateLimits[];
  .risk.initConcentrationLimits[];
  .risk.initMarketImpact[];
  / deep book so the market impact check has data (sizes in coins)
  `.risk.orderbook insert (4#.z.p;4#`kraken;4#`BTCUSD;`ask`ask`bid`bid;200.1 200.2 199.9 199.8;1000 1000 1000 1000f;0 1 0 1i);
  / quantities and prices are fixed-point longs (1e6 per unit), so notionals are ~1e12 x larger
  .risk.setPositionLimit[`direct;`BTCUSD;100000000j;100000000j];
  .risk.setGlobalPositionLimit[`BTCUSD;1000000000j;1000000000j];
  .risk.setOrderSizeLimit[`direct;50000000j;1000000000j];
  .risk.setGlobalOrderSizeLimit[0j;100000000j];
  .risk.setExposureLimit[`kraken;1e20];
  .risk.setGlobalExposureLimit[1e21];
  .risk.updatePortfolioValue[1e21];
 }

rsWiringCleanup:{
  delete from `.risk.orderbook;
  .risk.deactivateEmergencyStop[`test];
  .risk.updatePortfolioValue[0.0];
  .exchange.coordinator.init[];
  .exchange.registry.implementations:()!();
 }

rsWirePos:{first exec currentPosition from .risk.positionLimits where strategy=`direct,sym=`BTCUSD};

test_wiring_coordinator_order_is_risk_checked_and_fill_updates_risk_state:{
  rsWiringSetup[];
  qty:.qg.toVolume[0.1];
  r:.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`limit;`buy;.qg.toPrice[200.0];qty];
  .test.assert["the order filled on the stub exchange";r[`filled]>0j];
  .test.assertEqual["position moved by the filled quantity";r`filled;rsWirePos[]];
  .test.assert["exposure moved";(first exec currentNotional from .risk.exposureLimits where exchange=`kraken)>0.0];
  .test.assertEqual["daily volume moved";r`filled;first exec dailyVolume from .risk.orderSizeLimits where strategy=`direct];
  .test.assertEqual["global position moved";r`filled;first exec currentPosition from .risk.globalPositionLimits where sym=`BTCUSD];
  rsWiringCleanup[];
 }

test_wiring_coordinator_rejects_order_breaching_position_limit:{
  rsWiringSetup[];
  .risk.setPositionLimit[`direct;`BTCUSD;10000j;10000j];
  before:count .exchange.stub.orders;
  r:@[.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`limit;`buy;.qg.toPrice[200.0];];.qg.toVolume[0.1];{x}];
  .test.assert["the order is refused";10h=type r];
  .test.assert["the refusal names the risk check";$[10h=type r;r like "Risk check failed*";0b]];
  .test.assertEqual["nothing reached the exchange";before;count .exchange.stub.orders];
  .test.assertEqual["nothing was routed";0;count .exchange.coordinator.orderRouting];
  .test.assertEqual["position unchanged";0j;rsWirePos[]];
  rsWiringCleanup[];
 }

test_wiring_coordinator_rejects_everything_under_emergency_stop:{
  rsWiringSetup[];
  .risk.activateEmergencyStop[`test;`system];
  r:@[.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`limit;`buy;.qg.toPrice[200.0];];.qg.toVolume[0.1];{x}];
  .test.assert["the order is refused during an emergency stop";r~"Risk check failed: emergencyStopActive"];
  rsWiringCleanup[];
 }

test_wiring_coordinator_rejects_unpriced_order:{
  rsWiringSetup[];
  r:@[.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`market;`buy;0Nj;];.qg.toVolume[0.1];{x}];
  .test.assert["a market order with no price and no reference price is refused by risk";r~"Risk check failed: noReferencePrice"];
  rsWiringCleanup[];
 }

/ A fill reported later (e.g. by the exchange connector) is booked once, however often reported.
test_wiring_recordFill_books_a_late_fill_exactly_once:{
  rsWiringSetup[];
  .exchange.coordinator.setMode[`dryrun];
  r:.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`limit;`buy;.qg.toPrice[100.0];.qg.toVolume[1.0]];
  .test.assertEqual["a simulated order has not moved the position";0j;rsWirePos[]];
  .exchange.coordinator.recordFill[r`orderId;.qg.toVolume[0.4];.qg.toPrice[100.0];`partially_filled];
  .test.assertEqual["a partial fill moves the position";.qg.toVolume[0.4];rsWirePos[]];
  .exchange.coordinator.recordFill[r`orderId;.qg.toVolume[0.4];.qg.toPrice[100.0];`partially_filled];
  .test.assertEqual["reporting the same cumulative fill again changes nothing";.qg.toVolume[0.4];rsWirePos[]];
  .exchange.coordinator.recordFill[r`orderId;.qg.toVolume[1.0];.qg.toPrice[100.0];`filled];
  .test.assertEqual["a larger cumulative fill books only the difference";.qg.toVolume[1.0];rsWirePos[]];
  rsWiringCleanup[];
 }

test_wiring_recordFill_unknown_order_is_an_error:{
  rsWiringSetup[];
  .test.assertEqual["an unknown order is refused";`refused;@[.exchange.coordinator.recordFill[`nosuch;1j;1j;];`filled;{`refused}]];
  rsWiringCleanup[];
 }

/ ---- algo path: one risk check (inside the coordinator), fills booked against `algo ----
rsWireAlgoParent:{
  .algo.initAlgoOrderTable[];
  .algo.initChildOrderTable[];
  `.algo.algoOrder upsert ([algoOrderId:enlist `a1] exchange:enlist `kraken; pair:enlist `BTCUSD; side:enlist `buy; targetQty:enlist .qg.toVolume[1.0]; filledQty:enlist 0j; algo:enlist `twap; algoParams:enlist ()!(); benchmark:enlist `arrival; benchmarkPrice:enlist 0Nj; status:enlist `active; startTime:enlist .z.p; endTime:enlist 0Np; createdAt:enlist .z.p; completedAt:enlist 0Np);
 }

test_wiring_algo_child_order_goes_through_coordinator_risk:{
  rsWiringSetup[];
  .risk.setPositionLimit[`algo;`BTCUSD;100000000j;100000000j];
  .risk.setOrderSizeLimit[`algo;50000000j;1000000000j];
  rsWireAlgoParent[];
  qty:.qg.toVolume[0.1];
  cid:.algo.engine.submitChildOrder[`a1;`limit;.qg.toPrice[200.0];qty];
  .test.assert["the child order was submitted";not null cid];
  .test.assertEqual["its fill moved the algo strategy's position";qty;first exec currentPosition from .risk.positionLimits where strategy=`algo,sym=`BTCUSD];
  spent:15f-.risk.globalRateLimits[`kraken]`currentTokens;
  .test.assert["only one rate-limit token was spent (not two or three)";(spent>0.5) and spent<1.5];
  rsWiringCleanup[];
 }

test_wiring_algo_slice_is_skipped_when_risk_rejects:{
  rsWiringSetup[];
  .risk.setPositionLimit[`algo;`BTCUSD;10000j;10000j];
  .risk.setOrderSizeLimit[`algo;50000000j;1000000000j];
  rsWireAlgoParent[];
  before:count .exchange.stub.orders;
  cid:.algo.engine.submitChildOrder[`a1;`limit;.qg.toPrice[200.0];.qg.toVolume[0.1]];
  .test.assert["a risk-rejected slice returns the null symbol";null cid];
  .test.assertEqual["and nothing reached the exchange";before;count .exchange.stub.orders];
  rsWiringCleanup[];
 }

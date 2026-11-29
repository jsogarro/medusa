/ Nothing evaluated the drawdown monitor, so the halt could never fire in a running
/ system. Booking a fill through the coordinator now evaluates it against the intraday
/ P&L, and onPnLUpdate (the entry point for a P&L feed) no longer activates the
/ emergency stop a second time.

\l tests/q/test_framework.q
\l src/q/schema/types.q
\l src/q/lib/logger.q
\l src/q/exchange/base.q
\l src/q/exchange/registry.q
\l src/q/exchange/stub.q
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q

rsPnlImpl:{`placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(
  .exchange.stub.placeOrder;.exchange.stub.cancel;.exchange.stub.getBalance;.exchange.stub.getOrderbook;.exchange.stub.getOpenOrders;.exchange.stub.getPosition)}

rsPnlSetup:{
  .exchange.stub.init[()!()];
  .exchange.registry.implementations:()!();
  .exchange.registry.register[`kraken;rsPnlImpl[]];
  .exchange.coordinator.init[];
  .exchange.coordinator.setMode[`dryrun];
  .exchange.coordinator.connect[`kraken];
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  .risk.setMaxDrawdown[0.15];
  .risk.initRealtimePnL[];
  delete from `.risk.positionLimits;
  delete from `.risk.globalPositionLimits;
  delete from `.risk.orderSizeLimits;
  delete from `.risk.exposureLimits;
  delete from `.risk.riskEvents;
  .risk.initRateLimits[];
  .risk.initConcentrationLimits[];
  .risk.setPositionLimit[`direct;`BTCUSD;100000000j;100000000j];
  .risk.setGlobalPositionLimit[`BTCUSD;1000000000j;1000000000j];
  .risk.setOrderSizeLimit[`direct;50000000j;1000000000j];
  .risk.setGlobalOrderSizeLimit[0j;100000000j];
  .risk.setExposureLimit[`kraken;1e20];
  .risk.setGlobalExposureLimit[1e21];
  .risk.updatePortfolioValue[1e21];
  / deep book so the market impact check has data (sizes in coins)
  `.risk.orderbook insert (4#.z.p;4#`kraken;4#`BTCUSD;`ask`ask`bid`bid;100.1 100.2 99.9 99.8;1000 1000 1000 1000f;0 1 0 1i);
 }

rsPnlCleanup:{
  delete from `.risk.orderbook;
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  .risk.setMaxDrawdown[0.2];
  .risk.initRealtimePnL[];
  .risk.updatePortfolioValue[0.0];
  .exchange.coordinator.init[];
  .exchange.registry.implementations:()!();
 }

rsPnlEvents:{[t] count select from .risk.riskEvents where eventType=t}
rsPnlStopped:{not first .risk.checkEmergencyStop[]}
rsPnlSetTotal:{[p] .risk.intradayPnL[`totalPnL]:enlist p}

/ an order booked in dryrun, then fills reported against it
rsPnlOrder:{.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`limit;`buy;.qg.toPrice[100.0];.qg.toVolume[1.0]]}

test_pnlwire_onPnLUpdate_activates_the_emergency_stop_once:{
  rsPnlSetup[];
  .risk.updatePnL[0.0];
  .test.assert["a loss inside the limit does not breach";not .risk.onPnLUpdate[-1e20]];
  .test.assert["and does not stop";not rsPnlStopped[]];
  .test.assert["a loss of 20 percent of equity breaches";.risk.onPnLUpdate[-2e20]];
  .test.assert["the emergency stop is active";rsPnlStopped[]];
  .test.assertEqual["activated exactly once";1;rsPnlEvents`emergencyStop];
  .test.assertEqual["the breach is logged once";1;rsPnlEvents`drawdownHalt];
  rsPnlCleanup[];
 }

test_pnlwire_a_further_update_while_breached_does_not_stop_again:{
  rsPnlSetup[];
  .risk.onPnLUpdate[-2e20];
  .risk.onPnLUpdate[-2.5e20];
  .test.assertEqual["still one activation after a second update";1;rsPnlEvents`emergencyStop];
  .test.assert["the halt stays on";not first .risk.checkDrawdownHalt[]];
  rsPnlCleanup[];
 }

test_pnlwire_recordFill_evaluates_the_drawdown_and_fires_when_it_should:{
  rsPnlSetup[];
  r:rsPnlOrder[];
  rsPnlSetTotal[-2e20];
  .exchange.coordinator.recordFill[r`orderId;.qg.toVolume[0.4];.qg.toPrice[100.0];`partially_filled];
  .test.assert["a fill booked at a 20 percent loss halts trading";rsPnlStopped[]];
  .test.assertEqual["once";1;rsPnlEvents`emergencyStop];
  .test.assert["the fill itself was booked";0<first exec currentPosition from .risk.positionLimits where strategy=`direct];
  rsPnlCleanup[];
 }

test_pnlwire_recordFill_does_not_fire_inside_the_limit:{
  rsPnlSetup[];
  r:rsPnlOrder[];
  rsPnlSetTotal[-1e20];
  .exchange.coordinator.recordFill[r`orderId;.qg.toVolume[0.4];.qg.toPrice[100.0];`partially_filled];
  .test.assert["a 10 percent loss is inside a 15 percent limit";not rsPnlStopped[]];
  .test.assertNear["the drawdown was evaluated";0.1;.risk.drawdownState[0]`currentDrawdown;1e-9];
  rsPnlCleanup[];
 }

test_pnlwire_recordFill_without_a_pnl_feed_books_the_fill_and_evaluates_nothing:{
  rsPnlSetup[];
  delete from `.risk.intradayPnL;
  r:rsPnlOrder[];
  .test.assert["the fill is booked";.exchange.coordinator.recordFill[r`orderId;.qg.toVolume[0.4];.qg.toPrice[100.0];`partially_filled]];
  .test.assert["no emergency stop";not rsPnlStopped[]];
  .test.assertEqual["no drawdown was recorded from a P&L that does not exist";0.0;.risk.drawdownState[0]`currentDrawdown];
  rsPnlCleanup[];
 }

/ A failing P&L evaluation must not undo a fill that already happened.
test_pnlwire_recordFill_survives_a_failing_drawdown_evaluation:{
  rsPnlSetup[];
  r:rsPnlOrder[];
  rsPnlSetTotal[-1e20];
  saved:.risk.onPnLUpdate;
  .risk.onPnLUpdate:{[p] 'boom};
  ok:.exchange.coordinator.recordFill[r`orderId;.qg.toVolume[0.4];.qg.toPrice[100.0];`partially_filled];
  .risk.onPnLUpdate:saved;
  .test.assert["the fill is still booked and reported as such";ok];
  .test.assertEqual["the failure is on the risk log";1;rsPnlEvents`pnlEvaluationFailed];
  rsPnlCleanup[];
 }

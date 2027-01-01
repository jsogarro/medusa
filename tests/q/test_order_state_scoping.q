/ Regression for #11: order lookups and updates filtered on `orderId=orderId`, which
/ compares the column with itself, so cancelling or filling one order touched all of
/ them and lookups returned the first order in the table. Each test keeps two orders
/ and asserts only the target changes.

\l tests/q/test_framework.q
\l src/q/schema/types.q
\l src/q/schema/equity.q
\l src/q/exchange/base.q
\l src/q/exchange/calendar.q
\l src/q/exchange/registry.q
\l src/q/exchange/stub.q
\l src/q/exchange/alpaca.q
\l src/q/engine/types.q
\l src/q/engine/strategy.q
\l src/q/engine/config.q
\l src/q/engine/harness.q
\l src/q/engine/orders.q
\l src/q/engine/history.q
\l src/q/engine/position.q

rsOrderStatus:{[oid] first exec status from .exchange.stub.orders where orderId=oid};

/ ---- stub exchange ----
test_ordscope_stub_cancel_only_target:{
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[enlist[`USD]!enlist 100000.0];
  o1:(.exchange.stub.submitOrder[`BTCUSD;`limit;`buy;.qg.toPrice[40.0];.qg.toVolume[0.1]])`orderId;
  o2:(.exchange.stub.submitOrder[`BTCUSD;`limit;`buy;.qg.toPrice[41.0];.qg.toVolume[0.1]])`orderId;
  .exchange.stub.cancelOrder[o1];
  .test.assertEqual["target order is cancelled";`cancelled;rsOrderStatus[o1]];
  .test.assertEqual["other order is still open";`open;rsOrderStatus[o2]];
  r:.exchange.stub.cancelOrder[o2];
  .test.assertEqual["the other order can still be cancelled afterwards";`cancelled;r`status];
 }

test_ordscope_stub_cancel_refuses_non_open_target:{
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[enlist[`USD]!enlist 100000.0];
  o1:(.exchange.stub.submitOrder[`BTCUSD;`limit;`buy;.qg.toPrice[40.0];.qg.toVolume[0.1]])`orderId;
  o2:(.exchange.stub.submitOrder[`BTCUSD;`limit;`buy;.qg.toPrice[41.0];.qg.toVolume[0.1]])`orderId;
  .exchange.stub.cancelOrder[o1];
  .test.assertEqual["cancelling an already cancelled order is refused";`refused;@[.exchange.stub.cancelOrder;o1;{`refused}]];
  .test.assertEqual["the refusal did not touch the other order";`open;rsOrderStatus[o2]];
 }

test_ordscope_stub_fill_only_target:{
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[`USD`BTC!(1e7;10.0)];
  resting:(.exchange.stub.submitOrder[`BTCUSD;`limit;`buy;.qg.toPrice[40.0];.qg.toVolume[0.1]])`orderId;
  mkt:.exchange.stub.submitOrder[`BTCUSD;`market;`buy;0Nj;1000000j];
  .test.assert["the market order traded";mkt[`filled]>0j];
  .test.assertEqual["the resting order is not filled by it";`open;rsOrderStatus[resting]];
  .test.assertEqual["the resting order has no fills";0j;first exec filled from .exchange.stub.orders where orderId=resting];
 }

/ ---- alpaca stub (explicit test double opt-in) ----
/ (orders are inserted directly: alpaca.placeOrder calls the market calendar, whose DST
/ helper does not evaluate)
test_ordscope_alpaca_cancel_only_target:{
  .exchange.alpaca.allowSyntheticStub:1b;
  res:@[{
    delete from `.exchange.alpaca.orders;
    `.exchange.alpaca.orders insert (`ALP_1;`AAPL;`limit;`buy;100000000j;1000000j;0j;`open;.z.p);
    `.exchange.alpaca.orders insert (`ALP_2;`AAPL;`limit;`buy;101000000j;1000000j;0j;`open;.z.p);
    `.exchange.alpaca.orders insert (`ALP_3;`MSFT;`limit;`buy;300000000j;1000000j;0j;`open;.z.p);
    .exchange.alpaca.cancelOrder[`ALP_1];
    st:{first exec status from .exchange.alpaca.orders where orderId=x};
    .test.assertEqual["target order is cancelled";`cancelled;st`ALP_1];
    .test.assertEqual["other AAPL order is still open";`open;st`ALP_2];
    .test.assertEqual["MSFT order is still open";`open;st`ALP_3];
    .test.assertEqual["the one open AAPL order is the untouched one";enlist `ALP_2;exec orderId from .exchange.alpaca.getOpenOrders[`AAPL]];
    .test.assertEqual["cancelling the second order works (lookup returns the right row)";`cancelled;(.exchange.alpaca.cancelOrder[`ALP_2])`status];
    ::
   };::;{[e] .exchange.alpaca.allowSyntheticStub:0b; 'e}];
  .exchange.alpaca.allowSyntheticStub:0b;
  res
 }

/ ---- engine harness / order cache ----
test_ordscope_harness_cancel_only_target:{
  orders:flip `orderId`exchange`side`price`volume`status`placedAt`filled!(`o1`o2;`ex`ex;`buy`buy;100.0 101.0;1.0 1.0;`open`open;2#.z.p;0.0 0.0);
  h:`mode`dryRunOrders!(`dryrun;orders);
  h2:.engine.harness.cancelOrder[h;`o1];
  s:exec status from h2`dryRunOrders;
  .test.assertEqual["only o1 is cancelled";`cancelled`open;s];
 }

rsOrdCache:{
  `.engine.orders.cache set 1!flip `orderId`exchange`strategyId`side`price`volume`status`filled`placedAt`lastUpdate!(
    `o1`o2`o3;`ex`ex`ex;`s1`s1`s2;`buy`buy`buy;100.0 101.0 102.0;1.0 1.0 1.0;`open`open`open;0.0 0.0 0.0;3#.z.p;3#.z.p);
 }

test_ordscope_engine_updateStatus_only_target:{
  rsOrdCache[];
  .engine.orders.updateStatus[`o1;`filled;1.0];
  c:.engine.orders.cache;
  .test.assertEqual["o1 status updated";`filled;c[`o1]`status];
  .test.assertEqual["o1 filled updated";1.0;c[`o1]`filled];
  .test.assertEqual["o2 untouched";`open;c[`o2]`status];
  .test.assertEqual["o2 filled untouched";0.0;c[`o2]`filled];
  .test.assertEqual["o3 untouched";`open;c[`o3]`status];
 }

test_ordscope_engine_remove_only_target:{
  rsOrdCache[];
  .engine.orders.remove[`o2];
  .test.assertEqual["only o2 is removed";`o1`o3;exec orderId from .engine.orders.cache];
 }

test_ordscope_engine_getCached_filters_by_strategy:{
  rsOrdCache[];
  .test.assertEqual["s1 sees only its orders";`o1`o2;exec orderId from .engine.orders.getCached[`s1]];
  .test.assertEqual["s2 sees only its order";enlist `o3;exec orderId from .engine.orders.getCached[`s2]];
 }

/ ---- engine history / position lookups ----
test_ordscope_engine_history_lookups_filter:{
  `.engine.history.cache set 1!flip `id`timestamp`exchange`asset`side`price`volume`strategyId`actor!(
    1 2 3j;3#.z.p;`ex1`ex2`ex1;`BTC`ETH`BTC;`buy`buy`sell;100.0 10.0 101.0;1.0 1.0 1.0;`s1`s2`s1;`a1`a2`a1);
  .test.assertEqual["strategy filter";1 3j;exec id from .engine.history.getStrategyTrades[`s1]];
  .test.assertEqual["actor filter";enlist 2j;exec id from .engine.history.getActorTrades[`a2]];
  .test.assertEqual["exchange filter";1 3j;exec id from .engine.history.getByExchange[`ex1]];
  .test.assertEqual["asset filter";enlist 2j;exec id from .engine.history.getByAsset[`ETH]];
 }

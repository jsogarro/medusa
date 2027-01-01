/ The concentration checks fail closed without a portfolio value and nothing ever set one,
/ so every order was rejected. The coordinator now publishes the value from the balances
/ it fetches. refreshBalance also deleted every cached currency of the exchange
/ (its where-clause compared the currency column to itself).

\l tests/q/test_framework.q
\l src/q/schema/types.q
\l src/q/lib/logger.q
\l src/q/exchange/base.q
\l src/q/exchange/registry.q
\l src/q/exchange/stub.q
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q

rsPvSaved:()!();

rsPvImpl:{`placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(
  .exchange.stub.placeOrder;.exchange.stub.cancel;.exchange.stub.getBalance;.exchange.stub.getOrderbook;.exchange.stub.getOpenOrders;.exchange.stub.getPosition)}

rsPvSetup:{
  rsPvSaved::enlist[`trade]!enlist @[get;`trade;{()}];
  `trade set ([] time:`timestamp$(); exchange:`symbol$(); sym:`symbol$(); tradeId:`symbol$(); price:`float$(); size:`float$(); side:`symbol$(); notional:`float$());
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[`USD`BTC!(5000.0;2.0)];
  .exchange.registry.implementations:()!();
  .exchange.registry.register[`kraken;rsPvImpl[]];
  .exchange.registry.register[`binance;rsPvImpl[]];
  .exchange.coordinator.init[];
  .exchange.coordinator.setMode[`paper];
  .exchange.coordinator.connect[`kraken];
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  .risk.initConcentrationLimits[];
  / deep book so the market impact check has data (sizes in coins)
  `.risk.orderbook insert (4#.z.p;4#`kraken;4#`BTCUSD;`ask`ask`bid`bid;200.1 200.2 199.9 199.8;1000 1000 1000 1000f;0 1 0 1i);
 }

rsPvCleanup:{
  delete from `.risk.orderbook;
  `trade set rsPvSaved`trade;
  .risk.deactivateEmergencyStop[`test];
  .exchange.coordinator.init[];
  .exchange.registry.implementations:()!();
  .risk.initConcentrationLimits[];
  .risk.updatePortfolioValue[0.0];
 }

rsPvValue:{first .risk.portfolioValue`totalValue}

/ risk notionals are quantity x price, both 6-decimal fixed-point, so USD x 1e12
test_pvwire_usd_balance_publishes_the_portfolio_value:{
  rsPvSetup[];
  .test.assertEqual["no value before any balance is known";0.0;rsPvValue[]];
  .exchange.coordinator.getBalance[`kraken;`USD];
  .test.assertEqual["5000 USD in risk notional units";5000e12;rsPvValue[]];
  rsPvCleanup[];
 }

test_pvwire_refreshBalance_picks_up_a_changed_balance:{
  rsPvSetup[];
  .exchange.coordinator.getBalance[`kraken;`USD];
  .exchange.stub.setBalances[`USD`BTC!(7000.0;2.0)];
  .exchange.coordinator.refreshBalance[`kraken;`USD];
  .test.assertEqual["the refreshed balance replaces the old one";7000e12;rsPvValue[]];
  rsPvCleanup[];
 }

test_pvwire_refreshBalance_leaves_the_other_currencies_cached:{
  rsPvSetup[];
  .exchange.coordinator.getBalance[`kraken;`USD];
  .exchange.coordinator.getBalance[`kraken;`BTC];
  .test.assertEqual["two cached balances";2;count .exchange.coordinator.balances];
  .exchange.coordinator.refreshBalance[`kraken;`USD];
  .test.assert["the BTC balance was not deleted";(`kraken`BTC) in key .exchange.coordinator.balances];
  .test.assertEqual["both balances are cached again";2;count .exchange.coordinator.balances];
  rsPvCleanup[];
 }

test_pvwire_other_currencies_are_valued_at_the_reference_price:{
  rsPvSetup[];
  `trade insert (.z.p;`kraken;`BTCUSD;`t1;100.0;1.0;`buy;100.0);
  .exchange.coordinator.getBalance[`kraken;`USD];
  .exchange.coordinator.getBalance[`kraken;`BTC];
  .test.assertEqual["5000 USD plus 2 BTC at 100";5200e12;rsPvValue[]];
  rsPvCleanup[];
 }

/ Holdings that cannot be valued leave the value unknown, which keeps orders refused.
test_pvwire_unpriced_holding_leaves_the_value_unknown:{
  rsPvSetup[];
  .exchange.coordinator.getBalance[`kraken;`USD];
  .exchange.coordinator.getBalance[`kraken;`BTC];
  .test.assertEqual["a BTC balance with no BTCUSD price does not publish a partial total";5000e12;rsPvValue[]];
  rsPvCleanup[];
 }

test_pvwire_unpriced_holding_on_a_fresh_start_stays_unknown_and_orders_stay_refused:{
  rsPvSetup[];
  .exchange.coordinator.getBalance[`kraken;`BTC];
  .test.assertEqual["still unset";0.0;rsPvValue[]];
  r:.risk.checkAssetConcentration[`BTCUSD;1000000j;100000000j];
  .test.assertEqual["concentration fails closed";`portfolioValueUnknown;r 1];
  rsPvCleanup[];
 }

test_pvwire_waits_for_every_connected_exchange:{
  rsPvSetup[];
  .exchange.coordinator.connect[`binance];
  .exchange.coordinator.getBalance[`kraken;`USD];
  .test.assertEqual["binance has not reported: the total is unknown";0.0;rsPvValue[]];
  .exchange.coordinator.getBalance[`binance;`USD];
  .test.assertEqual["both exchanges reported";10000e12;rsPvValue[]];
  rsPvCleanup[];
 }

test_pvwire_disconnect_forgets_the_exchange_holdings:{
  rsPvSetup[];
  .exchange.coordinator.connect[`binance];
  .exchange.coordinator.getBalance[`kraken;`USD];
  .exchange.coordinator.getBalance[`binance;`USD];
  .exchange.coordinator.disconnect[`binance];
  .test.assertEqual["only kraken holdings remain";enlist `kraken;exec exchange from .exchange.coordinator.holdings];
  rsPvCleanup[];
 }

/ A balance fetch is all it takes for an order to clear the concentration checks.
test_pvwire_order_clears_concentration_once_balances_are_known:{
  rsPvSetup[];
  delete from `.risk.positionLimits;
  delete from `.risk.globalPositionLimits;
  delete from `.risk.orderSizeLimits;
  delete from `.risk.exposureLimits;
  .risk.initRateLimits[];
  .risk.setPositionLimit[`direct;`BTCUSD;100000000j;100000000j];
  .risk.setGlobalPositionLimit[`BTCUSD;1000000000j;1000000000j];
  .risk.setOrderSizeLimit[`direct;50000000j;1000000000j];
  .risk.setGlobalOrderSizeLimit[0j;100000000j];
  .risk.setExposureLimit[`kraken;1e20];
  .risk.setGlobalExposureLimit[1e21];
  order:{.exchange.coordinator.placeOrder[`kraken;`BTCUSD;`limit;`buy;.qg.toPrice[100.0];.qg.toVolume[1.0]]};
  r:@[order;::;{x}];
  .test.assert["refused while the portfolio value is unknown";r~"Risk check failed: portfolioValueUnknown"];
  .exchange.coordinator.getBalance[`kraken;`USD];
  r:@[order;::;{x}];
  .test.assert["accepted once the balance is known";99h=type r];
  rsPvCleanup[];
 }

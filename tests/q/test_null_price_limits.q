/ Regression for #8: orders with a null or non-positive price, tiny orders, and orders
/ placed while the portfolio value is zero all slipped past the exposure and
/ concentration limits.

\l tests/q/test_framework.q
\l src/q/risk/init.q

rsNpSetup:{
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  delete from `.risk.exposureLimits;
  .risk.setExposureLimit[`binance;1000.0];
  .risk.setGlobalExposureLimit[1e9];
  .risk.initConcentrationLimits[];
  .risk.updatePortfolioValue[1000000.0];
 }

rsNpCleanup:{
  .risk.updatePortfolioValue[0.0];
  .risk.initConcentrationLimits[];
  .risk.updatePortfolioValue[0.0];
 }

/ ---- roundNotional keeps six decimals (it rounded to whole dollars) ----
test_nullprice_roundNotional_keeps_six_decimals:{
  .test.assertEqual["0.4 stays 0.4";0.4;.risk.roundNotional[0.4]];
  .test.assertEqual["1.6 stays 1.6";1.6;.risk.roundNotional[1.6]];
  .test.assertEqual["rounds half up at the sixth decimal";1.234568;.risk.roundNotional[1.2345678]];
  .test.assertEqual["whole dollars are unchanged";250.0;.risk.roundNotional[250.0]];
  .test.assertEqual["a notional too large to scale is returned as is, not nulled";2e13;.risk.roundNotional[2e13]];
  .test.assertEqual["fixed-point long notionals survive";20000000000000.0;.risk.roundNotional[20000000000000j]];
 }

test_nullprice_small_fills_accumulate:{
  rsNpSetup[];
  do[10;.risk.updateExposure[`binance;`BTCUSD;1.0;0.4]];
  .test.assertNear["ten 0.4 USD fills are 4 USD, not 0";4.0;.risk.exposureLimits[`binance]`currentNotional;1e-9];
  rsNpCleanup[];
 }

/ ---- exposure limit ----
test_nullprice_exposure_rejects_unpriced_order:{
  rsNpSetup[];
  r:.risk.checkExposureLimit[`binance;1.0;0n];
  .test.assert["null price is rejected";not r 0];
  .test.assertEqual["reason";`invalidPrice;r 1];
  .test.assertEqual["zero price reason";`invalidPrice;.risk.checkExposureLimit[`binance;1.0;0.0] 1];
  .test.assertEqual["negative price reason";`invalidPrice;.risk.checkExposureLimit[`binance;1.0;-5.0] 1];
  rsNpCleanup[];
 }

test_nullprice_exposure_limit_fires_and_does_not:{
  rsNpSetup[];
  .test.assert["a priced order inside the limit passes";first .risk.checkExposureLimit[`binance;1.0;500.0]];
  r:.risk.checkExposureLimit[`binance;1.0;1500.0];
  .test.assert["a priced order over the limit is rejected";not r 0];
  .test.assertEqual["reason";`exchangeExposureLimitExceeded;r 1];
  rsNpCleanup[];
 }

/ ---- concentration ----
test_nullprice_concentration_rejects_unpriced_order:{
  rsNpSetup[];
  e:.risk.checkExchangeConcentration[`binance;1.0;0n];
  a:.risk.checkAssetConcentration[`BTCUSD;1.0;0n];
  .test.assert["exchange check rejects a null price";not e 0];
  .test.assertEqual["exchange reason";`invalidPrice;e 1];
  .test.assert["asset check rejects a null price";not a 0];
  .test.assertEqual["asset reason";`invalidPrice;a 1];
  rsNpCleanup[];
 }

test_nullprice_concentration_fails_closed_without_portfolio_value:{
  rsNpSetup[];
  .risk.updatePortfolioValue[0.0];
  e:.risk.checkExchangeConcentration[`binance;1.0;100.0];
  a:.risk.checkAssetConcentration[`BTCUSD;1.0;100.0];
  .test.assert["exchange check rejects with no portfolio value";not e 0];
  .test.assertEqual["exchange reason";`portfolioValueUnknown;e 1];
  .test.assert["asset check rejects with no portfolio value";not a 0];
  .test.assertEqual["asset reason";`portfolioValueUnknown;a 1];
  rsNpCleanup[];
 }

test_nullprice_concentration_still_passes_when_configured:{
  rsNpSetup[];
  .test.assert["small exchange order passes";first .risk.checkExchangeConcentration[`binance;1.0;10000.0]];
  .test.assert["small asset order passes";first .risk.checkAssetConcentration[`BTCUSD;1.0;10000.0]];
  .test.assert["order over the exchange limit is rejected";not first .risk.checkExchangeConcentration[`binance;1.0;500000.0]];
  rsNpCleanup[];
 }

/ ---- the pipeline rejects before spending a rate-limit token ----
test_nullprice_validateOrder_rejects_unpriced_before_rate_limit:{
  / a null price is a market order: with no reference price in the market data it is refused
  rsNpSetup[];
  .risk.initRateLimits[];
  before:.risk.globalRateLimits[`binance]`currentTokens;
  r:.risk.validateOrder[`stratNp;`BTCUSD;`binance;`buy;1.0;0n];
  .test.assert["validateOrder rejects a null price with no reference price";not r 0];
  .test.assertEqual["reason";`noReferencePrice;r 1];
  .test.assertEqual["no rate-limit token was spent";before;.risk.globalRateLimits[`binance]`currentTokens];
  rsNpCleanup[];
 }

/ ---- .money.mul no longer multiplies by a null ----
test_nullprice_money_mul_rejects_null:{
  .test.assertError["a null multiplier is an error";{.money.mul[.money.new[1.0;`USD];0n]}];
  .test.assertError["a null divisor is an error";{.money.div[.money.new[1.0;`USD];0n]}];
  .test.assertEqual["a real multiplier still works";2.0;.money.mul[.money.new[1.0;`USD];2.0]`amount];
 }

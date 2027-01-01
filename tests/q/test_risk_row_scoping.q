/ Regression for #1 (and #6, #33): inside a qSQL where-clause a column name shadows
/ a function parameter of the same name, so `where strategy=strategy` is true for
/ every row. Each test keeps two rows, acts on one, and asserts the other is untouched.

\l tests/q/test_framework.q
\l src/q/risk/init.q

/ ---- helpers (parameters deliberately do not reuse column names) ----
rsPos:{[s;sy] first exec currentPosition from .risk.positionLimits where strategy=s,sym=sy};
rsGlobalPos:{[sy] first exec currentPosition from .risk.globalPositionLimits where sym=sy};

rsResetPositions:{
  delete from `.risk.positionLimits;
  delete from `.risk.globalPositionLimits;
 };

/ ---- positionLimits.q ----
test_rowscope_updatePosition:{
  rsResetPositions[];
  .risk.setPositionLimit[`s1;`MSFT;1000j;1000j];
  .risk.setPositionLimit[`s1;`AAPL;1000j;1000j];
  .risk.setGlobalPositionLimit[`MSFT;1000j;1000j];
  .risk.setGlobalPositionLimit[`AAPL;1000j;1000j];
  .risk.updatePosition[`s1;`MSFT;900j];
  .risk.updatePosition[`s1;`AAPL;-900j];
  .test.assertEqual["strategy MSFT position is only its own fill";900j;rsPos[`s1;`MSFT]];
  .test.assertEqual["strategy AAPL position is only its own fill";-900j;rsPos[`s1;`AAPL]];
  .test.assertEqual["global MSFT position is only its own fill";900j;rsGlobalPos[`MSFT]];
  .test.assertEqual["global AAPL position is only its own fill";-900j;rsGlobalPos[`AAPL]];
 }

/ After +900 MSFT / -900 AAPL, a further +200 MSFT must be rejected (900+200 > 1000)
/ and a small order must still pass. With the shared-row bug every row nets to 0 and
/ the +200 passes.
test_rowscope_positionLimit_fires_and_does_not:{
  rsResetPositions[];
  .risk.setPositionLimit[`s1;`MSFT;1000j;1000j];
  .risk.setPositionLimit[`s1;`AAPL;1000j;1000j];
  .risk.setGlobalPositionLimit[`MSFT;5000j;5000j];
  .risk.setGlobalPositionLimit[`AAPL;5000j;5000j];
  .risk.updatePosition[`s1;`MSFT;900j];
  .risk.updatePosition[`s1;`AAPL;-900j];
  .test.assert["order breaching the MSFT limit is rejected";not first .risk.checkPositionLimit[`s1;`MSFT;`buy;200j]];
  .test.assertEqual["reason is the strategy long limit";`strategyLongLimitExceeded;.risk.checkPositionLimit[`s1;`MSFT;`buy;200j] 1];
  .test.assert["order inside the limit passes";first .risk.checkPositionLimit[`s1;`MSFT;`buy;50j]];
  .test.assert["selling MSFT back down passes";first .risk.checkPositionLimit[`s1;`MSFT;`sell;900j]];
 }

test_rowscope_setPositionLimit_update_only_target:{
  rsResetPositions[];
  .risk.setPositionLimit[`s1;`MSFT;1000j;1000j];
  .risk.setPositionLimit[`s1;`AAPL;1000j;1000j];
  .risk.setPositionLimit[`s1;`MSFT;2000j;300j];
  .test.assertEqual["target long limit updated";2000j;.risk.positionLimits[(`s1;`MSFT)]`maxLongQty];
  .test.assertEqual["target short limit updated";300j;.risk.positionLimits[(`s1;`MSFT)]`maxShortQty];
  .test.assertEqual["other row long limit untouched";1000j;.risk.positionLimits[(`s1;`AAPL)]`maxLongQty];
  .test.assertEqual["other row short limit untouched";1000j;.risk.positionLimits[(`s1;`AAPL)]`maxShortQty];
 }

test_rowscope_adjustPositionLimit_uses_target_position:{
  rsResetPositions[];
  .risk.setPositionLimit[`s1;`MSFT;1000j;1000j];
  .risk.setPositionLimit[`s1;`AAPL;1000j;1000j];
  .risk.setGlobalPositionLimit[`MSFT;5000j;5000j];
  .risk.setGlobalPositionLimit[`AAPL;5000j;5000j];
  .risk.updatePosition[`s1;`MSFT;900j];
  / AAPL is flat, so tightening it to 100 is fine; MSFT holds 900, so tightening it to 100 is not.
  .test.assert["flat symbol can be tightened";.risk.adjustPositionLimit[`s1;`AAPL;100j;100j;`ops]];
  .test.assertEqual["only AAPL limit changed";100j;.risk.positionLimits[(`s1;`AAPL)]`maxLongQty];
  .test.assertEqual["MSFT limit untouched";1000j;.risk.positionLimits[(`s1;`MSFT)]`maxLongQty];
  .test.assert["symbol holding 900 cannot be tightened to 100";not .risk.adjustPositionLimit[`s1;`MSFT;100j;100j;`ops]];
  .test.assertEqual["MSFT limit still untouched after refusal";1000j;.risk.positionLimits[(`s1;`MSFT)]`maxLongQty];
 }

/ ---- exposureLimits.q ----
test_rowscope_updateExposure:{
  delete from `.risk.exposureLimits;
  .risk.setGlobalExposureLimit[1e9];
  .risk.setExposureLimit[`binance;1e6];
  .risk.setExposureLimit[`coinbase;1e6];
  .risk.updateExposure[`binance;`BTCUSD;2.0;1000.0];
  .test.assertEqual["binance exposure is its own fill";2000.0;.risk.exposureLimits[`binance]`currentNotional];
  .test.assertEqual["coinbase exposure untouched";0.0;.risk.exposureLimits[`coinbase]`currentNotional];
 }

/ ---- orderSizeLimits.q (#1 and #33) ----
test_rowscope_setOrderSizeLimit_maps_arguments:{
  delete from `.risk.orderSizeLimits;
  .risk.setOrderSizeLimit[`s1;10j;1000j];
  row:.risk.orderSizeLimits[`s1];
  .test.assertEqual["maxOrderQty is the second argument";10j;row`maxOrderQty];
  .test.assertEqual["maxDailyVolume is the third argument";1000j;row`maxDailyVolume];
  .test.assertEqual["minOrderQty is not taken from an argument";0j;row`minOrderQty];
  .test.assertEqual["dailyVolume starts at zero";0j;row`dailyVolume];
 }

test_rowscope_updateDailyVolume:{
  delete from `.risk.orderSizeLimits;
  .risk.setOrderSizeLimit[`s1;100j;1000j];
  .risk.setOrderSizeLimit[`s2;100j;1000j];
  .risk.updateDailyVolume[`s1;950j];
  .test.assertEqual["s1 volume is its own";950j;.risk.orderSizeLimits[`s1]`dailyVolume];
  .test.assertEqual["s2 volume untouched";0j;.risk.orderSizeLimits[`s2]`dailyVolume];
 }

test_rowscope_dailyVolumeCap_fires_and_does_not:{
  delete from `.risk.orderSizeLimits;
  .risk.setOrderSizeLimit[`s1;100j;1000j];
  .risk.setOrderSizeLimit[`s2;100j;1000j];
  .risk.setGlobalOrderSizeLimit[0j;100000j];
  .risk.updateDailyVolume[`s1;950j];
  r:.risk.checkOrderSizeLimit[`s1;60j];
  .test.assert["s1 is capped by its daily volume";not r 0];
  .test.assertEqual["reason is the strategy daily volume";`strategyDailyVolumeExceeded;r 1];
  .test.assert["s2 has used none of its daily volume";first .risk.checkOrderSizeLimit[`s2;60j]];
  .test.assert["a single order above the per-order max is rejected";not first .risk.checkOrderSizeLimit[`s2;101j]];
  .test.assertEqual["reason is the per-order max";`aboveMaxOrderSize;.risk.checkOrderSizeLimit[`s2;101j] 1];
 }

/ ---- rateLimiting.q ----
test_rowscope_rateLimit_consumes_only_target:{
  .risk.initRateLimits[];
  r:.risk.checkRateLimit[`binance;`BTCUSD];
  .test.assert["request within the bucket is allowed";r 0];
  .test.assert["binance spent a token";(.risk.globalRateLimits[`binance]`currentTokens)<19.5];
  .test.assertEqual["coinbase bucket untouched";30.0;.risk.globalRateLimits[`coinbase]`currentTokens];
  .test.assertEqual["kraken bucket untouched";15.0;.risk.globalRateLimits[`kraken]`currentTokens];
 }

test_rowscope_rateLimit_fires_when_empty_only_for_target:{
  .risk.initRateLimits[];
  update currentTokens:0.0,maxRate:0.0 from `.risk.globalRateLimits where exchange=`binance;
  .test.assert["empty binance bucket rejects";not first .risk.checkRateLimit[`binance;`BTCUSD]];
  .test.assertEqual["reason is rateLimitExceeded";`rateLimitExceeded;.risk.checkRateLimit[`binance;`BTCUSD] 1];
  .test.assert["coinbase is unaffected";first .risk.checkRateLimit[`coinbase;`BTCUSD]];
 }

/ ---- circuitBreaker.q (the trip path is covered in test_circuit_breaker_trip.q, #6) ----
rsBreakerSetup:{[strats;threshold;base;maxp]
  .risk.initCircuitBreakers[];
  {[t;b;m;st]
    `.risk.circuitBreakerConfig upsert ([] strategy:enlist st; consecutiveLossThreshold:enlist `int$t; basePauseDuration:enlist `int$b; maxPauseDuration:enlist `int$m);
    `.risk.circuitBreakerState upsert ([] strategy:enlist st; consecutiveLosses:enlist 0i; breachCount:enlist 0i; active:enlist 0b; pausedUntil:enlist 0Np; lastTradeResult:enlist `; lastUpdate:enlist .z.p);
  }[threshold;base;maxp] each strats;
 }

test_rowscope_breaker_loss_count_only_target:{
  rsBreakerSetup[`sA`sB;3;300;3600];
  .risk.recordTradeResult[`sA;-1.0];
  .test.assertEqual["sA counted its loss";1i;.risk.circuitBreakerState[`sA]`consecutiveLosses];
  .test.assertEqual["sB counted nothing";0i;.risk.circuitBreakerState[`sB]`consecutiveLosses];
  .test.assertEqual["sA last result";`loss;.risk.circuitBreakerState[`sA]`lastTradeResult];
  .test.assertEqual["sB last result untouched";`;.risk.circuitBreakerState[`sB]`lastTradeResult];
  .test.assert["one loss below the threshold does not trip";not .risk.circuitBreakerState[`sA]`active];
 }

test_rowscope_breaker_resume_only_target:{
  rsBreakerSetup[`sA`sB;1;300;3600];
  update active:1b,pausedUntil:.z.p+3600000000000 from `.risk.circuitBreakerState;
  .risk.resumeCircuitBreaker[`sA];
  .test.assert["sA resumed";not .risk.circuitBreakerState[`sA]`active];
  .test.assert["sB still paused";.risk.circuitBreakerState[`sB]`active];
 }

/ ---- concentrationLimits.q ----
test_rowscope_updateConcentration:{
  .risk.initConcentrationLimits[];
  .risk.updatePortfolioValue[1000000.0];
  .risk.updateConcentration[`binance;`BTCUSD;1.0;10000.0];
  .test.assertEqual["binance concentration is its own fill";10000.0;.risk.exchangeConcentration[`binance]`currentValue];
  .test.assertEqual["coinbase concentration untouched";0.0;.risk.exchangeConcentration[`coinbase]`currentValue];
  .test.assertEqual["BTCUSD concentration is its own fill";10000.0;.risk.assetConcentration[`BTCUSD]`currentValue];
  .test.assertEqual["ETHUSD concentration untouched";0.0;.risk.assetConcentration[`ETHUSD]`currentValue];
 }

/ ---- marketImpact.q ----
test_rowscope_bookDepth_filters_exchange_and_sym:{
  .risk.initMarketImpact[];
  `.risk.orderbook insert (.z.p;`binance;`BTCUSD;`ask;100.0;5.0;0i);
  `.risk.orderbook insert (.z.p;`coinbase;`BTCUSD;`ask;100.0;50.0;0i);
  `.risk.orderbook insert (.z.p;`binance;`ETHUSD;`ask;10.0;500.0;0i);
  .test.assertEqual["depth sees only binance BTCUSD";50.0;.risk.calcBookDepth[`binance;`BTCUSD;`buy;10.0]];
  liq:.risk.getBookLiquidity[`binance;`BTCUSD];
  .test.assertEqual["liquidity ask depth is only binance BTCUSD";5.0;liq`askDepth];
 }

/ ---- correlationLimits.q ----
test_rowscope_correlation_group_updates_only_target:{
  .risk.initCorrelationGroups[];
  delete from `.risk.correlationGroups;
  `.risk.correlationGroups upsert ([] groupId:`gA`gB; members:(enlist `BTCUSD;enlist `ETHUSD); maxExposure:1e6 1e6; currentExposure:0.0 0.0; lastUpdate:2#.z.p);
  .risk.updateCorrelationExposure[`BTCUSD;1.0;10000.0];
  .test.assertEqual["gA exposure is its own fill";10000.0;.risk.correlationGroups[`gA]`currentExposure];
  .test.assertEqual["gB exposure untouched";0.0;.risk.correlationGroups[`gB]`currentExposure];
  .risk.setCorrelationGroupLimit[`gA;5e5];
  .test.assertEqual["gA limit set";5e5;.risk.correlationGroups[`gA]`maxExposure];
  .test.assertEqual["gB limit untouched";1e6;.risk.correlationGroups[`gB]`maxExposure];
 }

/ ---- alertEngine.q ----
test_rowscope_alertRule_toggle_only_target:{
  .risk.initAlertEngine[];
  a:.risk.registerAlertRule[`ruleA;`drawdown;`gt;0.1;`critical];
  b:.risk.registerAlertRule[`ruleB;`drawdown;`gt;0.2;`warning];
  .risk.setAlertRuleEnabled[a;0b];
  .risk.updateAlertThreshold[b;0.5];
  .test.assert["ruleA disabled";not .risk.alertRules[a]`enabled];
  .test.assert["ruleB still enabled";.risk.alertRules[b]`enabled];
  .test.assertEqual["ruleA threshold untouched";0.1;.risk.alertRules[a]`threshold];
  .test.assertEqual["ruleB threshold updated";0.5;.risk.alertRules[b]`threshold];
 }

/ ---- pnlAttribution.q ----
test_rowscope_pnlAttribution_aggregates_only_target:{
  .risk.initPnLAttribution[];
  `.risk.fillsAttributed insert (.z.p;`sA;`binance;`BTCUSD;`buy;1.0;100.0;`arb;`us;10.0);
  `.risk.fillsAttributed insert (.z.p;`sB;`coinbase;`BTCUSD;`buy;1.0;100.0;`mm;`asia;-4.0);
  .risk.updateStrategyPnL[`sA];
  .risk.updateExchangePnL[`coinbase];
  .test.assertEqual["strategy P&L sums only its own fills";10.0;first exec totalPnL from .risk.pnlByStrategy where strategy=`sA];
  .test.assertEqual["exchange P&L sums only its own fills";-4.0;first exec totalPnL from .risk.pnlByExchange where exchange=`coinbase];
 }

/ ---- settlement.q ----
test_rowscope_unsettledCash_updates_only_target_date:{
  delete from `.risk.unsettledCash;
  d1:2026.04.06;
  d2:2026.04.07;
  .risk.updateUnsettledCash[d1;100.0];
  .risk.updateUnsettledCash[d2;200.0];
  .risk.updateUnsettledCash[d1;50.0];
  .test.assertEqual["d1 accumulates its own cash";150.0;first exec totalUnsettled from .risk.unsettledCash where settleDate=d1];
  .test.assertEqual["d2 untouched by d1 updates";200.0;first exec totalUnsettled from .risk.unsettledCash where settleDate=d2];
 }

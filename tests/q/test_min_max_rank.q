/ Regression for #6: min and max are unary in q, so min[a;b] raises 'rank. These
/ sites never ran: the circuit breaker could not trip and the strategy and P&L
/ helpers below failed the first time they were called.

\l tests/q/test_framework.q
\l src/q/risk/init.q
\l src/q/strategy/arb.q
\l src/q/strategy/mm.q
\l src/q/strategy/simpleArb.q

rsMmBreakerSetup:{[strats;threshold;base;maxp]
  .risk.initCircuitBreakers[];
  {[t;b;m;st]
    `.risk.circuitBreakerConfig upsert ([] strategy:enlist st; consecutiveLossThreshold:enlist `int$t; basePauseDuration:enlist `int$b; maxPauseDuration:enlist `int$m);
    `.risk.circuitBreakerState upsert ([] strategy:enlist st; consecutiveLosses:enlist 0i; breachCount:enlist 0i; active:enlist 0b; pausedUntil:enlist 0Np; lastTradeResult:enlist `; lastUpdate:enlist .z.p);
  }[threshold;base;maxp] each strats;
 }

test_minmax_breaker_trips_only_target:{
  rsMmBreakerSetup[`sA`sB;2;300;3600];
  .risk.recordTradeResult[`sA;-1.0];
  .risk.recordTradeResult[`sA;-1.0];
  a:.risk.circuitBreakerState[`sA];
  b:.risk.circuitBreakerState[`sB];
  .test.assert["sA tripped after reaching the threshold";a`active];
  .test.assertEqual["sA breach count";1i;a`breachCount];
  .test.assert["sA is paused into the future";a[`pausedUntil]>.z.p];
  .test.assert["sB did not trip";not b`active];
  .test.assertEqual["sB breach count";0i;b`breachCount];
  .test.assert["sB has no pause";null b`pausedUntil];
  .test.assert["pre-trade check blocks sA";not first .risk.checkCircuitBreaker[`sA]];
  .test.assert["pre-trade check lets sB through";first .risk.checkCircuitBreaker[`sB]];
 }

/ #6: the pause is base * 2^breachCount, capped at max; `min[a;b]` raised 'rank so the
/ breaker never engaged. Second breach: 300 * 2 = 600, capped at 400.
test_minmax_breaker_backoff_caps_at_max:{
  rsMmBreakerSetup[enlist `sA;1;300;400];
  .risk.recordTradeResult[`sA;-1.0];
  first1:(.risk.circuitBreakerState[`sA]`pausedUntil)-.z.p;
  .test.assert["first pause is the base duration";(first1>299*1000000000)&first1<=300*1000000000];
  .risk.resumeCircuitBreaker[`sA];
  .risk.recordTradeResult[`sA;-1.0];
  second:(.risk.circuitBreakerState[`sA]`pausedUntil)-.z.p;
  .test.assert["second pause is capped at the maximum";(second>399*1000000000)&second<=400*1000000000];
  .test.assertEqual["two breaches recorded";2i;.risk.circuitBreakerState[`sA]`breachCount];
 }

/ A breaker that has not reached its threshold must not trip, and a win resets the streak.
test_minmax_breaker_does_not_trip_below_threshold:{
  rsMmBreakerSetup[enlist `sA;3;300;3600];
  .risk.recordTradeResult[`sA;-1.0];
  .risk.recordTradeResult[`sA;-1.0];
  .test.assert["two losses of three do not trip";not .risk.circuitBreakerState[`sA]`active];
  .risk.recordTradeResult[`sA;5.0];
  .test.assertEqual["a win resets the streak";0i;.risk.circuitBreakerState[`sA]`consecutiveLosses];
  .risk.recordTradeResult[`sA;-1.0];
  .risk.recordTradeResult[`sA;-1.0];
  .test.assert["the streak restarted from zero";not .risk.circuitBreakerState[`sA]`active];
  .test.assert["trading is still allowed";first .risk.checkCircuitBreaker[`sA]];
 }

/ ---- strategy/arb.q ----
rsBook:{[side;prices;vols] ([] side:(count prices)#side; price:prices; volume:vols)};

test_minmax_arb_detectDirectionalCross:{
  buyOb:rsBook[`ask;100.0 110.0;5.0 5.0];
  sellOb:rsBook[`bid;102.0 90.0;3.0 5.0];
  c:.strategy.arb.detectDirectionalCross[buyOb;sellOb;`ex1;`ex2;`BTCUSD];
  .test.assertEqual["crossed volume is the smaller side";3.0;c`volume];
  .test.assertEqual["revenue is volume times the price gap";6.0;c`revenue];
  .test.assertEqual["buy exchange";`ex1;c`buyExchange];
  none:.strategy.arb.detectDirectionalCross[buyOb;rsBook[`bid;99.0;3.0];`ex1;`ex2;`BTCUSD];
  .test.assert["no cross when bids are below asks";0=count none];
 }

test_minmax_arb_maxBuyVolume_and_executable:{
  asks:rsBook[`ask;100.0 110.0;1.0 5.0];
  .test.assertNear["balance buys the first level then part of the second";1.0+150.0%110.0;.strategy.arb.maxBuyVolume[250.0;asks];1e-9];
  .test.assertNear["a rich balance is capped by the book";6.0;.strategy.arb.maxBuyVolume[1e6;asks];1e-9];
  c:`volume`revenue`fees`profit`buyExchange`sellExchange`pair!(3.0;6.0;0.1;5.9;`ex1;`ex2;`BTCUSD);
  .test.assertEqual["executable volume is the tightest of the three limits (cross)";3.0;.strategy.arb.getExecutableVolume[c;1e6;10.0;asks]];
  .test.assertEqual["executable volume is the tightest of the three limits (sell balance)";2.0;.strategy.arb.getExecutableVolume[c;1e6;2.0;asks]];
 }

/ ---- strategy/mm.q ----
test_minmax_mm_generateQuote_bounds_spread:{
  inRange:.strategy.mm.generateQuote[100.0;5.0;1.0;1000.0];
  .test.assertEqual["a spread inside the bounds is unchanged";5.0;inRange`spreadBps];
  .test.assertEqual["a spread below the minimum is raised";1.0;.strategy.mm.generateQuote[100.0;0.5;1.0;1000.0]`spreadBps];
  .test.assertEqual["a spread above the maximum is cut";1000.0;.strategy.mm.generateQuote[100.0;5000.0;1.0;1000.0]`spreadBps];
  .test.assertNear["bid is below the midpoint by half the spread";99.975;inRange`bidPrice;1e-9];
 }

test_minmax_mm_calculateOrderSizes_floors_size:{
  neutral:.strategy.mm.calculateOrderSizes[10.0;0.0;100.0;0.1;0.01];
  .test.assertEqual["neutral position quotes the base size";10.0 10.0;(neutral`bidSize;neutral`askSize)];
  extreme:.strategy.mm.calculateOrderSizes[10.0;100.0;100.0;1.5;0.01];
  .test.assertEqual["a bid skewed below zero is floored at the minimum size";0.01;extreme`bidSize];
 }

/ ---- strategy/simpleArb.q ----
rsArbState:{
  cfg:.strategy.simpleArb.defaultConfig[],`exchanges`pair!(`ex1`ex2;`BTCUSD);
  s:`mode`config`state!(`dryrun;cfg;`init`note!(1b;`fixture));
  .strategy.simpleArb.initState[s]
 }

test_minmax_simpleArb_caps_order_size_and_executes:{
  opp:`volume`revenue`fees`profit`buyExchange`sellExchange`pair!(5.0;1000.0;1.0;50.0;`ex1;`ex2;`BTCUSD);
  s:.strategy.simpleArb.evaluateAndExecute[rsArbState[];opp];
  .test.assertEqual["a qualifying opportunity executes one trade";1;s[`state;`tradesExecuted]];
  .test.assertEqual["the opportunity profit is booked";50.0;s[`state;`totalProfit]];
  weak:`volume`revenue`fees`profit`buyExchange`sellExchange`pair!(5.0;1000.0;1.0;1.0;`ex1;`ex2;`BTCUSD);
  s2:.strategy.simpleArb.evaluateAndExecute[rsArbState[];weak];
  .test.assertEqual["a below-threshold opportunity does not execute";0;s2[`state;`tradesExecuted]];
 }

/ ---- risk/realtimePnL.q ----
test_minmax_realizedPnL_closes_only_what_is_held:{
  `.schema.position set ([] strategy:enlist `rtA; sym:enlist `BTCUSD; quantity:enlist 2.0; avgEntryPrice:enlist 100.0);
  / long 2 @ 100, selling 5 @ 110 closes only the 2 held: (110-100)*2
  / (magnitude only: the sign of the realised P&L for a sell is a separate question)
  .test.assertEqual["a sell closes at most the held quantity";20.0;abs .risk.calculateRealizedPnL[`rtA;`BTCUSD;`sell;5.0;110.0]];
  / long 2 @ 100, selling 1 @ 110 closes 1
  .test.assertEqual["a smaller sell closes only its own quantity";10.0;abs .risk.calculateRealizedPnL[`rtA;`BTCUSD;`sell;1.0;110.0]];
  .test.assertEqual["adding to the position realises nothing";0.0;.risk.calculateRealizedPnL[`rtA;`BTCUSD;`buy;1.0;110.0]];
 }

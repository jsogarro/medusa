/ Tests for Market Impact Module

\l src/q/risk/init.q
\l tests/q/test_framework.q

/ ═══════════════════════════════════════════════════════════════════
/ Market Impact Tests
/ ═══════════════════════════════════════════════════════════════════

-1 "\n=== MARKET IMPACT TESTS ===";

/ Test 1: Initialization
test_marketImpact_init:{[]
  .risk.initMarketImpact[];

  / Check default limits exist
  .test.assert["impactLimits initialized"; 4 = count .risk.impactLimits];
  .test.assert["binance BTCUSD in limits"; (`binance;`BTCUSD) in key .risk.impactLimits];
  .test.assertEqual["BTCUSD warn threshold"; 5.0; first exec warnPct from .risk.impactLimits where exchange=`binance, sym=`BTCUSD];
  .test.assertEqual["BTCUSD reject threshold"; 10.0; first exec rejectPct from .risk.impactLimits where exchange=`binance, sym=`BTCUSD];

  / Check orderbook initialized
  .test.assert["orderbook table exists"; .Q.qt .risk.orderbook];
  tmiRestore[];
 };

/ Test 2: Set market impact limit
test_marketImpact_setLimit:{[]
  .risk.initMarketImpact[];

  / Set custom limit
  .risk.setMarketImpactLimit[`kraken;`ADAUSD;3.0;8.0];

  / Verify it was set
  .test.assert["Custom limit exists"; (`kraken;`ADAUSD) in key .risk.impactLimits];
  .test.assertEqual["Custom warn pct"; 3.0; first exec warnPct from .risk.impactLimits where exchange=`kraken, sym=`ADAUSD];
  .test.assertEqual["Custom reject pct"; 8.0; first exec rejectPct from .risk.impactLimits where exchange=`kraken, sym=`ADAUSD];
  tmiRestore[];
 };

/ Each test resets the impact tables and loads its own book. Hand the state found at
/ load back afterwards so it cannot leak into other files.
tmiSaved:(.risk.impactLimits;.risk.orderbook;.risk.impactEvents);
tmiRestore:{.risk.impactLimits:tmiSaved 0; .risk.orderbook:tmiSaved 1; .risk.impactEvents:tmiSaved 2};

/ Book rows: (time;exchange;sym;side;price;size;level) for one exchange/sym/side
tmiBook:{[ex;sy;sd;px;sz]
  n:count sz;
  `.risk.orderbook insert (n#.z.p;n#ex;n#sy;n#sd;px;sz;`int$til n)};

/ Test 3: no book data -> fail closed
test_marketImpact_noData_rejects:{[]
  .risk.initMarketImpact[];
  result:.risk.checkMarketImpact[`binance;`BTCUSD;`buy;1.0;50000.0];
  .test.assert["Check rejects without orderbook"; not result 0];
  .test.assertEqual["Reason is noBookData"; `noBookData; result 1];
  tmiRestore[];
 };

/ Book for another symbol or the other side of the book is no book data either
test_marketImpact_noData_otherBookRejects:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`ETHUSD;`ask;3000 3001f;10 10f];
  tmiBook[`binance;`BTCUSD;`bid;49999 49998f;10 10f];
  result:.risk.checkMarketImpact[`binance;`BTCUSD;`buy;1.0;50000.0];
  .test.assert["Buy needs asks; bids and other symbols do not count"; not result 0];
  .test.assertEqual["Reason is noBookData"; `noBookData; result 1];
  tmiRestore[];
 };

/ Test 4: adequate depth, small order -> accepted (a single deep level counts)
test_marketImpact_withBook_pass:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`BTCUSD;`ask;50001 50002 50003f;10 10 10f];
  result:.risk.checkMarketImpact[`binance;`BTCUSD;`buy;1.0;50000.0];
  .test.assert["Check passes with adequate depth"; result 0];
  .test.assertEqual["Reason empty"; `; result 1];
  tmiRestore[];
 };

/ A sell consumes the bid side
test_marketImpact_sell_usesBids:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`BTCUSD;`bid;49999 49998f;10 10f];
  result:.risk.checkMarketImpact[`binance;`BTCUSD;`sell;1.0;50000.0];
  .test.assert["Sell passes against bid depth"; result 0];
  tmiRestore[];
 };

/ Test 5: impact above warn, below reject -> accepted with a warning event
test_marketImpact_withBook_warn:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`BTCUSD;`ask;50001 50002f;5 5f];
  before:count select from .risk.riskEvents where eventType=`marketImpactWarn;
  / 10 of 10.8 fills: impact 7.4%, over the 5% warn and under the 10% reject
  result:.risk.checkMarketImpact[`binance;`BTCUSD;`buy;10.8;50000.0];
  .test.assert["Check passes"; result 0];
  .test.assertEqual["One warn event"; 1; (count select from .risk.riskEvents where eventType=`marketImpactWarn) - before];
  tmiRestore[];
 };

/ Test 6: impact above reject -> rejected
test_marketImpact_withBook_reject:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`BTCUSD;`ask;50001f;5f];
  / 5 of 50 fills: impact 90%
  result:.risk.checkMarketImpact[`binance;`BTCUSD;`buy;50.0;50000.0];
  .test.assert["Check fails with excessive impact"; not result 0];
  .test.assertEqual["Reason is marketImpactTooHigh"; `marketImpactTooHigh; result 1];
  tmiRestore[];
 };

/ Test 7: Get book liquidity
test_marketImpact_bookLiquidity:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`BTCUSD;`bid;49999 49998f;10 10f];
  tmiBook[`binance;`BTCUSD;`ask;50001f;5f];
  liq:.risk.getBookLiquidity[`binance;`BTCUSD];
  .test.assert["Liquidity has bid"; `bid in key liq];
  .test.assert["Liquidity has ask"; `ask in key liq];
  .test.assert["Liquidity has bidDepth"; `bidDepth in key liq];
  .test.assertEqual["Bid depth correct"; 20.0; liq`bidDepth];
  .test.assertEqual["Ask depth correct"; 5.0; liq`askDepth];
  tmiRestore[];
 };

/ Test 8: Event logging
test_marketImpact_events:{[]
  .risk.initMarketImpact[];
  tmiBook[`binance;`BTCUSD;`ask;50001 50002f;10 10f];
  .risk.checkMarketImpact[`binance;`BTCUSD;`buy;1.0;50000.0];
  .test.assert["Event logged"; 1 = count .risk.impactEvents];
  .test.assertEqual["Event exchange"; `binance; first exec exchange from .risk.impactEvents];
  tmiRestore[];
 };

if[not `medusaRunAll in key `.; exit .test.run[`.]];

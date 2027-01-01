/ Market orders carry no price, so the notional checks rejected every one of them.
/ validateOrder now prices a market order from the latest trade (else the mid of the
/ latest book) for that exchange and symbol; with no reference price it still rejects.

\l tests/q/test_framework.q
\l src/q/risk/init.q

rsRpSaved:()!();

rsRpSetup:{
  rsRpSaved::`trade`orderbook!(@[get;`trade;{()}];@[get;`orderbook;{()}]);
  `trade set ([] time:`timestamp$(); exchange:`symbol$(); sym:`symbol$(); tradeId:`symbol$(); price:`float$(); size:`float$(); side:`symbol$(); notional:`float$());
  `orderbook set ([] time:`timestamp$(); exchange:`symbol$(); sym:`symbol$(); bids:(); asks:(); sequence:`long$(); mid:`float$());
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  delete from `.risk.positionLimits;
  delete from `.risk.globalPositionLimits;
  delete from `.risk.orderSizeLimits;
  delete from `.risk.exposureLimits;
  .risk.initRateLimits[];
  .risk.initConcentrationLimits[];
  / quantities and prices are fixed-point longs (1e6 per unit)
  .risk.setPositionLimit[`stratRp;`BTCUSD;100000000j;100000000j];
  .risk.setGlobalPositionLimit[`BTCUSD;1000000000j;1000000000j];
  .risk.setOrderSizeLimit[`stratRp;50000000j;1000000000j];
  .risk.setGlobalOrderSizeLimit[0j;100000000j];
  .risk.setExposureLimit[`binance;1e20];
  .risk.setGlobalExposureLimit[1e21];
  / notional = qty x price, so 1.0 at 100.0 is 1e14; a 1e15 portfolio makes that 10 percent
  .risk.updatePortfolioValue[1e15];
  / deep book so the market impact check has data (sizes in coins)
  `.risk.orderbook insert (4#.z.p;4#`binance;4#`BTCUSD;`ask`ask`bid`bid;200.1 200.2 199.9 199.8;1000 1000 1000 1000f;0 1 0 1i);
 }

rsRpCleanup:{
  delete from `.risk.orderbook;
  `trade set rsRpSaved`trade;
  `orderbook set rsRpSaved`orderbook;
  .risk.deactivateEmergencyStop[`test];
  .risk.updatePortfolioValue[0.0];
  .risk.initConcentrationLimits[];
  .risk.updatePortfolioValue[0.0];
 }

rsRpTrade:{[ex;sy;px] `trade insert (.z.p;ex;sy;`t1;px;1.0;`buy;px)}
rsRpBook:{[ex;sy;mid] `orderbook insert (.z.p;ex;sy;();();1j;mid)}
rsRpMarket:{[qty] .risk.validateOrder[`stratRp;`BTCUSD;`binance;`buy;qty;0Nj]}

test_refpx_prefers_latest_trade_for_that_exchange_and_symbol:{
  rsRpSetup[];
  rsRpTrade[`binance;`BTCUSD;90.0];
  rsRpTrade[`kraken;`BTCUSD;5000.0];
  rsRpTrade[`binance;`ETHUSD;7000.0];
  rsRpTrade[`binance;`BTCUSD;100.0];
  .test.assertEqual["the latest matching trade, as a 6-decimal fixed-point long";100000000j;.risk.referencePrice[`binance;`BTCUSD]];
  rsRpCleanup[];
 }

test_refpx_falls_back_to_book_mid_when_no_trade:{
  rsRpSetup[];
  rsRpTrade[`kraken;`BTCUSD;5000.0];
  rsRpBook[`binance;`BTCUSD;99.0];
  rsRpBook[`binance;`BTCUSD;101.0];
  .test.assertEqual["the latest book mid";101000000j;.risk.referencePrice[`binance;`BTCUSD]];
  rsRpCleanup[];
 }

test_refpx_is_null_without_market_data:{
  rsRpSetup[];
  rsRpTrade[`kraken;`BTCUSD;5000.0];
  .test.assert["no data for this exchange and symbol";null .risk.referencePrice[`binance;`BTCUSD]];
  rsRpCleanup[];
 }

test_refpx_missing_tick_tables_means_no_price:{
  rsRpSetup[];
  delete trade from `.;
  delete orderbook from `.;
  .test.assert["absent tables are not an error";null .risk.referencePrice[`binance;`BTCUSD]];
  rsRpCleanup[];
 }

test_refpx_order_without_book_data_is_refused:{
  rsRpSetup[];
  delete from `.risk.orderbook;
  rsRpTrade[`binance;`BTCUSD;100.0];
  r:rsRpMarket[1000000j];
  .test.assert["no book data, no order";not r 0];
  .test.assertEqual["the reason says the book is missing";`noBookData;r 1];
  rsRpCleanup[];
 }

test_refpx_order_larger_than_the_book_is_refused:{
  rsRpSetup[];
  delete from `.risk.orderbook;
  / half a coin of asks against a 1.0 coin order (quantities are 1e6 per coin)
  `.risk.orderbook insert (.z.p;`binance;`BTCUSD;`ask;100.1;0.5;0i);
  rsRpTrade[`binance;`BTCUSD;100.0];
  r:rsRpMarket[1000000j];
  .test.assert["half the order cannot be filled from the book";not r 0];
  .test.assertEqual["by the market impact limit";`marketImpactTooHigh;r 1];
  rsRpCleanup[];
 }

test_refpx_market_order_within_limits_is_accepted:{
  rsRpSetup[];
  rsRpTrade[`binance;`BTCUSD;100.0];
  r:rsRpMarket[1000000j];
  .test.assert["a market order with a reference price is accepted";r 0];
  .test.assertEqual["no reason";`;r 1];
  rsRpCleanup[];
 }

test_refpx_market_order_notional_comes_from_the_reference_price:{
  rsRpSetup[];
  rsRpTrade[`binance;`BTCUSD;100.0];
  .test.assert["1.0 at a reference price of 100 is 10 percent of the portfolio";(rsRpMarket[1000000j]) 0];
  rsRpTrade[`binance;`BTCUSD;1000.0];
  r:rsRpMarket[1000000j];
  .test.assert["the same order at a reference price of 1000 is 100 percent and is rejected";not r 0];
  .test.assertEqual["by the concentration limit, computed from the reference price";`exchangeConcentrationExceeded;r 1];
  rsRpCleanup[];
 }

test_refpx_market_order_without_reference_price_is_rejected_with_reason:{
  rsRpSetup[];
  tokens:.risk.globalRateLimits[`binance]`currentTokens;
  r:rsRpMarket[1000000j];
  .test.assert["rejected";not r 0];
  .test.assertEqual["the reason names the missing reference price";`noReferencePrice;r 1];
  .test.assertEqual["no rate-limit token was spent";tokens;.risk.globalRateLimits[`binance]`currentTokens];
  rsRpCleanup[];
 }

test_refpx_explicit_prices_are_never_replaced:{
  rsRpSetup[];
  rsRpTrade[`binance;`BTCUSD;1000.0];
  .test.assert["a limit order is priced by its own price, not the market";first .risk.validateOrder[`stratRp;`BTCUSD;`binance;`buy;1000000j;100000000j]];
  .test.assertEqual["a zero price is still invalid, not a market order";`invalidPrice;(.risk.validateOrder[`stratRp;`BTCUSD;`binance;`buy;1000000j;0j]) 1];
  .test.assertEqual["a negative price is still invalid";`invalidPrice;(.risk.validateOrder[`stratRp;`BTCUSD;`binance;`buy;1000000j;-5j]) 1];
  rsRpCleanup[];
 }

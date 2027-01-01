/ .u.upd accepts a one-row or multi-row table carrying the schema's column names and
/ types (the shape the Rust publishers send), and rejects anything else without
/ inserting or publishing.

\l tests/q/test_framework.q
\l src/q/tick/sym.q
\l src/q/tick/u.q
\l src/q/lib/ipc_security.q

tuSetup:{
  / other test files redefine the root trade table, so reload the tickerplant schema
  `tuSaved set (.u.allowedTables;.u.w;.u.send;trade;orderbook;gds_alert);
  system "l src/q/tick/sym.q";
  .u.w:()!();
  `tuSent set ();
  .u.send:{[h;m] tuSent,:enlist (h;m); (::)};
  .u.addSub[201;`trade;`symbol$()];
 };

tuTeardown:{
  .u.allowedTables:tuSaved 0; .u.w:tuSaved 1; .u.send:tuSaved 2; `trade set tuSaved 3; `orderbook set tuSaved 4; `gds_alert set tuSaved 5;
 };

/ n trades of the exact shape the Rust publisher sends
tuTrades:{[syms] n:count syms; ([]
  time:n#2026.01.01D00:00:00.000000000;
  exchange:n#`kraken; sym:syms; tradeId:n#`t1;
  price:n#100.5; size:n#1.0; side:n#`buy; notional:n#100.5)};

/ upd on a bad payload: returns (rows in trade; messages published)
tuTry:{[tn;d] tuSetup[]; @[.u.upd[tn];d;{[e] ::}]; r:(count trade;count tuSent); tuTeardown[]; r};

test_tick_upd_accepts_a_one_row_table:{
  tuSetup[];
  .u.upd[`trade;tuTrades enlist `BTCUSD];
  r:(trade;tuSent);
  tuTeardown[];
  .test.assertEqual["the row is stored";1;count r 0];
  .test.assertEqual["with its values";`BTCUSD;(r 0)[0;`sym]];
  .test.assertEqual["and published to the subscriber";1;count r 1];
  .test.assertEqual["as the same table";1;count r[1;0;1;2]];
 }

test_tick_upd_accepts_a_multi_row_table:{
  tuSetup[];
  .u.upd[`trade;tuTrades `BTCUSD`ETHUSD`BTCUSD];
  r:(trade;tuSent);
  tuTeardown[];
  .test.assertEqual["every row is stored";`BTCUSD`ETHUSD`BTCUSD;(r 0)`sym];
  .test.assertEqual["every row is published";3;count r[1;0;1;2]];
 }

test_tick_upd_accepts_columns_in_any_order:{
  tuSetup[];
  .u.upd[`trade;reverse flip reverse flip tuTrades enlist `BTCUSD];
  r:(cols trade;count trade);
  tuTeardown[];
  .test.assertEqual["stored under the schema's column order";`time`exchange`sym`tradeId`price`size`side`notional;r 0];
  .test.assertEqual["one row stored";1;r 1];
 }

test_tick_upd_still_accepts_a_bare_row:{
  tuSetup[];
  .u.upd[`trade;(2026.01.01D00:00:00.000000000;`kraken;`BTCUSD;`t1;100.5;1.0;`buy;100.5)];
  r:(count trade;count tuSent);
  tuTeardown[];
  .test.assertEqual["a row list is still stored and published";1 1;r];
 }

test_tick_upd_rejects_a_non_tickerplant_table:{
  `tuVictim set ([] time:enlist .z.p; sym:enlist `X; price:enlist 1f);
  tuSetup[];
  .u.upd[`tuVictim;tuTrades enlist `BTCUSD];
  r:(count tuVictim;count tuSent);
  tuTeardown[];
  delete tuVictim from `.;
  .test.assertEqual["a table outside the allow-list is untouched and nothing is published";1 0;r];
 }

test_tick_upd_rejects_a_missing_column:{
  .test.assertEqual["no row stored, nothing published";0 0;tuTry[`trade;delete notional from tuTrades enlist `X]];
 }

test_tick_upd_rejects_an_extra_column:{
  .test.assertEqual["no row stored, nothing published";0 0;tuTry[`trade;update extra:1 from tuTrades enlist `X]];
 }

test_tick_upd_rejects_a_renamed_column:{
  .test.assertEqual["no row stored, nothing published";0 0;tuTry[`trade;`px xcol `price xcol tuTrades enlist `X]];
 }

test_tick_upd_rejects_a_mistyped_column:{
  .test.assertEqual["a long price is refused";0 0;tuTry[`trade;update price:100j from tuTrades enlist `X]];
  .test.assertEqual["a string symbol column is refused";0 0;tuTry[`trade;update sym:enlist "X" from tuTrades enlist `X]];
 }

test_tick_upd_rejects_wrong_shaped_payloads:{
  .test.assertEqual["an atom";0 0;tuTry[`trade;1]];
  .test.assertEqual["a short row";0 0;tuTry[`trade;(2026.01.01D00:00:00.000000000;`kraken;`BTCUSD)]];
  .test.assertEqual["a dictionary";0 0;tuTry[`trade;`a`b!1 2]];
  .test.assertEqual["a keyed table";0 0;tuTry[`trade;`sym xkey tuTrades enlist `X]];
 }

test_tick_upd_empty_table_stores_and_publishes_nothing:{
  .test.assertEqual["an empty table of the right shape";0 0;tuTry[`trade;0#tuTrades enlist `X]];
 }

test_tick_upd_table_arrives_through_the_ipc_allow_list:{
  tuSetup[];
  m:(`.u.upd;`trade;tuTrades enlist `BTCUSD);
  allowed:.ipc.allowedMessage[m;.ipc.asyncAllow];
  .z.ps m;
  r:(count trade;count tuSent);
  tuTeardown[];
  .test.assert["the list-form publish passes the allow-list";allowed];
  .test.assertEqual["and the async handler stores and publishes it";1 1;r];
 }

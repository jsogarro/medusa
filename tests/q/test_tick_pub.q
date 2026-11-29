/ Regression: .u.pub referenced an outer local from a nested lambda (q has no closures),
/ so as soon as one subscriber existed every publish signalled 'tableName and nothing
/ was distributed. Sends are captured through .u.send so no real handle is needed.

\l tests/q/test_framework.q
\l src/q/tick/sym.q
\l src/q/tick/u.q

tpSchema:{([] time:`timestamp$(); sym:`symbol$(); price:`float$())};

/ Install private tables, a send recorder and an empty registry; returns the saved state
tpSetup:{
  `tpSaved set (.u.allowedTables;.u.w;.u.send);
  .u.allowedTables:.u.allowedTables,`tpA`tpB;
  `tpA set tpSchema[]; `tpB set tpSchema[];
  .u.w:()!();
  `tpSent set ();
  `tpDead set `long$();
  .u.send:{[h;m] if[h in tpDead; 'dead]; tpSent,:enlist (h;m); (::)};
 };

tpTeardown:{
  .u.allowedTables:tpSaved 0; .u.w:tpSaved 1; .u.send:tpSaved 2;
  delete tpA, tpB from `.;
 };

tpRows:{[syms] ([] time:(count syms)#.z.p; sym:syms; price:(count syms)#1.5)};

test_tick_pub_delivers_to_all_symbol_subscriber:{
  tpSetup[];
  .u.addSub[101;`tpA;`symbol$()];
  .u.upd[`tpA;tpRows `X`Y];
  m:tpSent;
  tpTeardown[];
  .test.assertEqual["one message sent";1;count m];
  .test.assertEqual["to the subscriber";101;m[0;0]];
  .test.assertEqual["as a .u.upd call for the table";(`.u.upd;`tpA);2#m[0;1]];
  .test.assertEqual["carrying both rows";`X`Y;exec sym from m[0;1;2]];
 }

test_tick_pub_filters_by_symbol:{
  tpSetup[];
  .u.addSub[101;`tpA;`X];
  .u.addSub[102;`tpA;`symbol$()];
  .u.upd[`tpA;tpRows `X`Y`X];
  m:tpSent;
  tpTeardown[];
  d:(exec h!m from ([] h:m[;0]; m:m[;1]));
  .test.assertEqual["filtered subscriber gets only its symbol";`X`X;exec sym from d[101][2]];
  .test.assertEqual["unfiltered subscriber gets everything";`X`Y`X;exec sym from d[102][2]];
 }

test_tick_pub_sends_nothing_when_filter_matches_no_row:{
  tpSetup[];
  .u.addSub[101;`tpA;`Z];
  .u.upd[`tpA;tpRows `X`Y];
  n:count tpSent;
  tpTeardown[];
  .test.assertEqual["no message for a symbol that did not trade";0;n];
 }

test_tick_pub_ignores_subscribers_of_other_tables:{
  tpSetup[];
  .u.addSub[101;`tpB;`symbol$()];
  .u.addSub[102;`tpA;`symbol$()];
  .u.upd[`tpA;tpRows `X];
  m:tpSent;
  tpTeardown[];
  .test.assertEqual["only the tpA subscriber is sent to";enlist 102;m[;0]];
 }

test_tick_pub_per_table_symbol_lists_stay_aligned:{
  tpSetup[];
  / tpA filtered to X, tpB unfiltered: the filter must not leak across tables
  .u.addSub[101;`tpA;`X];
  .u.addSub[101;`tpB;`symbol$()];
  .u.upd[`tpB;tpRows `X`Y];
  m:tpSent;
  tpTeardown[];
  .test.assertEqual["the unfiltered tpB subscription gets both rows";`X`Y;exec sym from m[0;1;2]];
 }

test_tick_pub_all_tables_subscriber_gets_every_table:{
  tpSetup[];
  .u.addSub[101;`;`symbol$()];
  .u.upd[`tpA;tpRows `X];
  .u.upd[`tpB;tpRows `Y];
  m:tpSent;
  tpTeardown[];
  .test.assertEqual["both tables delivered";`tpA`tpB;m[;1;1]];
 }

test_tick_pub_dead_subscriber_does_not_stop_the_others:{
  tpSetup[];
  tpDead::enlist 101;
  .u.addSub[101;`tpA;`symbol$()];
  .u.addSub[102;`tpA;`symbol$()];
  .u.addSub[103;`tpA;`symbol$()];
  .u.upd[`tpA;tpRows `X];
  m:tpSent; n:count tpA;
  tpTeardown[];
  .test.assertEqual["the healthy subscribers still receive";102 103;m[;0]];
  .test.assertEqual["the row was still recorded";1;n];
 }

test_tick_sub_registers_aligned_entries:{
  tpSetup[];
  .u.addSub[101;`tpA;`X`Y];
  .u.addSub[101;`tpB;`symbol$()];
  .u.addSub[101;`tpB;`Z];
  w:.u.w 101;
  tpTeardown[];
  .test.assertEqual["tables";`tpA`tpB;w 0];
  .test.assertEqual["symbol lists align with tables";(`X`Y;`symbol$());w 1];
 }

/ Wave 0: Paper-only lock, route mode migration, legacy live rejection,
/ and fail-closed synthetic Alpaca dispatch outside explicit test doubles.

\l tests/q/test_framework.q
\l src/q/lib/logger.q
\l src/q/schema/types.q
\l src/q/schema/equity.q
\l src/q/exchange/base.q
\l src/q/exchange/calendar.q
\l src/q/exchange/registry.q
\l src/q/exchange/alpaca.q
/ Capture fresh load-time default before any setup helper resets allowSyntheticStub
.tpl.loadedAllowSyntheticStubDefined:not ()~key `.exchange.alpaca.allowSyntheticStub;
.tpl.loadedAllowSyntheticStub:@[get;`.exchange.alpaca.allowSyntheticStub;{1b}];
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q
\l src/q/engine/types.q
\l src/q/engine/strategy.q
\l src/q/engine/config.q
\l src/q/engine/harness.q
\l src/q/engine/loop.q
\l src/q/engine/mode.q

.tpl.saved:()!();
.tpl.names:`.risk.validateOrder`.risk.checkRateLimit`.log.event;
.tpl.drop:{[n] ns:`$"."sv -1_"."vs string n; ![ns;();0b;enlist last `$"."vs string n]};

.tpl.placeLog:();
.tpl.cancelLog:();
.tpl.nextId:500j;
.tpl.riskCalls:0j;
.tpl.rlCalls:0j;

.tpl.mkDouble:{[]
  pl:{[pair;ot;side;price;qty]
    .tpl.nextId+:1;
    nid:`$"DBL_",string .tpl.nextId;
    .tpl.placeLog,:enlist (pair;ot;side;price;qty;nid);
    `orderId`status`filled`price`exchange!(nid;`open;0j;price;`alpaca)
   };
  cn:{[oid]
    .tpl.cancelLog,:enlist oid;
    `orderId`status!(oid;`cancelled)
   };
  `placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(
    pl; cn; {x}; {x}; {x}; {x})
 };

.tpl.setup:{[]
  .tpl.saved::.tpl.names!{$[()~key x;(0b;::);(1b;get x)]} each .tpl.names;
  if[first .tpl.saved `.risk.validateOrder; .tpl.drop `.risk.validateOrder];
  .risk.checkRateLimit:{[ex;pair] (1b;`)};
  .log.event:{[l;c;e;d] ::};
  .exchange.registry.implementations:()!();
  .exchange.coordinator.init[];
  if[not ()~key `.exchange.alpaca.allowSyntheticStub; .exchange.alpaca.allowSyntheticStub:0b];
  delete from `.exchange.alpaca.orders;
  .engine.mode.current:`dryrun;
  .engine.mode.liveConfirmed:0b;
  .tpl.placeLog::();
  .tpl.cancelLog::();
  .tpl.nextId::500j;
  .tpl.riskCalls::0j;
  .tpl.rlCalls::0j;
  .risk.deactivateEmergencyStop[`test];
  .risk.riskEvents:0#.risk.riskEvents;
 };

.tpl.teardown:{[]
  if[not ()~key `.exchange.alpaca.allowSyntheticStub; .exchange.alpaca.allowSyntheticStub:0b];
  delete from `.exchange.alpaca.orders;
  .exchange.registry.implementations:()!();
  .exchange.coordinator.init[];
  .engine.mode.current:`dryrun;
  .engine.mode.liveConfirmed:0b;
  .risk.deactivateEmergencyStop[`test];
  .risk.riskEvents:0#.risk.riskEvents;
  {[n] $[.tpl.saved[n] 0; n set .tpl.saved[n] 1; not ()~key n; .tpl.drop n; ::]} each .tpl.names;
 };

.tpl.isErr:{[x] $[99h=type x; `err in key x; 0b]};
.tpl.isErrLike:{[x;pat] $[.tpl.isErr x; (x`err) like pat; 0b]};

test_paperlock_coordinator_rejects_live_mode_and_allows_dryrun_and_paper:{
  .tpl.setup[];
  .exchange.registry.register[`alpaca;.tpl.mkDouble[]];
  .exchange.coordinator.connect[`alpaca];

  / setMode refuses `live from dryrun and preserves dryrun
  errLive:@[.exchange.coordinator.setMode;`live;{(enlist `err)!enlist x}];
  .test.assert["coordinator.setMode rejects `live";.tpl.isErr errLive];
  .test.assertEqual["mode stays dryrun after rejected live switch";`dryrun;.exchange.coordinator.coordinatorMode];

  / setMode accepts `paper and still refuses `live from paper
  .test.assert["coordinator.setMode accepts `paper";.exchange.coordinator.setMode[`paper]];
  .test.assertEqual["mode updated to paper";`paper;.exchange.coordinator.coordinatorMode];
  errLive2:@[.exchange.coordinator.setMode;`live;{(enlist `err)!enlist x}];
  .test.assert["coordinator.setMode rejects `live from paper";.tpl.isErr errLive2];
  .test.assertEqual["mode stays paper after rejected live switch";`paper;.exchange.coordinator.coordinatorMode];

  / Direct mutation of coordinatorMode to `live or malformed values fails closed before routing or dispatch
  badModes:(`live; `unknown; `; `dryrun`live; `paper`dryrun; enlist `paper; `symbol$(); "paper"; 1j);
  {[bm]
    .exchange.coordinator.coordinatorMode:bm;
    errSet:@[.exchange.coordinator.setMode;bm;{(enlist `err)!enlist x}];
    .test.assert["coordinator.setMode rejects malformed/live mode ",(-3!bm);.tpl.isErrLike[errSet;"Invalid mode*"]];
    badPlace:.[.exchange.coordinator.placeOrder;(`alpaca;`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];
    .test.assert["coordinator.placeOrder fails closed for mode ",(-3!bm);.tpl.isErrLike[badPlace;"Invalid mode*"]];
  } each badModes;
  .test.assertEqual["live and invalid modes make zero adapter calls";0;count .tpl.placeLog];
  .test.assertEqual["live and invalid modes record zero routing rows";0;count .exchange.coordinator.orderRouting];
  .test.assertEqual["live and invalid modes bind zero orderRoutes";0;count .exchange.coordinator.orderRoutes];

  / setMode rejects malformed symbol vectors without clobbering existing valid mode
  .exchange.coordinator.setMode[`paper];
  {[bm]
    errBad:@[.exchange.coordinator.setMode;bm;{(enlist `err)!enlist x}];
    .test.assert["setMode from paper rejects ",(-3!bm);.tpl.isErrLike[errBad;"Invalid mode*"]];
    .test.assertEqual["mode stays paper after rejecting ",(-3!bm);`paper;.exchange.coordinator.coordinatorMode];
  } each (`dryrun`live; `paper`dryrun; enlist `paper; `symbol$(); "paper");

  / setMode accepts switching back to `dryrun
  .test.assert["coordinator.setMode accepts `dryrun";.exchange.coordinator.setMode[`dryrun]];
  .test.assertEqual["mode updated back to dryrun";`dryrun;.exchange.coordinator.coordinatorMode];
  .tpl.teardown[];
 };

test_paperlock_route_mode_tags_and_filters_use_paper_not_live:{
  .tpl.setup[];
  .exchange.registry.register[`alpaca;.tpl.mkDouble[]];
  .exchange.coordinator.connect[`alpaca];

  / Paper placement tags orderRoutes and receipts with `paper
  .exchange.coordinator.setMode[`paper];
  rp:.exchange.coordinator.placeOrder[`alpaca;`AAPL;`limit;`buy;150000000j;1000000j];
  .test.assertEqual["paper place receipt mode is `paper";`paper;rp`mode];
  .test.assertEqual["orderRoutes row mode is `paper";`paper;(.exchange.coordinator.orderRoutes[rp`orderId])`mode];
  .test.assertEqual["routesForNativeId finds paper route";enlist rp`orderId;.exchange.coordinator.routesForNativeId[`alpaca;rp`exchangeOrderId]];
  .test.assertEqual["resolvePublicOrderId finds paper route";rp`orderId;.exchange.coordinator.resolvePublicOrderId[`alpaca;rp`exchangeOrderId]];

  / Paper cancellation returns mode `paper and dispatches once to test double
  cp:.exchange.coordinator.cancelOrder[`;rp`orderId];
  .test.assertEqual["paper cancel receipt mode is `paper";`paper;cp`mode];
  .test.assertEqual["paper cancel dispatched native ID once";enlist rp`exchangeOrderId;.tpl.cancelLog];

  / Forged legacy `live route is ignored by reverse lookup and fails closed on cancel
  .tpl.cancelLog::();
  forgedId:`ORD_FORGED_LIVE_1;
  `.exchange.coordinator.orderRouting upsert ([orderId:enlist forgedId] exchange:enlist `alpaca; routedAt:enlist .z.p; status:enlist `open);
  `.exchange.coordinator.orderRoutes upsert ([orderId:enlist forgedId] exchange:enlist `alpaca; nativeOrderId:enlist enlist `LEGACY_1; nativeOrderIdType:enlist -11h; mode:enlist `live; ambiguous:enlist 0b);
  .test.assertEqual["routesForNativeId excludes legacy `live route";`symbol$();.exchange.coordinator.routesForNativeId[`alpaca;`LEGACY_1]];
  .test.assertEqual["resolvePublicOrderId returns null for legacy `live route";`;.exchange.coordinator.resolvePublicOrderId[`alpaca;`LEGACY_1]];
  forgedCancel:.[.exchange.coordinator.cancelOrder;(`;forgedId);{(enlist `err)!enlist x}];
  .test.assert["cancelOrder fails closed on legacy `live route";.tpl.isErr forgedCancel];
  .test.assertEqual["legacy `live route cancel makes zero adapter calls";0;count .tpl.cancelLog];
  .tpl.teardown[];
 };

test_paperlock_alpaca_direct_synthetic_dispatch_fails_closed:{
  .test.assert["alpaca.allowSyntheticStub is defined on fresh load";.tpl.loadedAllowSyntheticStubDefined];
  .test.assertEqual["alpaca synthetic stub disabled by default on fresh load";0b;.tpl.loadedAllowSyntheticStub];
  .tpl.setup[];
  .test.assert["alpaca.allowSyntheticStub is defined";not ()~key `.exchange.alpaca.allowSyntheticStub];
  .test.assertEqual["alpaca synthetic stub disabled by default";0b;@[get;`.exchange.alpaca.allowSyntheticStub;{1b}]];

  / Seed one synthetic row to prove direct cancelOrder does not mutate it
  `.exchange.alpaca.orders insert (`ALP_SEED;`AAPL;`limit;`buy;100000000j;1000000j;0j;`open;.z.p);

  rPlace:.[.exchange.alpaca.placeOrder;(`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];
  rCancel:@[.exchange.alpaca.cancelOrder;`ALP_SEED;{(enlist `err)!enlist x}];
  rBal:@[.exchange.alpaca.getBalance;`USD;{(enlist `err)!enlist x}];
  rBook:@[.exchange.alpaca.getOrderbook;`AAPL;{(enlist `err)!enlist x}];
  rOpen:@[.exchange.alpaca.getOpenOrders;`AAPL;{(enlist `err)!enlist x}];
  rPos:@[.exchange.alpaca.getPosition;`AAPL;{(enlist `err)!enlist x}];

  pat:"*disabled outside explicit test double*";
  .test.assert["direct alpaca.placeOrder fails closed";.tpl.isErrLike[rPlace;pat]];
  .test.assert["direct alpaca.cancelOrder fails closed";.tpl.isErrLike[rCancel;pat]];
  .test.assert["direct alpaca.getBalance fails closed";.tpl.isErrLike[rBal;pat]];
  .test.assert["direct alpaca.getOrderbook fails closed";.tpl.isErrLike[rBook;pat]];
  .test.assert["direct alpaca.getOpenOrders fails closed";.tpl.isErrLike[rOpen;pat]];
  .test.assert["direct alpaca.getPosition fails closed";.tpl.isErrLike[rPos;pat]];
  .test.assertEqual["no synthetic order inserted";1;count .exchange.alpaca.orders];
  .test.assertEqual["seeded synthetic order untouched";`open;first exec status from .exchange.alpaca.orders where orderId=`ALP_SEED];

  / Registered synthetic Alpaca adapter also fails closed via base and coordinator in paper mode
  .exchange.alpaca.registerAlpaca[];
  .exchange.coordinator.connect[`alpaca];
  .exchange.coordinator.setMode[`paper];

  rBasePlace:.[.exchange.placeOrder;(`alpaca;`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];
  rBaseCancel:.[.exchange.cancelOrder;(`alpaca;`ALP_SEED);{(enlist `err)!enlist x}];
  rCoordPlace:.[.exchange.coordinator.placeOrder;(`alpaca;`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];

  .test.assert["base placeOrder fails closed against synthetic alpaca";.tpl.isErrLike[rBasePlace;pat]];
  .test.assert["base cancelOrder fails closed against synthetic alpaca";.tpl.isErrLike[rBaseCancel;pat]];
  .test.assert["coordinator paper placeOrder fails closed against synthetic alpaca";.tpl.isErrLike[rCoordPlace;pat]];
  .test.assertEqual["no order route bound on failed synthetic dispatch";0;count .exchange.coordinator.orderRoutes];
  .test.assertEqual["still no synthetic order inserted";1;count .exchange.alpaca.orders];
  .tpl.teardown[];
 };

test_paperlock_alpaca_disabled_rejects_before_risk_and_routing:{
  .tpl.setup[];
  .exchange.alpaca.registerAlpaca[];
  .exchange.coordinator.connect[`alpaca];
  .exchange.coordinator.setMode[`paper];

  / With validateOrder installed, disabled synthetic adapter must fail before risk/counter/owners/pending
  .risk.validateOrder:{[s;p;e;sd;q;pr] .tpl.riskCalls+:1j; (1b;`)};
  ctrBefore:.exchange.coordinator.orderIdCounter;
  r1:.[.exchange.coordinator.placeOrder;(`alpaca;`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["disabled synthetic alpaca rejects paper placement";.tpl.isErrLike[r1;"*disabled outside explicit test double*"]];
  .test.assertEqual["validateOrder not called for known-disabled synthetic alpaca";0j;.tpl.riskCalls];
  .test.assertEqual["orderIdCounter unchanged on pre-routing adapter refusal";ctrBefore;.exchange.coordinator.orderIdCounter];
  .test.assertEqual["orderRouting has zero pending rows on pre-routing refusal";0;count .exchange.coordinator.orderRouting];
  .test.assertEqual["orderOwners has zero rows on pre-routing refusal";0;count .exchange.coordinator.orderOwners];
  .test.assertEqual["orderRoutes has zero rows on pre-routing refusal";0;count .exchange.coordinator.orderRoutes];
  .test.assertEqual["synthetic alpaca orders table untouched";0;count .exchange.alpaca.orders];

  / With only checkRateLimit installed, disabled synthetic adapter still fails before rate-limit check
  .tpl.drop `.risk.validateOrder;
  .risk.checkRateLimit:{[ex;pair] .tpl.rlCalls+:1j; (1b;`)};
  r2:.[.exchange.coordinator.placeOrder;(`alpaca;`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["disabled synthetic alpaca rejects paper placement without validateOrder";.tpl.isErrLike[r2;"*disabled outside explicit test double*"]];
  .test.assertEqual["checkRateLimit not called for known-disabled synthetic alpaca";0j;.tpl.rlCalls];
  .test.assertEqual["orderIdCounter still unchanged";ctrBefore;.exchange.coordinator.orderIdCounter];
  .test.assertEqual["orderRouting still empty";0;count .exchange.coordinator.orderRouting];
  .test.assertEqual["orderOwners still empty";0;count .exchange.coordinator.orderOwners];

  / Emergency stop after rejected synthetic dispatch must see zero phantom live orders
  .risk.activateEmergencyStop[`test;`operator];
  s1:last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary;
  .test.assertEqual["no phantom cancel attempts in emergency stop";0;s1`attempted];
  .test.assertEqual["no phantom cancel failures in emergency stop";0;s1`failed];
  .test.assertEqual["no phantom stillLive orders in emergency stop";`symbol$();s1`stillLive];
  .risk.deactivateEmergencyStop[`test];
  .risk.riskEvents:0#.risk.riskEvents;

  / Genuinely ambiguous mid-flight failure from an explicit paper double still leaves pending for kill switch
  ambPl:{[pair;ot;side;price;qty] '"timeout after accept"};
  ambCn:{[oid] `orderId`status!(oid;`cancelled)};
  .exchange.registry.register[`alpaca;`placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(ambPl;ambCn;{x};{x};{x};{x})];
  .tpl.riskCalls::0j;
  .risk.validateOrder:{[s;p;e;sd;q;pr] .tpl.riskCalls+:1j; (1b;`)};
  rAmb:.[.exchange.coordinator.placeOrder;(`alpaca;`AAPL;`limit;`buy;100000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["ambiguous explicit paper double error propagates";.tpl.isErrLike[rAmb;"*timeout after accept*"]];
  .test.assertEqual["explicit paper double ran risk validation";1j;.tpl.riskCalls];
  .test.assertEqual["explicit paper double incremented orderIdCounter";ctrBefore+1;.exchange.coordinator.orderIdCounter];
  .test.assertEqual["ambiguous explicit failure preserves pending routing row";1;count select from .exchange.coordinator.orderRouting where status=`pending];
  .test.assertEqual["ambiguous explicit failure preserves orderOwners row";1;count .exchange.coordinator.orderOwners];
  .risk.activateEmergencyStop[`test;`operator];
  s2:last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary;
  .test.assertEqual["emergency stop attempts genuinely ambiguous pending order";1;s2`attempted];
  .test.assertEqual["emergency stop reports unresolved ambiguous order as stillLive";1;count s2`stillLive];
  .tpl.teardown[];
 };

test_paperlock_harness_refuses_paper_ops_and_preserves_dryrun:{
  .tpl.setup[];

  / Valid paper harness must refuse all four operations and leave nextOrderId unchanged
  hPaper:.engine.harness.init[enlist `alpaca;`paper];
  .test.assertEqual["paper harness starts with nextOrderId 1";1;hPaper`nextOrderId];
  errBook:.[.engine.harness.getOrderbook;(hPaper;`alpaca);{(enlist `err)!enlist x}];
  errPlace:.[.engine.harness.placeOrder;(hPaper;`alpaca;`buy;100.0;1.0);{(enlist `err)!enlist x}];
  errCancel:.[.engine.harness.cancelOrder;(hPaper;`order_1);{(enlist `err)!enlist x}];
  errOpen:@[.engine.harness.getOpenOrders;hPaper;{(enlist `err)!enlist x}];
  .test.assert["harness.getOrderbook refuses valid paper mode";.tpl.isErrLike[errBook;"*dryrun*"]];
  .test.assert["harness.placeOrder refuses valid paper mode";.tpl.isErrLike[errPlace;"*dryrun*"]];
  .test.assert["harness.cancelOrder refuses valid paper mode";.tpl.isErrLike[errCancel;"*dryrun*"]];
  .test.assert["harness.getOpenOrders refuses valid paper mode";.tpl.isErrLike[errOpen;"*dryrun*"]];
  hAfter:$[.tpl.isErr errPlace; hPaper; first errPlace];
  .test.assertEqual["paper harness nextOrderId unchanged after refused place";1;hAfter`nextOrderId];
  .test.assertEqual["paper harness dryRunOrders empty after refused ops";0;count hAfter`dryRunOrders];

  / Positive dryrun harness operations succeed end to end
  hDry:.engine.harness.init[enlist `alpaca;`dryrun];
  book:.engine.harness.getOrderbook[hDry;`alpaca];
  .test.assert["dryrun getOrderbook returns dict";99h=type book];
  .test.assert["dryrun getOrderbook has bids and asks";all `bids`asks in key book];
  .test.assert["dryrun getOrderbook has bid levels";0<count book`bids];
  .test.assert["dryrun getOrderbook has ask levels";0<count book`asks];

  placed:.engine.harness.placeOrder[hDry;`alpaca;`buy;100.0;2.0];
  hDry1:placed 0;
  oid:placed 1;
  .test.assertEqual["dryrun placeOrder returns order_1";`order_1;oid];
  .test.assertEqual["dryrun placeOrder increments nextOrderId";2;hDry1`nextOrderId];
  open1:.engine.harness.getOpenOrders[hDry1];
  .test.assertEqual["dryrun getOpenOrders shows placed order";enlist oid;exec orderId from open1];

  hDry2:.engine.harness.cancelOrder[hDry1;oid];
  .test.assertEqual["dryrun cancelOrder removes order from open list";0;count .engine.harness.getOpenOrders[hDry2]];
  .test.assertEqual["dryrun cancelOrder marks order cancelled";`cancelled;first exec status from hDry2[`dryRunOrders] where orderId=oid];
  .tpl.teardown[];
 };

test_paperlock_alpaca_allows_dryrun_and_explicit_test_double:{
  .tpl.setup[];
  .exchange.alpaca.registerAlpaca[];
  .exchange.coordinator.connect[`alpaca];
  .exchange.coordinator.setMode[`dryrun];

  / Dryrun succeeds without enabling synthetic stub or creating stub orders
  rd:.exchange.coordinator.placeOrder[`alpaca;`AAPL;`limit;`buy;150000000j;1000000j];
  .test.assertEqual["dryrun alpaca order status is simulated";`simulated;rd`status];
  .test.assertEqual["dryrun alpaca order mode is dryrun";`dryrun;rd`mode];
  .test.assertEqual["dryrun alpaca order touches zero synthetic stub rows";0;count .exchange.alpaca.orders];
  cd:.exchange.coordinator.cancelOrder[`;rd`orderId];
  .test.assertEqual["dryrun alpaca cancel succeeds locally";`cancelled;cd`status];
  .test.assertEqual["dryrun alpaca cancel mode is dryrun";`dryrun;cd`mode];

  / Coexisting explicit double on another venue works while synthetic alpaca still fails closed
  .exchange.registry.register[`binance;.tpl.mkDouble[]];
  .exchange.coordinator.connect[`binance];
  .exchange.coordinator.setMode[`paper];
  rb:.exchange.coordinator.placeOrder[`binance;`BTCUSD;`limit;`buy;150000000j;1000000j];
  .test.assertEqual["coexisting explicit double accepts paper order";`open;rb`status];
  rStillBlocked:.[.exchange.coordinator.placeOrder;(`alpaca;`AAPL;`limit;`buy;150000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["synthetic alpaca stays blocked alongside explicit double";.tpl.isErrLike[rStillBlocked;"*disabled outside explicit test double*"]];
  .tpl.placeLog::();

  / Replacing registry entry with an explicit test double works in paper mode
  .exchange.registry.register[`alpaca;.tpl.mkDouble[]];
  .exchange.coordinator.setMode[`paper];
  rp:.exchange.coordinator.placeOrder[`alpaca;`AAPL;`limit;`buy;150000000j;1000000j];
  .test.assertEqual["explicit test double accepts paper order";`open;rp`status];
  .test.assertEqual["explicit test double receipt mode is paper";`paper;rp`mode];
  .test.assertEqual["explicit test double saw one placement";1;count .tpl.placeLog];
  cp:.exchange.coordinator.cancelOrder[`;rp`orderId];
  .test.assertEqual["explicit test double cancels paper order";`cancelled;cp`status];
  .test.assertEqual["explicit test double saw one cancel";1;count .tpl.cancelLog];
  .tpl.teardown[];
 };

test_paperlock_engine_legacy_live_settings_rejected:{
  .tpl.setup[];

  / types.validModes excludes `live and includes `dryrun and `paper
  .test.assertEqual["engine validModes is dryrun and paper";asc `dryrun`paper;asc .engine.types.validModes];
  .test.assert["engine validModes excludes live";not `live in .engine.types.validModes];

  / mode.confirmLive and mode.set[`live] fail closed
  errConfirm:@[.engine.mode.confirmLive;::;{(enlist `err)!enlist x}];
  .test.assert["engine.mode.confirmLive fails closed";.tpl.isErr errConfirm];
  .test.assertEqual["liveConfirmed remains false";0b;.engine.mode.liveConfirmed];

  .engine.mode.liveConfirmed:1b;
  errSetLive:@[.engine.mode.set;`live;{(enlist `err)!enlist x}];
  .test.assert["engine.mode.set rejects live even if liveConfirmed mutated";.tpl.isErr errSetLive];
  .test.assertEqual["engine mode stays dryrun";`dryrun;.engine.mode.current];
  .test.assertEqual["isLive is false";0b;.engine.mode.isLive[]];

  / mode.set accepts paper and dryrun
  .test.assertEqual["engine.mode.set accepts paper";`paper;.engine.mode.set[`paper]];
  .test.assert["isPaper returns true in paper mode";.engine.mode.isPaper[]];
  .test.assert["isDryRun returns false in paper mode";not .engine.mode.isDryRun[]];
  .test.assert["isLive returns false in paper mode";not .engine.mode.isLive[]];
  .test.assertEqual["engine.mode.set accepts dryrun";`dryrun;.engine.mode.set[`dryrun]];

  / mode.guard rejects live target mode and forged live current mode without invoking fn
  ran:0b;
  probeFn:{[x] ran::1b; x};
  errGuardTarget:.[.engine.mode.guard;(`live;probeFn;enlist 1);{(enlist `err)!enlist x}];
  .test.assert["mode.guard rejects live target mode";.tpl.isErr errGuardTarget];
  .test.assert["mode.guard did not run function for live target";not ran];

  .engine.mode.current:`live;
  errGuardCurrent:.[.engine.mode.guard;(`paper;probeFn;enlist 1);{(enlist `err)!enlist x}];
  .test.assert["mode.guard fails closed on mutated live current mode";.tpl.isErr errGuardCurrent];
  .test.assert["mode.guard did not run function on mutated live current mode";not ran];
  .engine.mode.current:`dryrun;

  / mode.validateConsistency rejects legacy live even when both sides claim live
  errConsLive:.[.engine.mode.validateConsistency;(enlist[`mode]!enlist `live;enlist[`mode]!enlist `live);{(enlist `err)!enlist x}];
  .test.assert["validateConsistency rejects live/live";.tpl.isErr errConsLive];
  .test.assert["validateConsistency accepts paper/paper";.engine.mode.validateConsistency[enlist[`mode]!enlist `paper;enlist[`mode]!enlist `paper]];
  errConsMismatch:.[.engine.mode.validateConsistency;(enlist[`mode]!enlist `dryrun;enlist[`mode]!enlist `paper);{(enlist `err)!enlist x}];
  .test.assert["validateConsistency rejects dryrun/paper mismatch";.tpl.isErr errConsMismatch];

  / strategy.setMode rejects live, allows paper and dryrun, and setUp/start reject forged live mode
  st:.engine.strategy.new[`pl1;"Paper Lock Strat";`op;()!()];
  errStratLive:.[.engine.strategy.setMode;(st;`live);{(enlist `err)!enlist x}];
  .test.assert["strategy.setMode rejects live";.tpl.isErr errStratLive];
  stPaper:.engine.strategy.setMode[st;`paper];
  .test.assertEqual["strategy.setMode accepts paper";`paper;stPaper`mode];
  stDry:.engine.strategy.setMode[stPaper;`dryrun];
  .test.assertEqual["strategy.setMode accepts dryrun";`dryrun;stDry`mode];

  forgedStrat:st;
  forgedStrat[`mode]:`live;
  errStratSetup:@[.engine.strategy.setUp;forgedStrat;{(enlist `err)!enlist x}];
  .test.assert["strategy.setUp rejects forged live mode";.tpl.isErr errStratSetup];
  forgedReady:forgedStrat;
  forgedReady[`status]:`ready;
  errStratStart:@[.engine.strategy.start;forgedReady;{(enlist `err)!enlist x}];
  .test.assert["strategy.start rejects forged live mode";.tpl.isErr errStratStart];

  / harness.init rejects live, accepts paper and dryrun; forged live harness fails closed
  errHarnLive:.[.engine.harness.init;(enlist `alpaca;`live);{(enlist `err)!enlist x}];
  .test.assert["harness.init rejects live";.tpl.isErr errHarnLive];
  hPaper:.engine.harness.init[enlist `alpaca;`paper];
  .test.assertEqual["harness.init accepts paper";`paper;hPaper`mode];
  hDry:.engine.harness.init[enlist `alpaca;`dryrun];
  .test.assertEqual["harness.init accepts dryrun";`dryrun;hDry`mode];

  forgedH:hDry;
  forgedH[`mode]:`live;
  .test.assert["harness.getOrderbook rejects forged live mode";.tpl.isErr .[.engine.harness.getOrderbook;(forgedH;`alpaca);{(enlist `err)!enlist x}]];
  .test.assert["harness.placeOrder rejects forged live mode";.tpl.isErr .[.engine.harness.placeOrder;(forgedH;`alpaca;`buy;100.0;1.0);{(enlist `err)!enlist x}]];
  .test.assert["harness.cancelOrder rejects forged live mode";.tpl.isErr .[.engine.harness.cancelOrder;(forgedH;`order_1);{(enlist `err)!enlist x}]];
  .test.assert["harness.getOpenOrders rejects forged live mode";.tpl.isErr @[.engine.harness.getOpenOrders;forgedH;{(enlist `err)!enlist x}]];

  / loop.init rejects live and malformed vector modes, accepts paper and dryrun
  errLoopLive:.[.engine.loop.init;(enlist `alpaca;`live);{(enlist `err)!enlist x}];
  .test.assert["loop.init rejects live";.tpl.isErrLike[errLoopLive;"Invalid mode*"]];
  .test.assert["engine.mode.set rejects symbol vector mode";.tpl.isErrLike[@[.engine.mode.set;`dryrun`live;{(enlist `err)!enlist x}];"Invalid mode*"]];
  .test.assert["engine.mode.set rejects enlisted paper mode";.tpl.isErrLike[@[.engine.mode.set;enlist `paper;{(enlist `err)!enlist x}];"Invalid mode*"]];
  .test.assert["strategy.setMode rejects symbol vector mode";.tpl.isErrLike[.[.engine.strategy.setMode;(st;`dryrun`live);{(enlist `err)!enlist x}];"Invalid mode*"]];
  .test.assert["harness.init rejects symbol vector mode";.tpl.isErrLike[.[.engine.harness.init;(enlist `alpaca;`dryrun`live);{(enlist `err)!enlist x}];"Invalid mode*"]];
  .test.assert["loop.init rejects symbol vector mode";.tpl.isErrLike[.[.engine.loop.init;(enlist `alpaca;`dryrun`live);{(enlist `err)!enlist x}];"Invalid mode*"]];
  .engine.loop.init[enlist `alpaca;`paper];
  .test.assertEqual["loop.init accepts paper";`paper;.engine.loop.state[`harness;`mode]];
  .engine.loop.init[enlist `alpaca;`dryrun];
  .test.assertEqual["loop.init accepts dryrun";`dryrun;.engine.loop.state[`harness;`mode]];
  .tpl.teardown[];
 };

if[not `medusaRunAll in key `.; exit .test.run[`.]];

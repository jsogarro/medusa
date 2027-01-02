/ T1.0: Public order identity before cancellation (Q7, E6, XI-3)
/ Placement returns one public coordinator ID regardless of adapter native ID type.
/ Cancellation takes the public ID, resolves venue and native ID/type server-side,
/ keeps dry-run cancels local, never routes unknown IDs, isolates shared native IDs
/ across venues, treats negative receipts as failures, and propagates public IDs to algo children.

\l tests/q/test_framework.q
\l src/q/lib/logger.q
\l src/q/schema/types.q
\l src/q/exchange/base.q
\l src/q/exchange/registry.q
\l src/q/exchange/stub.q
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q
\l src/q/algo/schema.q
\l src/q/algo/engine.q

.toid.placeLog:();
.toid.cancelLog:();
.toid.nextNum:100j;
.toid.nextSym:200j;
.toid.cancelResp:()!();
.toid.origValidate:.risk.validateOrder;

.toid.mkImpl:{[placeFn;cancelFn]
  `placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition!(
    placeFn; cancelFn; {x}; {x}; {x}; {x})
 };

.toid.placeNumeric:{[ex;pair;ot;side;price;qty]
  .toid.nextNum+:1;
  nid:.toid.nextNum;
  .toid.placeLog,:enlist (ex;nid;type nid);
  `orderId`status`filled`price!(nid;`open;0j;price)
 };

.toid.placeSymbol:{[ex;pair;ot;side;price;qty]
  .toid.nextSym+:1;
  nid:`$"ALP_",string .toid.nextSym;
  .toid.placeLog,:enlist (ex;nid;type nid);
  `orderId`status`filled`price!(nid;`open;0j;price)
 };

.toid.placeFixed:{[fixedId;ex;pair;ot;side;price;qty]
  .toid.placeLog,:enlist (ex;fixedId;type fixedId);
  `orderId`status`filled`price!(fixedId;`open;0j;price)
 };

.toid.cancelOk:{[ex;oid]
  .toid.cancelLog,:enlist (ex;oid;type oid);
  if[ex in key .toid.cancelResp; :.toid.cancelResp[ex][oid]];
  `orderId`status!(oid;`cancelled)
 };

.toid.placeResp:()!();

.toid.placeBin:{[p;ot;s;pr;q]
  if[`binance in key .toid.placeResp; :.toid.placeResp[`binance][p;ot;s;pr;q]];
  .toid.placeNumeric[`binance;p;ot;s;pr;q]
 };
.toid.cancelBin:{[oid] .toid.cancelOk[`binance;oid]};
.toid.placeCb:{[p;ot;s;pr;q] .toid.placeSymbol[`coinbase;p;ot;s;pr;q]};
.toid.cancelCb:{[oid] .toid.cancelOk[`coinbase;oid]};
.toid.placeBinFixed:{[p;ot;s;pr;q] .toid.placeFixed[42j;`binance;p;ot;s;pr;q]};
.toid.placeKrkFixed:{[p;ot;s;pr;q] .toid.placeFixed[42j;`kraken;p;ot;s;pr;q]};
.toid.placeBinFixedSym:{[p;ot;s;pr;q] .toid.placeFixed[`SHARED_1;`binance;p;ot;s;pr;q]};
.toid.placeKrkFixedSym:{[p;ot;s;pr;q] .toid.placeFixed[`SHARED_1;`kraken;p;ot;s;pr;q]};
.toid.cancelKrk:{[oid] .toid.cancelOk[`kraken;oid]};

.toid.setup:{[]
  .exchange.coordinator.init[];
  .exchange.coordinator.setMode[`paper];
  .exchange.registry.implementations:()!();
  .exchange.registry.register[`binance;.toid.mkImpl[.toid.placeBin;.toid.cancelBin]];
  .exchange.registry.register[`coinbase;.toid.mkImpl[.toid.placeCb;.toid.cancelCb]];
  .exchange.coordinator.connect[`binance];
  .exchange.coordinator.connect[`coinbase];
  .risk.validateOrder:{[s;p;e;sd;q;pr] (1b;`)};
  .risk.deactivateEmergencyStop[`test];
  .toid.placeLog::();
  .toid.cancelLog::();
  .toid.nextNum::100j;
  .toid.nextSym::200j;
  .toid.cancelResp::()!();
  .toid.placeResp::()!();
 };

.toid.teardown:{[]
  .risk.validateOrder:.toid.origValidate;
  .risk.deactivateEmergencyStop[`test];
  .exchange.registry.implementations:()!();
  .exchange.coordinator.init[];
  .algo.initAlgoOrderTable[];
  .algo.initChildOrderTable[];
  .toid.cancelResp::()!();
  .toid.placeResp::()!();
 };

.toid.status:{[coid] first exec status from .exchange.coordinator.orderRouting where orderId=coid};
.toid.isErr:{[x] $[99h=type x; `err in key x; 0b]};
.toid.isErrLike:{[x;pat] $[.toid.isErr x; (x`err) like pat; 0b]};

test_oid_place_returns_public_coordinator_id_for_numeric_and_symbol_adapters:{
  .toid.setup[];
  rNum:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  rSym:.exchange.coordinator.placeOrderAs[`strat;`coinbase;`BTCUSD;`limit;`buy;50000000000j;1000000j];

  .test.assertEqual["numeric adapter placement returns symbol public ID";-11h;type rNum`orderId];
  .test.assertEqual["numeric adapter placement returns paper mode";`paper;rNum`mode];
  .test.assert["numeric adapter public ID is in orderRouting";rNum[`orderId] in key .exchange.coordinator.orderRouting];
  .test.assertEqual["numeric adapter native ID preserved as long";101j;rNum`exchangeOrderId];
  .test.assertEqual["numeric adapter native ID type is long";-7h;type rNum`exchangeOrderId];

  .test.assertEqual["symbol adapter placement returns symbol public ID";-11h;type rSym`orderId];
  .test.assertEqual["symbol adapter placement returns paper mode";`paper;rSym`mode];
  .test.assert["symbol adapter public ID is in orderRouting";rSym[`orderId] in key .exchange.coordinator.orderRouting];
  .test.assert["symbol adapter public ID differs from venue native ID";not rSym[`orderId]~`ALP_201];
  .test.assertEqual["symbol adapter native ID preserved as symbol";`ALP_201;rSym`exchangeOrderId];
  .test.assertEqual["symbol adapter native ID type is symbol";-11h;type rSym`exchangeOrderId];

  .test.assertEqual["reverse lookup resolves numeric native ID";rNum`orderId;.exchange.coordinator.resolvePublicOrderId[`binance;101j]];
  .test.assertEqual["reverse lookup resolves symbol native ID";rSym`orderId;.exchange.coordinator.resolvePublicOrderId[`coinbase;`ALP_201]];
  .toid.teardown[];
 };

test_oid_cancel_by_public_id_resolves_venue_and_native_id_and_type:{
  .toid.setup[];
  rNum:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  rSym:.exchange.coordinator.placeOrderAs[`strat;`coinbase;`BTCUSD;`limit;`buy;50000000000j;1000000j];

  / Cancel numeric-venue order with null exchange (server resolves venue from stored route)
  c1:.exchange.coordinator.cancelOrder[`;rNum`orderId];
  / Cancel symbol-venue order even with wrong venue hint (stored route must win)
  c2:.exchange.coordinator.cancelOrder[`binance;rSym`orderId];

  .test.assertEqual["two adapter cancels executed";2;count .toid.cancelLog];
  .test.assertEqual["numeric order routed to binance with long 101j";(`binance;101j;-7h);.toid.cancelLog 0];
  .test.assertEqual["symbol order routed to coinbase with symbol ALP_201";(`coinbase;`ALP_201;-11h);.toid.cancelLog 1];
  .test.assertEqual["first cancel receipt carries public ID";rNum`orderId;c1`orderId];
  .test.assertEqual["first cancel receipt carries paper mode";`paper;c1`mode];
  .test.assertEqual["second cancel receipt carries public ID";rSym`orderId;c2`orderId];
  .test.assertEqual["second cancel receipt carries paper mode";`paper;c2`mode];
  .test.assertEqual["first order marked cancelled";`cancelled;.toid.status rNum`orderId];
  .test.assertEqual["second order marked cancelled";`cancelled;.toid.status rSym`orderId];
  .toid.teardown[];
 };

test_oid_unknown_id_never_calls_adapter:{
  .toid.setup[];
  r1:.[.exchange.coordinator.cancelOrder;(`binance;`ORD_999_binance);{(enlist `err)!enlist x}];
  r2:.[.exchange.coordinator.cancelOrder;( `;`ORD_999_binance);{(enlist `err)!enlist x}];
  r3:.[.exchange.coordinator.cancelOrder;(`binance;101j);{(enlist `err)!enlist x}];
  r4:.[.exchange.coordinator.cancelOrder;(`binance;`);{(enlist `err)!enlist x}];

  .test.assert["unknown public ID with venue errors with Unknown order";(`err in key r1) and (r1`err) like "Unknown order*"];
  .test.assert["unknown public ID without venue errors with Unknown order";(`err in key r2) and (r2`err) like "Unknown order*"];
  .test.assert["raw native numeric ID is rejected";`err in key r3];
  .test.assert["null public ID is rejected";`err in key r4];
  .test.assertEqual["no adapter cancel was ever called";0;count .toid.cancelLog];
  .toid.teardown[];
 };

test_oid_dryrun_cancel_is_local_and_never_calls_adapter:{
  .toid.setup[];
  .exchange.coordinator.setMode[`dryrun];
  r1:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  r2:.exchange.coordinator.placeOrderAs[`strat;`coinbase;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  .test.assertEqual["dryrun placement never calls adapter";0;count .toid.placeLog];

  c1:.exchange.coordinator.cancelOrder[`;r1`orderId];
  .test.assertEqual["dryrun cancel returns cancelled status";`cancelled;c1`status];
  .test.assertEqual["dryrun cancel returns public ID";r1`orderId;c1`orderId];
  .test.assertEqual["dryrun routing status updated to cancelled";`cancelled;.toid.status r1`orderId];
  .test.assertEqual["dryrun cancel never calls adapter";0;count .toid.cancelLog];

  / Even after mode switches to paper, cancelling an order placed in dryrun must stay local
  .exchange.coordinator.setMode[`paper];
  c2:.exchange.coordinator.cancelOrder[`coinbase;r2`orderId];
  .test.assertEqual["dryrun order still cancels locally after mode switch";`cancelled;c2`status];
  .test.assertEqual["still zero adapter calls";0;count .toid.cancelLog];

  / Cancelling an already-cancelled dryrun order is refused locally
  again:.[.exchange.coordinator.cancelOrder;( `;r1`orderId);{(enlist `err)!enlist x}];
  .test.assert["re-cancelling already-cancelled dryrun order fails";`err in key again];
  .test.assertEqual["re-cancel never calls adapter";0;count .toid.cancelLog];
  .toid.teardown[];
 };

test_oid_same_native_id_on_two_venues_is_isolated:{
  .toid.setup[];
  .exchange.registry.register[`binance;.toid.mkImpl[.toid.placeBinFixed;.toid.cancelBin]];
  .exchange.registry.register[`kraken;.toid.mkImpl[.toid.placeKrkFixed;.toid.cancelKrk]];
  .exchange.coordinator.connect[`kraken];

  rBin:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  rKrk:.exchange.coordinator.placeOrderAs[`strat;`kraken;`BTCUSD;`limit;`buy;50000000000j;1000000j];

  .test.assert["two venues with same native ID get distinct public IDs";not rBin[`orderId]~rKrk`orderId];
  .test.assertEqual["binance reverse lookup isolates binance order";rBin`orderId;.exchange.coordinator.resolvePublicOrderId[`binance;42j]];
  .test.assertEqual["kraken reverse lookup isolates kraken order";rKrk`orderId;.exchange.coordinator.resolvePublicOrderId[`kraken;42j]];

  / Cancel binance order even with kraken passed as hint: must ONLY hit binance
  .exchange.coordinator.cancelOrder[`kraken;rBin`orderId];
  .test.assertEqual["only binance received cancel";enlist (`binance;42j;-7h);.toid.cancelLog];
  .test.assertEqual["binance order cancelled";`cancelled;.toid.status rBin`orderId];
  .test.assertEqual["kraken order still open";`open;.toid.status rKrk`orderId];

  / Now cancel kraken order by public ID via cancelOrderById
  .exchange.coordinator.cancelOrderById[rKrk`orderId];
  .test.assertEqual["second cancel routed to kraken with 42j";(`kraken;42j;-7h);.toid.cancelLog 1];
  .test.assertEqual["kraken order cancelled";`cancelled;.toid.status rKrk`orderId];

  / Same isolation holds when two venues share an identical symbol native ID
  .toid.cancelLog::();
  .exchange.registry.register[`binance;.toid.mkImpl[.toid.placeBinFixedSym;.toid.cancelBin]];
  .exchange.registry.register[`kraken;.toid.mkImpl[.toid.placeKrkFixedSym;.toid.cancelKrk]];
  sBin:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  sKrk:.exchange.coordinator.placeOrderAs[`strat;`kraken;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  .exchange.coordinator.cancelOrder[`binance;sKrk`orderId];
  .test.assertEqual["shared symbol ID cancelled only on kraken";enlist (`kraken;`SHARED_1;-11h);.toid.cancelLog];
  .test.assertEqual["binance shared symbol order still open";`open;.toid.status sBin`orderId];
  .test.assertEqual["kraken shared symbol order cancelled";`cancelled;.toid.status sKrk`orderId];
  .toid.teardown[];
 };

test_oid_same_venue_reused_native_id_is_ambiguous_until_reconciled:{
  .toid.setup[];
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[`USD`BTC!(100000.0;10.0)];
  .exchange.stub.registerStub[];
  .exchange.coordinator.connect[`stub];

  / Place first resting order on stub (native ID 1j)
  r1:.exchange.coordinator.placeOrderAs[`strat;`stub;`BTCUSD;`limit;`buy;.qg.toPrice[40.0];.qg.toVolume[1.0]];
  .test.assertEqual["first stub order gets native ID 1j";1j;r1`exchangeOrderId];

  / Reset stub while retaining coordinator state so stub reuses native ID 1j
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[`USD`BTC!(100000.0;10.0)];

  / Place second resting order on stub (also gets native ID 1j)
  r2:.exchange.coordinator.placeOrderAs[`strat;`stub;`BTCUSD;`limit;`buy;.qg.toPrice[40.0];.qg.toVolume[1.0]];
  .test.assert["two placements get distinct public IDs";not r1[`orderId]~r2`orderId];
  .test.assertEqual["second stub order reuses native ID 1j";1j;r2`exchangeOrderId];

  / Reverse lookup refuses ambiguous binding instead of returning first match
  rev:.[.exchange.coordinator.resolvePublicOrderId;(`stub;1j);{(enlist `err)!enlist x}];
  .test.assert["reverse lookup refuses ambiguous same-venue native ID";.toid.isErrLike[rev;"*Ambiguous*"]];

  / Cancelling the older public ID must refuse dispatch and leave the newer stub order open
  cOld:.[.exchange.coordinator.cancelOrder;(`;r1`orderId);{(enlist `err)!enlist x}];
  .test.assert["cancelling older colliding ID refuses dispatch";.toid.isErrLike[cOld;"*Ambiguous*"]];
  .test.assertEqual["newer stub order remains open after older ID cancel attempt";`open;first exec status from .exchange.stub.orders where orderId=1j];
  .test.assertEqual["stub hold remains intact after refused cancel";99960.0;.exchange.stub.getAvailableBalance[`USD]];

  / Cancelling the newer colliding ID also refuses dispatch until reconciled
  cNew:.[.exchange.coordinator.cancelOrder;(`;r2`orderId);{(enlist `err)!enlist x}];
  .test.assert["cancelling newer colliding ID refuses dispatch until reconciled";.toid.isErrLike[cNew;"*Ambiguous*"]];
  .test.assertEqual["newer stub order still open";`open;first exec status from .exchange.stub.orders where orderId=1j];

  / Also prove zero adapter cancel calls on a tracked adapter reusing a native ID on the same venue
  .toid.cancelLog::();
  .exchange.registry.register[`binance;.toid.mkImpl[.toid.placeBinFixed;.toid.cancelBin]];
  b1:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  b2:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  cb1:.[.exchange.coordinator.cancelOrder;(`;b1`orderId);{(enlist `err)!enlist x}];
  cb2:.[.exchange.coordinator.cancelOrder;(`;b2`orderId);{(enlist `err)!enlist x}];
  .test.assert["tracked adapter older colliding ID refused";.toid.isErr cb1];
  .test.assert["tracked adapter newer colliding ID refused";.toid.isErr cb2];
  .test.assertEqual["zero adapter cancel calls on ambiguous bindings";0;count .toid.cancelLog];
  .toid.teardown[];
 };

test_oid_negative_cancel_receipt_is_failure_not_cancellation:{
  .toid.setup[];
  negReceipts:(
    {[oid] `orderId`status!(oid;`rejected)};
    {[oid] `orderId`status!(oid;`open)};
    {[oid] `ok`reason!(0b;`alreadyFilled)};
    {[oid] (enlist `cancelled)!enlist 0b};
    {[oid] `orderId`status`error!(oid;`cancelled;"venue rejected")};
    {[oid] `orderId`status!(999999j;`cancelled)};
    {[oid] 0b}
  );

  {[fn]
    r:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
    .toid.cancelResp[`binance]:fn;
    out:.[.exchange.coordinator.cancelOrder;( `;r`orderId);{(enlist `err)!enlist x}];
    .test.assert["negative cancel receipt fails";`err in key out];
    .test.assertEqual["order remains open after negative cancel receipt";`open;.toid.status r`orderId];
  } each negReceipts;

  .toid.teardown[];
 };

test_oid_stub_adapter_roundtrip_and_type_checks:{
  .toid.setup[];
  .exchange.stub.init[()!()];
  .exchange.stub.setBalances[`USD`BTC!(100000.0;10.0)];
  reg:.exchange.stub.registerStub[];
  .test.assertEqual["registerStub returns registered stub venue";`stub;reg];
  .test.assert["stub is registered in exchange registry";.exchange.registry.isRegistered[`stub]];
  .exchange.coordinator.connect[`stub];

  / Resting limit buy below mid so it stays open on stub
  r:.exchange.coordinator.placeOrderAs[`strat;`stub;`BTCUSD;`limit;`buy;.qg.toPrice[40.0];.qg.toVolume[1.0]];
  .test.assertEqual["stub placement returns symbol public ID";-11h;type r`orderId];
  .test.assertEqual["stub native ID is long 1j";1j;r`exchangeOrderId];
  .test.assertEqual["stub hold placed before cancel";99960.0;.exchange.stub.getAvailableBalance[`USD]];

  c:.exchange.coordinator.cancelOrder[`;r`orderId];
  .test.assertEqual["stub cancel via public ID succeeds";`cancelled;c`status];
  .test.assertEqual["stub cancel receipt returns public ID";r`orderId;c`orderId];
  .test.assertEqual["stub table row cancelled";`cancelled;first exec status from .exchange.stub.orders where orderId=1j];
  .test.assertEqual["stub hold released after cancel";100000.0;.exchange.stub.getAvailableBalance[`USD]];

  / Direct stub.cancelOrder rejects wrong type and unknown ID with clear errors
  badType:@[.exchange.stub.cancelOrder;`ORD_1_stub;{x}];
  .test.assert["stub.cancelOrder rejects symbol ID";10h=type badType];
  notFound:@[.exchange.stub.cancelOrder;999j;{x}];
  .test.assert["stub.cancelOrder reports Order not found for unknown ID";notFound~"Order not found"];
  .toid.teardown[];
 };

test_oid_algo_child_propagates_public_coordinator_id:{
  .toid.setup[];
  .algo.initAlgoOrderTable[];
  .algo.initChildOrderTable[];
  `.algo.algoOrder upsert ([algoOrderId:enlist `ALGO_T1]
    exchange:enlist `binance; pair:enlist `BTCUSD; side:enlist `buy;
    targetQty:enlist 10000000j; filledQty:enlist 0j; algo:enlist `twap;
    algoParams:enlist ()!(); benchmark:enlist `arrival; benchmarkPrice:enlist 0Nj;
    status:enlist `active; startTime:enlist .z.p; endTime:enlist 0Np;
    createdAt:enlist .z.p; completedAt:enlist 0Np);

  cid:.algo.engine.submitChildOrder[`ALGO_T1;`limit;50000000000j;1000000j];
  .test.assertEqual["algo child ID is a symbol";-11h;type cid];
  .test.assert["algo child ID is registered in coordinator orderRouting";cid in key .exchange.coordinator.orderRouting];
  .test.assert["algo child table stores public coordinator ID";cid in key .algo.childOrder];

  / Cancelling the child by its stored childOrderId resolves to binance's native numeric ID 101j
  c:.exchange.coordinator.cancelOrder[`;cid];
  .test.assertEqual["child cancel succeeded";`cancelled;c`status];
  .test.assertEqual["child cancel sent native numeric ID to binance";enlist (`binance;101j;-7h);.toid.cancelLog];
  .toid.teardown[];
 };

test_oid_negative_place_receipt_is_rejected_without_binding_route:{
  .toid.setup[];
  badPlaces:(
    {[p;ot;s;pr;q] `orderId`status!(101j;`rejected)};
    {[p;ot;s;pr;q] (enlist `status)!enlist `open};
    {[p;ot;s;pr;q] `orderId`status!(0j;`open)};
    {[p;ot;s;pr;q] `orderId`status!(`;`open)};
    {[p;ot;s;pr;q] 0b}
  );
  {[fn]
    .toid.placeResp[`binance]:fn;
    out:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
    .test.assert["negative place receipt fails";`err in key out];
  } each badPlaces;
  .test.assertEqual["no route bound for rejected placements";0;count .exchange.coordinator.orderRoutes];
  .toid.teardown[];
 };

test_oid_stale_public_id_after_init_never_cancels_new_order:{
  .toid.setup[];
  rOld:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  oldId:rOld`orderId;

  / Reinitialize coordinator and reconnect binance in paper mode
  .exchange.coordinator.init[];
  .exchange.coordinator.setMode[`paper];
  .exchange.coordinator.connect[`binance];
  .toid.cancelLog::();

  rNew:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];
  newId:rNew`orderId;

  .test.assert["public ID after init differs from pre-init ID";not oldId~newId];
  res:.[.exchange.coordinator.cancelOrder;(`;oldId);{(enlist `err)!enlist x}];
  .test.assert["cancelling stale pre-init ID fails with Unknown order";(`err in key res) and (res`err) like "Unknown order*"];
  .test.assertEqual["cancelling stale pre-init ID makes zero adapter calls";0;count .toid.cancelLog];
  .test.assertEqual["new post-init order remains open";`open;.toid.status newId];
  .toid.teardown[];
 };

test_oid_definitive_place_rejection_marks_terminal_and_skips_emergency_stop:{
  .toid.setup[];
  .risk.riskEvents:0#.risk.riskEvents;
  cases:(
    ({[p;ot;s;pr;q] `success`status`reason!(0b;`rejected;"insufficient funds")}; "Order rejected by exchange: insufficient funds");
    ({[p;ot;s;pr;q] `ok`rejected`reason!(0b;1b;`marginExceeded)}; "Order rejected by exchange: marginExceeded");
    ({[p;ot;s;pr;q] `orderId`status`error!(101j;`rejected;"price out of range")}; "Order rejected by exchange: price out of range");
    ({[p;ot;s;pr;q] `orderId`status!(101j;`rejected)}; "Order rejected by exchange: status: rejected");
    ({[p;ot;s;pr;q] `ok`success`status!(0b;0b;`rejected)}; "Order rejected by exchange: status: rejected")
  );
  {[c]
    .exchange.coordinator.connections[`binance;`errorCount]:0j;
    .exchange.coordinator.connections[`binance;`connected]:1b;
    .toid.placeResp[`binance]:c 0;
    out:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
    .test.assert["definitive rejection errors";.toid.isErr out];
    .test.assertEqual["definitive rejection preserves exact reason";c 1;$[.toid.isErr out; out`err; ""]];
  } each cases;

  .test.assertEqual["all definitive rejections marked terminal rejected";count cases;count select from .exchange.coordinator.orderRouting where status=`rejected];
  .test.assertEqual["no definitive rejection left pending";0;count select from .exchange.coordinator.orderRouting where status=`pending];
  .test.assertEqual["no routes bound for definitive rejections";0;count .exchange.coordinator.orderRoutes];

  / Emergency stop must not treat definitively rejected rows as potentially live
  .risk.activateEmergencyStop[`drawdown;`system];
  summary:last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary;
  .test.assertEqual["emergency stop attempts zero rejected orders";0;summary`attempted];
  .test.assertEqual["emergency stop records zero failures";0;summary`failed];
  .test.assertEqual["emergency stop reports nothing still live";`symbol$();summary`stillLive];
  .toid.teardown[];
 };

test_oid_uncertain_place_reply_stays_pending_for_emergency_stop:{
  .toid.setup[];
  .risk.riskEvents:0#.risk.riskEvents;
  .toid.placeResp[`binance]:{[p;ot;s;pr;q] (enlist `status)!enlist `open};
  out1:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["uncertain reply does not signal definitive rejection";.toid.isErr[out1] and not .toid.isErrLike[out1;"Order rejected by exchange:*"]];
  .test.assert["uncertain reply signals Exchange did not accept order";.toid.isErrLike[out1;"Exchange did not accept order:*"]];

  / Adapter-thrown error stays pending and cannot spoof definitive rejection prefix
  .toid.placeResp[`binance]:{[p;ot;s;pr;q] '"Order rejected by exchange: spoofed"};
  out2:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["adapter throw does not spoof definitive rejection prefix";.toid.isErr[out2] and not .toid.isErrLike[out2;"Order rejected by exchange:*"]];

  .test.assertEqual["both uncertain outcomes stay pending";2;count select from .exchange.coordinator.orderRouting where status=`pending];
  .test.assertEqual["no routes bound for uncertain placements";0;count .exchange.coordinator.orderRoutes];

  .risk.activateEmergencyStop[`drawdown;`system];
  summary:last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary;
  .test.assertEqual["emergency stop sweeps both pending uncertain rows";2;summary`attempted];
  .test.assertEqual["emergency stop reports both pending rows still live";2;count summary`stillLive];
  .toid.teardown[];
 };

test_oid_error_only_and_contradictory_receipts_stay_pending_for_emergency_stop:{
  .toid.setup[];
  .risk.riskEvents:0#.risk.riskEvents;
  uncertain:(
    {[p;ot;s;pr;q] (enlist `error)!enlist "timed out waiting for venue acknowledgement"};
    {[p;ot;s;pr;q] `orderId`error!(101j;"timed out waiting for venue acknowledgement")};
    {[p;ot;s;pr;q] `success`error!(0b;"timed out waiting for venue acknowledgement")};
    {[p;ot;s;pr;q] `ok`error!(0b;"timeout")};
    {[p;ot;s;pr;q] `status`error!(`failed;"timeout")};
    {[p;ot;s;pr;q] `ok`success`status`error!(0b;0b;`failed;"timed out waiting for venue acknowledgement")};
    {[p;ot;s;pr;q] `ok`success`status!(0b;0b;`failed)};
    {[p;ot;s;pr;q] (enlist `status)!enlist `failed};
    {[p;ot;s;pr;q] `success`reason!(0b;"insufficient funds")};
    {[p;ot;s;pr;q] `ok`reason!(0b;`marginExceeded)};
    {[p;ot;s;pr;q] `ok`success!(0b;0b)};
    {[p;ot;s;pr;q] `status`error!(`open;"post-ack parse warning")};
    {[p;ot;s;pr;q] `orderId`status`error!(101j;`open;"post-ack parse warning")};
    {[p;ot;s;pr;q] `status`ok!(`open;0b)};
    {[p;ot;s;pr;q] `status`success!(`open;0b)};
    {[p;ot;s;pr;q] `orderId`status`rejected!(101j;`open;1b)};
    {[p;ot;s;pr;q] `status`rejected!(`rejected;0b)};
    {[p;ot;s;pr;q] `rejected`ok!(1b;1b)};
    {[p;ot;s;pr;q] `rejected`filled!(1b;1j)};
    {[p;ot;s;pr;q] `status`ok!(`rejected;1b)};
    {[p;ot;s;pr;q] `ok`success!(0b;1b)}
  );
  {[fn]
    .exchange.coordinator.connections[`binance;`errorCount]:0j;
    .exchange.coordinator.connections[`binance;`connected]:1b;
    .toid.placeResp[`binance]:fn;
    out:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
    .test.assert["error-only or contradictory receipt does not signal definitive rejection";.toid.isErr[out] and not .toid.isErrLike[out;"Order rejected by exchange:*"]];
    .test.assert["error-only or contradictory receipt signals Exchange did not accept order";.toid.isErrLike[out;"Exchange did not accept order:*"]];
  } each uncertain;

  n:count uncertain;
  .test.assertEqual["all error-only and contradictory replies stay pending";n;count select from .exchange.coordinator.orderRouting where status=`pending];
  .test.assertEqual["none of error-only or contradictory replies marked rejected";0;count select from .exchange.coordinator.orderRouting where status=`rejected];
  .test.assertEqual["no routes bound for error-only or contradictory replies";0;count .exchange.coordinator.orderRoutes];

  .risk.activateEmergencyStop[`drawdown;`system];
  summary:last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary;
  .test.assertEqual["emergency stop sweeps every pending uncertain row";n;summary`attempted];
  .test.assertEqual["emergency stop reports every pending uncertain row still live";n;count summary`stillLive];
  .toid.teardown[];
 };

test_oid_open_receipt_with_false_error_and_valid_native_id_is_accepted:{
  .toid.setup[];
  .toid.placeResp[`binance]:{[p;ot;s;pr;q] `orderId`status`error`rejected`filled`price!(101j;`open;0b;0b;0j;pr)};
  r:.exchange.coordinator.placeOrderAs[`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j];

  .test.assertEqual["accepted open receipt with error:0b returns symbol public ID";-11h;type r`orderId];
  .test.assertEqual["accepted open receipt with error:0b preserves native ID";101j;r`exchangeOrderId];
  .test.assertEqual["accepted open receipt with error:0b marks order open";`open;.toid.status r`orderId];
  .test.assert["accepted open receipt with error:0b binds route";r[`orderId] in key .exchange.coordinator.orderRoutes];

  c:.exchange.coordinator.cancelOrder[`;r`orderId];
  .test.assertEqual["accepted order with error:0b cancels cleanly via public ID";`cancelled;c`status];
  .test.assertEqual["cancel routed native ID 101j to binance";enlist (`binance;101j;-7h);.toid.cancelLog];
  .toid.teardown[];
 };

test_oid_positive_filled_rejected_receipt_stays_pending_for_emergency_stop:{
  .toid.setup[];
  .risk.riskEvents:0#.risk.riskEvents;

  / Contradictory positive-filled rejected receipt must remain pending for reconciliation
  .toid.placeResp[`binance]:{[p;ot;s;pr;q] `orderId`status`filled!(101j;`rejected;1j)};
  out:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assert["positive-filled rejected receipt does not signal definitive rejection";.toid.isErr[out] and not .toid.isErrLike[out;"Order rejected by exchange:*"]];
  .test.assert["positive-filled rejected receipt signals Exchange did not accept order";.toid.isErrLike[out;"Exchange did not accept order:*"]];

  posId:first exec orderId from .exchange.coordinator.orderRouting;
  .test.assertEqual["positive-filled rejected receipt stays pending";`pending;.toid.status posId];
  .test.assertEqual["positive-filled rejected receipt binds no route";0;count .exchange.coordinator.orderRoutes];

  / Conservative checks: negative and malformed filled values on rejected receipts also stay pending
  badFills:(
    {[p;ot;s;pr;q] `orderId`status`filled!(102j;`rejected;0.5)};
    {[p;ot;s;pr;q] `orderId`status`filled!(103j;`rejected;-1j)};
    {[p;ot;s;pr;q] `orderId`status`filled!(104j;`rejected;0Nj)};
    {[p;ot;s;pr;q] `orderId`status`filled!(105j;`rejected;"1")}
  );
  {[fn]
    .exchange.coordinator.connections[`binance;`errorCount]:0j;
    .exchange.coordinator.connections[`binance;`connected]:1b;
    .toid.placeResp[`binance]:fn;
    r:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
    .test.assert["non-zero or malformed filled rejected receipt stays uncertain";.toid.isErrLike[r;"Exchange did not accept order:*"]];
  } each badFills;

  / Zero-fill rejected control is a definitive rejection and is skipped by emergency stop
  .exchange.coordinator.connections[`binance;`errorCount]:0j;
  .exchange.coordinator.connections[`binance;`connected]:1b;
  .toid.placeResp[`binance]:{[p;ot;s;pr;q] `orderId`status`filled!(106j;`rejected;0j)};
  zeroOut:.[.exchange.coordinator.placeOrderAs;(`strat;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);{(enlist `err)!enlist x}];
  .test.assertEqual["zero-fill rejected control signals definitive rejection";"Order rejected by exchange: status: rejected";$[.toid.isErr zeroOut;zeroOut`err;""]];
  zeroId:last exec orderId from .exchange.coordinator.orderRouting;
  .test.assertEqual["zero-fill rejected control marked rejected";`rejected;.toid.status zeroId];

  pendingIds:exec orderId from .exchange.coordinator.orderRouting where status=`pending;
  .test.assertEqual["all contradictory/malformed filled rows stay pending";1+count badFills;count pendingIds];

  .risk.activateEmergencyStop[`drawdown;`system];
  summary:last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary;
  .test.assertEqual["emergency stop sweeps every pending contradictory filled row";count pendingIds;summary`attempted];
  .test.assert["emergency stop stillLive includes positive-filled rejected public ID";posId in summary`stillLive];
  .test.assert["emergency stop stillLive excludes zero-fill rejected control";not zeroId in summary`stillLive];
  .toid.teardown[];
 };

if[not `medusaRunAll in key `.; exit .test.run[`.]];

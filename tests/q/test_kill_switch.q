/ Regression for #2: the emergency stop never cancelled open orders but logged
/ "All open orders cancelled". The guarded call @[f;(ex;oid);h] applied the
/ two-argument lambda to ONE argument (the pair), so cancelOrder was never called.

\l tests/q/test_framework.q
\l src/q/schema/types.q
\l src/q/exchange/base.q
\l src/q/exchange/registry.q
\l src/q/exchange/coordinator.q
\l src/q/risk/init.q

rsKsOrigCancel:.exchange.coordinator.cancelOrder;
rsKsCalls:();
rsKsFail:`symbol$();

/ A stand-in exchange: records every (exchange;order) it is asked to cancel,
/ fails for orders listed in rsKsFail, and otherwise marks the order cancelled.
rsKsCancel:{[ex;oid]
  rsKsCalls,:enlist (ex;oid);
  if[oid in rsKsFail; '"exchange rejected cancel"];
  update status:`cancelled from `.exchange.coordinator.orderRouting where orderId=oid;
  `orderId`status!(oid;`cancelled)
 };

rsKsSetup:{[fail]
  .exchange.coordinator.init[];
  `.exchange.coordinator.connections upsert ([] exchange:`ex1`ex2`ex3; connected:110b; lastHeartbeat:3#.z.p; errorCount:3#0j; lastError:(();();()));
  `.exchange.coordinator.orderRouting upsert ([] orderId:`o1`o2`o3`o4; exchange:`ex1`ex2`ex1`ex3; routedAt:4#.z.p; status:`open`open`filled`open);
  rsKsCalls::();
  rsKsFail::fail;
  .exchange.coordinator.cancelOrder:rsKsCancel;
  .risk.deactivateEmergencyStop[`test];
  .risk.riskEvents:0#.risk.riskEvents;
 }

rsKsTeardown:{
  .exchange.coordinator.cancelOrder:rsKsOrigCancel;
  .risk.deactivateEmergencyStop[`test];
  .exchange.coordinator.init[];
 }

rsKsStatus:{[oid] first exec status from .exchange.coordinator.orderRouting where orderId=oid};
rsKsSummary:{last exec details from .risk.riskEvents where eventType=`emergencyStopCancelSummary};

test_killswitch_cancels_open_orders_on_connected_exchanges:{
  rsKsSetup[`symbol$()];
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["cancel was called once per open order, with exchange and order id";asc ((`ex1;`o1);(`ex2;`o2));asc rsKsCalls];
  .test.assertEqual["o1 is cancelled";`cancelled;rsKsStatus[`o1]];
  .test.assertEqual["o2 is cancelled";`cancelled;rsKsStatus[`o2]];
  .test.assertEqual["a filled order is left alone";`filled;rsKsStatus[`o3]];
  .test.assertEqual["an order on a disconnected exchange is not attempted";`open;rsKsStatus[`o4]];
  s:rsKsSummary[];
  .test.assertEqual["summary: two attempted";2;s`attempted];
  .test.assertEqual["summary: two cancelled";2;s`cancelled];
  .test.assertEqual["summary: none failed";0;s`failed];
  .test.assert["the stop itself is active";not first .risk.checkEmergencyStop[]];
  rsKsTeardown[];
 }

test_killswitch_counts_failures_and_still_cancels_the_rest:{
  rsKsSetup[enlist `o2];
  r:.risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["both cancels were attempted despite the failure";2;count rsKsCalls];
  .test.assertEqual["the order that could be cancelled is cancelled";`cancelled;rsKsStatus[`o1]];
  .test.assertEqual["the rejected order is still open";`open;rsKsStatus[`o2]];
  s:rsKsSummary[];
  .test.assertEqual["summary: two attempted";2;s`attempted];
  .test.assertEqual["summary: one cancelled";1;s`cancelled];
  .test.assertEqual["summary: one failed";1;s`failed];
  .test.assertEqual["the failure is logged as a risk event";1;count select from .risk.riskEvents where eventType=`emergencyStopCancelFailures];
  .test.assert["activation still completes and the stop is active";r and not first .risk.checkEmergencyStop[]];
  rsKsTeardown[];
 }

test_killswitch_with_no_open_orders_attempts_nothing:{
  rsKsSetup[`symbol$()];
  update status:`filled from `.exchange.coordinator.orderRouting;
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["no cancel calls";0;count rsKsCalls];
  .test.assertEqual["summary: none attempted";0;rsKsSummary[]`attempted];
  rsKsTeardown[];
 }

/ With no coordinator the stop still activates, but it must say it cancelled nothing.
test_killswitch_without_coordinator_reports_it_could_not_cancel:{
  rsKsSetup[`symbol$()];
  .exchange.coordinator.cancelOrder:rsKsOrigCancel;
  saved:.exchange.coordinator.cancelOrder;
  delete cancelOrder from `.exchange.coordinator;
  .risk.activateEmergencyStop[`drawdown;`system];
  .test.assertEqual["the unavailability is a risk event";1;count select from .risk.riskEvents where eventType=`emergencyStopCancelUnavailable];
  .test.assertEqual["no cancel summary is claimed";0;count select from .risk.riskEvents where eventType=`emergencyStopCancelSummary];
  .test.assert["the stop is still active";not first .risk.checkEmergencyStop[]];
  .exchange.coordinator.cancelOrder:saved;
  rsKsTeardown[];
 }

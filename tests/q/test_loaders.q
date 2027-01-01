/ Regression for #3: every source file must define its public names when loaded.
/ Each file is loaded in a fresh q process so a load error is visible and the
/ file's globals (root tables in tick/sym.q etc.) cannot leak into other tests.

loaderQ:first .z.X;

/ Start a child q (loading `file` if non-empty), feed it `probe` on stdin, return the child's output lines.
/ ("env" stops q reading a leading "q" as its own quit command; "; true" ignores the child exit status.)
spawn:{[file;probe]
  base:"/tmp/medusa_loader_",string[.z.i];
  (hsym `$base,"_in.q") 0: enlist probe;
  system "env ",loaderQ," ",file," -q < ",base,"_in.q > ",base,"_out.txt 2>&1; true";
  out:read0 hsym `$base,"_out.txt";
  hdel each hsym each `$base,/:("_in.q";"_out.txt");
  out
 }

assertLoads:{[file;names] assertLoadsAfter[();file;names]}

/ As assertLoads, but first \l's the files in `deps` (repo-relative paths).
assertLoadsAfter:{[deps;file;names]
  pre:raze {"\\l ",x,"\n"} each deps,enlist file;
  out:spawn["";pre,"-1 \"PROBE \",raze string `int${not ()~@[get;x;()]} each (),",(raze "`",/:string names),";exit 0"];
  pl:out where out like "PROBE *";
  .test.assert[file," loads without error";(0<count pl) and not any out like "'*"];
  if[0<count pl;
    flags:"1"=6_first pl;
    missing:names where not flags;
    if[count missing; -1 "    missing in ",file,": ",", " sv string missing];
    .test.assert[file," defines its public functions";0=count missing]];
  if[0=count pl; -1 "    child output:"; {-1 "      ",x} each out];
 }

test_loaders_tick:{
  assertLoads["src/q/tick/u.q";`.u.init`.u.sub`.u.unsub`.u.upd`.u.pub`.u.end];
  assertLoads["src/q/tick/sym.q";`orderbook`trade`gds_alert];
 }

test_loaders_strategy:{
  assertLoads["src/q/strategy/arb.q";`.strategy.arb.detectCross`.strategy.arb.detectDirectionalCross`.strategy.arb.rankOpportunities];
  assertLoads["src/q/strategy/mm.q";`.strategy.mm.validateOrderbook`.strategy.mm.bestBid`.strategy.mm.bestAsk];
  assertLoads["src/q/strategy/simpleArb.q";`.strategy.simpleArb.validateConfig`.strategy.simpleArb.configure`.strategy.simpleArb.tick];
  assertLoads["src/q/strategy/simpleMM.q";`.strategy.simpleMM.validateConfig`.strategy.simpleMM.configure`.strategy.simpleMM.tick];
 }

test_loaders_exchange:{
  base:enlist "src/q/exchange/base.q";
  reg:base,enlist "src/q/exchange/registry.q";
  assertLoadsAfter[base;"src/q/exchange/registry.q";enlist `.exchange.registry.isRegistered];
  assertLoadsAfter[reg;"src/q/exchange/coordinator.q";`.exchange.coordinator.init`.exchange.coordinator.connect`.exchange.coordinator.placeOrder`.exchange.coordinator.cancelOrder`.exchange.coordinator.connections`.exchange.coordinator.orderRouting];
  assertLoadsAfter[reg;"src/q/exchange/alpaca.q";`.exchange.alpaca.placeOrder`.exchange.alpaca.cancelOrder`.exchange.alpaca.orders];
 }

test_loaders_gds:{
  assertLoads["src/q/gds/alert_manager.q";`.gds.alert.init`.gds.alert.raise];
  assertLoads["src/q/gds/audit_dashboard.q";enlist `.gds.dashboard.show];
  assertLoads["src/q/gds/heartbeat_auditor.q";`.gds.heartbeat.init`.gds.heartbeat.check];
  assertLoads["src/q/gds/orderbook_auditor.q";`.gds.orderbook.init`.gds.orderbook.check];
  assertLoads["src/q/gds/perf_auditor.q";`.gds.perf.init`.gds.perf.record`.gds.perf.check];
  assertLoads["src/q/gds/trade_auditor.q";`.gds.trade.init`.gds.trade.check];
  assertLoads["src/q/gds/gds_init.q";`.gds.init`.gds.start`.gds.stop`.gds.alert.raise`.gds.perf.record];
 }

/ r.q is a process entry point: it parses fully, then connects to a tickerplant
/ and exits. A parse/assign error would print a line starting with a quote.
test_loaders_rdb_script_parses:{
  out:spawn["src/q/tick/r.q";"exit 0"];
  .test.assert["tick/r.q parses and starts";any out like "*Medusa RDB Starting*"];
  .test.assert["tick/r.q has no q errors";not any out like "'*"];
 }

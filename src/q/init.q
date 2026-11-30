/ Medusa — Main initialization script
/ Loads all modules in correct dependency order from the resolved repo root.

\d .medusa

/ Project metadata
version:"0.1.0";
name:`medusa;

/ Resolve repository root so init.q boots identically from any working directory.
resolveRoot:{[]
  envRoot:getenv `MEDUSA_ROOT;
  if[(0<count envRoot) and not ()~key hsym `$envRoot,"/src/q/init.q"; :envRoot];
  cwd:first system "pwd";
  f:string .z.f;
  if[0<count f;
    fullPath:$["/"~first f; f; cwd,"/",f];
    if[fullPath like "*/src/q/*";
      root:(last ss[fullPath;"/src/q/"])#fullPath;
      if[not ()~key hsym `$root,"/src/q/init.q"; :root]
    ]
  ];
  cands:(cwd; cwd,"/.."; cwd,"/../.."; cwd,"/../../..");
  hits:cands where {not ()~key hsym `$x,"/src/q/init.q"} each cands;
  if[0<count hits; :first hits];
  '"Cannot resolve Medusa repo root for src/q/init.q"
 };

origCwd:first system "pwd";
root:resolveRoot[];

\d .

/ Anchor working directory at repo root so nested repo-relative loaders succeed.
system "cd ",.medusa.root;

/ Display banner
-1 "========================================";
-1 "  Medusa — Algorithmic Trading System";
-1 "  Version: ",.medusa.version;
-1 "========================================";
-1 "";

/ Load schema (table definitions)
-1 "Loading schema...";
system "l ",.medusa.root,"/src/q/schema/init.q";
.qg.loadAllSchemas[];
.qg.initAllTables[];
.qg.validateSchema[];

/ Load libraries
-1 "Loading libraries...";
system "l ",.medusa.root,"/src/q/lib/money.q";
system "l ",.medusa.root,"/src/q/lib/logger.q";
system "l ",.medusa.root,"/src/q/lib/cleanup.q";
system "l ",.medusa.root,"/src/q/config/config.q";
system "l ",.medusa.root,"/src/q/config/riskLimits.q";

/ Load pricing modules
-1 "Loading pricing modules...";
system "l ",.medusa.root,"/src/q/pricing/init.q";

/ Load exchange wrappers
-1 "Loading exchange wrappers...";
system "l ",.medusa.root,"/src/q/exchange/base.q";
system "l ",.medusa.root,"/src/q/exchange/registry.q";
system "l ",.medusa.root,"/src/q/exchange/calendar.q";
system "l ",.medusa.root,"/src/q/exchange/stub.q";
system "l ",.medusa.root,"/src/q/exchange/alpaca.q";
system "l ",.medusa.root,"/src/q/exchange/coordinator.q";

/ Load strategy libraries
-1 "Loading strategy libraries...";
system "l ",.medusa.root,"/src/q/strategy/arb.q";

/ Load engine
/ -1 "Loading strategy engine...";
/ system "l ",.medusa.root,"/src/q/engine/harness.q";

/ Load audit system
-1 "Loading audit system...";
system "l ",.medusa.root,"/src/q/audit/audit.q";
system "l ",.medusa.root,"/src/q/audit/order.q";
system "l ",.medusa.root,"/src/q/audit/volume_balance.q";
system "l ",.medusa.root,"/src/q/audit/fiat_balance.q";
system "l ",.medusa.root,"/src/q/audit/ledger.q";
system "l ",.medusa.root,"/src/q/audit/position_cache.q";
system "l ",.medusa.root,"/src/q/audit/runner.q";

/ Load risk management
system "l ",.medusa.root,"/src/q/risk/init.q";

/ Load TCA (Transaction Cost Analysis)
-1 "Loading TCA module...";
system "l ",.medusa.root,"/src/q/tca/init.q";

/ Load risk limits from config
-1 "Loading risk limits configuration...";
.config.risk.loadLimits[`$":",.medusa.root,"/configs/risk-limits.json"];

/ Restrict who can connect and what a message may call (must be loaded last)
-1 "Locking down IPC...";
system "cd ",.medusa.root,"/src/q";
\l lib/ipc_security.q
system "cd ",.medusa.origCwd;

/ Schedule cleanup (run hourly)
-1 "Scheduling event log cleanup...";
.cleanup.scheduleCleanup[];

-1 "";
-1 "Medusa initialized successfully";
-1 "Available namespaces: .schema .money .log .cleanup .conf .qg .exchange .strategy .audit .risk .tca .pricing .config";
-1 "Core tables: exchange balance position target order trade transaction datum flag";
-1 "TCA tables: tcaBenchmark preTradeTCA tcaReport";
-1 "Exchange wrappers: base, registry, stub, coordinator";
-1 "Strategy libraries: arb (arbitrage detection)";
-1 "Audit system: ORDER, VOLUME_BALANCE, FIAT_BALANCE, LEDGER, POSITION_CACHE";
-1 "Risk management: position limits, order size, exposure, drawdown, emergency stop";
-1 "TCA: benchmark tracking, pre-trade estimates, post-trade reports, aggregate analytics";
-1 "Logging: structured logging with INFO/WARN/ERROR/CRITICAL levels";
-1 "Cleanup: hourly event log pruning (24h retention, 1h for snapshots)";
-1 "Config: risk limits loaded from configs/risk-limits.json";
-1 "";

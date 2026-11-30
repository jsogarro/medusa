/ Risk Management — Module Loader
/ Loads all risk sub-modules in dependency order from the resolved repo root.

-1 "Loading risk management...";

.risk.resolveRoot:{[]
  envRoot:getenv `MEDUSA_ROOT;
  if[(0<count envRoot) and not ()~key hsym `$envRoot,"/src/q/risk/schema.q"; :envRoot];
  cwd:first system "pwd";
  f:string .z.f;
  if[0<count f;
    fullPath:$["/"~first f; f; cwd,"/",f];
    if[fullPath like "*/src/q/*";
      root:(last ss[fullPath;"/src/q/"])#fullPath;
      if[not ()~key hsym `$root,"/src/q/risk/schema.q"; :root]
    ]
  ];
  cands:(cwd; cwd,"/.."; cwd,"/../.."; cwd,"/../../..");
  hits:cands where {not ()~key hsym `$x,"/src/q/risk/schema.q"} each cands;
  if[0<count hits; :first hits];
  '"Cannot resolve Medusa repo root for risk/init.q"
 };

.risk.loaderRoot:.risk.resolveRoot[];

/ Load schema first (table definitions)
system "l ",.risk.loaderRoot,"/src/q/risk/schema.q";
system "l ",.risk.loaderRoot,"/src/q/lib/money.q";

/ Load individual checkers
system "l ",.risk.loaderRoot,"/src/q/risk/positionLimits.q";
system "l ",.risk.loaderRoot,"/src/q/risk/orderSizeLimits.q";
system "l ",.risk.loaderRoot,"/src/q/risk/exposureLimits.q";
system "l ",.risk.loaderRoot,"/src/q/risk/drawdownMonitor.q";
system "l ",.risk.loaderRoot,"/src/q/risk/emergencyStop.q";

/ Load advanced risk controls
system "l ",.risk.loaderRoot,"/src/q/risk/rateLimiting.q";
system "l ",.risk.loaderRoot,"/src/q/risk/correlationLimits.q";
system "l ",.risk.loaderRoot,"/src/q/risk/concentrationLimits.q";
system "l ",.risk.loaderRoot,"/src/q/risk/marketImpact.q";
system "l ",.risk.loaderRoot,"/src/q/risk/circuitBreaker.q";
system "l ",.risk.loaderRoot,"/src/q/risk/pnlAttribution.q";
system "l ",.risk.loaderRoot,"/src/q/risk/marketHours.q";

/ Load intraday risk modules
system "l ",.risk.loaderRoot,"/src/q/risk/realtimePnL.q";
system "l ",.risk.loaderRoot,"/src/q/risk/exposureHeatmap.q";
system "l ",.risk.loaderRoot,"/src/q/risk/orderFlowRisk.q";
system "l ",.risk.loaderRoot,"/src/q/risk/alertEngine.q";
system "l ",.risk.loaderRoot,"/src/q/risk/riskSnapshot.q";

/ Load Phase 3: Alpaca equity regulations
system "l ",.risk.loaderRoot,"/src/q/risk/pdt.q";
system "l ",.risk.loaderRoot,"/src/q/risk/margin.q";
system "l ",.risk.loaderRoot,"/src/q/risk/settlement.q";

/ Load validation pipeline (depends on all checkers)
system "l ",.risk.loaderRoot,"/src/q/risk/validate.q";

-1 "  Risk management loaded: .risk namespace";

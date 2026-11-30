/ ============================================================================
/ tp.q - Medusa Tickerplant Entrypoint
/ ============================================================================
/ Loads the tickerplant schema and utility library, initializes managed tables,
/ and applies IPC security last. Resolves paths from a single repo root so it
/ boots identically from the repository root, src/q, or any other directory.
//
/ Usage:
/   q src/q/tick/tp.q -p 5010
/ ============================================================================

.tp.resolveRoot:{[]
  envRoot:getenv `MEDUSA_ROOT;
  if[(0<count envRoot) and not ()~key hsym `$envRoot,"/src/q/tick/u.q"; :envRoot];
  cwd:first system "pwd";
  cands:(cwd; cwd,"/.."; cwd,"/../.."; cwd,"/../../..");
  hits:cands where {not ()~key hsym `$x,"/src/q/tick/u.q"} each cands;
  if[0<count hits; :first hits];
  f:string .z.f;
  if[f like "*/src/q/*";
    root:(first ss[f;"/src/q/"])#f;
    if[not ()~key hsym `$root,"/src/q/tick/u.q"; :root]
  ];
  '"Cannot resolve Medusa repo root for tick/tp.q"
 };

.tp.root:.tp.resolveRoot[];

system "l ",.tp.root,"/src/q/tick/sym.q";
system "l ",.tp.root,"/src/q/tick/u.q";
.u.init[`orderbook`trade`gds_alert];

/ Lock down IPC last so nothing reinstalls .z handlers after it.
system "l ",.tp.root,"/src/q/lib/ipc_security.q";

-1 "Medusa Tickerplant initialized on port ",string system "p";

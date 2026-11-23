/ ============================================================================
/ ipc_security.q - Lock down the q process's IPC surface
/ ============================================================================
/ By default a q process accepts any client, evaluates whatever message it is
/ sent (q strings, function calls and HTTP queries alike) and so hands out remote
/ code execution. This module installs:
/   .z.pw  login check: credentials from MEDUSA_KDB_USER / MEDUSA_KDB_PASSWORD;
/          with none configured only loopback clients are accepted
/   .z.pg  sync messages:  allow-list of calls (subscribe / unsubscribe / info, plus the
/          few risk and order calls the desktop client makes)
/   .z.ps  async messages: allow-list of calls (the publisher's .u.upd)
/   .z.ph .z.pp .z.ws  HTTP and websocket access refused
/ A message is accepted only if it calls an allowed function with constant
/ arguments; q string messages are parsed and every argument checked, so
/ ".u.upd[`trade;system\"id\"]" is refused. Publishers keep working because
/ they send exactly ".u.upd[`table;enlist(...)]".
/ ============================================================================

\d .ipc

/ Functions each kind of message may call
syncAllow:`.u.sub`.u.unsub`.u.subCount`.u.subInfo`.risk.activateEmergencyStop`.risk.validateOrder`.exchange.coordinator.placeOrder`.exchange.coordinator.cancelOrder;
asyncAllow:`.u.upd;

/ Constants only: an expression is safe if it is data, a clock variable, or built
/ from enlist and the $ cast out of safe parts (the shapes the publishers send).
safeHeads:("enlist";enlist "$");
safeRefs:`.z.p`.z.d`.z.t;

isSafeExpr:{[t]
  if[-11h=type t; :t in safeRefs];             / a bare symbol is a variable reference
  if[not 0h=type t; :1b];                      / atoms, vectors, strings, tables: data
  if[0=count t; :1b];
  if[not (-3!first t) in safeHeads; :0b];      / any other function head: refuse
  all .z.s each 1_t
 };

/ Is a message a call to one of `allowed` with only constant arguments?
/ Accepts a q string (parsed and checked) or a list (function; args...).
allowedMessage:{[m;allowed]
  / a q string: parse it, then check the function and every argument
  if[10h=type m;
    t:@[parse;m;{0b}];
    if[not 0h=type t; :0b];
    if[0=count t; :0b];
    :$[-11h=type first t; ((first t) in allowed) and all isSafeExpr each 1_t; 0b]
  ];
  / a list (function; args...): all symbols arrives as a symbol vector, otherwise general
  if[11h=type m; :(first m) in allowed];
  if[0h=type m; :$[-11h=type first m; (first m) in allowed; 0b]];
  0b
 };

deny:{[kind;m]
  -1 "[SECURITY] refused ",string[kind]," message from ",string[.z.u]," @ ",("." sv string `int$0x0 vs .z.a),": ",80 sublist .Q.s1 m;
 };

/ Is this login acceptable? addr is the client's IPv4 address as an int.
/ With no credentials configured only loopback (127.0.0.1) is accepted.
authenticate:{[user;pass;addr;cfgUser;cfgPass]
  configured:(not null cfgUser) and 0<count cfgPass;
  $[configured;
    (not null user) and (user=cfgUser) and (md5 pass)~md5 cfgPass;
    addr=2130706433i]
 };

/ ============================================================================
/ HANDLERS
/ ============================================================================

install:{[]
  `.z.pw set {[u;p] .ipc.authenticate[u;p;.z.a;`$getenv`MEDUSA_KDB_USER;getenv`MEDUSA_KDB_PASSWORD]};
  `.z.pg set {[m] if[not .ipc.allowedMessage[m;.ipc.syncAllow]; .ipc.deny[`sync;m]; 'access]; value m};
  `.z.ps set {[m] if[not .ipc.allowedMessage[m;.ipc.asyncAllow]; .ipc.deny[`async;m]; :()]; value m};
  `.z.ph set {[x] .h.hn["403 Forbidden";`txt;"forbidden"]};
  `.z.pp set {[x] .h.hn["403 Forbidden";`txt;"forbidden"]};
  `.z.ws set {[x] .ipc.deny[`websocket;x]};
 };

\d .

.ipc.install[];

-1 "  IPC security loaded: .z.pw .z.pg .z.ps .z.ph .z.pp .z.ws restricted";

/ Regression for #10: the q process on port 5010 accepted any client, evaluated any
/ message (including HTTP queries), and .u.upd inserted into whichever table was named.

\l tests/q/test_framework.q
\l src/q/tick/sym.q
\l src/q/tick/u.q
\l src/q/lib/ipc_security.q

rsLoop:2130706433i;     / 127.0.0.1
rsRemote:167772161i;    / 10.0.0.1

/ ---- authentication ----
test_ipc_auth_without_credentials_allows_loopback_only:{
  .test.assert["loopback is allowed";.ipc.authenticate[`anyone;"x";rsLoop;`;""]];
  .test.assert["a remote client is refused";not .ipc.authenticate[`anyone;"x";rsRemote;`;""]];
  .test.assert["a remote client with an empty user is refused";not .ipc.authenticate[`;"";rsRemote;`;""]];
 }

test_ipc_auth_with_credentials_requires_them_from_everywhere:{
  .test.assert["right user and password from a remote host";.ipc.authenticate[`medusa;"s3cret";rsRemote;`medusa;"s3cret"]];
  .test.assert["right user and password from loopback";.ipc.authenticate[`medusa;"s3cret";rsLoop;`medusa;"s3cret"]];
  .test.assert["wrong password is refused";not .ipc.authenticate[`medusa;"wrong";rsRemote;`medusa;"s3cret"]];
  .test.assert["wrong user is refused";not .ipc.authenticate[`mallory;"s3cret";rsRemote;`medusa;"s3cret"]];
  .test.assert["empty credentials are refused even from loopback";not .ipc.authenticate[`;"";rsLoop;`medusa;"s3cret"]];
 }

test_ipc_pw_hook_reads_credentials_from_the_environment:{
  `MEDUSA_KDB_USER setenv "medusa";
  `MEDUSA_KDB_PASSWORD setenv "s3cret";
  ok:.z.pw[`medusa;"s3cret"];
  bad:.z.pw[`medusa;"nope"];
  `MEDUSA_KDB_USER setenv "";
  `MEDUSA_KDB_PASSWORD setenv "";
  .test.assert["the hook accepts the configured login";ok];
  .test.assert["the hook refuses a wrong password";not bad];
 }

/ ---- message allow-list ----
/ The exact strings the Rust publishers send
rsOkMsgs:(
  ".u.upd[`orderbook;enlist(2026.11.23D01:00:00.000000000;`binance;`BTCUSD;1 2 3f;4 5 6f;5j;0.5)]";
  ".u.upd[`trade;enlist(2026.11.23D01:00:00.000000000;`binance;`BTCUSD;`t1;100.5;2.0;`buy;201.0)]";
  ".u.upd[`gds_alert;enlist(.z.p;`INFO;`hb;`$\"msg x\";`kraken;`BTCUSD)]";
  ".u.upd[`equityTrade;enlist(2026.11.23D01:00:00.000000000;`alpaca;`AAPL;`123;150.5;100;`unknown;15050.0)]");

rsBadMsgs:(
  "system\"id\"";
  "\\ls";
  ".u.upd[`trade;system\"id\"]";
  ".u.upd[`trade;1];system\"id\"";
  "{system\"id\"}[]";
  "value\"system 1\"";
  "hopen 5010";
  ".u.sub[`trade;`] , system\"id\"";
  "1+1");

test_ipc_async_allows_publisher_strings_and_blocks_everything_else:{
  allowed:{.ipc.allowedMessage[x;.ipc.asyncAllow]} each rsOkMsgs;
  .test.assert["every publisher message is allowed";all allowed];
  blocked:{.ipc.allowedMessage[x;.ipc.asyncAllow]} each rsBadMsgs;
  .test.assert["no injection is allowed";not any blocked];
  .test.assert["a function-call message for an allowed function is allowed";.ipc.allowedMessage[(`.u.upd;`trade;([] a:1 2));.ipc.asyncAllow]];
  .test.assert["a list message naming system is blocked";not .ipc.allowedMessage[(`system;"id");.ipc.asyncAllow]];
  .test.assert["a lambda message is blocked";not .ipc.allowedMessage[({system"id"};::);.ipc.asyncAllow]];
  .test.assert["a bare symbol message is blocked";not .ipc.allowedMessage[`.u.subInfo;.ipc.asyncAllow]];
 }

test_ipc_sync_allowlist_is_subscription_calls_only:{
  .test.assert["subscribing is allowed";.ipc.allowedMessage[".u.sub[`trade;`]";.ipc.syncAllow]];
  .test.assert["a list-form subscribe is allowed";.ipc.allowedMessage[(`.u.sub;`trade;`);.ipc.syncAllow]];
  .test.assert["publishing is not a sync call";not .ipc.allowedMessage[".u.upd[`trade;enlist(.z.p;`a;`b;`c;1f;1f;`buy;1f)]";.ipc.syncAllow]];
  .test.assert["system is blocked";not .ipc.allowedMessage["system\"id\"";.ipc.syncAllow]];
 }

/ ---- the handlers themselves ----
test_ipc_handlers_evaluate_allowed_and_refuse_the_rest:{
  `rsProbe set 0;
  `rsProbeFn set {rsProbe+:1};
  .ipc.syncAllow:.ipc.syncAllow,`rsProbeFn;
  .ipc.asyncAllow:.ipc.asyncAllow,`rsProbeFn;
  / allowed sync call returns its result
  .z.pg[(`rsProbeFn;::)];
  .test.assertEqual["an allowed sync call ran";1;rsProbe];
  / a blocked sync call signals and does not run
  r:@[.z.pg;"rsProbe:99";{`refused}];
  .test.assertEqual["a blocked sync call is refused";`refused;r];
  .test.assertEqual["and did not run";1;rsProbe];
  / a blocked async message is dropped silently and does not run
  .z.ps["rsProbe:99"];
  .test.assertEqual["a blocked async message did not run";1;rsProbe];
  .z.ps[(`rsProbeFn;::)];
  .test.assertEqual["an allowed async message ran";2;rsProbe];
  .ipc.syncAllow:.ipc.syncAllow except `rsProbeFn;
  .ipc.asyncAllow:.ipc.asyncAllow except `rsProbeFn;
 }

test_ipc_http_handlers_refuse_queries:{
  .test.assert["GET is refused";(.z.ph[enlist "?system\"id\""]) like "HTTP/1.1 403*"];
  .test.assert["POST is refused";(.z.pp[("";"")]) like "HTTP/1.1 403*"];
 }

/ ---- .u.upd and .u.sub only touch the tickerplant tables ----
test_ipc_upd_inserts_only_into_tickerplant_tables:{
  / a private tickerplant table, so other test files' root tables cannot interfere
  saved:.u.allowedTables;
  .u.allowedTables:.u.allowedTables,`rsTp;
  `rsTp set ([] time:`timestamp$(); sym:`symbol$(); price:`float$());
  `rsVictim set ([] a:1 2);
  row:([] time:enlist .z.p; sym:enlist `BTCUSD; price:enlist 100.5);
  .u.upd[`rsTp;row];
  .test.assertEqual["an allowed table receives the row";1;count rsTp];
  .u.upd[`rsVictim;([] a:enlist 9)];
  .test.assertEqual["an arbitrary table is left alone";1 2;exec a from rsVictim];
  .u.upd[`rsNoSuchTable;row];
  .test.assert["a table that does not exist is not created";not `rsNoSuchTable in tables `.];
  .u.upd[`;row];
  .test.assertEqual["a null table name inserts nothing";1;count rsTp];
  .u.allowedTables:saved;
 }

test_ipc_sub_does_not_hand_out_arbitrary_variables:{
  `rsSecret set ([] password:enlist "hunter2");
  r:@[.u.sub[`rsSecret];`symbol$();{`refused}];
  .test.assertEqual["subscribing to a non-tickerplant name is refused";`refused;r];
 }

/ ---- compose publishes q only on loopback ----
test_ipc_compose_binds_q_ports_to_loopback:{
  lines:read0 hsym `$"docker-compose.yml";
  published:lines where {(0<count ss[x;"- \""]) and 0<count ss[x;":501"]} each lines;
  .test.assert["the q ports are listed";0<count published];
  .test.assert["each is bound to 127.0.0.1";all {0<count ss[x;"\"127.0.0.1:"]} each published];
 }

/ ---- arguments are checked recursively, not just the head ----
rsNestedBad:(
  ".u.upd[`trade;enlist system\"id\"]";
  ".u.upd[`trade;enlist enlist system\"id\"]";
  ".u.upd[`trade;enlist(.z.p;`binance;system\"id\")]";
  ".u.upd[`trade;enlist(1;`$system\"id\")]";
  ".u.upd[`trade;enlist(1;`$ enlist system\"id\")]";
  ".u.upd[`trade;enlist(1;value\"1\")]";
  ".u.upd[`trade;enlist(1;.u.subInfo)]";
  ".u.upd[`trade;enlist(1;{system\"id\"}[])]");

test_ipc_isSafeExpr_checks_nested_arguments:{
  .test.assert["a call buried under enlist is refused";not .ipc.allowedMessage[rsNestedBad 0;.ipc.asyncAllow]];
  .test.assert["every nested form is refused";not any {.ipc.allowedMessage[x;.ipc.asyncAllow]} each rsNestedBad];
  p:parse rsNestedBad 0;
  .test.assert["the unsafe arg is unsafe on its own";not .ipc.isSafeExpr p 2];
  .test.assert["and an enlist of safe parts stays safe";.ipc.isSafeExpr parse "enlist(1;`a;.z.p)"];
 }

/ ---- websocket: refused for everything, never evaluated ----
test_ipc_ws_never_evaluates_a_message:{
  `rsWsProbe set 0;
  `rsWsFn set {rsWsProbe+:1};
  .ipc.syncAllow:.ipc.syncAllow,`rsWsFn;
  .ipc.asyncAllow:.ipc.asyncAllow,`rsWsFn;
  .z.ws["rsWsProbe:99"];
  .test.assertEqual["a string message did not run";0;rsWsProbe];
  .z.ws["system\"id\""];
  .z.ws[(`rsWsFn;::)];
  .test.assertEqual["even an allow-listed call is not run over a websocket";0;rsWsProbe];
  .ipc.syncAllow:.ipc.syncAllow except `rsWsFn;
  .ipc.asyncAllow:.ipc.asyncAllow except `rsWsFn;
 }

/ ---- init.q loads the lock-down, and loads it last ----
test_ipc_init_loads_ipc_security_last:{
  lines:read0 `:src/q/init.q;
  loads:lines where {"\\l "~3#x} each lines;
  .test.assert["init.q loads lib/ipc_security.q";any loads like "*lib/ipc_security.q*"];
  .test.assertEqual["and it is the last module loaded, so nothing reinstalls .z handlers after it";"\\l lib/ipc_security.q";last loads];
  .test.assert["and only once";1=sum loads like "*ipc_security*"];
 }

/ ---- the calls the desktop client makes must pass for a logged-in client, and only those ----
/ Electron sends q strings for the emergency stop and function+args lists for the rest.
electronMsgs:(
  ".risk.activateEmergencyStop[`manual;`ui]";
  (`.risk.validateOrder;`momentum;`BTCUSD;`binance;`buy;1000000j;50000000000j);
  (`.exchange.coordinator.placeOrder;`binance;`BTCUSD;`limit;`buy;50000000000j;1000000j);
  (`.exchange.coordinator.cancelOrder;`binance;`ord1));

desktopAllowed:{.ipc.allowedMessage[x;.ipc.syncAllow]};
test_ipc_sync_allows_desktop_emergency_stop:{.test.assert["emergency stop string is allowed";desktopAllowed electronMsgs 0]};
test_ipc_sync_allows_desktop_validate_order:{.test.assert["validateOrder call is allowed";desktopAllowed electronMsgs 1]};
test_ipc_sync_allows_desktop_place_order:{.test.assert["placeOrder call is allowed";desktopAllowed electronMsgs 2]};
test_ipc_sync_allows_desktop_cancel_order:{.test.assert["cancelOrder call is allowed";desktopAllowed electronMsgs 3]; .test.assert["and as an all-symbol vector";desktopAllowed `.exchange.coordinator.cancelOrder`binance`ord1]};

test_ipc_sync_still_refuses_functions_outside_the_allow_list:{
  .test.assert["a risk function that is not listed is refused";not .ipc.allowedMessage[".risk.deactivateEmergencyStop[`ui]";.ipc.syncAllow]];
  .test.assert["an unlisted function in list form is refused";not .ipc.allowedMessage[(`.exchange.coordinator.reset;`binance);.ipc.syncAllow]];
  .test.assert["an injected argument to a listed call is refused";not .ipc.allowedMessage[".risk.activateEmergencyStop[`manual;system\"id\"]";.ipc.syncAllow]];
  .test.assert["the desktop calls are not async messages";not any {.ipc.allowedMessage[x;.ipc.asyncAllow]} each electronMsgs];
 }

test_ipc_desktop_calls_need_a_login:{
  / the handlers only run for a client that passed .z.pw, so a failed login is what keeps these out
  .test.assert["no credentials configured: a remote client cannot log in";not .ipc.authenticate[`electron;"x";rsRemote;`;""]];
  .test.assert["credentials configured: a wrong password cannot log in";not .ipc.authenticate[`electron;"bad";rsRemote;`medusa;"s3cret"]];
 }

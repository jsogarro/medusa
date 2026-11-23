/ ============================================================================
/ u.q - Tickerplant Utility Functions
/ ============================================================================
//
/ Standard kdb+tick infrastructure providing:
/   - .u.init   : Initialize tables from schema
/   - .u.sub    : Subscribe to updates (by table and symbol)
/   - .u.upd    : Receive data from publishers, distribute to subscribers
/   - .u.pub    : Publish updates to all subscribers for a table
/   - .u.end    : End-of-day processing
//
/ Usage:
/   Load after sym.q in the tickerplant process
/ ============================================================================

\d .u

/ Subscriber registry: handle -> (table names; symbol lists)
/ Each subscriber is keyed by handle (IPC connection)
w:()!();

/ Tables being managed by this tickerplant
/ Set during .u.init from global namespace
t:();

/ Tables publishers may write to and subscribers may read. .u.upd and .u.sub refuse any
/ other name, so a client cannot insert into or read arbitrary variables of the process.
allowedTables:`orderbook`trade`gds_alert`equityTrade`equityQuote`equityBar;

/ Is tn a tickerplant table that exists?
isAllowedTable:{[tn] (not null tn) and (tn in allowedTables) and tn in tables `.};

/ Log handle for journaling (if enabled)
/ Set to 0Ni for no journaling, or file handle for persistence
L:0Ni;

/ ============================================================================
/ INITIALIZATION
/ ============================================================================

/ Initialize tickerplant tables and metadata
/ @param tables symbol list - Table names to manage (empty list = all tables)
/ @return null
init:{[tables]
  / Store table list - always as symbol list, never as dict
  t::$[count tables; tables; `symbol$()];
  if[count tables; allowedTables::tables];

  / Initialize subscriber registry as empty
  w::()!();

  / Display init confirmation
  -1 ".u.init complete — managing tables: ",(" " sv string t);
 };

/ ============================================================================
/ SUBSCRIPTION MANAGEMENT
/ ============================================================================

/ Register a subscription: w[h] is (table names; one symbol list per table, empty = all)
addSub:{[h;tn;syms]
  if[not h in key w; w[h]:(`symbol$();())];
  if[not tn in first w h;
    w[h]:(w[h][0],tn; w[h][1],enlist distinct ((),syms) except `)
  ];
 };

/ Async send to a subscriber handle (a seam so tests can capture deliveries)
send:{[h;m] (neg h) m};

/ Subscribe caller to updates
/ @param tableName symbol - Table to subscribe to (` = all tables)
/ @param symList symbol list - Symbols to subscribe (` or () = all symbols)
/ @return (table name; table data) pair for recovery
sub:{[tableName;symList]
  handle:.z.w;  / Caller's handle

  / Only tickerplant tables can be subscribed to (` = all of them)
  if[not (tableName~`) or isAllowedTable[tableName];
    -1 "[SECURITY] .u.sub refused for table: ",string tableName;
    '"access"
  ];

  addSub[handle;tableName;symList];

  / Return table data for recovery (full snapshot)
  / If specific table requested, return that table; otherwise return all
  if[tableName~`;
    :(`;{x!get each x}t)
  ];

  (tableName; $[count symList;
    ?[tableName;enlist(in;`sym;enlist symList);0b;()];
    get tableName])
 };

/ Unsubscribe caller
/ @param tableName symbol - Table to unsubscribe from
/ @return null
unsub:{[tableName]
  handle:.z.w;

  if[handle in key w;
    / Remove table from subscriber's list
    idx:where not tableName = first w[handle];
    w[handle]:(w[handle][0][idx]; w[handle][1][idx]);

    / If no tables left, remove subscriber entirely
    if[0=count first w[handle]; w::handle _ w];
  ];
 };

/ ============================================================================
/ DATA DISTRIBUTION
/ ============================================================================

/ Payload -> table with the schema of tn. Accepts a table carrying exactly the schema's
/ column names (any order; a one-row or multi-row table), or a row / column list.
/ Signals on missing, extra or renamed columns, mistyped columns or a wrong shape.
norm:{[tn;d]
  s:0#get tn;
  if[98h=type d;
    if[not (asc cols d)~asc cols s; 'mismatch];
    d:(cols s)#d
  ];
  s upsert d
 };

/ Receive data from publisher and distribute to subscribers
/ @param tableName symbol - Table receiving data
/ @param data table - Data rows to insert and publish
/ @return null
upd:{[tableName;data]
  / Only tickerplant tables accept rows: never insert into a caller-chosen variable
  if[not isAllowedTable[tableName];
    -1 "[SECURITY] .u.upd refused for table: ",string tableName;
    :(::)
  ];

  / Normalise the payload to a table in schema column order, insert it and keep it
  / for publishing; any wrong shape or type signals and is logged below.
  / (.[f;args;h] applies f to both arguments; @[f;(a;b);h] would pass one and never insert)
  result:.[{[tn;d] t:norm[tn;d]; tn insert t; t}; (tableName;data); {[tn;d;err]
    -1 "[ERROR] Failed to insert into ",string[tn],": ",err;
    if[not ()~key `.gds.alert.raise;
      .gds.alert.raise[`CRITICAL;`tickerplant;"Insert failed for ",string[tn];`error`count!(err;count d)]];
    0b
  }[tableName;data]];

  / Only publish if insert succeeded
  if[98h=type result;
    pub[tableName;result];
  ];
 };

/ Rows of d that subscriber h wants for table tn (empty if it is not subscribed).
/ No lambda here refers to an outer local: q lambdas have no closures.
feed:{[tn;d;h]
  e:w h;
  i:where (e 0) in (tn;`);
  if[0=count i; :0#d];
  sl:e[1] i;
  if[(any 0=count each sl) or not `sym in cols d; :d];
  d where (d`sym) in raze sl
 };

/ Deliver to one subscriber; a failing subscriber is logged and never stops the rest
deliver:{[tn;d;h]
  r:feed[tn;d;h];
  if[count r; send[h;(`.u.upd;tn;r)]];
 };

/ Publish data to all subscribers of a table
/ @param tableName symbol - Table name
/ @param data table - Data to publish (one-row or multi-row table)
/ @return null
pub:{[tableName;data]
  {[tn;d;h] @[deliver[tn;d];h;{[h;e] -1 "[ERROR] publish to handle ",string[h]," failed: ",e;}[h]]}[tableName;data] each key w;
 };

/ ============================================================================
/ END-OF-DAY PROCESSING
/ ============================================================================

/ End-of-day processing
/ @param date date - Date to process (typically .z.d)
/ @return null
end:{[date]
  -1 ".u.end called for date: ",string date;

  / Send end-of-day message to all subscribers
  {(neg x)`.u.end} each key w;

  / Close log handle if open
  if[not 0Ni~L; hclose L; L::0Ni];

  -1 ".u.end complete";
 };

/ ============================================================================
/ UTILITY FUNCTIONS
/ ============================================================================

/ Get subscriber count
/ @return long - Number of active subscribers
subCount:{[] count w};

/ Get subscriber info
/ @return table - Subscriber details (handle, tables, symbols)
subInfo:{[]
  flip `handle`tables`symbols!(key w; first each value w; last each value w)
 };

-1 ".u namespace loaded: init, sub, unsub, upd, pub, end, subCount, subInfo";

\d .

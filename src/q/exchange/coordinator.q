/ ============================================================================
/ coordinator.q - Exchange Coordinator for Multi-Exchange Orchestration
/ ============================================================================
/ // Provides:
/   - Multi-exchange connection management
/   - Order routing across exchanges
/   - Balance management and fund allocation
/   - Cross-exchange position aggregation
/   - Exchange health monitoring
/ // Dependencies:
/   - base.q (exchange interface)
/   - registry.q (exchange implementation registry)
/ // Functions:
/   - init: Initialize coordinator
/   - connect: Connect to exchange
/   - disconnect: Disconnect from exchange
/   - placeOrder: Place order with routing
/   - cancelOrder: Cancel order
/   - getBalance: Get balance across exchanges
/   - getAllBalances: Get balances for all exchanges
/   - getPosition: Get position across exchanges
/   - getAllPositions: Get positions across all exchanges
/   - getHealthStatus: Get exchange health status
/ ============================================================================

\d .exchange

// ============================================================================
// STATE TABLES
// ============================================================================

/ Exchange connections (keyed by exchange)
coordinator.connections:([exchange:`symbol$()]
  connected:`boolean$();
  lastHeartbeat:`timestamp$();
  errorCount:`long$();
  lastError:()
 );

/ Balance cache (keyed by exchange and currency)
coordinator.balances:([exchange:`symbol$(); currency:`symbol$()]
  amount:`float$();
  available:`float$();
  reserved:`float$();
  lastUpdate:`timestamp$()
 );

/ Position cache (keyed by exchange and pair)
coordinator.positions:([exchange:`symbol$(); pair:`symbol$()]
  quantity:`float$();
  avgPrice:`float$();
  unrealizedPnL:`float$();
  lastUpdate:`timestamp$()
 );

/ Order routing state (keyed by order ID)
coordinator.orderRouting:([orderId:`symbol$()]
  exchange:`symbol$();
  routedAt:`timestamp$();
  status:`symbol$()
 );

/ Strategy, pair and side of each routed order, so a later fill can be booked against
/ the strategy that placed it (keyed by coordinator order ID)
coordinator.orderOwners:([orderId:`symbol$()] strategy:`symbol$(); pair:`symbol$(); side:`symbol$());

/ Cumulative filled quantity already booked into risk, per coordinator order ID
coordinator.bookedFills:()!();

/ Fallback when coordinator.q is loaded standalone without base.q
if[()~key `.exchange.isValidNativeOrderId;
  .exchange.isValidNativeOrderId:{[oid]
    $[-7h=type oid; oid > 0j; -11h=type oid; not null oid; 0b]
   }];

/ Authoritative route per public coordinator order ID.
/ nativeOrderId stores a 1-element list (or empty list for dryrun) so long and symbol
/ venue IDs coexist in one general list column without type promotion errors.
coordinator.orderRoutes:([orderId:`symbol$()]
  exchange:`symbol$();
  nativeOrderId:();
  nativeOrderIdType:`short$();
  mode:`symbol$();
  ambiguous:`boolean$()
 );

/ The exchange's own order ID for each coordinator order ID (what cancelOrder must send).
/ Each value is a one-element list so venues with different ID types (long, symbol) can coexist.
coordinator.exchangeOrderIds:()!();

/ Coordinator mode (dryrun or paper)
coordinator.coordinatorMode:`dryrun;

/ Monotonic generation sequence (never reset by init) so stale public IDs cannot collide after init
if[()~key `.exchange.coordinator.generationSeq; coordinator.generationSeq:0j];
coordinator.nextGeneration:{[]
  coordinator.generationSeq+:1j;
  "G",string[coordinator.generationSeq],"_",string[`long$.z.p],"_",string[.z.i]
 };
coordinator.generation:coordinator.nextGeneration[];

/ Atomic order ID counter (scoped to current generation)
coordinator.orderIdCounter:0;

// ============================================================================
/ CONFIGURATION
// ============================================================================

/ Cache TTL in milliseconds
coordinator.balanceCacheTTL:5000;
coordinator.positionCacheTTL:5000;

/ Health check interval in milliseconds
coordinator.healthCheckInterval:10000;

/ Maximum error count before marking exchange unhealthy
coordinator.maxErrorCount:5;

// ============================================================================
/ INITIALIZATION
// ============================================================================

/ Initialize coordinator
/ @return boolean - Success status
coordinator.init:{[]
  / Clear all state
  coordinator.connections::0#coordinator.connections;
  coordinator.balances::0#coordinator.balances;
  coordinator.holdings::0#coordinator.holdings;
  coordinator.positions::0#coordinator.positions;
  coordinator.orderRouting::0#coordinator.orderRouting;
  coordinator.orderRoutes::0#coordinator.orderRoutes;
  coordinator.orderOwners::0#coordinator.orderOwners;
  coordinator.bookedFills::()!();
  coordinator.exchangeOrderIds::()!();
  coordinator.coordinatorMode::`dryrun;
  coordinator.generation::coordinator.nextGeneration[];
  coordinator.orderIdCounter::0;

  / Log initialization
  -1 "  Exchange coordinator initialized (mode: dryrun)";

  1b
 };

/ Validate scalar coordinator mode (`dryrun or `paper)
coordinator.isValidMode:{[mode]
  $[-11h=type mode; mode in `dryrun`paper; 0b]
 };

/ Set coordinator mode (dryrun or paper)
/ @param mode symbol - Mode to set (`dryrun or `paper)
/ @return boolean - Success status
coordinator.setMode:{[mode]
  if[not coordinator.isValidMode[mode];
    '"Invalid mode. Must be `dryrun or `paper"];

  coordinator.coordinatorMode::mode;
  -1 "  Coordinator mode set to: ",string mode;

  1b
 };

// ============================================================================
/ CONNECTION MANAGEMENT
// ============================================================================

/ Connect to exchange
/ @param exchangeName symbol - Exchange name
/ @return boolean - Success status
coordinator.connect:{[exchangeName]
  / Validate exchange is registered
  if[not .exchange.registry.isRegistered[exchangeName];
    '"Exchange not registered: ",string exchangeName];

  / Check if already connected
  if[exchangeName in key coordinator.connections;
    if[coordinator.connections[exchangeName;`connected];
      -1 "  Exchange already connected: ",string exchangeName;
      :1b;
    ];
  ];

  / Add to connections table
  coordinator.connections,:([exchange:enlist exchangeName] connected:enlist 1b; lastHeartbeat:enlist .z.p; errorCount:enlist 0j; lastError:enlist ());

  / Initialize balances for this exchange
  / (Will be populated on first getBalance call)

  / Log connection
  -1 "  Connected to exchange: ",string exchangeName;

  1b
 };

/ Disconnect from exchange
/ @param exchangeName symbol - Exchange name
/ @return boolean - Success status
coordinator.disconnect:{[exchangeName]
  / Remove from connections
  coordinator.connections::delete exchangeName from coordinator.connections;

  / Clear cached data for this exchange
  coordinator.balances::delete from coordinator.balances where exchange=exchangeName;
  coordinator.holdings::delete from coordinator.holdings where exchange=exchangeName;
  coordinator.positions::delete from coordinator.positions where exchange=exchangeName;

  / Log disconnection
  -1 "  Disconnected from exchange: ",string exchangeName;

  1b
 };

/ Check if exchange is connected
/ @param exchangeName symbol - Exchange name
/ @return boolean - True if connected
coordinator.isConnected:{[exchangeName]
  (exchangeName in key coordinator.connections) and coordinator.connections[exchangeName;`connected]
 };

// ============================================================================
/ ORDER ROUTING
// ============================================================================

/ Format a receipt text value (string or symbol) as a string; returns "" when null/empty
coordinator.receiptText:{[v]
  $[10h=type v; trim v; -11h=type v; $[null v; ""; string v]; ()~v; ""; (::)~v; ""; -1h=type v; ""; -3!v]
 };

/ True when an adapter receipt carries a non-empty error field
coordinator.hasReceiptError:{[receipt]
  if[not `error in key receipt; :0b];
  err:receipt`error;
  $[-1h=type err; err; 10h=type err; 0<count trim err; -11h=type err; not null err; (::)~err; 0b; not ()~err]
 };

/ True when an adapter placement receipt is an explicit, internally consistent venue rejection
coordinator.isDefinitivePlaceRejection:{[receipt]
  if[not 99h=type receipt; :0b];
  ks:key receipt;
  if[`filled in ks;
    f:receipt`filled;
    if[not $[(type f) in -5 -6 -7 -8 -9h; 0=f; 0b]; :0b]];
  if[`ok in ks; if[not 0b~receipt`ok; :0b]];
  if[`success in ks; if[not 0b~receipt`success; :0b]];
  hasRejectionEvidence:0b;
  if[`rejected in ks;
    if[not 1b~receipt`rejected; :0b];
    hasRejectionEvidence:1b];
  if[`status in ks;
    st:receipt`status;
    if[not `rejected~st; :0b];
    hasRejectionEvidence:1b];
  hasRejectionEvidence
 };

/ Extract a human-readable rejection reason from a definitive placement rejection receipt
coordinator.placeRejectionReason:{[receipt]
  ks:key receipt;
  if[coordinator.hasReceiptError[receipt]; if[0<count s:coordinator.receiptText[receipt`error]; :s]];
  if[`reason in ks; if[0<count s:coordinator.receiptText[receipt`reason]; :s]];
  if[`message in ks; if[0<count s:coordinator.receiptText[receipt`message]; :s]];
  if[`status in ks; if[0<count s:coordinator.receiptText[receipt`status]; :"status: ",s]];
  "rejected by exchange"
 };

/ True when an adapter placement receipt is a valid acceptance with a typed native ID
coordinator.isAcceptedPlaceReceipt:{[receipt]
  if[not 99h=type receipt; :0b];
  ks:key receipt;
  if[not `orderId in ks; :0b];
  if[not .exchange.isValidNativeOrderId[receipt`orderId]; :0b];
  if[coordinator.hasReceiptError[receipt]; :0b];
  if[`ok in ks; if[not 1b~receipt`ok; :0b]];
  if[`success in ks; if[not 1b~receipt`success; :0b]];
  if[`rejected in ks; if[not 0b~receipt`rejected; :0b]];
  if[`status in ks;
    st:receipt`status;
    if[not $[-11h=type st; not st in `rejected`failed`error; 0b]; :0b]];
  1b
 };

/ True only when an adapter cancel receipt positively confirms cancellation of expectedNativeId
coordinator.isConfirmedCancelReceipt:{[receipt;expectedNativeId]
  if[not 99h=type receipt; :0b];
  ks:key receipt;
  if[coordinator.hasReceiptError[receipt]; :0b];
  if[`ok in ks; if[not 1b~receipt`ok; :0b]];
  if[`success in ks; if[not 1b~receipt`success; :0b]];
  if[`cancelled in ks; if[not 1b~receipt`cancelled; :0b]];
  if[`orderId in ks; if[not expectedNativeId~receipt`orderId; :0b]];
  if[`status in ks; :receipt[`status] in `cancelled`canceled];
  if[`cancelled in ks; :1b~receipt`cancelled];
  0b
 };

/ Return all paper public order IDs bound to (ex; nativeId) with exact value and type
coordinator.routesForNativeId:{[ex;nativeId]
  t:type nativeId;
  target:enlist nativeId;
  r:select orderId, nativeOrderId from coordinator.orderRoutes where exchange=ex, mode=`paper, nativeOrderIdType=t;
  if[0=count r; :`symbol$()];
  exec orderId from r where {x~y}[;target] each nativeOrderId
 };

/ Resolve a paper (exchange, nativeOrderId) pair back to its unique public coordinator order ID.
/ Returns null symbol if not found; refuses ambiguous bindings until reconciled.
coordinator.resolvePublicOrderId:{[ex;nativeId]
  matches:coordinator.routesForNativeId[ex;nativeId];
  if[0=count matches; :`];
  if[(1<count matches) or any exec ambiguous from coordinator.orderRoutes where orderId in matches;
    '"Ambiguous native order ID binding on ",string[ex],": ",(-3!nativeId)];
  first matches
 };

/ Place order with routing, checked by pre-trade risk as strategy `direct
/ (callers that know their strategy should use placeOrderAs)
/ @param exchangeName symbol - Exchange name
/ @param pair symbol - Trading pair
/ @param orderType symbol - Order type
/ @param side symbol - Buy or sell
/ @param price long - Order price (null for market)
/ @param quantity long - Order quantity
/ @return dict - Order response
coordinator.placeOrder:{[exchangeName;pair;orderType;side;price;quantity]
  coordinator.placeOrderAs[`direct;exchangeName;pair;orderType;side;price;quantity]
 };

/ Check optional adapter availability hook before risk checks or pending routing
coordinator.checkAdapterAvailable:{[exchangeName;op]
  if[()~key `.exchange.registry.implementations; :1b];
  if[not exchangeName in key .exchange.registry.implementations; :1b];
  impl:.exchange.registry.implementations[exchangeName];
  if[not 99h=type impl; :1b];
  if[`checkAvailable in key impl;
    ok:impl[`checkAvailable][op];
    if[0b~ok; '"Exchange adapter unavailable for ",op,": ",string exchangeName]];
  1b
 };

/ Place order with routing on behalf of a strategy.
/ Runs .risk.validateOrder first (when the risk module is loaded) and rejects with
/ 'Risk check failed: <reason>; any fill the exchange reports is booked into risk state.
/ @param strat symbol - Strategy placing the order (the key its risk limits are held under)
/ @return dict - Order response
coordinator.placeOrderAs:{[strat;exchangeName;pair;orderType;side;price;quantity]
  / Validate exchange connection
  if[not coordinator.isConnected[exchangeName];
    '"Exchange not connected: ",string exchangeName];

  / Input validation
  if[not coordinator.isValidMode[coordinator.coordinatorMode];
    '"Invalid mode. Must be `dryrun or `paper"];
  if[not null price; if[price <= 0; '"Invalid price: must be > 0"]];
  if[quantity <= 0; '"Invalid quantity: must be > 0"];
  if[not side in `buy`sell; '"Invalid side: must be `buy or `sell"];
  if[null pair; '"Invalid pair: pair cannot be null"];

  / Reject statically unavailable paper adapters before risk checks or pending routing
  if[`paper~coordinator.coordinatorMode;
    coordinator.checkAdapterAvailable[exchangeName;"placeOrder"]];

  / Pre-trade risk. validateOrder includes the rate limit, so only fall back to the
  / bare rate-limit gate when the full pipeline is not loaded.
  $[not ()~key `.risk.validateOrder;
    [riskResult:.risk.validateOrder[strat;pair;exchangeName;side;quantity;price];
     if[not riskResult 0; '"Risk check failed: ",string riskResult 1]];
    not ()~key `.risk.checkRateLimit;
    [rateLimitResult:.risk.checkRateLimit[exchangeName;pair];
     if[not rateLimitResult 0; '"Rate limit violation: ",string rateLimitResult 1]];
    ::
  ];

  / Generate coid scoped to current generation and atomic counter
  coordinator.orderIdCounter+:1;
  coid:`$"ORD_",coordinator.generation,"_",string[coordinator.orderIdCounter],"_",string[exchangeName];

  / Check for duplicate order (race condition prevention)
  if[coid in key coordinator.orderRouting;
    '"Duplicate order detected: ",string coid];

  / Record routing as pending BEFORE placement
  `.exchange.coordinator.orderRouting upsert ([orderId:enlist coid] exchange:enlist exchangeName; routedAt:enlist .z.p; status:enlist `pending);
  `.exchange.coordinator.orderOwners upsert ([orderId:enlist coid] strategy:enlist strat; pair:enlist pair; side:enlist side);

  / Log order placement attempt
  .log.event[`INFO;`exchange;`placeOrder;`orderId`exchange`pair`side`price`quantity`mode!(coid;exchangeName;pair;side;price;quantity;coordinator.coordinatorMode)];

  / Check mode - in dryrun mode, simulate order placement
  isDryRun:coordinator.coordinatorMode=`dryrun;
  result:$[isDryRun;
    [
      / Dry-run mode: simulate order placement
      -1 "  [DRY-RUN] Simulating order placement: ",string coid;
      .log.event[`INFO;`exchange;`orderSimulated;`orderId`exchange`pair!(coid;exchangeName;pair)];
      `orderId`status`exchange`pair`side`price`quantity`mode!(coid;`simulated;exchangeName;pair;side;price;quantity;`dryrun)
    ];
    [
      / Paper mode: delegate to exchange implementation
      .log.event[`INFO;`exchange;`orderPlacedPaper;`orderId`exchange!(coid;exchangeName)];
      / an exchange failure counts against the exchange's health, then reaches the caller
      .[.exchange.placeOrder;(exchangeName;pair;orderType;side;price;quantity);{[ex;err] coordinator.updateHealth[ex;0b]; '"Exchange placement error: ",err}[exchangeName]]
    ]
  ];

  / Persist route and normalize the response so callers always receive the public coordinator ID
  publicResult:$[isDryRun;
    [
      `.exchange.coordinator.orderRoutes upsert ([orderId:enlist coid] exchange:enlist exchangeName; nativeOrderId:enlist (); nativeOrderIdType:enlist 0h; mode:enlist `dryrun; ambiguous:enlist 0b);
      update status:`open from `.exchange.coordinator.orderRouting where orderId=coid;
      result
    ];
    [
      if[not coordinator.isAcceptedPlaceReceipt[result];
        coordinator.updateHealth[exchangeName;0b];
        if[coordinator.isDefinitivePlaceRejection[result];
          update status:`rejected from `.exchange.coordinator.orderRouting where orderId=coid;
          '"Order rejected by exchange: ",coordinator.placeRejectionReason[result]];
        '"Exchange did not accept order: ",string coid];
      nativeId:result`orderId;
      existing:coordinator.routesForNativeId[exchangeName;nativeId];
      isAmbiguous:0<count existing;
      coordinator.exchangeOrderIds[coid]:enlist nativeId;
      `.exchange.coordinator.orderRoutes upsert ([orderId:enlist coid] exchange:enlist exchangeName; nativeOrderId:enlist enlist nativeId; nativeOrderIdType:enlist type nativeId; mode:enlist `paper; ambiguous:enlist isAmbiguous);
      if[isAmbiguous;
        update ambiguous:1b from `.exchange.coordinator.orderRoutes where orderId in existing;
        if[not ()~key `.log.event;
          .log.event[`WARN;`exchange;`ambiguousNativeOrderId;`orderId`exchange`nativeOrderId`conflictingOrderIds!(coid;exchangeName;nativeId;existing)]]];
      update status:`open from `.exchange.coordinator.orderRouting where orderId=coid;
      rest:(`orderId`exchangeOrderId`exchange`mode) _ result;
      (`orderId`exchangeOrderId`exchange`mode!(coid;nativeId;exchangeName;`paper)),rest
    ]
  ];

  / Book any fill the exchange has already reported (cumulative, at the limit price
  / unless the exchange reports an average fill price)
  if[(`filled in key publicResult) and not null publicResult`filled;
    if[publicResult[`filled] > 0;
      coordinator.recordFill[coid;publicResult`filled;$[`avgPrice in key publicResult;publicResult`avgPrice;publicResult`price];publicResult`status]];
  ];

  / Invalidate balance cache for this exchange after order placement
  / Delete balance cache entries for all currencies on this exchange
  coordinator.balances::delete from coordinator.balances where exchange=exchangeName;

  / Update health (successful operation)
  coordinator.updateHealth[exchangeName;1b];

  publicResult
 };

/ Evaluate the drawdown monitor against the intraday P&L the risk module holds. A fill
/ is when P&L changes, so booking one re-evaluates the halt; with no P&L recorded there
/ is nothing to evaluate. Failures are logged and never undo the booked fill.
coordinator.evaluateDrawdown:{[]
  if[not all `intradayPnL`onPnLUpdate in key `.risk; :(::)];
  if[1<>count .risk.intradayPnL; :(::)];
  @[{.risk.onPnLUpdate first .risk.intradayPnL`totalPnL;::};::;
    {[err] .risk.logRiskEvent[.z.p;`pnlEvaluationFailed;`;`;`;(enlist `error)!enlist `$err;`halt;`critical]}]
 };

/ Book a fill into risk state (positions, exposure, daily volume, concentration).
/ Idempotent: pass the CUMULATIVE filled quantity; only the part not yet booked is applied.
/ The exchange connector should call this for every fill or order update it receives.
/ @param oid symbol - Coordinator order ID
/ @param cumFilled long - Cumulative filled quantity for the order
/ @param fillPrice long - Fill price
/ @param st symbol - Order status the exchange reports (`filled, `partially_filled, ...)
/ @return boolean - 1b if new quantity was booked
coordinator.recordFill:{[oid;cumFilled;fillPrice;st]
  if[not oid in key coordinator.orderOwners; '"Unknown order: ",string oid];
  booked:$[oid in key coordinator.bookedFills;coordinator.bookedFills oid;0j];
  delta:cumFilled - booked;
  if[delta <= 0; :0b];

  owner:coordinator.orderOwners oid;
  ex:first exec exchange from coordinator.orderRouting where orderId=oid;

  / Risk bookkeeping must not undo an exchange action that already happened: log loudly instead
  ok:$[not ()~key `.risk.onFill;
    .[{[o;e;d;p] .risk.onFill[o`strategy;o`pair;e;o`side;d;p]; 1b};(owner;ex;delta;fillPrice);{[err] .risk.logRiskEvent[.z.p;`fillBookingFailed;`;`;`;(enlist `error)!enlist `$err;`halt;`critical]; 0b}];
    0b];
  if[ok;
    coordinator.evaluateDrawdown[];
    coordinator.bookedFills[oid]:cumFilled;
    / keep the routing status honest so the kill switch only cancels orders still working
    newSt:$[st in `filled`partially_filled`cancelled`rejected`expired;st;`partially_filled];
    update status:newSt from `.exchange.coordinator.orderRouting where orderId=oid];
  ok
 };

/ Cancel order by public coordinator ID.
/ The stored route chooses the venue, execution mode, and typed native ID server-side;
/ exchangeName is accepted only for backward-compatible arity and cannot reroute cancels.
/ @param exchangeName symbol - Ignored hint (may be null symbol `)
/ @param coid symbol - Public coordinator order ID
/ @return dict - Cancellation response carrying the public order ID
coordinator.cancelOrder:{[exchangeName;coid]
  if[(not -11h=type coid) or null coid;
    '"Invalid public order ID: ",(-3!coid)];
  if[not coid in key coordinator.orderRoutes;
    '"Unknown order: ",string coid];

  route:coordinator.orderRoutes[coid];
  targetExchange:route`exchange;

  / Dry-run orders cancel locally and never reach an exchange adapter
  if[`dryrun~route`mode;
    rows:select status from coordinator.orderRouting where orderId=coid;
    curStatus:$[count rows; first exec status from rows; `];
    if[not curStatus in `pending`open`partially_filled;
      '"Cannot cancel order in status: ",string curStatus];
    update status:`cancelled from `.exchange.coordinator.orderRouting where orderId=coid;
    if[not ()~key `.log.event;
      .log.event[`INFO;`exchange;`orderCancelledDryRun;`orderId`exchange!(coid;targetExchange)]];
    :`orderId`exchange`status`mode!(coid;targetExchange;`cancelled;`dryrun)
  ];

  / Paper orders resolve venue and native ID/type strictly from the stored route
  if[not `paper~route`mode;
    '"Unsupported order route mode: ",string route`mode];
  if[not coordinator.isConnected[targetExchange];
    '"Exchange not connected: ",string targetExchange];

  nativeCell:route`nativeOrderId;
  if[1<>count nativeCell;
    '"No native order ID recorded for order: ",string coid];
  nativeId:first nativeCell;
  if[(not (type nativeId)=route`nativeOrderIdType) or not .exchange.isValidNativeOrderId[nativeId];
    '"Invalid stored native order ID for order: ",string coid];
  matches:coordinator.routesForNativeId[targetExchange;nativeId];
  if[(route`ambiguous) or (1<count matches);
    '"Ambiguous native order ID binding for order: ",string coid];

  result:.[.exchange.cancelOrder;(targetExchange;nativeId);
    {[ex;err] coordinator.updateHealth[ex;0b]; 'err}[targetExchange]];

  if[not coordinator.isConfirmedCancelReceipt[result;nativeId];
    coordinator.updateHealth[targetExchange;0b];
    '"Cancel not confirmed by exchange: ",string coid];

  update status:`cancelled from `.exchange.coordinator.orderRouting where orderId=coid;
  coordinator.updateHealth[targetExchange;1b];

  rest:(`orderId`exchangeOrderId`exchange`status`mode) _ result;
  (`orderId`exchangeOrderId`exchange`status`mode!(coid;nativeId;targetExchange;`cancelled;`paper)),rest
 };

/ Cancel order using only the public coordinator ID
coordinator.cancelOrderById:{[coid]
  coordinator.cancelOrder[`;coid]
 };

// ============================================================================
/ BALANCE MANAGEMENT
// ============================================================================

/ Get balance for currency on exchange
/ @param exchangeName symbol - Exchange name
/ @param currency symbol - Currency code
/ @return dict - Balance dict with amount, available, reserved
coordinator.getBalance:{[exchangeName;currency]
  / Check cache first
  cacheKey:(exchangeName;currency);

  if[cacheKey in key coordinator.balances;
    cached:coordinator.balances[cacheKey];
    / Check if cache is fresh
    age:.z.p - cached`lastUpdate;
    if[age < coordinator.balanceCacheTTL;
      :cached;
    ];
  ];

  / Cache miss or stale - query exchange
  balance:.[.exchange.getBalance;(exchangeName;currency);{
    -1 "  Error getting balance: ",x;
    coordinator.updateHealth[exchangeName;0b];
    `amount`available`reserved`error!(0.0;0.0;0.0;x)
  }];

  / Update health if successful
  if[not `error in key balance;
    coordinator.updateHealth[exchangeName;1b];

    / Update cache using proper keyed table upsert
    / (an exchange may report the total as `total rather than `amount)
    balance:balance,(enlist `lastUpdate)!enlist .z.p;
    amt:`float$$[`amount in key balance;balance`amount;balance`total];
    `.exchange.coordinator.balances upsert ([exchange:enlist exchangeName; currency:enlist currency] amount:enlist amt; available:enlist `float$balance`available; reserved:enlist `float$balance`reserved; lastUpdate:enlist balance`lastUpdate);
    coordinator.publishPortfolioValue[exchangeName;currency;amt];
  ];

  balance
 };

/ USD value of every balance last fetched, kept apart from the balance cache because an
/ order placement clears that cache. null usd = held but not valued.
coordinator.holdings:([exchange:`symbol$(); currency:`symbol$()] usd:`float$());

/ Record the USD value of a freshly fetched balance and publish the portfolio value to
/ the risk module. Dollar balances count at par, other currencies at the reference price
/ of <currency>USD on that exchange. The value is published only when every connected
/ exchange has reported and every holding is valued; otherwise the last published value
/ stands (unset = unknown, so the concentration checks keep refusing orders).
/ Counts only the currencies the coordinator has fetched; the balance poller must fetch
/ each currency that is held.
/// ponytail: no re-valuation between fetches; a price move shows at the next fetch.
coordinator.publishPortfolioValue:{[exchangeName;currency;amt]
  if[()~key `.risk.updatePortfolioValue; :(::)];
  px:$[currency in `USD`USDT;1.0;0f=amt;0.0;.risk.referencePrice[exchangeName;`$string[currency],"USD"]%.risk.priceScale];
  usd:$[null px;0n;amt*px];
  `.exchange.coordinator.holdings upsert ([exchange:enlist exchangeName; currency:enlist currency] usd:enlist usd);
  conn:exec exchange from coordinator.connections where connected;
  h:select from coordinator.holdings where exchange in conn;
  if[(count conn)>count distinct exec exchange from h; :(::)];
  if[any null exec usd from h;
    .risk.logRiskEvent[.z.p;`portfolioValueUnpriced;`;`;exchangeName;(enlist `currency)!enlist currency;`warn;`warning];
    :(::)];
  .risk.updatePortfolioValue[.risk.notionalScale*sum exec usd from h]
 };

/ Get all balances for exchange
/ @param exchangeName symbol - Exchange name
/ @return table - Balances for all currencies
coordinator.getAllBalances:{[exchangeName]
  / Validate connection
  if[not coordinator.isConnected[exchangeName];
    '"Exchange not connected: ",string exchangeName];

  / Get all balances from cache for this exchange
  select from coordinator.balances where exchange=exchangeName
 };

/ Refresh balance cache for exchange
/ @param exchangeName symbol - Exchange name
/ @param currency symbol - Currency code
/ @return dict - Updated balance
coordinator.refreshBalance:{[exchangeName;currency]
  / Force cache refresh by deleting this entry only (the parameter must not be named
  / like the column: a where-clause on currency=currency matches every row)
  cur:currency;
  coordinator.balances::delete from coordinator.balances where exchange=exchangeName, currency=cur;

  / Fetch fresh balance
  coordinator.getBalance[exchangeName;currency]
 };

// ============================================================================
/ POSITION AGGREGATION
// ============================================================================

/ Get position for pair on exchange
/ @param exchangeName symbol - Exchange name
/ @param pair symbol - Trading pair
/ @return dict - Position dict
coordinator.getPosition:{[exchangeName;pair]
  / Check cache first
  cacheKey:(exchangeName;pair);

  if[cacheKey in key coordinator.positions;
    cached:coordinator.positions[cacheKey];
    / Check if cache is fresh
    age:.z.p - cached`lastUpdate;
    if[age < coordinator.positionCacheTTL;
      :cached;
    ];
  ];

  / Cache miss or stale - query exchange
  position:.[.exchange.getPosition;(exchangeName;pair);{
    -1 "  Error getting position: ",x;
    coordinator.updateHealth[exchangeName;0b];
    `quantity`avgPrice`unrealizedPnL`error!(0.0;0.0;0.0;x)
  }];

  / Update health if successful
  if[not `error in key position;
    coordinator.updateHealth[exchangeName;1b];

    / Update cache using proper keyed table upsert
    position:position,(enlist `lastUpdate)!enlist .z.p;
    `.exchange.coordinator.positions upsert ([exchange:enlist exchangeName; pair:enlist pair] quantity:enlist `float$position`quantity; avgPrice:enlist `float$position`avgPrice; unrealizedPnL:enlist `float$position`unrealizedPnL; lastUpdate:enlist position`lastUpdate);
  ];

  position
 };

/ Get all positions across exchanges for a pair
/ @param pair symbol - Trading pair
/ @return table - Positions across all connected exchanges
coordinator.getAllPositions:{[pair]
  / Get positions from all connected exchanges
  connectedExchanges:exec exchange from coordinator.connections where connected;

  / Query each exchange
  positions:raze {[pair;ex]
    pos:coordinator.getPosition[ex;pair];
    if[not `error in key pos;
      enlist `exchange`pair`quantity`avgPrice`unrealizedPnL!(ex;pair;pos`quantity;pos`avgPrice;pos`unrealizedPnL)
    ]
  }[pair] each connectedExchanges;

  / Return as table
  flip positions
 };

/ Calculate aggregate position across all exchanges
/ @param pair symbol - Trading pair
/ @return dict - Aggregated position
coordinator.getAggregatePosition:{[pair]
  / Get all positions
  allPositions:coordinator.getAllPositions[pair];

  / Calculate aggregate
  if[0=count allPositions;
    :`quantity`avgPrice`unrealizedPnL!(0.0;0.0;0.0)
  ];

  / Sum quantities
  totalQuantity:sum exec quantity from allPositions;

  / Weighted average price (corrected for mixed long/short positions)
  if[totalQuantity=0;
    :`quantity`avgPrice`unrealizedPnL!(0.0;0.0;0.0)
  ];

  / Separate long and short positions
  longPositions:select from allPositions where quantity > 0;
  shortPositions:select from allPositions where quantity < 0;

  / Calculate weighted average for the net direction
  weightedAvg:$[
    totalQuantity > 0;
    / Net long: use long positions' weighted avg
    sum[exec quantity*avgPrice from longPositions] % sum[exec quantity from longPositions];
    totalQuantity < 0;
    / Net short: use short positions' weighted avg
    sum[exec quantity*avgPrice from shortPositions] % sum[exec quantity from shortPositions];
    / Flat
    0.0
  ];

  totalPnL:sum exec unrealizedPnL from allPositions;

  `quantity`avgPrice`unrealizedPnL!(totalQuantity;weightedAvg;totalPnL)
 };

// ============================================================================
/ HEALTH MONITORING
// ============================================================================

/ Update exchange health status
/ @param exchangeName symbol - Exchange name
/ @param success boolean - Whether operation succeeded
coordinator.updateHealth:{[exchangeName;success]
  / Update last heartbeat
  coordinator.connections[exchangeName;`lastHeartbeat]:.z.p;

  / Update error count
  if[success;
    / Reset error count on success
    coordinator.connections[exchangeName;`errorCount]:0j;
    coordinator.connections[exchangeName;`lastError]:();
  ];

  if[not success;
    / Increment error count
    currentErrors:coordinator.connections[exchangeName;`errorCount];
    coordinator.connections[exchangeName;`errorCount]:currentErrors+1;
    / enlist keeps the column a general list; a bare timestamp would turn it into a timestamp column that later connects cannot insert into
    coordinator.connections[exchangeName;`lastError]:enlist .z.p;

    / Mark as disconnected if error threshold exceeded
    if[currentErrors >= coordinator.maxErrorCount;
      coordinator.connections[exchangeName;`connected]:0b;
      -1 "  Exchange marked unhealthy due to errors: ",string exchangeName;
    ];
  ];
 };

/ Get health status for exchange
/ @param exchangeName symbol - Exchange name
/ @return dict - Health status
coordinator.getHealthStatus:{[exchangeName]
  if[not exchangeName in key coordinator.connections;
    :`status`error!(`unknown;"Exchange not in connections table")
  ];

  conn:coordinator.connections[exchangeName];

  / Check connection status
  if[not conn`connected;
    :`status`errorCount`lastError!(`disconnected;conn`errorCount;conn`lastError)
  ];

  / Check heartbeat age
  age:.z.p - conn`lastHeartbeat;
  isStale:age > coordinator.healthCheckInterval;

  `status`errorCount`lastHeartbeat`age`stale!(
    $[isStale;`stale;`healthy];
    conn`errorCount;
    conn`lastHeartbeat;
    age;
    isStale
  )
 };

/ Get health status for all exchanges
/ @return table - Health status for all connected exchanges
coordinator.getAllHealthStatus:{[]
  {[ex]
    status:coordinator.getHealthStatus[ex];
    status[`exchange]:ex;
    status
  } each exec exchange from coordinator.connections
 };

\d .

/ Export namespace
-1 "  Exchange coordinator loaded: .exchange.coordinator namespace";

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

/ Coordinator mode (dryrun or live)
coordinator.coordinatorMode:`dryrun;

/ Atomic order ID counter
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
  coordinator.positions::0#coordinator.positions;
  coordinator.orderRouting::0#coordinator.orderRouting;
  coordinator.coordinatorMode::`dryrun;
  coordinator.orderIdCounter::0;

  / Log initialization
  -1 "  Exchange coordinator initialized (mode: dryrun)";

  1b
 };

/ Set coordinator mode (dryrun or live)
/ @param mode symbol - Mode to set (`dryrun or `live)
/ @return boolean - Success status
coordinator.setMode:{[mode]
  if[not mode in `dryrun`live;
    '"Invalid mode. Must be `dryrun or `live"];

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
  newRow:(enlist exchangeName)!(1b;.z.p;0j;());
  coordinator.connections,:newRow;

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

/ Place order with routing
/ @param exchangeName symbol - Exchange name
/ @param pair symbol - Trading pair
/ @param orderType symbol - Order type
/ @param side symbol - Buy or sell
/ @param price long - Order price (null for market)
/ @param quantity long - Order quantity
/ @return dict - Order response
coordinator.placeOrder:{[exchangeName;pair;orderType;side;price;quantity]
  / Validate exchange connection
  if[not coordinator.isConnected[exchangeName];
    '"Exchange not connected: ",string exchangeName];

  / Input validation
  if[not null price; if[price <= 0; '"Invalid price: must be > 0"]];
  if[quantity <= 0; '"Invalid quantity: must be > 0"];
  if[not side in `buy`sell; '"Invalid side: must be `buy or `sell"];
  if[null pair; '"Invalid pair: pair cannot be null"];

  / Defense-in-depth: Enforce rate limiting at coordinator level
  / (Risk module already checks this, but coordinator enforces as final gate)
  if[not ()~key `.risk.checkRateLimit;
    rateLimitResult:.risk.checkRateLimit[exchangeName;pair];
    if[not rateLimitResult 0;
      '"Rate limit violation: ",string rateLimitResult 1];
  ];

  / Generate orderId using atomic counter
  coordinator.orderIdCounter+:1;
  orderId:`$"ORD_",string[coordinator.orderIdCounter],"_",string[exchangeName];

  / Check for duplicate order (race condition prevention)
  if[orderId in key coordinator.orderRouting;
    '"Duplicate order detected: ",string orderId];

  / Record routing as pending BEFORE placement
  coordinator.orderRouting[orderId]:(exchangeName;.z.p;`pending);

  / Log order placement attempt
  .log.event[`INFO;`exchange;`placeOrder;`orderId`exchange`pair`side`price`quantity`mode!(orderId;exchangeName;pair;side;price;quantity;coordinator.coordinatorMode)];

  / Check mode - in dryrun mode, simulate order placement
  result:$[coordinator.coordinatorMode=`dryrun;
    [
      / Dry-run mode: simulate order placement
      -1 "  [DRY-RUN] Simulating order placement: ",string orderId;
      .log.event[`INFO;`exchange;`orderSimulated;`orderId`exchange`pair!(orderId;exchangeName;pair)];
      `orderId`status`exchange`pair`side`price`quantity!(orderId;`simulated;exchangeName;pair;side;price;quantity)
    ];
    [
      / Live mode: delegate to exchange implementation
      .log.event[`INFO;`exchange;`orderPlacedLive;`orderId`exchange!(orderId;exchangeName)];
      .exchange.placeOrder[exchangeName;pair;orderType;side;price;quantity]
    ]
  ];

  / Update routing status to open
  if[`orderId in key result;
    coordinator.orderRouting[result`orderId;`status]:`open;
  ];

  / Invalidate balance cache for this exchange after order placement
  / Delete balance cache entries for all currencies on this exchange
  coordinator.balances::delete from coordinator.balances where exchange=exchangeName;

  / Update health (successful operation)
  coordinator.updateHealth[exchangeName;1b];

  result
 };

/ Cancel order
/ @param exchangeName symbol - Exchange name
/ @param orderId long - Order ID
/ @return dict - Cancellation response
coordinator.cancelOrder:{[exchangeName;orderId]
  / Validate exchange connection
  if[not coordinator.isConnected[exchangeName];
    '"Exchange not connected: ",string exchangeName];

  / Delegate to exchange implementation
  result:.exchange.cancelOrder[exchangeName;orderId];

  / Update routing status
  if[orderId in key coordinator.orderRouting;
    coordinator.orderRouting[orderId;`status]:`cancelled;
  ];

  / Update health
  coordinator.updateHealth[exchangeName;1b];

  result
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
  balance:@[.exchange.getBalance;(exchangeName;currency);{
    -1 "  Error getting balance: ",x;
    coordinator.updateHealth[exchangeName;0b];
    `amount`available`reserved`error!(0.0;0.0;0.0;x)
  }];

  / Update health if successful
  if[not `error in key balance;
    coordinator.updateHealth[exchangeName;1b];

    / Update cache using proper keyed table upsert
    balance[`lastUpdate]:.z.p;
    coordinator.balances[cacheKey]:(balance`amount;balance`available;balance`reserved;balance`lastUpdate);
  ];

  balance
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
  / Force cache refresh by deleting entry
  coordinator.balances::delete from coordinator.balances where exchange=exchangeName, currency=currency;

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
  position:@[.exchange.getPosition;(exchangeName;pair);{
    -1 "  Error getting position: ",x;
    coordinator.updateHealth[exchangeName;0b];
    `quantity`avgPrice`unrealizedPnL`error!(0.0;0.0;0.0;x)
  }];

  / Update health if successful
  if[not `error in key position;
    coordinator.updateHealth[exchangeName;1b];

    / Update cache using proper keyed table upsert
    position[`lastUpdate]:.z.p;
    coordinator.positions[cacheKey]:(position`quantity;position`avgPrice;position`unrealizedPnL;position`lastUpdate);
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
    coordinator.connections[exchangeName;`lastError]:.z.p;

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

/ ============================================================================
/ alpaca.q - Alpaca Markets Exchange Implementation
/ ============================================================================
/ // Provides:
/   - Alpaca exchange registration with stub implementation
/   - Equity trading interface (placeOrder, cancelOrder, etc.)
/   - Balance and position tracking for equities
/   - Integration with Rust connector (future)
/ // Dependencies:
/   - base.q (exchange interface)
/   - registry.q (exchange implementation registry)
/   - types.q (validation)
/ // Asset Class: Equity (US stocks)
/ Trading Hours: 9:30-16:00 ET (regular), 4:00-9:30 and 16:00-20:00 (extended)
/ // Functions:
/   - placeOrder: Place equity order (stub)
/   - cancelOrder: Cancel order (stub)
/   - getBalance: Get cash balance (stub)
/   - getOrderbook: Get orderbook snapshot (stub)
/   - getOpenOrders: Get open orders (stub)
/   - getPosition: Get equity position (stub)
/   - registerAlpaca: Register Alpaca with exchange registry
/ ============================================================================

\d .exchange

// ============================================================================
// CONFIGURATION
// ============================================================================

/ Asset class for this exchange
alpaca.ASSET_CLASS:`equity;

/ Exchange name
alpaca.EXCHANGE_NAME:`alpaca;

/ Commission (Alpaca is commission-free for stocks)
alpaca.COMMISSION:0.0;

/ Supported order types for equities
alpaca.SUPPORTED_ORDER_TYPES:`market`limit`stop_loss`take_profit;

/ Slippage model parameters (basis points)
alpaca.SLIPPAGE_BP:2.0;  / 2 basis points average slippage

// ============================================================================
// STUB STATE TABLES (in-memory simulation)
// ============================================================================

/ Orders table (stub - simulated orders)
alpaca.orders:([]
  orderId:`symbol$();
  pair:`symbol$();
  orderType:`symbol$();
  side:`symbol$();
  price:`long$();
  quantity:`long$();
  filled:`long$();
  status:`symbol$();
  timestamp:`timestamp$()
 );

/ Positions table (stub - simulated positions)
alpaca.positions:([pair:`symbol$()]
  quantity:`long$();
  avgEntryPrice:`long$();
  marketValue:`long$();
  unrealizedPnL:`long$();
  side:`symbol$();
  marginUsed:`long$()
 );

/ Cash balance (stub)
alpaca.cashBalance:100000.0;  / $100k default paper trading balance

/ Fail closed by default: synthetic Alpaca stub dispatch requires explicit test-double opt-in
alpaca.allowSyntheticStub:0b;

alpaca.requireSyntheticTestDouble:{[op]
  if[not 1b~alpaca.allowSyntheticStub;
    '"Alpaca ",op," disabled outside explicit test double"]
 };

/ Next order ID counter
alpaca.nextOrderId:1j;

// ============================================================================
// HELPER FUNCTIONS
// ============================================================================

/ Generate order ID
alpaca.genOrderId:{[]
  oid:`$"ALP_",string[alpaca.nextOrderId];
  alpaca.nextOrderId+::1;
  oid
 };

/ Log stub operation
alpaca.logStub:{[operation;params]
  -1 "  [ALPACA STUB] ",operation," - ",(-3!params);
 };

// ============================================================================
// EXCHANGE API IMPLEMENTATION (STUBS)
// ============================================================================

/ Place order (stub implementation)
/ @param pair symbol - Trading pair (e.g., `AAPL)
/ @param orderType symbol - Order type
/ @param side symbol - Buy or sell
/ @param price long - Order price (null for market)
/ @param quantity long - Order quantity
/ @return dict - Order response
alpaca.placeOrder:{[pair;orderType;side;price;quantity]
  alpaca.requireSyntheticTestDouble["placeOrder"];

  / Validate order parameters
  .exchange.validateOrderParams[orderType;side;price;quantity];

  / Validate asset class
  if[not .schema.isEquity[pair];
    '"Alpaca only supports equity symbols"];

  / Check market hours (only for regular session)
  if[not .exchange.calendar.isMarketOpen[];
    -1 "  [ALPACA STUB] Warning: Market is closed. Order will be queued.";
  ];

  / Generate order ID
  oid:alpaca.genOrderId[];

  / Create order record
  `.exchange.alpaca.orders insert (oid;pair;orderType;side;price;quantity;0j;`pending;.z.p);

  / Update status to open (simulate immediate acceptance)
  update status:`open from `.exchange.alpaca.orders where orderId=oid;

  / Log operation
  alpaca.logStub["placeOrder";`pair`orderType`side`price`quantity!(pair;orderType;side;price;quantity)];

  / Return order response
  `orderId`pair`orderType`side`price`quantity`filled`status`timestamp`exchange!(
    oid;pair;orderType;side;price;quantity;0j;`open;.z.p;alpaca.EXCHANGE_NAME
  )
 };

/ Cancel order (stub implementation)
/ @param orderId long - Order ID
/ @return dict - Cancellation response
alpaca.cancelOrder:{[oid]
  alpaca.requireSyntheticTestDouble["cancelOrder"];

  / Check order exists
  ord:first select from alpaca.orders where orderId=oid;
  if[0 = count ord;
    '"Order not found: ",string oid];

  / Check order is cancellable
  if[not ord[`status] in `open`partially_filled;
    '"Cannot cancel order in status: ",string ord`status];

  / Update status
  update status:`cancelled from `.exchange.alpaca.orders where orderId=oid;

  / Log operation
  alpaca.logStub["cancelOrder";(enlist `orderId)!enlist oid];

  / Return response
  `orderId`status!(oid;`cancelled)
 };

/ Get balance (stub implementation)
/ @param currency symbol - Currency code (should be `USD for Alpaca)
/ @return dict - Balance dict with amount, available, reserved
alpaca.getBalance:{[currency]
  alpaca.requireSyntheticTestDouble["getBalance"];

  / Validate currency
  if[not currency in `USD`CASH;
    '"Alpaca only supports USD cash balance"];

  / Calculate reserved (sum of open buy order notional)
  reserved:exec sum quantity*price from alpaca.orders where status in `open`partially_filled, side=`buy;
  reserved:$[null reserved;0.0;reserved];

  / Log operation
  alpaca.logStub["getBalance";(enlist `currency)!enlist currency];

  / Return balance
  `currency`amount`available`reserved!(currency;alpaca.cashBalance;alpaca.cashBalance-reserved;reserved)
 };

/ Get orderbook snapshot (stub implementation)
/ @param pair symbol - Trading pair
/ @return table - Orderbook with bids and asks
alpaca.getOrderbook:{[pair]
  alpaca.requireSyntheticTestDouble["getOrderbook"];

  / Validate asset class
  if[not .schema.isEquity[pair];
    '"Alpaca only supports equity symbols"];

  / Log operation
  alpaca.logStub["getOrderbook";(enlist `pair)!enlist pair];

  / Return stub orderbook (5 levels, mock data)
  midPrice:100.0;
  spread:0.02;
  ([]
    side:5#`bid,5#`ask;
    price:midPrice*(1.0-spread%2.0)*1.0 1.0005 1.001 1.0015 1.002,
          midPrice*(1.0+spread%2.0)*1.0 1.0005 1.001 1.0015 1.002;
    quantity:10#100 200 150 300 250;
    timestamp:10#.z.p
  )
 };

/ Get open orders (stub implementation)
/ @param pair symbol - Trading pair
/ @return table - Open orders
alpaca.getOpenOrders:{[pr]
  alpaca.requireSyntheticTestDouble["getOpenOrders"];

  / Log operation
  alpaca.logStub["getOpenOrders";(enlist `pair)!enlist pr];

  / Return open orders for pair
  select from alpaca.orders where pair=pr, status in `open`partially_filled
 };

/ Get position (stub implementation)
/ @param pair symbol - Trading pair
/ @return dict - Position dict with quantity, avgEntryPrice, etc.
alpaca.getPosition:{[pair]
  alpaca.requireSyntheticTestDouble["getPosition"];

  / Log operation
  alpaca.logStub["getPosition";(enlist `pair)!enlist pair];

  / Check if position exists
  if[not pair in key alpaca.positions;
    :` pair`quantity`avgEntryPrice`marketValue`unrealizedPnL`side`marginUsed!(
      pair;0j;0j;0j;0j;`;0j
    )
  ];

  / Return position
  pos:alpaca.positions[pair];
  `pair`quantity`avgEntryPrice`marketValue`unrealizedPnL`side`marginUsed!(
    pair;pos`quantity;pos`avgEntryPrice;pos`marketValue;pos`unrealizedPnL;pos`side;pos`marginUsed
  )
 };

// ============================================================================
// REGISTRATION
// ============================================================================

/ Register Alpaca exchange implementation
alpaca.registerAlpaca:{[]
  / Create implementation dict
  impl:`placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition`checkAvailable!(
    alpaca.placeOrder;
    alpaca.cancelOrder;
    alpaca.getBalance;
    alpaca.getOrderbook;
    alpaca.getOpenOrders;
    alpaca.getPosition;
    alpaca.requireSyntheticTestDouble
  );

  / Register with registry
  .exchange.registry.register[alpaca.EXCHANGE_NAME;impl];

  / Log registration
  -1 "  Alpaca exchange registered (asset class: equity, commission: $0)";
 };

\d .

/ Export namespace
-1 "  Alpaca exchange loaded: .exchange.alpaca namespace with stub implementation";

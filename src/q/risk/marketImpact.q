/ Risk Management — Market Impact Estimation
/ Real-time orderbook depth analysis to prevent excessive slippage
/ Performance: <50μs per check

\d .risk

/ Initialize market impact limits with default thresholds
initMarketImpact:{[]
  / Clear existing limits
  delete from `.risk.impactLimits;
  delete from `.risk.orderbook;
  delete from `.risk.impactEvents;

  / Default market impact thresholds (% of available book depth)
  / BTC/ETH: warn at 5%, reject at 10%
  / Alts: warn at 3%, reject at 8%
  `.risk.impactLimits set 2!flip `exchange`sym`warnPct`rejectPct`lastCheck!(
    `binance`binance`coinbase`coinbase;
    `BTCUSD`ETHUSD`BTCUSD`ETHUSD;
    5 5 5 5f;
    10 10 10 10f;
    4#.z.p
  );

  / Initialize orderbook snapshot table (populated from TP updates)
  / This will be updated via .u.upd from the tickerplant
  `.risk.orderbook set ([]
    time:`timestamp$();
    exchange:`symbol$();
    sym:`symbol$();
    side:`symbol$();
    price:`float$();
    size:`float$();
    level:`int$()
  );

  -1 "Market impact limits initialized: ",string[count .risk.impactLimits]," exchange-symbol pairs";
 };

/ Calculate available book depth for a given size
/ Helper function (not part of hot path)
calcBookDepth:{[ex;sy;side;targetSize]
  / Get orderbook snapshot for this exchange/sym
  / side: `buy means we're buying (lift asks), `sell means we're selling (hit bids)
  bookSide:$[side=`buy;`ask;`bid];

  / Get sorted book levels
  book:select from .risk.orderbook where exchange=ex, sym=sy, side=bookSide;

  / If no book data, return null
  if[0 = count book; :0n];

  / The part of the order the book can fill (a level larger than the order fills it all)
  availableDepth:targetSize & sum exec size from book;

  / Guard against division by zero
  if[targetSize = 0; :0n];

  / Return available depth as % of target
  100.0 * availableDepth % targetSize
 };

/ Check market impact (pre-trade)
/ Returns: (pass:boolean; reason:symbol; detail:dictionary)
/ HOT PATH: <50μs per check
checkMarketImpact:{[exchange;sym;side;qty;price]
  / If no limits configured, default to warning at 5%, reject at 10%
  limits:$[
    (exchange;sym) in key .risk.impactLimits;
    .risk.impactLimits[(exchange;sym)];
    `warnPct`rejectPct!(5.0;10.0)
  ];

  / Calculate available book depth
  depthPct:calcBookDepth[exchange;sym;side;qty];

  / No orderbook data: the impact cannot be estimated, so the order is refused
  if[null depthPct;
    .risk.logRiskEvent[.z.p;`marketImpactNoData;`;sym;exchange;`qty`price!(qty;price);`reject;`warning];
    :(0b;`noBookData;`exchange`sym!(exchange;sym))
  ];

  / Calculate impact percentage (inverse of depth)
  / If we can fill 100% from the book, impact is 0%
  / If we can fill 50% from the book, impact is 50%
  impactPct:100.0 - depthPct;

  / Log event
  `.risk.impactEvents insert (.z.p;exchange;sym;side;qty;price;depthPct;impactPct);

  / Check against reject threshold
  if[impactPct > limits`rejectPct;
    .risk.logRiskEvent[.z.p;`marketImpactReject;`;sym;exchange;`qty`price`impact`threshold!(qty;price;impactPct;limits`rejectPct);`reject;`critical];
    :(0b;`marketImpactTooHigh;`exchange`sym`impact`threshold!(exchange;sym;impactPct;limits`rejectPct))
  ];

  / Check against warn threshold
  if[impactPct > limits`warnPct;
    .risk.logRiskEvent[.z.p;`marketImpactWarn;`;sym;exchange;`qty`price`impact`threshold!(qty;price;impactPct;limits`warnPct);`warn;`warning];
    / Allow but warn
  ];

  / All checks passed
  (1b;`;()!())
 };

/ Set market impact limit for exchange+symbol
setMarketImpactLimit:{[exchange;sym;warnPct;rejectPct]
  `.risk.impactLimits upsert ([]
    exchange:enlist exchange;
    sym:enlist sym;
    warnPct:enlist warnPct;
    rejectPct:enlist rejectPct;
    lastCheck:enlist .z.p
  );
  -1 "Market impact limit set: ",string[exchange]," ",string[sym]," [warn:",string[warnPct],"%, reject:",string[rejectPct],"%]";
 };

/ Get book liquidity for a symbol (monitoring/debugging)
getBookLiquidity:{[ex;sy]
  bidBook:select from .risk.orderbook where exchange=ex, sym=sy, side=`bid;
  askBook:select from .risk.orderbook where exchange=ex, sym=sy, side=`ask;

  `bid`ask`bidDepth`askDepth`bidLevels`askLevels!(
    bidBook;
    askBook;
    sum exec size from bidBook;
    sum exec size from askBook;
    count bidBook;
    count askBook
  )
 };

\d .

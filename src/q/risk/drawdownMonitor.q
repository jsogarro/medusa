/ Risk Management — Drawdown Monitor
/ Tracks drawdown from peak P&L, as a fraction of portfolio value, and halts trading on breach

\d .risk

/ Update P&L and check drawdown (called on P&L change)
/ Returns: boolean — 1b if drawdown breached
updatePnL:{[cp]
  / ROBUSTNESS: Validate single-row table integrity
  if[1<>count .risk.drawdownState;
    -1 "CRITICAL: drawdownState table corrupted (row count: ",string[count .risk.drawdownState],")";
    :0b
  ];

  / ROBUSTNESS: Validate input PnL is finite (not null or infinity)
  if[(null cp) or (cp~0w) or (cp~-0w);
    -1 "CRITICAL: Invalid PnL value received: ",string[cp];
    :0b
  ];

  state:first select from .risk.drawdownState;
  wasBreached:state`breached;

  pk:state`peakPnL;
  maxDDPct:state`maxDrawdownPct;

  / Update peak if new high
  if[cp>pk;pk:cp];

  / Drawdown as a fraction (0.1 = 10%, the unit maxDrawdownPct is held in): the loss from
  / the peak P&L over portfolio value (current equity). The P&L peak is no base: a fall
  / from 100 to 80 on a 1,000,000 portfolio is 0.002% of equity. Conservative when the
  / portfolio value already reflects the loss (the true peak equity is a little larger).
  / With no portfolio value the drawdown cannot be measured: report it and record none,
  / rather than call a one-cent loss a 100% drawdown and halt. Orders already fail
  / closed in that state (the concentration checks refuse without a portfolio value).
  pv:first .risk.portfolioValue`totalValue;
  loss:pk-cp;
  known:(not null pv) and pv>0.0;
  if[(loss>0.0) and not known;
    .risk.logRiskEvent[.z.p;`drawdownUnmeasurable;`;`;`;
      `peakPnL`currentPnL!(pk;cp);`warn;`warning]];
  dd:$[(loss>0.0) and known;loss%pv;0.0];

  / Check if breach
  breach:dd>maxDDPct;

  / Update state
  drawdownState::update peakPnL:pk, currentPnL:cp, currentDrawdown:dd, maxDrawdown:dd | maxDrawdown, drawdownPct:dd, maxDrawdownPct:maxDDPct, breached:breach, lastUpdate:.z.p from drawdownState;

  / Halt on the transition into breach; later updates while breached change nothing
  if[breach and not wasBreached;
    .risk.logRiskEvent[.z.p;`drawdownHalt;`;`;`;
      `peakPnL`currentPnL`drawdownPct`maxDrawdownPct!(pk;cp;dd;maxDDPct);
      `halt;`critical];
    -1 "CRITICAL: Drawdown limit breached! ",string[100.0*dd],"% > ",string[100.0*maxDDPct],"%";
    .risk.activateEmergencyStop[`drawdownBreach;`system];
  ];

  breach
 };

/ Check if drawdown halt is active (pre-trade)
/ Returns: (pass:boolean; reason:symbol)
checkDrawdownHalt:{[]
  / ROBUSTNESS: Validate single-row table integrity
  if[1<>count .risk.drawdownState;
    -1 "CRITICAL: drawdownState table corrupted (row count: ",string[count .risk.drawdownState],")";
    / FAIL-SAFE: If state is corrupted, HALT trading
    :(0b;`drawdownStateCorrupted)
  ];

  breached:first exec breached from .risk.drawdownState;
  $[breached;(0b;`drawdownHaltActive);(1b;`)]
 };

/ Set max drawdown as a fraction (0.15 = 15%)
setMaxDrawdown:{[maxFraction]
  drawdownState::update maxDrawdownPct:maxFraction from drawdownState;
  -1 "Max drawdown set: ",string[100.0*maxFraction],"%";
 };

/ Reset drawdown state (admin function); the configured limit is kept
resetDrawdown:{[]
  drawdownState::update peakPnL:0.0, currentPnL:0.0, currentDrawdown:0.0, maxDrawdown:0.0, drawdownPct:0.0, breached:0b, lastUpdate:.z.p from drawdownState;
  -1 "Drawdown state reset";
 };

\d .

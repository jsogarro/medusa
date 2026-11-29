/ Clean q fixture covering valid forms of each guarded pattern.
/
Closed block comment with ignored text:
select from t where pair=pair
max[0; 1]
@[f; (a; b); {0b}]
\

getRows:{[p]
  select from orders where pair=p, side=`side
 };

getAdjusted:{[]
  select from orders where col=col+1, qty=qty|0, px=(px*2)
 };

clampZero:{[x]
  0 | x
 };

safeMaxList:{[xs]
  max[xs]
 };

safeCancel:{[ex;oid]
  .[.exchange.coordinator.cancelOrder; (ex; oid); {0b}]
 };

safeUnary:{[val]
  @[{"J"$x}; val; {0Nj}]
 };

safeUnaryCountTuple:{[]
  @[count; (1; 2); {0}]
 };

unarySum:{[xs] sum xs};

safeUnaryDefinedTuple:{[]
  @[unarySum; (1; 2); {0}]
 };

safeUnaryInv:{[]
  @[inv; ((1 0f); (0 1f)); {0N}]
 };

safeAmend:{[d;i;j]
  @[d; (i; j); +; 1]
 };

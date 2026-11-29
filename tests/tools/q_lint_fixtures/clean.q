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

safeAmend:{[d;i;j]
  @[d; (i; j); +; 1]
 };

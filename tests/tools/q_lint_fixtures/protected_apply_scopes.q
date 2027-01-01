/ Lexical scope resolution for protected apply (local, global, callback params, namespaces).

/ 1. Sibling local scopes do not clobber each other (both orders).
sibBinFirst:{[]
  h:{[x;y] x + y};
  @[h; (1; 2); {0}]
 };
sibUnSecond:{[]
  h:{[xs] sum xs};
  @[h; (1; 2); {0}]
 };
sibUnFirst:{[]
  k:{[xs] sum xs};
  @[k; (1; 2); {0}]
 };
sibBinSecond:{[]
  k:{[x;y] x + y};
  @[k; (1; 2); {0}]
 };
sibNoLeak:{[]
  @[h; (1; 2); {0}]
 };

/ 2. Global binary shadowed by local unary, and global unary shadowed by local binary.
gBin:{[x;y] x + y};
useGlobalBinBefore:{[]
  @[gBin; (1; 2); {0}]
 };
shadowGlobalBinWithLocalUnary:{[]
  gBin:{[xs] sum xs};
  @[gBin; (1; 2); {0}]
 };
useGlobalBinAfter:{[]
  @[gBin; (1; 2); {0}]
 };

gUn:{[xs] sum xs};
useGlobalUnBefore:{[]
  @[gUn; (1; 2); {0}]
 };
shadowGlobalUnWithLocalBin:{[]
  gUn:{[x;y] x + y};
  @[gUn; (1; 2); {0}]
 };
useGlobalUnAfter:{[]
  @[gUn; (1; 2); {0}]
 };

/ 3. Callback parameters are unknown unless explicitly established in scope.
cbBin:{[x;y] x + y};
paramShadowsGlobalBin:{[cbBin]
  @[cbBin; (1; 2); {0}]
 };
paramShadowsGlobalUn:{[gUn]
  @[gUn; (1; 2); {0}]
 };
paramReboundToBin:{[cb]
  cb:{[x;y] x + y};
  @[cb; (1; 2); {0}]
 };
paramReboundToUn:{[cbBin]
  cbBin:{[xs] sum xs};
  @[cbBin; (1; 2); {0}]
 };
x:{[a;b] a + b};
implicitParamShadowsGlobal:{
  @[x; (1; 2); {0}]
 };
shadowGlobalBinWithParamAlias:{[fn]
  gBin:fn;
  @[gBin; (1; 2); {0}]
 };

/ 4. Nested lambda does not capture outer local unary; resolves global binary.
outerLocalUnInnerGlobalBin:{[]
  gBin:{[xs] sum xs};
  inner:{[]
    @[gBin; (1; 2); {0}]
   };
  inner[]
 };

/ 5. Same bare name in distinct namespaces resolves per call-site namespace.
\d .scopeA
nsFn:{[x;y] x + y};
callA:{[]
  @[nsFn; (1; 2); {0}]
 };
\d .scopeB
nsFn:{[xs] sum xs};
callB:{[]
  @[nsFn; (1; 2); {0}]
 };
callBQualifiedA:{[]
  @[.scopeA.nsFn; (1; 2); {0}]
 };
\d .

/ 6. Chronological local rebinding preserves call-site binding (both directions).
rebindBinThenUnary:{[cb]
  cb:{[a;b] a + b};
  r1:@[cb; (1; 2); {0}];
  cb:sum;
  r2:@[cb; (1; 2); {0}];
  (r1; r2)
 };
rebindUnaryThenBin:{[cb]
  cb:sum;
  r1:@[cb; (1; 2); {0}];
  cb:{[a;b] a + b};
  r2:@[cb; (1; 2); {0}];
  (r1; r2)
 };

/ 7. Same-expression RHS rebinding (q right-to-left evaluation) does not false-positive.
sameExprRhsRebind:{[cb]
  cb:{[a;b] a + b};
  @[cb; (1; 2); {0}] + count enlist (cb:sum)
 };
sameExprListRebind:{[cb]
  cb:{[a;b] a + b};
  (@[cb; (1; 2); {0}]; cb:sum)
 };

/ 8. Sequential control bodies (if/do/while) keep binary diagnostic while same-expression RHS rebinds stay clean.
ifSeqBodyRebind:{[cb]
  cb:{[a;b] a + b};
  r:-1;
  if[1b; r:@[cb; (1; 2); {0}]; cb:sum];
  r
 };
doSeqBodyRebind:{[cb]
  cb:{[a;b] a + b};
  r:-1;
  do[1; r:@[cb; (1; 2); {0}]; cb:sum];
  r
 };
doSpacedSeqBodyRebind:{[cb]
  cb:{[a;b] a + b};
  r:-1;
  do [1; r:@[cb; (1; 2); {0}]; cb:sum];
  r
 };
doSameExprRebind:{[cb]
  cb:{[a;b] a + b};
  r:-1;
  do[1; r:@[cb; (1; 2); {0}] + count enlist (cb:sum)];
  r
 };
doSameExprListRebind:{[cb]
  cb:{[a;b] a + b};
  r:();
  do[1; r:(@[cb; (1; 2); {0}]; cb:sum)];
  r
 };
whileSeqBodyRebind:{[cb]
  cb:{[a;b] a + b};
  flag:1b;
  r:-1;
  while[flag; r:@[cb; (1; 2); {0}]; cb:sum; flag:0b];
  r
 };
whileSameExprRebind:{[cb]
  cb:{[a;b] a + b};
  flag:1b;
  r:-1;
  while[flag; r:@[cb; (1; 2); {0}] + count enlist (cb:sum); flag:0b];
  r
 };
awhile:{[a;b;c] b};
nonLoopIdentCallRebind:{[cb]
  cb:{[a;b] a + b};
  awhile   [1; @[cb; (1; 2); {0}]; cb:sum]
 };
gLoopBin:{[a;b] a + b};
gLoopRes:-1;
do[1; gLoopRes:@[gLoopBin; (1; 2); {0}]; gLoopBin:sum];
gLoopSame:{[a;b] a + b};
gLoopSameRes:-1;
do[1; gLoopSameRes:@[gLoopSame; (1; 2); {0}] + count enlist (gLoopSame:sum)];

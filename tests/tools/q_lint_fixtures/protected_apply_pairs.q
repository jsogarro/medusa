/ Paired unary (valid) and binary (flagged) protected-apply cases.
sumList:{[xs] sum xs};
addTwo:{[a;b] a + b};

okBuiltin:@[count; (1; 2); {0}];
okImplicit:@[{count x}; (1; 2); {0}];
okExplicit:@[{[xs] sum xs}; (1; 2); {0}];
okDefined:@[sumList; (1; 2); {0}];
okUnknownFn:{[] @[unknownExternalFn; (1; 2); {0}]};

badDefined:@[addTwo; (1; 2); {0}];
badImplicit:@[{x + y}; (1; 2); {0}];
badExplicit:@[{[a;b] a + b}; (1; 2); {0}];
badBuiltin:@[+; (1; 2); {0}];

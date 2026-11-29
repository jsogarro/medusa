/ Paired valid and self-comparing where-clause operand cases.
checkOperands:{[sym;requestedSym;col;qty]
  ok1:select from t where col=col+1;
  ok2:select from t where (col+1)=col;
  ok3:select from t where col=(col+1);
  ok4:select from t where qty=qty|0;
  ok5:select from t where sym=`sym;
  ok6:select from t where (not qty)=qty;
  ok7:select from t where active & sym=requestedSym;
  ok8:select from t where (col|0)=col;
  bad1:select from t where sym=(sym);
  bad2:select from t where (sym)=sym;
  bad3:select from t where ((sym))=((sym));
  bad4:select from t where not sym=(sym);
  bad5:select from t where (sym=sym) & (qty>0);
  bad6:select from t where (qty>0) & sym=sym;
  bad7:select from t where (qty>0) & not sym=sym;
  bad8:select from t where active & sym=sym;
  bad9:select from t where active | sym=sym;
  bad10:select from t where active & not sym=sym;
  bad11:select from t where active & sym=(sym);
  (ok1;ok2;ok3;ok4;ok5;ok6;ok7;ok8;bad1;bad2;bad3;bad4;bad5;bad6;bad7;bad8;bad9;bad10;bad11)
 };

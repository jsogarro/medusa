/ Paired valid and self-comparing where-clause operand cases.
checkOperands:{[sym;col;qty]
  ok1:select from t where col=col+1;
  ok2:select from t where (col+1)=col;
  ok3:select from t where col=(col+1);
  ok4:select from t where qty=qty|0;
  ok5:select from t where sym=`sym;
  ok6:select from t where (not qty)=qty;
  bad1:select from t where sym=(sym);
  bad2:select from t where (sym)=sym;
  bad3:select from t where ((sym))=((sym));
  bad4:select from t where not sym=(sym);
  bad5:select from t where (sym=sym) & (qty>0);
  bad6:select from t where (qty>0) & sym=sym;
  bad7:select from t where (qty>0) & not sym=sym;
  (ok1;ok2;ok3;ok4;ok5;ok6;bad1;bad2;bad3;bad4;bad5;bad6;bad7)
 };

/ Fixture with a self-comparing where predicate.
getRows:{[pair]
  select from orders where pair=pair
 };

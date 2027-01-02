/ ============================================================================
/ registry.q - Exchange Implementation Registry
/ ============================================================================
/ // Provides:
/   - Exchange implementation registration and dispatch
/   - Dictionary-based polymorphism for exchange operations
/   - Validation of implementation completeness
/ // Dependencies:
/   - types.q (validation)
/ // Functions:
/   - register: Register exchange implementation
/   - getImplementation: Retrieve implementation by exchange name
/   - listExchanges: List all registered exchanges
/   - isRegistered: Check if exchange is registered
/ ============================================================================

\d .exchange

// ============================================================================
// REGISTRY STATE
// ============================================================================

/ Dictionary of registered exchange implementations
/ Key: exchangeName (symbol)
/ Value: implementation dict with functions
registry.implementations:()!();

/ Required implementation functions
registry.REQUIRED_FUNCTIONS:`placeOrder`cancelOrder`getBalance`getOrderbook`getOpenOrders`getPosition;

// ============================================================================
// IMPLEMENTATION VALIDATION
// ============================================================================

/ Validate implementation dict has all required functions
/ @param impl dict - Implementation dictionary
/ @return boolean - True if valid
registry.validateImplementation:{[impl]
  / Check is dictionary
  if[not 99h = type impl;
    '"Implementation must be a dictionary"];

  / Check all required functions are present
  missingFunctions:registry.REQUIRED_FUNCTIONS except key impl;
  if[count missingFunctions;
    '"Missing required functions: ",", " sv string missingFunctions];

  / Check all values are functions
  nonFunctions:where not (type each impl) in 100h;
  if[count nonFunctions;
    '"Non-function values for keys: ",", " sv string (key impl) nonFunctions];

  1b
 };

// ============================================================================
// REGISTRY FUNCTIONS
// ============================================================================

/ Register exchange implementation
/ @param exchangeName symbol - Exchange name
/ @param impl dict - Implementation dictionary with required functions
/ @param assetClass symbol - Asset class (optional, default `crypto)
/ @return symbol - Exchange name (for chaining)
registry.register:{[exchangeName;impl]
  / Validate exchange name
  if[not .qg.isValidExchange[exchangeName];
    '"Invalid exchange name: ",string exchangeName];

  / Validate implementation
  registry.validateImplementation[impl];

  / Rebuild cleanly so replacing an adapter drops stale optional hooks and mixed key sets coexist
  ks:`symbol$((key registry.implementations) except exchangeName);
  vals:$[0=count ks;
    enlist impl;
    1_(((::),({registry.implementations x} each ks)),enlist impl)];
  registry.implementations::(ks,exchangeName)!vals;

  / Log registration
  -1 "  Registered exchange implementation: ",string exchangeName;

  exchangeName
 };

/ Get implementation for exchange
/ @param exchangeName symbol - Exchange name
/ @return dict - Implementation dictionary
registry.getImplementation:{[exchangeName]
  if[not exchangeName in key registry.implementations;
    '"Exchange not registered: ",string exchangeName];

  registry.implementations[exchangeName]
 };

/ List all registered exchanges
/ @return symbol[] - List of registered exchange names
registry.listExchanges:{[]
  key registry.implementations
 };

/ Check if exchange is registered
/ @param exchangeName symbol - Exchange name
/ @return boolean - True if registered
registry.isRegistered:{[exchangeName]
  exchangeName in key registry.implementations
 };

/ Unregister exchange (for testing)
/ @param exchangeName symbol - Exchange name
registry.unregister:{[exchangeName]
  registry.implementations::enlist[exchangeName] _ registry.implementations;
  exchangeName
 };

\d .

/ Export namespace
-1 "  Exchange registry loaded: .exchange.registry namespace";

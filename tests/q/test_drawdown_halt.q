/ Regression for #7: the drawdown halt could never fire.
/   - drawdown is a fraction but the configured threshold (15.0) is a percent
/   - a non-positive peak forced drawdown to 0 whatever the loss
/   - setMaxDrawdown wrote the column back to itself
/   - applyRateLimits bound `limits` to the whole config, a type error on load

\l tests/q/test_framework.q
\l src/q/risk/init.q
\l src/q/config/riskLimits.q

rsDdReset:{
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  .risk.updatePortfolioValue[1000000.0];
 }
rsDdState:{first select from .risk.drawdownState}

/ Leave shared risk state as other test files expect to find it.
rsDdCleanup:{
  .risk.deactivateEmergencyStop[`test];
  .risk.resetDrawdown[];
  .risk.updatePortfolioValue[0.0];
  .risk.initRateLimits[];
 }

test_drawdown_config_percent_is_stored_as_fraction:{
  rsDdReset[];
  .config.risk.applyDrawdownLimits[`warnPct`haltPct`maxPct!(5.0;10.0;15.0)];
  .test.assertNear["15 percent is stored as 0.15";0.15;rsDdState[]`maxDrawdownPct;1e-12];
  rsDdCleanup[];
 }

/ Drawdown is the loss from the peak P&L measured against portfolio value (equity),
/ not against the peak P&L: a peak of 100 on a 1,000,000 portfolio is a tiny base.
test_drawdown_halt_fires_when_config_threshold_is_exceeded:{
  rsDdReset[];
  .config.risk.applyDrawdownLimits[`warnPct`haltPct`maxPct!(5.0;10.0;15.0)];
  .test.assert["peak of 100000 is recorded without a breach";not .risk.updatePnL[100000.0]];
  .test.assert["a 1 percent drawdown is inside a 15 percent limit";not .risk.updatePnL[90000.0]];
  .test.assert["no emergency stop yet";first .risk.checkEmergencyStop[]];
  .test.assert["a 20 percent drawdown of equity breaches the 15 percent limit";.risk.updatePnL[-100000.0]];
  .test.assertNear["drawdown is the loss from the peak over portfolio value";0.2;rsDdState[]`currentDrawdown;1e-12];
  .test.assert["drawdown halt is active";not first .risk.checkDrawdownHalt[]];
  .test.assert["the breach activated the emergency stop";not first .risk.checkEmergencyStop[]];
  rsDdCleanup[];
 }

test_drawdown_just_inside_limit_does_not_fire:{
  rsDdReset[];
  .config.risk.applyDrawdownLimits[`warnPct`haltPct`maxPct!(5.0;10.0;15.0)];
  .risk.updatePnL[100000.0];
  .test.assert["a 14 percent drawdown of equity does not fire";not .risk.updatePnL[-40000.0]];
  .test.assert["halt not active";first .risk.checkDrawdownHalt[]];
  rsDdCleanup[];
 }

/ A P&L move that is large against the P&L peak but tiny against equity is no halt.
test_drawdown_pnl_move_from_100_to_80_on_a_million_does_not_halt:{
  rsDdReset[];
  .config.risk.applyDrawdownLimits[`warnPct`haltPct`maxPct!(5.0;10.0;15.0)];
  .risk.updatePnL[100.0];
  .test.assert["a 20 percent fall in P&L is 0.002 percent of equity";not .risk.updatePnL[80.0]];
  .test.assert["no emergency stop";first .risk.checkEmergencyStop[]];
  .test.assert["halt not active";first .risk.checkDrawdownHalt[]];
  rsDdCleanup[];
 }

/ With no positive peak the drawdown is measured against portfolio value.
test_drawdown_halt_fires_without_a_positive_peak:{
  rsDdReset[];
  .config.risk.applyDrawdownLimits[`warnPct`haltPct`maxPct!(5.0;10.0;15.0)];
  .test.assert["a 5 percent loss from a zero peak is inside the limit";not .risk.updatePnL[-50000.0]];
  .test.assert["a 20 percent loss from a zero peak breaches the limit";.risk.updatePnL[-200000.0]];
  .test.assertNear["drawdown is the loss over portfolio value";0.2;rsDdState[]`currentDrawdown;1e-12];
  .test.assert["halt is active";not first .risk.checkDrawdownHalt[]];
  rsDdCleanup[];
 }

/ With no portfolio value the drawdown cannot be measured: orders are refused (the
/ concentration checks fail closed) but a one-cent loss must not look like a 100 percent
/ drawdown and halt the system.
test_drawdown_unknown_equity_refuses_orders_but_fires_no_halt:{
  rsDdReset[];
  `.risk.portfolioValue set ([] totalValue:enlist 0.0; lastUpdate:enlist .z.p);
  .test.assert["no loss, no breach";not .risk.updatePnL[0.0]];
  .test.assert["a one-cent loss with no equity is not a breach";not .risk.updatePnL[-0.01]];
  .test.assert["no emergency stop";first .risk.checkEmergencyStop[]];
  .test.assert["no drawdown halt";first .risk.checkDrawdownHalt[]];
  .test.assertEqual["drawdown is not invented";0.0;rsDdState[]`currentDrawdown];
  .test.assertEqual["orders still fail closed on the missing portfolio value";`portfolioValueUnknown;(.risk.checkExchangeConcentration[`binance;1.0;1.0]) 1];
  .test.assert["the unmeasurable drawdown is on the risk log";0<count select from .risk.riskEvents where eventType=`drawdownUnmeasurable];
  .risk.updatePortfolioValue[1000000.0];
  rsDdCleanup[];
 }

test_drawdown_setMaxDrawdown_takes_effect:{
  rsDdReset[];
  .risk.setMaxDrawdown[0.05];
  .test.assertNear["threshold is stored";0.05;rsDdState[]`maxDrawdownPct;1e-12];
  .risk.updatePnL[100000.0];
  .test.assert["a 4 percent drawdown of equity is inside a 5 percent limit";not .risk.updatePnL[60000.0]];
  .test.assert["a 10 percent drawdown of equity breaches a 5 percent limit";.risk.updatePnL[0.0]];
  rsDdCleanup[];
 }

/ resetDrawdown put the hard-coded default back and silently loosened a configured limit.
test_drawdown_reset_keeps_the_configured_limit:{
  rsDdReset[];
  .config.risk.applyDrawdownLimits[`warnPct`haltPct`maxPct!(5.0;10.0;15.0)];
  .risk.updatePnL[100000.0];
  .risk.resetDrawdown[];
  .test.assertNear["a 15 percent limit is still 15 percent after a reset";0.15;rsDdState[]`maxDrawdownPct;1e-12];
  .test.assertEqual["the peak is cleared";0.0;rsDdState[]`peakPnL];
  .risk.updatePortfolioValue[1000000.0];
  .test.assert["so 16 percent still halts";.risk.updatePnL[-160000.0]];
  rsDdCleanup[];
 }

/ warnPct and haltPct were read from the config and never used; only maxPct is honoured.
test_drawdown_config_carries_only_what_is_enforced:{
  cfg:(.j.k raze read0 hsym `$"configs/risk-limits.json")`drawdown;
  .test.assertEqual["the shipped drawdown config holds the one enforced limit";enlist `maxPct;key cfg];
  rsDdReset[];
  .config.risk.applyDrawdownLimits[(enlist `maxPct)!enlist 12.0];
  .test.assertNear["it applies without the unused keys";0.12;rsDdState[]`maxDrawdownPct;1e-12];
  rsDdCleanup[];
 }

/ ---- rate-limit loader ----
test_drawdown_rateLimit_loader_applies_every_exchange:{
  .risk.initRateLimits[];
  cfg:(.j.k raze read0 hsym `$"configs/risk-limits.json")`rateLimit;
  .config.risk.applyRateLimits[cfg];
  g:.risk.globalRateLimits;
  .test.assertEqual["all configured exchanges are loaded";asc `binance`bitstamp`coinbase`kraken`alpaca;asc exec exchange from g];
  .test.assertEqual["alpaca rate";200.0;g[`alpaca]`maxRate];
  .test.assertEqual["alpaca burst";500j;g[`alpaca]`burstSize];
  .test.assertEqual["alpaca starts with a full bucket";500.0;g[`alpaca]`currentTokens];
  .test.assertEqual["binance rate is its own";8.0;g[`binance]`maxRate];
  .test.assertEqual["bitstamp burst is its own";12j;g[`bitstamp]`burstSize];
  rsDdCleanup[];
 }

test_drawdown_loadLimits_end_to_end:{
  rsDdReset[];
  .risk.initRateLimits[];
  .test.assert["the shipped config loads";.config.risk.loadLimits[`$"configs/risk-limits.json"]];
  .test.assertNear["shipped drawdown limit is 15 percent";0.15;rsDdState[]`maxDrawdownPct;1e-12];
  .test.assert["a newly configured exchange can be rate-checked";first .risk.checkRateLimit[`alpaca;`AAPL]];
  rsDdReset[];
  rsDdCleanup[];
 }

/ Mode management and safeguards
/ Load order: 6 - mode.q (depends on types.q)

\d .engine

/ Current global default mode
mode.current:`dryrun

/ Live mode confirmation flag (retained for compatibility; live mode is disabled)
mode.liveConfirmed:0b

/ Set execution mode
/ @param m symbol - `dryrun or `paper
mode.set:{[m]
  / Validate mode
  if[not types.isValidMode[m];
    '"Invalid mode: ",types.fmtMode[m],". Must be one of: ",", " sv string types.validModes];

  / Set mode
  mode.current:m;

  / Log mode change
  -1"[MODE] Set to: ",string m;

  m
 }

/ Live mode is disabled in paper-only builds
mode.confirmLive:{
  mode.liveConfirmed:0b;
  '"Live mode is disabled; only `dryrun and `paper modes are supported"
 }

/ Query if currently in live mode (always false; live mode is disabled)
/ @return boolean - always 0b
mode.isLive:{
  0b
 }

/ Query if currently in paper mode
/ @return boolean - true if paper mode
mode.isPaper:{
  mode.current~`paper
 }

/ Query if currently in dry-run mode
/ @return boolean - true if dry-run mode
mode.isDryRun:{
  mode.current~`dryrun
 }

/ Execute function only in specified mode
/ @param m symbol - required mode
/ @param fn function - function to execute
/ @param args list - function arguments
/ @return any - function result if mode matches, null otherwise
mode.guard:{[m;fn;args]
  if[not types.isValidMode[m];
    '"Invalid mode: ",types.fmtMode[m],". Must be one of: ",", " sv string types.validModes];
  if[not types.isValidMode[mode.current];
    '"Invalid current mode: ",types.fmtMode[mode.current]];

  / Check if current mode matches required mode
  if[not mode.current~m;
    -1"[MODE] Function requires mode: ",string[m],", current mode: ",string mode.current;
    :();
  ];

  / Execute function with args
  fn . args
 }

/ Validate mode consistency between strategy and harness
/ @param strategy dict - strategy state
/ @param harness dict - harness state
/ @return boolean - true if modes match
mode.validateConsistency:{[strategy;harness]
  strategyMode:strategy[`mode];
  harnessMode:harness[`mode];

  if[not types.isValidMode[strategyMode];
    '"Invalid strategy mode: ",types.fmtMode[strategyMode]];
  if[not types.isValidMode[harnessMode];
    '"Invalid harness mode: ",types.fmtMode[harnessMode]];

  if[not strategyMode~harnessMode;
    '"Mode mismatch: strategy is ",string[strategyMode],", harness is ",string harnessMode;
  ];

  1b
 }

/ Reset live mode confirmation (for safety)
mode.resetConfirmation:{
  mode.liveConfirmed:0b;
  -1"[MODE] Live mode confirmation reset";
 }

/ Get current mode
/ @return symbol - current mode
mode.get:{
  mode.current
 }

\d .

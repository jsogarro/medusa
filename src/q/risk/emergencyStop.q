/ Risk Management — Emergency Stop Controller (Kill Switch)
/ Halts all trading and cancels open orders

\d .risk

/ Activate emergency stop
activateEmergencyStop:{[r;user]
  / Log activation with structured logging
  if[`log in key `.;
    .log.event[`CRITICAL;`risk;`emergencyStopActivated;`user`reason!(user;r)]
  ];

  / Set emergency stop state
  emergencyStopState::update active:1b, activatedBy:user, activatedAt:.z.p, reason:r from emergencyStopState;

  / Log event
  .risk.logRiskEvent[.z.p;`emergencyStop;`;`;`;
    `activatedBy`reason!(user;r);
    `halt;`critical];

  -1 "EMERGENCY STOP ACTIVATED by ",string[user]," - Reason: ",string[r];

  / Cancel all open orders via coordinator (if available)
  / ROBUSTNESS: Check ALL required coordinator components before proceeding
  coordinatorReady:(not ()~key `.exchange.coordinator.cancelOrder) and (not ()~key `.exchange.coordinator.connections) and (not ()~key `.exchange.coordinator.orderRouting);

  if[coordinatorReady;
    / Protected evaluation: log errors but continue
    connectedExchanges:@[{exec exchange from .exchange.coordinator.connections where connected};::;{[e] -1 "WARN: Failed to query connections: ",e; `symbol$()}];

    / Every order not known to be terminal may still be live, `pending included (a venue
    / call that failed mid-flight leaves one behind)
    liveOrders:@[{select orderId,exchange from .exchange.coordinator.orderRouting where not status in `filled`cancelled`rejected`expired};::;{[e] -1 "WARN: Failed to query open orders: ",e; ([] orderId:`symbol$(); exchange:`symbol$())}];
    reachable:liveOrders where liveOrders[`exchange] in connectedExchanges;
    unreachable:exec orderId from liveOrders where not exchange in connectedExchanges;

    / One (exchange;orderId;result) row per attempted order; result is 1b or `Error: ...
    attempts:{[row]
      ex:row`exchange; oid:row`orderId;
      / Protected cancel: .[f;args;h] applies f to BOTH arguments (@[f;(ex;oid);h] passes one)
      result:.[{[e;o] .exchange.coordinator.cancelOrder[e;o]; 1b};(ex;oid);{[err] `$"Error: ",err}];
      if[not result~1b; -1 "WARN: Failed to cancel order ",string[oid]," on ",string[ex],": ",string result];
      (ex;oid;result)
    } each reachable;

    cancelErrors:attempts where not {x[2]~1b} each attempts;
    nAttempted:count attempts;
    nFailed:count cancelErrors;
    stillLive:distinct `symbol$({x 1} each cancelErrors),unreachable;

    .risk.logRiskEvent[.z.p;`emergencyStopCancelSummary;`;`;`;
      `attempted`cancelled`failed`stillLive!(nAttempted;nAttempted-nFailed;nFailed;stillLive);
      `halt;$[count stillLive;`critical;`info]];

    / Only report success when nothing is left live
    $[0=count stillLive;
      -1 "All open orders cancelled across exchanges (",string[nAttempted]," cancelled)";
      [-1 "Emergency stop: orders may still be live: ",", " sv string stillLive;
       .risk.logRiskEvent[.z.p;`emergencyStopCancelFailures;`;`;`;`failures`count`stillLive!(cancelErrors;nFailed;stillLive);`warn;`warning]]
    ];
  ];

  / Without the coordinator nothing can be cancelled; say so rather than say nothing
  if[not coordinatorReady;
    -1 "CRITICAL: Emergency stop could not cancel open orders - exchange coordinator is not loaded";
    .risk.logRiskEvent[.z.p;`emergencyStopCancelUnavailable;`;`;`;()!();`halt;`critical]
  ];

  1b
 };

/ Deactivate emergency stop (admin only)
deactivateEmergencyStop:{[user]
  / Log deactivation with structured logging
  if[`log in key `.;
    .log.event[`CRITICAL;`risk;`emergencyStopDeactivated;(enlist `user)!enlist user]
  ];

  emergencyStopState::update active:0b, activatedBy:user, activatedAt:.z.p, reason:`deactivated from emergencyStopState;

  .risk.logRiskEvent[.z.p;`emergencyStopDeactivated;`;`;`;
    (enlist `deactivatedBy)!enlist user;
    `resume;`warning];

  -1 "Emergency stop deactivated by ",string[user];
  1b
 };

/ Check if emergency stop is active (pre-trade)
/ Returns: (pass:boolean; reason:symbol)
checkEmergencyStop:{[]
  / ROBUSTNESS: Validate single-row table integrity
  if[1<>count .risk.emergencyStopState;
    -1 "CRITICAL: emergencyStopState table corrupted (row count: ",string[count .risk.emergencyStopState],")";
    / FAIL-SAFE: If state is corrupted, HALT trading
    :(0b;`emergencyStopStateCorrupted)
  ];

  active:first exec active from .risk.emergencyStopState;
  $[active;(0b;`emergencyStopActive);(1b;`)]
 };

\d .

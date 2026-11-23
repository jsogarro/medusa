/ Master test runner for Medusa q tests
/ Loads all test files and executes them

-1 "\n╔════════════════════════════════════════════════════════════════╗";
-1 "║            Medusa q/kdb+ Test Suite                           ║";
-1 "╚════════════════════════════════════════════════════════════════╝\n";

/ Load test framework
\l tests/q/test_framework.q

/ Load all test modules
-1 "Loading test modules...\n";

medusaRunAll:1b;

/ Discover every tests/q/**/test_*.q (bar the framework and quarantined drafts).
/ A file that fails to load counts as a failure, so a broken or missing
/ dependency can no longer leave the run green.
testFiles:asc `$system "find tests/q -name 'test_*.q' -not -name test_framework.q";
qLines:read0 `:tests/q/quarantine.txt;
qLines:qLines where not (0=count each qLines) or qLines like "#*";
quarantined:`$trim each (qLines?\:"#")#'qLines;
testFiles:testFiles except quarantined;
loadFailures:();
{[f]
  r:@[{system "l ",x;::};string f;{[e] e}];
  if[10h=type r; -1 "LOAD ERROR: ",string[f]," -> ",r; loadFailures,::enlist f];
 } each testFiles;
-1 "Loaded ",string[count testFiles]," test files (",string[count quarantined]," quarantined, ",string[count loadFailures]," failed to load)";

/ Re-pin the PDT clock to a known trading date AFTER all test-file loads.
/ Each \l of src/q/risk/init.q re-runs pdt.q which resets pdt.today:{.z.d},
/ so this needs to land after the last risk-touching test file.
.risk.pdt.today:{2026.04.06};

-1 "\n╔════════════════════════════════════════════════════════════════╗";
-1 "║            Running All Tests                                   ║";
-1 "╚════════════════════════════════════════════════════════════════╝\n";

/ Run all tests
totalFailed:.test.run[`.];

-1 "\n╔════════════════════════════════════════════════════════════════╗";
-1 "║            Test Run Complete                                   ║";
-1 "╚════════════════════════════════════════════════════════════════╝\n";

/ Exit with appropriate code
totalFailed+:count loadFailures;
if[count loadFailures; -1 "Files that failed to load:"; {-1 "  - ",string x} each loadFailures];
-1 "Exiting with code: ",string $[totalFailed>0;1;0];
exit $[totalFailed>0;1;0]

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

/ A test file that calls exit while loading would end the run with its own code
/ (often 0) before any result is reported. .z.exit fires on every exit: unless the
/ summary below was reached, report it and force a failing code.
.z.exit:{if[not `runnerDone in key `.; -1 "RUNNER ABORTED: a test file called exit before the summary"; if[0=x; exit 1]]};

/ MEDUSA_TEST_DIR lets the runner self-test point this runner at fixture trees.
testRoot:$[count e:getenv `MEDUSA_TEST_DIR; e; "tests/q"];

/ Discover every tests/q/**/test_*.q (bar the framework and quarantined drafts).
/ A file that fails to load counts as a failure, so a broken or missing
/ dependency can no longer leave the run green.
testFiles:asc `$system "find ",testRoot," -name 'test_*.q' -not -name test_framework.q";
qLines:@[read0;hsym `$testRoot,"/quarantine.txt";{()}];
qLines:qLines where not (0=count each qLines) or qLines like "#*";
quarantined:`$trim each (qLines?\:"#")#'qLines;
testFiles:testFiles except quarantined;

/ Test functions share the root namespace, so a later file (or a later definition in
/ the same file) silently replaces an earlier test of the same name. Treat any
/ duplicate as a failure instead of letting a test vanish.
testNames:raze {l:read0 hsym x; n:l where {("test_"~5#x) and ":" in x} each l; `$({x?":"} each n)#'n} each testFiles;
dupNames:distinct testNames where 1<(count each group testNames) testNames;
if[count dupNames; -1 "DUPLICATE TEST NAMES (a later definition overwrites the earlier test):"; {-1 "  - ",string x} each dupNames];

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
totalFailed+:(count loadFailures)+count dupNames;
if[count loadFailures; -1 "Files that failed to load:"; {-1 "  - ",string x} each loadFailures];
-1 "Exiting with code: ",string $[totalFailed>0;1;0];
runnerDone:1b;
exit $[totalFailed>0;1;0]

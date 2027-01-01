/ The runner itself must fail loudly. Each fixture tree under tests/q_runner_fixtures
/ is run by a fresh q running run_all_tests.q (MEDUSA_TEST_DIR points it there).
/ If the runner ignores load errors, tolerates exit 0 during load, or tolerates
/ duplicate test names, the matching case below fails.

\l tests/q/test_framework.q

rsRunnerExit:{[dir] "I"$first system "MEDUSA_TEST_DIR=tests/q_runner_fixtures/",dir," q tests/q/run_all_tests.q </dev/null >/dev/null 2>&1; echo $?"};

test_runner_accepts_a_clean_tree:{
  .test.assertEqual["clean fixture tree exits 0";0i;rsRunnerExit "ok"];
 }

test_runner_fails_on_a_file_that_does_not_load:{
  .test.assertEqual["load error exits 1";1i;rsRunnerExit "load_error"];
 }

test_runner_fails_on_exit_zero_during_load:{
  .test.assertEqual["exit 0 at load exits 1";1i;rsRunnerExit "exit_zero"];
 }

test_runner_fails_on_duplicate_test_names:{
  .test.assertEqual["duplicate names exit 1";1i;rsRunnerExit "duplicate"];
 }

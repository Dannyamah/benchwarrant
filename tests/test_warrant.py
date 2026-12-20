"""Behaviour tests for warrant.py. Run with:  python3 -m unittest discover -s tests -v

Every test builds a small throwaway git repository (tests/fixture.py) with a slowdown planted
at a known commit, runs warrant.py as a real subprocess, and checks the verdict, the exit
code and that no worktree was left behind. Most tests use --metric so they do not depend on
how busy the machine is; the wall-clock path has its own test.
"""
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
WARRANT = os.path.join(HERE, "..", "warrant.py")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
import fixture  # noqa: E402
import warrant  # noqa: E402

METRIC = ["--metric", r"score: ([\d.]+)"]
BENCH = ["--", sys.executable, "bench.py"]


def worktrees(repo):
    """The worktrees git knows about: just the main checkout, unless something was left behind."""
    out = subprocess.run(["git", "-C", repo, "worktree", "list"], capture_output=True, text=True).stdout
    return out.strip().splitlines()


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="warrant-test-")
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)

    def repo(self, **kw):
        kw.setdefault("commits", 16)
        kw.setdefault("culprit", 11)
        kw.setdefault("noise", 0.02)
        path = os.path.join(self.dir, "repo")
        fixture.build(path, **kw)
        return path, fixture.revs(path)

    def warrant(self, repo, *args):
        """Run warrant.py from inside repo; return (exit code, parsed JSON or None, stderr)."""
        cut = args.index("--") if "--" in args else len(args)
        argv = [sys.executable, WARRANT, *args[:cut], "--json", "--quiet", *args[cut:]]
        done = subprocess.run(argv, cwd=repo, capture_output=True, text=True, timeout=600)
        out = json.loads(done.stdout) if done.stdout.strip().startswith("{") else None
        trees = worktrees(repo)  # empty outside a repository
        self.assertLessEqual(len(trees), 1, "worktree left behind: %s" % trees)
        return done.returncode, out, done.stderr


class Statistics(unittest.TestCase):
    def test_interval_brackets_the_true_ratio(self):
        data, rng = random.Random(7), random.Random(0)
        a = [10 * data.gauss(1, 0.03) for _ in range(20)]
        b = [12 * data.gauss(1, 0.03) for _ in range(20)]
        ratio, low, high = warrant.ratio_interval(a, b, rng, 0.95)
        self.assertLess(low, 1.2)
        self.assertGreater(high, 1.2)
        self.assertAlmostEqual(ratio, warrant.typical(b) / warrant.typical(a))

    def test_identical_samples_give_a_tight_interval_around_one(self):
        ratio, low, high = warrant.ratio_interval([5.0] * 8, [5.0] * 8, random.Random(0), 0.95)
        self.assertEqual((ratio, low, high), (1.0, 1.0, 1.0))

    def test_one_wild_outlier_does_not_move_the_ratio(self):
        a = [10.0, 10.1, 9.9, 10.0, 10.2, 9.8, 10.0, 10.1]
        b = a[:-1] + [500.0]  # one run stalled by a background job
        ratio, _, _ = warrant.ratio_interval(a, b, random.Random(0), 0.95)
        self.assertLess(abs(ratio - 1), 0.02)

    def test_typical_trims_a_fifth_from_each_end(self):
        self.assertEqual(warrant.typical([1, 2, 3, 4, 100]), 3.0)  # 5 // 5 = 1 trimmed each side
        self.assertEqual(warrant.typical([7.0, 9.0]), 8.0)  # too few to trim

    def test_interval_coverage_matches_its_promise(self):
        data, rng, hits = random.Random(3), random.Random(4), 0
        for _ in range(200):
            a = [20 * data.gauss(1, 0.05) for _ in range(12)]
            b = [25 * data.gauss(1, 0.05) for _ in range(12)]
            _, low, high = warrant.ratio_interval(a, b, rng, 0.95, draws=1000)
            hits += low <= 1.25 <= high
        self.assertGreaterEqual(hits, 180)  # 95% promised; allow for chance and small-sample bootstrap


class Bisect(Case):
    def test_names_the_planted_culprit(self):
        repo, revs = self.repo(slowdown=0.25)
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"], out["culprit"]), (0, "guilty", revs[10]))
        self.assertGreater(out["interval"][0], 0.03)

    def test_no_regression_means_nobody_is_blamed(self):
        repo, revs = self.repo(slowdown=0)
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"]), (0, "clear"))
        self.assertNotIn("culprit", out)

    def test_culprit_right_after_good_and_right_at_bad(self):
        for culprit in (2, 16):
            with self.subTest(culprit=culprit):
                shutil.rmtree(os.path.join(self.dir, "repo"), ignore_errors=True)
                repo, revs = self.repo(slowdown=0.3, culprit=culprit)
                code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
                self.assertEqual((code, out["verdict"], out["culprit"]), (0, "guilty", revs[culprit - 1]))

    def test_commits_that_cannot_run_are_skipped(self):
        repo, revs = self.repo(slowdown=0.25, broken={8, 9, 13})
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"], out["culprit"]), (0, "guilty", revs[10]))

    def test_unrunnable_neighbour_leaves_two_suspects_instead_of_a_guess(self):
        repo, revs = self.repo(slowdown=0.25, broken={10})  # commit 10, just before the culprit
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"]), (2, "inconclusive"))
        self.assertEqual([s.split()[0] for s in out["suspects"]], [revs[9][:7], revs[10][:7]])

    def test_two_regressions_never_blame_an_innocent_commit(self):
        repo, revs = self.repo(slowdown=0.25, culprit=5, extra={12: 1.25})
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        if out["verdict"] == "guilty":
            self.assertIn(out["culprit"], (revs[4], revs[11]))
        else:
            self.assertEqual(out["verdict"], "inconclusive")

    def test_slowdown_that_creeps_in_has_no_single_culprit(self):
        repo, revs = self.repo(slowdown=0.02, culprit=9, extra={10: 1.02, 11: 1.02}, noise=0.002)  # 3 steps of +2%
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"]), (2, "inconclusive"))  # +6% overall, but no commit is +3% alone
        self.assertEqual(len(out["suspects"]), 1)
        self.assertIn(out["suspects"][0].split()[0], {revs[k][:7] for k in (8, 9, 10)})

    def test_higher_is_better_metric(self):
        repo, revs = self.repo(slowdown=0.25)  # rps falls when the cost rises
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], "--metric", r"rps: ([\d.]+)",
                                    "--higher-is-better", *BENCH)
        self.assertEqual((code, out["verdict"], out["culprit"]), (0, "guilty", revs[10]))

    def test_wall_clock_timing(self):
        repo, revs = self.repo(slowdown=1.0, commits=8, culprit=5, base=60.0)
        code, out, _ = self.warrant(repo, "bisect", revs[0], revs[-1], *BENCH, "--sleep")
        self.assertEqual((code, out["verdict"], out["culprit"]), (0, "guilty", revs[4]))


class CompareAndNoise(Case):
    def test_compare_exit_codes_gate_ci(self):
        repo, revs = self.repo(slowdown=0.25)
        code, out, _ = self.warrant(repo, "compare", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"]), (1, "slower"))
        self.assertLess(abs(out["change"] - 0.25), 0.05)  # coverage is measured in evaluate.py, not here
        code, out, _ = self.warrant(repo, "compare", revs[0], revs[5], *METRIC, *BENCH)
        self.assertEqual((code, out["verdict"]), (0, "clear"))

    def test_noise_reports_the_floor(self):
        repo, revs = self.repo(slowdown=0, noise=0.05)
        code, out, _ = self.warrant(repo, "noise", revs[0], *METRIC, *BENCH)
        self.assertEqual(code, 0)
        self.assertGreater(out["noise"], 0.0)
        self.assertLess(out["noise"], 0.15)
        self.assertEqual(out["runs_each"], 30)


class HostileInput(Case):
    def test_unknown_revision(self):
        repo, revs = self.repo(slowdown=0.25)
        code, _, err = self.warrant(repo, "bisect", "no-such-tag", revs[-1], *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("unknown revision 'no-such-tag'", err)

    def test_good_and_bad_swapped(self):
        repo, revs = self.repo(slowdown=0.25)
        code, _, err = self.warrant(repo, "bisect", revs[-1], revs[0], *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("GOOD must be an older commit", err)

    def test_good_equals_bad(self):
        repo, revs = self.repo(slowdown=0.25)
        code, _, err = self.warrant(repo, "bisect", revs[3], revs[3], *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("GOOD must be an older commit", err)

    def test_not_a_git_repository(self):
        code, _, err = self.warrant(self.dir, "noise", "HEAD", *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("warrant:", err)

    def test_benchmark_broken_at_good(self):
        repo, revs = self.repo(slowdown=0.25, broken={1})
        code, _, err = self.warrant(repo, "bisect", revs[0], revs[-1], *METRIC, *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("build is broken here", err)

    def test_benchmark_command_does_not_exist(self):
        repo, revs = self.repo(slowdown=0.25)
        code, _, err = self.warrant(repo, "compare", revs[0], revs[-1], "--", "no-such-program-xyz")
        self.assertEqual(code, 3)
        self.assertIn("benchmark fails", err)

    def test_metric_that_never_matches(self):
        repo, revs = self.repo(slowdown=0.25)
        code, _, err = self.warrant(repo, "compare", revs[0], revs[-1], "--metric", r"latency=(\d+)", *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("found no number", err)

    def test_metric_that_is_zero_negative_infinite_or_nan(self):
        repo, revs = self.repo(slowdown=0.25)
        for printed in ("-3.0", "0.0", "inf", "nan", "1e999"):
            with self.subTest(printed=printed):
                code, _, err = self.warrant(repo, "compare", revs[0], revs[-1], "--metric", r"value=(\S+)", "--",
                                            sys.executable, "-c", f"print('value={printed}')")
                self.assertEqual(code, 3)
                self.assertIn("must be a positive, finite number", err)

    @unittest.skipIf(os.name == "nt", "Windows has no SIGINT or SIGTERM to send to a child process")
    def test_ctrl_c_and_kill_clean_up_every_worktree(self):
        repo, revs = self.repo(slowdown=0.25)
        for sig, code, said in ((signal.SIGINT, 130, "interrupted"), (signal.SIGTERM, 143, "")):
            with self.subTest(signal=sig.name):
                # a shell's background jobs inherit "ignore SIGINT"; give the child the normal handler
                proc = subprocess.Popen([sys.executable, WARRANT, "bisect", revs[0], revs[-1], "--", sys.executable,
                                         "-c", "import time; time.sleep(0.2)"], cwd=repo, stderr=subprocess.PIPE,
                                        text=True, preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL))
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and len(worktrees(repo)) < 3:  # mid-investigation
                    time.sleep(0.05)
                self.assertEqual(len(worktrees(repo)), 3, "never got going")
                proc.send_signal(sig)
                _, err = proc.communicate(timeout=60)
                self.assertEqual(proc.returncode, code)
                self.assertIn(said, err)
                self.assertEqual(len(worktrees(repo)), 1)

    @unittest.skipIf(os.name == "nt", "Windows has no SIGTERM to send to a child process")
    def test_killed_at_any_moment_leaves_no_worktree(self):
        repo, revs = self.repo(slowdown=0.25)  # before the fix, about 1 kill in 10 left a worktree behind
        timing = random.Random(1)
        for k in range(25):
            proc = subprocess.Popen([sys.executable, WARRANT, "bisect", revs[0], revs[-1], "--", sys.executable,
                                     "-c", "pass"], cwd=repo, stderr=subprocess.DEVNULL)
            time.sleep(timing.uniform(0.05, 0.6))  # setting up, adding worktrees, timing, or cleaning up
            proc.terminate()
            proc.wait(timeout=60)
            self.assertEqual(worktrees(repo)[1:], [], f"kill {k} left a worktree")

    def test_binary_garbage_output_does_not_crash(self):
        repo, revs = self.repo(slowdown=0.25)
        noise = "import sys; sys.stdout.buffer.write(bytes(range(256)) * 50)"
        code, _, err = self.warrant(repo, "compare", revs[0], revs[-1], *METRIC, "--", sys.executable, "-c", noise)
        self.assertEqual(code, 3)
        self.assertIn("found no number", err)

    def test_hanging_benchmark_times_out(self):
        repo, revs = self.repo(slowdown=0.25)
        code, _, err = self.warrant(repo, "noise", revs[0], "--timeout", "0.5", "--",
                                    sys.executable, "-c", "import time; time.sleep(30)")
        self.assertEqual(code, 3)
        self.assertIn("timed out", err)

    def test_build_step_runs_first_and_its_failure_is_reported(self):
        repo, revs = self.repo(slowdown=0.25)
        code, out, _ = self.warrant(repo, "compare", revs[0], revs[-1], "--build", "echo built > built.txt",
                                    *METRIC, "--", sys.executable, "-c", "open('built.txt'); print('score: 1.0')")
        self.assertEqual((code, out["verdict"]), (0, "clear"))
        code, _, err = self.warrant(repo, "compare", revs[0], revs[-1], "--build", "exit 7", *BENCH)
        self.assertEqual(code, 3)
        self.assertIn("exit status 7", err)

    def test_runs_from_a_subfolder_of_the_repository(self):
        repo, revs = self.repo(slowdown=0.25)  # the fixture tracks a docs/ folder in every commit
        code, out, _ = self.warrant(os.path.join(repo, "docs"), "compare", revs[0], revs[-1], *METRIC, "--",
                                    sys.executable, os.path.join("..", "bench.py"))
        self.assertEqual((code, out["verdict"]), (1, "slower"))

    def test_dirty_checkout_is_left_untouched(self):
        repo, revs = self.repo(slowdown=0.25)
        with open(os.path.join(repo, "bench.py"), "a") as fh:
            fh.write("# local edit\n")
        self.warrant(repo, "compare", revs[0], revs[-1], *METRIC, *BENCH)
        with open(os.path.join(repo, "bench.py")) as fh:
            self.assertTrue(fh.read().endswith("# local edit\n"))

    def test_bad_options_are_refused(self):
        for args in (["bisect", "HEAD"], ["noise", "HEAD"], ["noise", "HEAD", "--min-runs", "2", "--", "x"],
                     ["noise", "HEAD", "--confidence", "1.5", "--", "x"], ["noise", "HEAD", "--metric", "(", "--", "x"],
                     ["noise", "HEAD", "--higher-is-better", "--", "x"], ["explode", "HEAD", "--", "x"]):
            with self.subTest(args=args):
                done = subprocess.run([sys.executable, WARRANT, *args], capture_output=True, text=True)
                self.assertEqual(done.returncode, 2)
                self.assertIn("usage:", done.stderr)


if __name__ == "__main__":
    unittest.main()

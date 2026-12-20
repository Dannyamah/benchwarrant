# Decisions

Why Bench Warrant works the way it does. The entries are in the order the problems came up
during the build, and each one says what we saw that changed our minds.

## 1. Throwaway worktrees, never the user's checkout

`git bisect` checks commits out *in your working tree*: your uncommitted edits get in the way,
and an interrupted run leaves you on a detached HEAD. Bench Warrant checks each commit out into
its own `git worktree` under a temp folder and removes them all on exit, including after errors
and Ctrl-C. A test edits `bench.py` in the checkout, runs an investigation, and checks the edit
is still there. Every test also checks that `git worktree list` is back to one entry.

## 2. Measure side by side, in rotating order

Measuring all of A and then all of B lets drift (thermal throttling, a backup kicking in, caches
warming up) look like a regression. Every duel measures its commits in rounds, and the order
rotates each round (`a b`, `b a`, ...; with three commits `a b c`, `b c a`, `c a b`), so drift
lands on every side equally.

## 3. Stop early, but only at checkpoints, and pay for every look

Stopping the moment an interval looks decisive is "optional stopping": peek after every run and a
95% interval will eventually exclude the truth far more than 5% of the time. Our first version
did this, starting from 5 runs, and in the very first demo two of eight intervals missed the true
value. A duel now only looks at checkpoints (8, 12, 18, 27 and 30 runs by default, growing by
half). Each look uses a wider interval, a Bonferroni correction across all looks and all
comparisons in the duel, so the promised confidence holds overall. The evaluation measures the
result instead of assuming it (see `evidence/RESULTS.md`).

## 4. Race three commits per step, not one commit against a threshold

The first bisect compared the middle commit with GOOD and called it "slow" if it was more than
halfway to BAD's slowdown. But the halfway line came from a noisy estimate: in one demo it
estimated the regression at +33% when the truth was +25%, a commit that truly was +25% measured
+21.6% (+15.1 to +26.0), straddled the wrong line, and the search stalled after four steps.

Now each step races GOOD, the middle commit and BAD together and moves only after proving one
of two things: the middle is slower than GOOD (so a slowdown happened at or before it), or BAD
is slower than the middle (so one happened after it). Either way, the half that is kept is proven
to contain a slowdown. The same demo then named the right commit.

## 5. A 20% trimmed mean, not the median

We started with medians so that one stalled run could not swing a ruling. But a median throws
away much of the data. In a smoke run (4 trials per cell) it gave up on every +10% regression
with ±5% noise. The 20% trimmed mean is just as deaf to a stalled run (a test checks this: one
run 50x too slow moves the result by under 2%), and it found all four.

## 6. Confirm the suspect against its own parent before naming it

Bisection ends with one suspect, but in a range with two separate regressions, or a slow drift,
that suspect might not carry a slowdown of its own. Before saying GUILTY, Bench Warrant races the
suspect against its parent. If that does not show a slowdown beyond `--min-effect`, the verdict is
INCONCLUSIVE with the list of suspects.

## 7. Saying "I don't know" is a verdict

Plain `git bisect` always names a commit, even when nothing changed. Bench Warrant has three
answers (GUILTY, CLEAR, INCONCLUSIVE), and INCONCLUSIVE says what it does know: the suspects
left, or the biggest slowdown that could not be ruled out. Commits whose benchmark cannot run
are skipped, like `git bisect skip`. If the only commits left cannot run, both neighbours stay
suspects instead of one being guessed.

## 8. First-parent history only

Merges make "the commit that did it" ambiguous: a regression can live on a side branch.
Bench Warrant walks GOOD..BAD along the first-parent line (the merge commits of your main
branch), so on a merge-heavy history it names the merge that brought the slowdown in. That is
usually what you need to revert first. Then you can run it again inside the branch.

## 9. A kill at the wrong moment must not leave a worktree behind

One CI job on Linux failed the Ctrl-C/kill test: one worktree was left behind. A stress test that
sent SIGTERM at random moments found 6 leftover worktrees in 60 kills, from three separate causes:

- the path was recorded only after `git worktree add` returned, so a kill in between was missed;
- a kill during the add stopped git halfway, leaving a locked, half-made tree that
  `git worktree remove` and `prune` cannot find or clear;
- a kill that arrived while cleanup was already running cut the cleanup short.

The fix: record the path first, hold Ctrl-C and SIGTERM for the moment git takes to add a
worktree (`pthread_sigmask`; they take effect once it is done), and ignore further signals
during cleanup, since the program is exiting anyway. After the fix: 0 leftovers in 400 random kills.
Windows has no signal mask, so the middle fix is skipped there. The first version of this fix
used `signal.SIG_BLOCK` unguarded and crashed on Windows; the CI matrix caught it.
A test now kills an investigation at 25 random moments and checks that nothing is left behind.

## 10. The "nothing planted" demo uses a 5% bar, and says so

`make demo-clear` times commits that are all the same speed, with 3% noise. With the default 3%
bar, 1 run in 13 said INCONCLUSIVE ("a +3.3% slowdown cannot be ruled out"). That answer is
honest, but it is not what the demo is meant to show. The demo now passes `--min-effect 5
--max-runs 60` on its visible command line, and said CLEAR in 20 runs out of 20.

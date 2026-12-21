# Bench Warrant

[![ci](https://github.com/Dannyamah/benchwarrant/actions/workflows/ci.yml/badge.svg)](https://github.com/Dannyamah/benchwarrant/actions/workflows/ci.yml)

**Finds the commit that made your code slower, and won't accuse anyone without evidence.**
256 lines of standard-library Python, one file. Code Olympics Winter 2026, **Sprint** discipline.

<a href="https://youtu.be/enGAPHuaVOs"><img src="https://img.youtube.com/vi/enGAPHuaVOs/maxresdefault.jpg" alt="Watch the 2-minute demo" width="560"></a>

**[Watch the 2-minute demo](https://youtu.be/enGAPHuaVOs)**: real runs of everything below, narrated.

`make demo`: a 64-commit history where commit #41 made the benchmark 25% slower, timed for real:

```
$ make demo
built demo-repo: 64 commits, +25% planted at commit 41, noise 3%
python3 warrant.py bisect HEAD~63 HEAD --repo demo-repo -- python3 bench.py --sleep; echo "exit code $?"
suspects: 63 commits after b9912da api: add pagination to /orders (#1)
good -> bad: +16.4% (+12.5% to +30.6%, 8 runs each)
step 1 of ~6: 0ebd9d9 perf: tune connection pool (#32)
    good -> it -0.6% (-5.2% to +3.6%, 8 runs each), it -> bad +15.7% (+12.6% to +20.0%, 8 runs each) = fast
step 2 of ~6: d8a8d4c docs: clarify retry semantics (#48)
    good -> it +12.8% (+7.6% to +18.8%, 8 runs each), it -> bad +0.6% (-3.3% to +3.3%, 8 runs each) = slow
step 3 of ~6: 72e9e0e fix: off-by-one in invoice totals (#40)
    good -> it -0.1% (-5.6% to +4.8%, 8 runs each), it -> bad +13.8% (+5.4% to +19.1%, 8 runs each) = fast
step 4 of ~6: 2256486 perf: tune connection pool (#44)
    good -> it +11.4% (+7.4% to +17.0%, 8 runs each), it -> bad +1.3% (-3.3% to +5.3%, 8 runs each) = slow
step 5 of ~6: 009852c feat: export orders as CSV (#42)
    good -> it +13.4% (+8.3% to +19.0%, 8 runs each), it -> bad +0.1% (-2.7% to +3.7%, 8 runs each) = slow
step 6 of ~6: 88d6b6e cache: switch serializer to json for portability (#41)
    good -> it +11.0% (+5.8% to +17.2%, 8 runs each), it -> bad +0.8% (-3.6% to +6.3%, 8 runs each) = slow
parent -> suspect: +17.3% (+11.8% to +21.7%, 8 runs each)
GUILTY  88d6b6e cache: switch serializer to json for portability (#41)
  +17.3% (+11.8% to +21.7%, 8 runs each) against its parent
evidence: 176 benchmark runs in 19.5s
exit code 0
```

Every step shows its evidence: "it" is the middle commit, raced against GOOD and BAD. The 25%
shows up as about 11 to 17% because the wall time includes Python starting up.

In 300 seeded trials against the usual `git bisect run` recipe ([how we measured](#evidence)):

| | Bench Warrant | naive `git bisect run` |
|---|---|---|
| **Innocent commits accused** | **0 / 300** | 164 / 300 |
| Right commit named (240 planted slowdowns) | **163 / 240** | 136 / 240 |
| Blamed somebody when nothing changed | **0 / 60** | 60 / 60 |
| 95% interval contains the true slowdown | 160 / 163 (98%) | no interval |

When the evidence is not there, it says INCONCLUSIVE and tells you why, instead of sending you
to read an innocent diff. On a real project's history it found the commit behind a documented
Pygments slowdown, out of 168, and an independent check agrees ([details](evidence/REAL_WORLD.md)).

## Why

"The API got 20% slower since the last release, and there are 140 commits in between. Which one
did it?" The usual answer is `git bisect run` with a script that times the benchmark once and
compares it with a threshold. But `git bisect` was built for tests that pass or fail. A timing
is a noisy number: one slow run on a busy laptop marks an innocent commit as guilty, the search
heads the wrong way, and `git bisect` still names a commit with full confidence. People then
spend an afternoon reading a diff that did nothing wrong.

Big projects solve this with infrastructure: Chromium runs a bisect service (Pinpoint) that
repeats measurements on dedicated machines. Bench Warrant brings the same discipline to any
repository, as a single file you can run on your laptop.

## Quick start

Needs Python 3.9+ and git. Nothing to install.

```sh
git clone https://github.com/Dannyamah/benchwarrant && cd benchwarrant
make demo        # 64 commits, one of them 25% slower: watch it get named (about 20 s)
make demo-clear  # the same history with nothing planted: nobody gets blamed
make test        # 32 behaviour tests, about a minute and a half
```

No `make` (Windows)? `python tests/fixture.py demo-repo --noise 3 --base 50` builds the demo repository. Then run
`python warrant.py bisect HEAD~63 HEAD --repo demo-repo -- python bench.py --sleep`.

On your own project:

```sh
# Which commit between v2.3.0 and main made the test suite slower?
python3 warrant.py bisect v2.3.0 main -- python3 -m pytest -q tests/test_api.py

# Compiled project: build each commit first, then time the binary
python3 warrant.py bisect v1.8 HEAD --build "make -j8" -- ./bin/server --selftest

# The benchmark prints its own number? Compare that instead of wall time.
python3 warrant.py bisect v1.8 HEAD --metric "p95_ms=([\d.]+)" -- ./bench.sh
python3 warrant.py bisect v1.8 HEAD --metric "([\d.]+) req/s" --higher-is-better -- ./load.sh

# A CI gate: exit 1 if this branch is more than 5% slower than main
python3 warrant.py compare main HEAD --min-effect 5 -- python3 bench.py

# How noisy is this benchmark on this machine? Tells you what --min-effect makes sense.
python3 warrant.py noise HEAD -- python3 bench.py
```

The benchmark command runs from the same subfolder you start in, inside a throwaway checkout of
each commit. **Your own working tree is never touched**, uncommitted edits included.

## How it works

1. **Every commit gets its own throwaway checkout** (`git worktree`), built once with
   `--build`, warmed up with one untimed run, and removed when the investigation ends, even after
   an error or Ctrl-C.
2. **Commits are measured side by side.** Runs alternate between commits, and the order rotates
   each round, so thermal drift and warming caches hit every side equally.
3. **Every ruling is a confidence interval.** A bootstrap over the 20% trimmed mean (it ignores
   the odd stalled run) gives the slowdown with a 95% interval. Measuring stops early only at
   fixed checkpoints, and each look pays for itself with a wider interval, so the 95% stays honest
   (see [DECISIONS.md](DECISIONS.md#3-stop-early-but-only-at-checkpoints-and-pay-for-every-look)).
4. **First, prove there is a slowdown.** GOOD against BAD. If it is not beyond `--min-effect`
   (3% by default), the answer is CLEAR or INCONCLUSIVE, and nobody gets bisected.
5. **Each bisection step races three commits:** GOOD, the middle one and BAD. It moves only
   after proving a slowdown in the half it keeps. A step that cannot prove one stops the search
   instead of guessing.
6. **The last suspect is confirmed against its own parent** before it is named. If two commits
   each added a bit, or the slowdown crept in, you get INCONCLUSIVE and a short list of suspects.
7. **Commits that cannot run are skipped**, like `git bisect skip`. If they leave a gap, the
   suspects around the gap are reported instead of one being guessed.

| Verdict | Means | Exit code |
|---|---|---|
| `GUILTY` | this commit is slower than its parent by more than `--min-effect`, with the interval | 0 |
| `CLEAR` | no slowdown beyond `--min-effect` (bisect, compare) | 0 |
| `SLOWER` | compare only: B is slower than A beyond `--min-effect`; fail your CI on it | 1 |
| `INCONCLUSIVE` | the evidence cannot settle it: the remaining suspects, or the slowdown that cannot be ruled out | 2 |
| error | unknown revision, benchmark failing at GOOD or BAD, not a git repository... | 3 |

`--json` prints the same verdict for scripts: `verdict`, `summary`, `culprit` and `subject`, `suspects`,
`change`, `interval`, `runs_each`, `noise` (for `noise`), `runs` and `seconds`.

## Main decisions

Each one is in [DECISIONS.md](DECISIONS.md) with what we saw that forced it.

1. **[Throwaway worktrees](DECISIONS.md#1-throwaway-worktrees-never-the-users-checkout)**, so your checkout and uncommitted edits are never touched.
2. **[Side by side, in rotating order](DECISIONS.md#2-measure-side-by-side-in-rotating-order)**, so thermal drift and warm caches hit every commit equally.
3. **[Early stopping only at checkpoints, paid for with wider intervals](DECISIONS.md#3-stop-early-but-only-at-checkpoints-and-pay-for-every-look)**: peeking after every run made 2 of 8 intervals miss in the first demo.
4. **[Each step races three commits](DECISIONS.md#4-race-three-commits-per-step-not-one-commit-against-a-threshold)** instead of comparing one with a halfway threshold, which stalled on a noisy estimate.
5. **[A 20% trimmed mean, not the median](DECISIONS.md#5-a-20-trimmed-mean-not-the-median)**: just as deaf to a stalled run, and it found every +10% regression the median gave up on.
6. **[The suspect is confirmed against its own parent](DECISIONS.md#6-confirm-the-suspect-against-its-own-parent-before-naming-it)** before anyone is called GUILTY.
7. **[INCONCLUSIVE is a verdict](DECISIONS.md#7-saying-i-dont-know-is-a-verdict)**, with the suspects or the slowdown that cannot be ruled out.
8. **[First-parent history](DECISIONS.md#8-first-parent-history-only)**, so a merge-heavy history names the merge to revert first.
9. **[A kill at any moment leaves nothing behind](DECISIONS.md#9-a-kill-at-the-wrong-moment-must-not-leave-a-worktree-behind)**: a stress test found 6 leftovers in 60 kills; after the fix, 0 in 400.
10. **[The "nothing planted" demo uses a visible 5% bar](DECISIONS.md#10-the-nothing-planted-demo-uses-a-5-bar-and-says-so)**, because 3% noise against a 3% bar is honestly INCONCLUSIVE now and then.

## Evidence

### A real regression in a real project

In 2020 a markdown file took 21 seconds to highlight with Pygments
([pygments#1617](https://github.com/pygments/pygments/issues/1617)). The issue was fixed, but
nobody recorded which commit caused it. Given only the releases `2.6.1` and `2.7.3`,
**Bench Warrant names `a486735f` "Improve Markdown lexer (#1495)" out of 168 commits**: 8 steps,
224 real timed runs, 99 seconds. That is exactly the commit that `git log -S` shows added the
slow regex. The full transcript, the oracle and what this does and does not prove are in
[evidence/REAL_WORLD.md](evidence/REAL_WORLD.md). Reproduce it with `python3 tests/real_world.py`.

### 300 planted regressions against naive bisect

`tests/evaluate.py` builds 300 fresh 64-commit repositories. In each one a slowdown of 0%, 5%, 10%,
25% or 50% sits at a random commit, under benchmark noise of ±2%, ±5% or ±10% per run, with 20
trials per cell. It asks two detectives to find it:

- **Bench Warrant**: `warrant.py bisect`, default settings.
- **Naive**: the usual recipe. Time GOOD and BAD once each, put the threshold halfway between
  them, and let `git bisect run` judge each commit by a single run.

"Right" means naming the planted commit, or blaming nobody when nothing was planted. "Wrong"
means naming any other commit. "Abstained" means INCONCLUSIVE.

| planted slowdown | noise | Bench Warrant: right / wrong / abstained | naive bisect: right / wrong | runs (warrant / naive) |
|---|---|---|---|---|
| none (0%) | ±2% | 20 / **0** / 0 | 0 / **20** | 22 / 8 |
| none (0%) | ±5% | 12 / **0** / 8 | 0 / **20** | 46 / 8 |
| none (0%) | ±10% | 3 / **0** / 17 | 0 / **20** | 61 / 8 |
| +5% | ±2% | 4 / **0** / 16 | 9 / **11** | 207 / 8 |
| +5% | ±5% | 0 / **0** / 20 | 1 / **19** | 66 / 8 |
| +5% | ±10% | 0 / **0** / 20 | 1 / **19** | 60 / 8 |
| +10% | ±2% | 20 / **0** / 0 | 19 / **1** | 175 / 8 |
| +10% | ±5% | 19 / **0** / 1 | 5 / **15** | 280 / 8 |
| +10% | ±10% | 0 / **0** / 20 | 1 / **19** | 107 / 8 |
| +25% | ±2% | 20 / **0** / 0 | 20 / **0** | 176 / 8 |
| +25% | ±5% | 20 / **0** / 0 | 17 / **3** | 176 / 8 |
| +25% | ±10% | 20 / **0** / 0 | 8 / **12** | 196 / 8 |
| +50% | ±2% | 20 / **0** / 0 | 20 / **0** | 176 / 8 |
| +50% | ±5% | 20 / **0** / 0 | 20 / **0** | 176 / 8 |
| +50% | ±10% | 20 / **0** / 0 | 15 / **5** | 175 / 8 |

What the table says, including what does not flatter us:

- **Bench Warrant never accused an innocent commit.** Naive bisect did 164 times out of 300.
  When nothing changed at all, naive bisect still named a culprit in all 60 trials.
- **It names the right commit more often than naive bisect** (163 against 136), even though
  naive bisect always names somebody.
- **Its price is runs and caution.** A median of 176 benchmark runs against naive's 8.
  +5% slowdowns under ±5% or ±10% noise, and +10% under ±10% noise, end INCONCLUSIVE within the
  default budget of 30 runs per side. Naive bisect "solves" those cells too, by naming the
  wrong commit 19 times out of 20.
- **The intervals keep their promise:** of the 163 culprits named, the reported 95% interval
  contained the true slowdown 160 times (98%).

Reproduce it: `make evaluate` (or `python3 tests/evaluate.py --trials 20`). It is seeded, and it
uses `--metric` with planted noise so the results do not depend on the judge's machine.
[`tests/evaluate.py`](tests/evaluate.py) shows exactly what the naive baseline does: time GOOD and
BAD once, threshold halfway, `git bisect run`. Raw results: [`evidence/results.json`](evidence/results.json).

**Tests.** `make test` runs 32 behaviour tests against the real CLI in real git repositories
built by [`tests/fixture.py`](tests/fixture.py). Each one also checks that no worktree was left
behind. They cover:

- **Finding the culprit:** the planted culprit is named; right after GOOD and right at BAD;
  higher-is-better metrics; real wall-clock timing.
- **Not blaming the innocent:** no regression means nobody is blamed; two regressions never
  blame an innocent commit; a slowdown that creeps in over three commits names nobody.
- **Commits that cannot run:** they are skipped, and a gap leaves two suspects instead of a guess.
- **Statistics:** the interval brackets the truth, an outlier is ignored, and coverage keeps its promise.
- **Hostile input:**
  - an unknown revision, GOOD and BAD swapped or equal, not a repository
  - a benchmark that crashes at GOOD, that does not exist, or that hangs (timeout)
  - a `--metric` that never matches, or finds zero, a negative number, `inf` or `nan`
  - 12 KB of binary garbage on stdout
  - a failing `--build`, running from a subfolder, a dirty checkout, and seven kinds of bad option
  - Ctrl-C or a SIGTERM (a cancelled CI job) in the middle of an investigation, and 25 kills at random
    moments: every worktree is still removed ([why that needed care](DECISIONS.md#9-a-kill-at-the-wrong-moment-must-not-leave-a-worktree-behind))

CI runs them on Linux, macOS and Windows with Python 3.10 and the latest 3.x. Python 3.9 is
tested locally (3.9.6 on macOS); hosted runners no longer offer it. CI also runs the judges'
line counter.

## The one rule

Sprint: at most 300 lines, standard library only. The judges' own counter:

```
$ python3 sprint_count.py .
   256  warrant.py
   256  TOTAL of 300: inside the limit
        4 test file(s) not counted
```

The only imports are `argparse json os random re shutil signal statistics subprocess sys tempfile time`.
There is no requirements file, nothing copied from libraries, and no packed lines. Tests, the
fixture and the evaluation harness live in `tests/`, which the rules leave free.

## Limits

What Bench Warrant does not do, or does only roughly:

- **It needs a benchmark that runs from the commit's own files.** If your benchmark script is
  newer than GOOD, pass it by absolute path from outside the repository.
- **First-parent history only.** On a merge-heavy history it names the merge that brought the
  slowdown in; run it again inside that branch to go further ([why](DECISIONS.md#8-first-parent-history-only)).
- **One slowdown at a time.** With two separate regressions it names one of them, or says
  INCONCLUSIVE. It never names an innocent commit in our tests. After fixing the first, run it again.
- **Slowdowns that creep in** a little per commit have no single culprit. You will get
  INCONCLUSIVE with the suspects, which is the truth (a test plants three +2% steps to check this).
- **Small slowdowns on noisy machines cost many runs, or end INCONCLUSIVE.** In the evaluation,
  +5% under ±5% noise is beyond the default budget of 30 runs per side. Raise `--max-runs`,
  quiet the machine, or check `noise` first.
- **Wall time includes process start-up.** A 25% slowdown in a 20 ms benchmark shows up as about
  9% once Python's start-up is included. For tiny benchmarks, have them print their own number and
  use `--metric`.
- **The intervals are bootstrap intervals.** With the 8-run minimum they are approximate. The
  evaluation measures their coverage instead of assuming it, and a test checks it.
- **A timeout kills the benchmark, but not processes it started in the background.**
- **Cost.** Each step runs three commits, so a 64-commit bisect takes roughly 150 to 300
  benchmark runs. Thoroughness costs time; a wrong answer would cost more.

## For the judges

| Criterion | Where to look |
|---|---|
| See it run | [The 2-minute demo video](https://youtu.be/enGAPHuaVOs): every terminal run in it is a real recording |
| Functionality | `make demo`, `make demo-clear`, `make test`; the hostile-input tests in `tests/test_warrant.py`; a real Pygments regression found ([evidence/REAL_WORLD.md](evidence/REAL_WORLD.md)) |
| Discipline mastery (Sprint) | The counter output above; one file, standard library only, no packed lines; every line does work |
| Code quality | [`warrant.py`](warrant.py) top to bottom: 21 small functions, and comments that say why |
| Innovation | Statistically honest bisection: three-way races, paid-for early stopping, and INCONCLUSIVE as a verdict. [DECISIONS.md](DECISIONS.md) explains each choice |

## How AI was used

Built with Claude Code (Anthropic) as pair programmer. The research, lane choice and idea
selection were done with Claude; Claude wrote the code, tests and docs under my direction.
Every design decision is recorded in [DECISIONS.md](DECISIONS.md), and I reviewed each one.

## License

MIT, see [LICENSE](LICENSE).

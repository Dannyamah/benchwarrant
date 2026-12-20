#!/usr/bin/env python3
"""Bench Warrant: find the commit that made your code slower. No warrant without evidence.

  warrant.py bisect GOOD BAD -- CMD   name the commit between GOOD and BAD that slowed CMD down
  warrant.py compare A B -- CMD       is CMD slower at B than at A, and by how much?
  warrant.py noise REV -- CMD         how much does CMD's timing wobble on this machine?

CMD runs inside a throwaway checkout of each commit (a git worktree), so your own checkout
is never touched. Two commits are always measured side by side, in alternating order, and
each ruling waits until a bootstrap confidence interval settles it or the run budget is
spent. When the evidence cannot single out one commit, Bench Warrant says so instead of
guessing.

Exit codes: 0 guilty or clear, 1 slower (compare), 2 inconclusive, 3 error.
"""
import argparse
import json
import os
import random
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

EXIT_CODES = {"guilty": 0, "clear": 0, "slower": 1, "inconclusive": 2}  # every error exits 3


class WarrantError(Exception):
    """A problem the user can fix: an unknown revision, a failing benchmark, no git repository."""


def git(repo, *args):
    """Run git inside repo and return its output; a failure becomes a readable WarrantError."""
    done = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True)
    if done.returncode:
        raise WarrantError(f"git {' '.join(args)} failed: {done.stderr.strip() or 'no output'}")
    return done.stdout.strip()


def hold_signals(hold):
    """Hold Ctrl-C and kill back (True) or let them through (False); held ones arrive on release.
    Windows has no signal mask, so there this does nothing."""
    if hasattr(signal, "pthread_sigmask"):
        signal.pthread_sigmask(signal.SIG_BLOCK if hold else signal.SIG_UNBLOCK, {signal.SIGINT, signal.SIGTERM})


def typical(samples):
    """20% trimmed mean: ignores the odd run stalled by a background job, like a median does,
    but wastes far less of the data, so rulings need fewer runs."""
    cut = len(samples) // 5
    return statistics.mean(sorted(samples)[cut:len(samples) - cut])


def ratio_interval(base, other, rng, level, draws=4000):
    """How many times larger other's typical run is than base's, with a bootstrap confidence interval."""
    boot = sorted(typical(rng.choices(other, k=len(other))) / typical(rng.choices(base, k=len(base)))
                  for _ in range(draws))
    cut = int(draws * (1 - level) / 2)
    return typical(other) / typical(base), boot[cut], boot[-cut - 1]


class Bench:
    """Runs one benchmark command against many commits, each in its own throwaway worktree."""

    def __init__(self, repo, cmd, opts):
        self.repo, self.cmd, self.opts = repo, cmd, opts
        self.prefix = git(opts.repo, "rev-parse", "--show-prefix")  # run CMD from the same subfolder
        self.tmp = tempfile.mkdtemp(prefix="benchwarrant-")
        self.trees, self.ready, self.runs, self.last_error = [], {}, 0, ""
        self.rng = random.Random(opts.seed)
        # Peeking after every run and stopping at the first good-looking interval inflates false
        # alarms. So a duel looks only at a few checkpoints (growing by half each time), and each
        # look uses a wider interval so that all the looks together keep the promised confidence.
        n, self.looks = opts.min_runs, {opts.max_runs}
        while n < opts.max_runs:
            self.looks.add(n)
            n = max(n + 1, int(n * 1.5))

    def checkout(self, sha):
        """Folder to run the benchmark in for sha (built and warmed up), or None if it cannot run."""
        if sha not in self.ready:
            path = os.path.join(self.tmp, sha[:12])
            self.trees.append(path)
            hold_signals(True)  # git stopped halfway leaves a locked, half-made tree that no cleanup can find
            try:
                git(self.repo, "worktree", "add", "--detach", path, sha)
            finally:
                hold_signals(False)
            work = os.path.join(path, self.prefix)
            ok = os.path.isdir(work) and (not self.opts.build or self.run(self.opts.build, work) is not None)
            ok = ok and all(self.run(self.cmd, work) is not None for _ in range(self.opts.warmup))
            self.ready[sha] = work if ok else None
        return self.ready[sha]

    def run(self, cmd, cwd):
        """Run cmd once in cwd: (seconds, stdout), or None if it failed, timed out or never started."""
        start = time.perf_counter()
        try:
            done = subprocess.run(cmd, cwd=cwd, shell=isinstance(cmd, str), capture_output=True,
                                  encoding="utf-8", errors="replace", timeout=self.opts.timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.last_error = str(exc)
            return None
        if done.returncode:
            lines = (done.stderr or done.stdout).strip().splitlines() or ["(no output)"]
            self.last_error = f"exit status {done.returncode}: {lines[-1]}"
            return None
        return time.perf_counter() - start, done.stdout

    def measure(self, sha):
        """One sample for sha: wall time in seconds, or the number --metric finds in the output."""
        work = self.checkout(sha)
        result = work and self.run(self.cmd, work)
        if not result:
            return None
        self.runs += 1
        if not self.opts.metric:
            return result[0]
        found = re.search(self.opts.metric, result[1])
        try:
            value = float(found.group(1 if found.re.groups else 0))
        except (AttributeError, ValueError):  # no match, or the match is not a number
            self.last_error = f"--metric {self.opts.metric!r} found no number in the output"
            return None
        if not 0 < value < float("inf"):  # ratios only make sense for positive, finite numbers (and not nan)
            self.last_error = f"--metric found {value}; it must be a positive, finite number"
            return None
        return 1 / value if self.opts.higher_is_better else value

    def duel(self, shas, decide):
        """Measure shas in rotation until decide(ratios) rules, or the run budget is spent.

        ratios[i] compares shas[i + 1] with shas[i]. The running order rotates every round
        (a b c, then b c a, then c a b) so warm caches and thermal drift land on every
        commit equally instead of favouring whichever happens to run later.
        """
        samples = [[] for _ in shas]
        level = 1 - (1 - self.opts.confidence) / (len(self.looks) * (len(shas) - 1))
        for n in range(1, self.opts.max_runs + 1):
            for i in [(n + k) % len(shas) for k in range(len(shas))]:
                value = self.measure(shas[i])
                if value is None:
                    return {"ruling": "broken", "commit": shas[i]}
                samples[i].append(value)
            if n in self.looks:
                ratios = [dict(zip(("ratio", "low", "high"), ratio_interval(a, b, self.rng, level)), runs=n)
                          for a, b in zip(samples, samples[1:])]
                ruling = decide(ratios) or (n == self.opts.max_runs and "unsure")
                if ruling:
                    return {"ruling": ruling, "ratios": ratios, **ratios[0]}

    def must(self, result):
        """Pass a duel result through, or stop: the endpoints of an investigation have to run."""
        if result["ruling"] == "broken":
            raise WarrantError(f"the benchmark fails at {self.name(result['commit'])}: {self.last_error}")
        return result

    def name(self, sha):
        """'1a2b3c4 subject line' for a commit, the way people recognise it."""
        return git(self.repo, "log", "-1", "--format=%h %s", sha)

    def close(self):
        """Remove every worktree this run created; the user's repository is left as it was."""
        for sig in (signal.SIGINT, signal.SIGTERM):  # we are leaving anyway: a second signal must not cut this short
            signal.signal(sig, signal.SIG_IGN)
        for path in self.trees:
            subprocess.run(["git", "-C", self.repo, "worktree", "remove", "--force", path], capture_output=True)
        shutil.rmtree(self.tmp, ignore_errors=True)
        subprocess.run(["git", "-C", self.repo, "worktree", "prune"], capture_output=True)


def pct(ratio):
    """1.234 -> '+23.4%'."""
    return f"{(ratio - 1) * 100:+.1f}%"


def describe(r):
    """'+23.4% (+20.1% to +26.9%, 12 runs each)' for one duel."""
    return f"{pct(r['ratio'])} ({pct(r['low'])} to {pct(r['high'])}, {r['runs']} runs each)"


def evidence(r):
    """The measured change of a duel, in the shape the JSON output uses."""
    return {"change": r["ratio"] - 1, "interval": [r["low"] - 1, r["high"] - 1], "runs_each": r["runs"]}


def slowdown_test(min_effect):
    """Ruling on a two-commit duel: 'slower' past min_effect, 'clear' if it cannot reach it, else wait."""
    bar = 1 + min_effect
    return lambda ratios: "slower" if ratios[0]["low"] > bar else "clear" if ratios[0]["high"] < bar else None


def compare(bench, a, b, log):
    """Is the benchmark slower at b than at a by more than --min-effect?"""
    r = bench.must(bench.duel([a, b], slowdown_test(bench.opts.min_effect)))
    log(f"{bench.name(a)}  ->  {bench.name(b)}: {describe(r)}")
    ruling = {"slower": "slower", "clear": "clear", "unsure": "inconclusive"}[r["ruling"]]
    words = {"slower": "SLOWER", "clear": "CLEAR  no slowdown beyond the threshold", "inconclusive": "INCONCLUSIVE"}
    return {"verdict": ruling, "summary": f"{words[ruling]}  {describe(r)}", **evidence(r)}


def noise(bench, rev, log):
    """Measure one commit against itself: the wobble any real slowdown has to stand out from."""
    r = bench.must(bench.duel([rev, rev], lambda ratios: None))  # never rules early: spend the budget
    wobble = max(r["high"] - 1, 1 - r["low"])
    summary = (f"NOISE FLOOR  ±{wobble * 100:.1f}%  (same code against itself: {describe(r)})\n"
               f"slowdowns smaller than about {max(2 * wobble * 100, 1):.0f}% will not get a warrant here")
    if r["low"] > 1 or r["high"] < 1:
        summary += "\nwarning: identical code measured differently: look for warm-up or caching effects"
    return {"verdict": "clear", "summary": summary, "noise": wobble, **evidence(r)}


def bisect(bench, good, bad, log):
    """Narrow GOOD..BAD down to the commit that introduced the slowdown, or say why it cannot."""
    repo, opts = bench.repo, bench.opts
    commits = [good] + git(repo, "rev-list", "--reverse", "--first-parent", f"{good}..{bad}").split()
    try:
        connected = len(commits) > 1 and git(repo, "rev-parse", commits[1] + "^") == good
    except WarrantError:  # commits[1] is a root commit, so GOOD is not behind it
        connected = False
    if not connected:
        raise WarrantError("GOOD must be an older commit on BAD's first-parent history")
    log(f"suspects: {len(commits) - 1} commits after {bench.name(good)}")
    confirm = bench.must(bench.duel([good, bad], slowdown_test(opts.min_effect)))
    log(f"good -> bad: {describe(confirm)}")
    if confirm["ruling"] != "slower":
        why = ("CLEAR  no slowdown beyond the threshold between GOOD and BAD, so nobody to blame"
               if confirm["ruling"] == "clear" else
               f"INCONCLUSIVE  no slowdown proven, but one of up to {pct(confirm['high'])} cannot be ruled out")
        return {"verdict": "clear" if confirm["ruling"] == "clear" else "inconclusive",
                "summary": f"{why}: {describe(confirm)}", **evidence(confirm)}
    # Each step races good, the middle commit and bad, and only moves once it has proven a
    # slowdown inside the half it keeps: middle slower than good, or bad slower than middle.
    bar = 1 + opts.min_effect
    locate = lambda ratios: "slow" if ratios[0]["low"] > bar else "fast" if ratios[1]["low"] > bar else None
    lo, hi, skipped, step, steps = 0, len(commits) - 1, set(), 0, (len(commits) - 1).bit_length()
    while hi - lo > 1:
        options = [i for i in range(lo + 1, hi) if i not in skipped]
        if not options:
            break
        mid = min(options, key=lambda i: abs(i - (lo + hi) / 2))
        r, step = bench.duel([good, commits[mid], bad], locate), step + 1
        verdict = ("cannot run, skipped" if r["ruling"] == "broken" else
                   f"good -> it {describe(r['ratios'][0])}, it -> bad {describe(r['ratios'][1])} = {r['ruling']}")
        log(f"step {step} of ~{steps}: {bench.name(commits[mid])}\n    {verdict}")
        if r["ruling"] == "broken":
            skipped.add(mid)
        elif r["ruling"] == "unsure":
            break
        else:
            lo, hi = (lo, mid) if r["ruling"] == "slow" else (mid, hi)
    suspects = commits[lo + 1:hi + 1]
    names = [bench.name(c) for c in suspects]
    narrowed = f"{len(suspects)} commits, not one"
    if len(suspects) == 1:  # one suspect left: confirm it against its own parent before naming it
        arrest = bench.must(bench.duel([commits[lo], commits[hi]], slowdown_test(opts.min_effect)))
        log(f"parent -> suspect: {describe(arrest)}")
        if arrest["ruling"] == "slower":
            return {"verdict": "guilty", "culprit": commits[hi], "subject": names[0],
                    "summary": f"GUILTY  {names[0]}\n  {describe(arrest)} against its parent", **evidence(arrest)}
        narrowed = f"one commit, which did not prove slower than its parent ({describe(arrest)})"
    shown = "\n".join(f"  {n}" for n in names[:10]) + (f"\n  ... and {len(names) - 10} more" if len(names) > 10 else "")
    summary = (f"INCONCLUSIVE  the slowdown is real ({describe(confirm)}) but the evidence narrows it to "
               f"{narrowed}. Suspects:\n{shown}")
    return {"verdict": "inconclusive", "suspects": names, "summary": summary, **evidence(confirm)}


def parse(argv):
    """Split 'warrant.py COMMAND REV... [options] -- CMD' into options and the benchmark command."""
    cut = argv.index("--") if "--" in argv else len(argv)
    p = argparse.ArgumentParser(prog="warrant.py", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=["bisect", "compare", "noise"])
    p.add_argument("revs", nargs="+", metavar="REV", help="GOOD BAD for bisect, A B for compare, one for noise")
    p.add_argument("--repo", default=".", help="repository to investigate (default: the current folder)")
    p.add_argument("--build", metavar="SHELL", help="command run once in each checkout before timing, e.g. 'make'")
    p.add_argument("--metric", metavar="REGEX", help="compare the number REGEX finds in CMD's output, not run time")
    p.add_argument("--higher-is-better", action="store_true", help="with --metric: bigger is better, e.g. req/s")
    p.add_argument("--min-effect", type=float, default=3.0, metavar="PCT", help="smallest slowdown worth naming (3)")
    p.add_argument("--min-runs", type=int, default=8, metavar="N", help="runs per side before any ruling (8)")
    p.add_argument("--max-runs", type=int, default=30, metavar="N", help="runs per side before giving up (30)")
    p.add_argument("--warmup", type=int, default=1, metavar="N", help="untimed runs in each new checkout (1)")
    p.add_argument("--timeout", type=float, default=600, metavar="SEC", help="one run longer than this fails (600)")
    p.add_argument("--confidence", type=float, default=0.95, help="confidence level of every ruling (0.95)")
    p.add_argument("--seed", type=int, default=0, help="bootstrap seed, so the same samples give the same ruling")
    p.add_argument("--json", action="store_true", help="print the verdict as JSON on stdout")
    p.add_argument("-q", "--quiet", action="store_true", help="no progress lines on stderr")
    opts, cmd = p.parse_args(argv[:cut]), argv[cut + 1:]
    need = {"bisect": 2, "compare": 2, "noise": 1}[opts.command]
    if len(opts.revs) != need:
        p.error(f"{opts.command} takes {need} revision(s), got {len(opts.revs)}")
    if not cmd:
        p.error("put the benchmark command after --, for example: -- python bench.py")
    if not 3 <= opts.min_runs <= opts.max_runs:
        p.error("need 3 <= --min-runs <= --max-runs")
    if not 0.5 < opts.confidence < 1 or min(opts.min_effect, opts.warmup) < 0 or opts.timeout <= 0:
        p.error("--confidence must be between 0.5 and 1, --min-effect and --warmup at least 0, --timeout above 0")
    if opts.higher_is_better and not opts.metric:
        p.error("--higher-is-better only applies with --metric")
    try:
        re.compile(opts.metric or "")
    except re.error as exc:
        p.error(f"--metric is not a valid regular expression: {exc}")
    opts.min_effect /= 100
    return opts, cmd[0] if len(cmd) == 1 else cmd  # one word: run it through the shell


def main(argv=None):
    opts, cmd = parse(sys.argv[1:] if argv is None else argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # a cancelled CI job still cleans up (finally)
    log = (lambda msg: None) if opts.quiet else (lambda msg: print(msg, file=sys.stderr, flush=True))
    started, bench = time.monotonic(), None
    try:
        repo = git(opts.repo, "rev-parse", "--show-toplevel")
        revs = []
        for rev in opts.revs:
            try:
                revs.append(git(repo, "rev-parse", "--verify", f"{rev}^{{commit}}"))
            except WarrantError:
                raise WarrantError(f"unknown revision {rev!r}") from None
        bench = Bench(repo, cmd, opts)
        result = {"bisect": bisect, "compare": compare, "noise": noise}[opts.command](bench, *revs, log)
    except (WarrantError, OSError) as exc:  # OSError: git itself is missing, or no temp folder can be made
        print(f"warrant: {exc}", file=sys.stderr)
        return 3
    except KeyboardInterrupt:
        print("warrant: interrupted; worktrees cleaned up", file=sys.stderr)
        return 130
    finally:
        if bench:
            bench.close()
    result.update(runs=bench.runs, seconds=round(time.monotonic() - started, 1))
    if opts.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"{result['summary']}\nevidence: {bench.runs} benchmark runs in {result['seconds']}s")
    return EXIT_CODES[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())

"""Builds throwaway git repositories with a slowdown planted at a known commit.

    python tests/fixture.py DIR [--commits 64] [--culprit 41] [--slowdown 25] [--noise 5] [--base 20]

Each commit carries bench.py, which prints "score: X" and, with --sleep, also takes
about X milliseconds of wall time. X is BASE * (1 + slowdown) from the culprit onwards, with
Gaussian noise of the given percent on every run, so we always know the right answer.
"""
import argparse
import os
import subprocess

BENCH = '''import random, sys, time
COST = {cost!r}
NOISE = {noise!r}
value = COST * max(0.05, random.gauss(1.0, NOISE))
if "--sleep" in sys.argv:
    time.sleep(value / 1000)
print("score: %.6f" % value)
print("rps: %.6f" % (1000 / value))
'''

SUBJECTS = [
    "docs: clarify retry semantics", "api: add pagination to /orders", "deps: bump certifi",
    "refactor: split order service", "fix: off-by-one in invoice totals", "ci: cache wheels",
    "feat: export orders as CSV", "test: cover refund edge cases", "perf: tune connection pool",
    "chore: tidy logging config", "feat: webhook signatures", "fix: timezone in reports",
]
CULPRIT_SUBJECT = "cache: switch serializer to json for portability"


def git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True)


def build(path, commits=64, culprit=41, slowdown=0.25, noise=0.05, base=20.0, extra=None, broken=()):
    """Create the repository; returns the commit index of the culprit (1-based, 0 = no culprit).

    extra maps a commit index to a further multiplier, for planting a second regression.
    broken lists commit indexes whose benchmark exits with an error, like a commit that fails to build.
    Commit 1 is GOOD and the last commit is BAD. slowdown=0 plants nothing.
    """
    os.makedirs(path, exist_ok=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "fixture@example.invalid")
    git(path, "config", "user.name", "Fixture")
    git(path, "config", "commit.gpgsign", "false")
    cost = base
    for i in range(1, commits + 1):
        if slowdown and i == culprit:
            cost *= 1 + slowdown
        cost *= (extra or {}).get(i, 1.0)
        with open(os.path.join(path, "bench.py"), "w") as fh:
            fh.write("raise SystemExit('ImportError: build is broken here')\n" if i in broken
                     else BENCH.format(cost=round(cost, 6), noise=noise))
        os.makedirs(os.path.join(path, "docs"), exist_ok=True)
        with open(os.path.join(path, "docs", "CHANGELOG.md"), "a") as fh:
            fh.write(f"- change {i}\n")
        git(path, "add", "-A")
        subject = CULPRIT_SUBJECT if slowdown and i == culprit else SUBJECTS[i % len(SUBJECTS)]
        git(path, "commit", "-q", "-m", f"{subject} (#{i})")
    return culprit if slowdown else 0


def revs(path):
    """Commit hashes oldest first, so revs(path)[k - 1] is commit k."""
    out = subprocess.run(["git", "-C", path, "rev-list", "--reverse", "HEAD"], check=True,
                         capture_output=True, text=True).stdout
    return out.split()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("dir")
    p.add_argument("--commits", type=int, default=64)
    p.add_argument("--culprit", type=int, default=41)
    p.add_argument("--slowdown", type=float, default=25, help="percent")
    p.add_argument("--noise", type=float, default=5, help="percent")
    p.add_argument("--base", type=float, default=20, help="milliseconds of work per run with --sleep")
    a = p.parse_args()
    build(a.dir, a.commits, a.culprit, a.slowdown / 100, a.noise / 100, base=a.base)
    planted = f"+{a.slowdown:g}% planted at commit {a.culprit}" if a.slowdown else "nothing planted"
    print(f"built {a.dir}: {a.commits} commits, {planted}, noise {a.noise:g}%")

"""How often does Bench Warrant name the right commit, and how often does it accuse an innocent one?

    python3 tests/evaluate.py [--trials 20] [--commits 64] [--jobs 8] [--out evidence]

For every cell of a grid (planted slowdown x benchmark noise) this builds fresh repositories
with the slowdown planted at a random commit, then asks two detectives to find it:

  warrant  warrant.py bisect, default settings
  naive    the usual recipe: time GOOD and BAD once each, put the threshold halfway between,
           and let `git bisect run` judge every commit by a single run against it

A slowdown of 0% plants nothing: the only right answer is to blame nobody.
Results go to OUT/results.json and OUT/RESULTS.md. Uses --metric, so the noise is exactly the
noise we planted and the machine's own load does not matter. The run is seeded and repeatable.
"""
import argparse
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fixture  # noqa: E402

WARRANT = os.path.join(HERE, "..", "warrant.py")
SLOWDOWNS = [0.0, 0.05, 0.10, 0.25, 0.50]
NOISES = [0.02, 0.05, 0.10]
JUDGE = """import re, subprocess, sys
out = subprocess.run([sys.executable, "bench.py"], capture_output=True, text=True).stdout
score = float(re.search(r"score: ([\\d.]+)", out).group(1))
sys.exit(1 if score > float(sys.argv[1]) else 0)
"""


def score(repo, sha):
    subprocess.run(["git", "-C", repo, "checkout", "-q", sha], check=True)
    out = subprocess.run([sys.executable, "bench.py"], cwd=repo, capture_output=True, text=True).stdout
    return float(re.search(r"score: ([\d.]+)", out).group(1))


def naive(repo, revs, scratch):
    """git bisect run with one timing per commit; always names somebody. Returns (sha, runs)."""
    threshold = (score(repo, revs[0]) + score(repo, revs[-1])) / 2
    judge = os.path.join(scratch, "judge.py")
    with open(judge, "w") as fh:
        fh.write(JUDGE)
    subprocess.run(["git", "-C", repo, "bisect", "start", revs[-1], revs[0]], check=True, capture_output=True)
    out = subprocess.run(["git", "-C", repo, "bisect", "run", sys.executable, judge, str(threshold)],
                         capture_output=True, text=True).stdout
    subprocess.run(["git", "-C", repo, "bisect", "reset", "-q"], capture_output=True)
    found = re.search(r"([0-9a-f]{40}) is the first bad commit", out)
    return (found.group(1) if found else None), 2 + out.count("running")


def trial(job):
    slowdown, noise, seed, commits = job
    rng = random.Random(seed)
    culprit = rng.randint(2, commits)
    scratch = tempfile.mkdtemp(prefix="warrant-eval-")
    try:
        repo = os.path.join(scratch, "repo")
        fixture.build(repo, commits=commits, culprit=culprit, slowdown=slowdown, noise=noise)
        revs = fixture.revs(repo)
        truth = revs[culprit - 1] if slowdown else None
        started = time.monotonic()
        done = subprocess.run([sys.executable, WARRANT, "bisect", revs[0], revs[-1], "--json", "--quiet",
                               "--seed", str(seed), "--metric", r"score: ([\d.]+)", "--", sys.executable, "bench.py"],
                              cwd=repo, capture_output=True, text=True)
        w = json.loads(done.stdout)
        named = w.get("culprit")
        covered = None
        if named and named == truth:  # does the reported interval contain the true slowdown?
            covered = w["interval"][0] <= slowdown <= w["interval"][1]
        n_sha, n_runs = naive(repo, revs, scratch)
        return {"slowdown": slowdown, "noise": noise, "seed": seed, "culprit": culprit,
                "warrant": "right" if named and named == truth else "wrong" if named
                else "right" if (truth is None and w["verdict"] == "clear") else "abstained",
                "warrant_verdict": w["verdict"], "warrant_runs": w["runs"], "covered": covered,
                "warrant_seconds": round(time.monotonic() - started, 1),
                "naive": "right" if n_sha == truth else "wrong", "naive_runs": n_runs}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def table(rows):
    lines = ["| planted slowdown | noise | Bench Warrant: right / wrong / abstained | naive bisect: right / wrong "
             "| runs (warrant / naive) |", "|---|---|---|---|---|"]
    for s in SLOWDOWNS:
        for n in NOISES:
            cell = [r for r in rows if r["slowdown"] == s and r["noise"] == n]
            if not cell:
                continue
            k = len(cell)
            count = lambda who, what: sum(r[who] == what for r in cell)
            avg = lambda key: sum(r[key] for r in cell) / k
            label = "none (0%)" if s == 0 else f"+{s:.0%}"
            lines.append(f"| {label} | ±{n:.0%} | {count('warrant', 'right')} / **{count('warrant', 'wrong')}** / "
                         f"{count('warrant', 'abstained')} | {count('naive', 'right')} / **{count('naive', 'wrong')}** "
                         f"| {avg('warrant_runs'):.0f} / {avg('naive_runs'):.0f} |")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--trials", type=int, default=20)
    p.add_argument("--commits", type=int, default=64)
    p.add_argument("--jobs", type=int, default=os.cpu_count() or 4)
    p.add_argument("--out", default=os.path.join(HERE, "..", "evidence"))
    a = p.parse_args()
    jobs = [(s, n, 1000 * i + t, a.commits) for i, (s, n) in enumerate((s, n) for s in SLOWDOWNS for n in NOISES)
            for t in range(a.trials)]
    started, rows = time.monotonic(), []
    with ProcessPoolExecutor(a.jobs) as pool:
        for k, row in enumerate(pool.map(trial, jobs), 1):
            rows.append(row)
            print(f"\r{k}/{len(jobs)} trials", end="", file=sys.stderr, flush=True)
    print(file=sys.stderr)
    total = len(rows)
    wrong_w, wrong_n = sum(r["warrant"] == "wrong" for r in rows), sum(r["naive"] == "wrong" for r in rows)
    cov = [r["covered"] for r in rows if r["covered"] is not None]
    summary = (f"{total} trials, {a.commits} commits each, {a.trials} per cell, "
               f"{time.monotonic() - started:.0f}s on {a.jobs} workers.\n\n"
               f"- Innocent commits accused: Bench Warrant **{wrong_w}/{total}**, naive bisect **{wrong_n}/{total}**\n"
               f"- When Bench Warrant names the right commit, its 95% interval contains the true slowdown in "
               f"**{sum(cov)}/{len(cov)}** cases ({sum(cov) / max(1, len(cov)):.0%})\n")
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "results.json"), "w") as fh:
        json.dump(rows, fh, indent=1)
    with open(os.path.join(a.out, "RESULTS.md"), "w") as fh:
        fh.write(f"# Evaluation results\n\nGenerated by `python3 tests/evaluate.py --trials {a.trials}`.\n\n"
                 f"{summary}\n{table(rows)}\n")
    print(summary + "\n" + table(rows))


if __name__ == "__main__":
    main()

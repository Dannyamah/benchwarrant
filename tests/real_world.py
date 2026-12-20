"""Replay a real, documented performance regression from Pygments' history.

    python3 tests/real_world.py [--clone-into DIR]

In 2020 a markdown file of about 80 KB took 21 seconds to highlight with Pygments
(github.com/pygments/pygments/issues/1617). The cause was a strikethrough regex,
`([^~]*)(~~[^~]+~~)`, which rescans long runs of text without a `~` and goes quadratic. It was
fixed in PR #1623 in January 2021. Nobody recorded which commit introduced it.

This script finds the answer two independent ways and checks they agree:

  oracle    `git log -S` on the regex text: the commit that added it, read from the diff
  warrant   warrant.py bisect 2.6.1 2.7.3, timing a 20 KB markdown highlight on each commit

It needs network access to clone Pygments (about 30 MB), and it runs Pygments' own code from
each commit it checks.
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WARRANT = os.path.join(HERE, "..", "warrant.py")
SLOW_REGEX = "([^~]*)(~~[^~]+~~)"
BENCH = '''import os, sys
sys.path.insert(0, os.getcwd())  # the Pygments of the commit being checked, not an installed one
from pygments.lexers.markup import MarkdownLexer
for _ in MarkdownLexer().get_tokens("this is text " * 1500):
    pass
'''


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--clone-into", help="reuse or create a Pygments clone here")
    a = p.parse_args()
    work = tempfile.mkdtemp(prefix="warrant-real-")
    try:
        return replay(a.clone_into or os.path.join(work, "pygments"), work)
    finally:
        shutil.rmtree(work, ignore_errors=True)  # the benchmark, and the clone unless --clone-into kept it


def replay(repo, work):
    """Find the culprit with git log -S and with Bench Warrant; 0 if they agree."""
    if not os.path.isdir(os.path.join(repo, ".git")):
        subprocess.run(["git", "clone", "-q", "https://github.com/pygments/pygments.git", repo], check=True)
    bench = os.path.join(work, "bench_markdown.py")
    with open(bench, "w") as fh:
        fh.write(BENCH)
    oracle = subprocess.run(["git", "-C", repo, "log", "--reverse", "--format=%H %s", "-S", SLOW_REGEX,
                             "2.6.1..2.7.3", "--", "pygments/lexers/markup.py"],
                            capture_output=True, text=True, check=True).stdout.splitlines()[0]
    print(f"oracle (git log -S): {oracle[:7]} {oracle[41:]}\n", flush=True)
    # progress streams to the terminal on stderr; the verdict comes back as JSON on stdout
    done = subprocess.run([sys.executable, WARRANT, "bisect", "2.6.1", "2.7.3", "--repo", repo, "--json", "--",
                           sys.executable, bench], stdout=subprocess.PIPE, text=True)
    verdict = json.loads(done.stdout)
    print(f"\n{verdict['summary']}\nevidence: {verdict['runs']} benchmark runs in {verdict['seconds']}s")
    agrees = verdict.get("culprit") == oracle[:40]
    print("\nagrees with the oracle" if agrees else "\nDOES NOT AGREE with the oracle")
    return 0 if agrees else 1


if __name__ == "__main__":
    sys.exit(main())

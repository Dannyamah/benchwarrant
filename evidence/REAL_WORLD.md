# A real regression: Pygments' markdown lexer, 2020

In 2020 a markdown file of about 80 KB took 21 seconds to highlight with Pygments
([pygments#1617](https://github.com/pygments/pygments/issues/1617)). The cause was a
strikethrough regex, `([^~]*)(~~[^~]+~~)`, which rescans long runs of text that contain no `~`
and goes quadratic. It was fixed by [#1623](https://github.com/pygments/pygments/pull/1623) in
January 2021. The issue thread never records which commit introduced the regex.

## The answer, found without Bench Warrant

`git log -S` lists the commits whose diff adds or removes that exact regex text:

```
$ git log --oneline -S'([^~]*)(~~[^~]+~~)' -- pygments/lexers/markup.py
811f1a6d Markdown lexer improvements (#1623)      <- the fix, January 2021
a486735f Improve Markdown lexer (#1495)           <- added it, 21 July 2020
```

Timing 20 KB of plain markdown text (`"this is text " * 1500`) at four points, one run each:

| Pygments commit | time |
|---|---|
| `2.6.1` (release before) | 0.13 s |
| `a486735f~1` (just before the suspect) | 0.08 s |
| **`a486735f`** Improve Markdown lexer (#1495) | **0.84 s** |
| `2.7.3` (release after) | 0.84 s |

So the slowdown is real, about tenfold, and it appears exactly at `a486735f`. That commit is one
of 168 first-parent commits between `2.6.1` and `2.7.3`.

## Bench Warrant's turn

`python3 tests/real_world.py` clones Pygments and gives Bench Warrant only the two releases and
the benchmark. It then checks that the commit it names is the one `git log -S` found.

Run on 19 December 2026 on an Apple M1 laptop, Python 3.9.6, default settings:

```
$ python3 tests/real_world.py
oracle (git log -S): a486735 Improve Markdown lexer (#1495)

suspects: 168 commits after d2eae858 Bump version to 2.6.1.
good -> bad: +1432.3% (+1085.9% to +1692.3%, 8 runs each)
step 1 of ~8: bb7aa2ba changelog: fix markup
    good -> it +1483.1% (+1340.7% to +1597.2%, 8 runs each), it -> bad +0.3% (-5.5% to +49.1%, 8 runs each) = slow
step 2 of ~8: 9e1fa195 Merge pull request #1463 from cjdrake/refactor
    good -> it -2.1% (-22.3% to +0.8%, 8 runs each), it -> bad +1501.3% (+1470.2% to +1544.9%, 8 runs each) = fast
step 3 of ~8: 609cda16 Add Systemverilog Queue support #1496 (#1504)
    good -> it +1481.8% (+1423.7% to +1517.2%, 8 runs each), it -> bad +0.6% (-1.0% to +3.2%, 8 runs each) = slow
step 4 of ~8: 5c9af23b Update CHAGES, language list.
    good -> it -0.5% (-2.7% to +4.8%, 8 runs each), it -> bad +1500.3% (+1420.0% to +1530.8%, 8 runs each) = fast
step 5 of ~8: 18d1f8f3 Add Arrow lexer (#1481)
    good -> it -0.1% (-1.7% to +0.9%, 8 runs each), it -> bad +1506.7% (+1493.3% to +1514.9%, 8 runs each) = fast
step 6 of ~8: a486735f Improve Markdown lexer (#1495)
    good -> it +1485.0% (+1464.0% to +1502.1%, 8 runs each), it -> bad +0.2% (-0.1% to +0.4%, 8 runs each) = slow
step 7 of ~8: b5577a68 Add support for PowerShell Remoting sessions (#1398)
    good -> it -1.2% (-2.3% to +1.3%, 8 runs each), it -> bad +1518.2% (+1475.7% to +1544.9%, 8 runs each) = fast
step 8 of ~8: 728fd19e Fix Solarized line number colors (#1477)
    good -> it -0.9% (-3.0% to +0.5%, 8 runs each), it -> bad +1517.1% (+1500.6% to +1541.0%, 8 runs each) = fast
parent -> suspect: +1507.8% (+1492.9% to +1525.5%, 8 runs each)

GUILTY  a486735f Improve Markdown lexer (#1495)
  +1507.8% (+1492.9% to +1525.5%, 8 runs each) against its parent
evidence: 224 benchmark runs in 98.8s

agrees with the oracle
```

Bench Warrant named the commit `git log -S` found, in 8 steps and 224 benchmark runs, timing
Pygments' real code at each commit. Step 2 landed on a merge commit. Walking the first-parent
line handled it like any other commit.

What this does and does not show, honestly:

- **It is one regression, and a large one** (about 15x in this benchmark; the one-off timings
  above show about 10x). Any careful bisect finds a slowdown this big. The point is that Bench
  Warrant does it on a real project's history, with real builds and real timing noise, and its
  answer matches an independent oracle. How it handles small slowdowns in noise is what
  [RESULTS.md](RESULTS.md) measures.
- **The benchmark lives outside the repository** (`tests/real_world.py` writes it to a temp
  folder), because Pygments 2.6.1 has no such script. The [Limits](../README.md#limits) section
  explains how to do that.
- The size of the slowdown depends on the input: 20 KB here. The original report used 80 KB
  and took 21 seconds.

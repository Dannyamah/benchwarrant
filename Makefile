# Bench Warrant: every command a judge needs. Python 3.9+ and git; nothing to install.
PY ?= python3
DEMO := $(shell mktemp -d 2>/dev/null || echo /tmp/benchwarrant-demo)

.PHONY: demo demo-clear test evaluate

# A 64-commit repository where commit 41 made the benchmark 25% slower. Real wall-clock timing.
demo:
	@$(PY) tests/fixture.py "$(DEMO)/repo" --commits 64 --culprit 41 --slowdown 25 --noise 3 --base 50
	$(PY) warrant.py bisect HEAD~63 HEAD --repo "$(DEMO)/repo" -- $(PY) bench.py --sleep; echo "exit code $$?"
	@rm -rf "$(DEMO)"

# The same repository with nothing planted: the right answer is to blame nobody.
demo-clear:
	@$(PY) tests/fixture.py "$(DEMO)/repo" --commits 64 --slowdown 0 --noise 3 --base 50
	$(PY) warrant.py bisect HEAD~63 HEAD --min-effect 5 --max-runs 60 --repo "$(DEMO)/repo" -- $(PY) bench.py --sleep; echo "exit code $$?"
	@rm -rf "$(DEMO)"

test:
	$(PY) -m unittest discover -s tests -v

# Regenerates evidence/RESULTS.md: 300 seeded trials against naive git bisect (about 10 minutes).
evaluate:
	$(PY) tests/evaluate.py --trials 20

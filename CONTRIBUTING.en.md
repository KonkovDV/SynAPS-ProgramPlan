# Contributing

[Русская версия](CONTRIBUTING.md)

## <a id="setup"></a>Setup

```bash
python -m pip install -e ".[dev,mpp]"   # mpp reads MPP files through MPXJ and needs Java 17+
```

## <a id="before-a-pull-request"></a>Before a pull request

```bash
make check   # or one by one:
python -m pytest tests -q
python scripts/build_evidence.py --check
python scripts/lint_claims.py
python scripts/check_links.py
ruff check src tests scripts && ruff format --check src tests scripts
mypy src
```

`make hooks` runs the number, banned-phrase and link checks before every `git push`. Changes to the delivery (`Dockerfile`, `deploy/`, `requirements*`) are also checked with `make wheelhouse os-check image image-smoke` on a machine with Docker. The short rules of the repository are in [`AGENTS.md`](AGENTS.md).

## <a id="conventions"></a>Conventions

* Every plan passes the independent checker before it reaches a report, an
  export or the journal. Test a new planner feature through that checker, not
  through the solver's own bookkeeping.
* Verdicts are honest. `OPTIMAL` and `INFEASIBLE` come only from a solver
  proof; an infeasible deadline is explained by a witness, a set of
  requirements that cannot hold together.
* Import loses nothing silently. Every rounding, approximation or dropped item
  is written to the import report with a code, and `--strict` stops on it.
* Numbers in documents come from scripts. `scripts/build_evidence.py` writes
  `evidence.json`; `scripts/lint_claims.py` catches the phrases listed in
  `BANNED_CLAIMS.txt`, and the claims that may be made are kept in
  `CLAIMS_REGISTRY.md`. Re-run the script instead of editing a number.
* An input error is a code. The command line prints one line to stderr and
  exits with code 2.
* No real company data: only synthetic programmes and PSPLIB.
* Changes users can notice go into `CHANGELOG.md`.

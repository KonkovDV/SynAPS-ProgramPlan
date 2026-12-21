# SynAPS-ProgramPlan

Consolidated plan of an R&D (ОКР) programme on the SynAPS kernel. A domain layer, not the kernel:
solver changes go to https://github.com/KonkovDV/SynAPS, never into this repository.

- Kernel pin: one 40-character commit in `src/synaps_programplan/versions.py`, `pyproject.toml`,
  `requirements.lock`, `requirements-hashed.txt`, `sbom.cdx.json`, `README.md`, `CLAIMS_REGISTRY.md`;
  `tests/test_pin.py` fails when they diverge. Kernel `main` asks for Python 3.12 and NumPy 2.5.4, which
  breaks the Python 3.11 delivery (Astra Linux SE 1.8, RED OS 8): do not move the pin to it.
- A plan reaches a report, an export, the workbench, the journal or HTTP 200 only with `outcome.ok`:
  the solver found it, the kernel check and the independent `checker.py` found no hard violation.
  `checker.py` imports neither the compiler nor the solver (tested).
- `OPTIMAL` and `INFEASIBLE` come only from a CP-SAT proof. `FEASIBLE` ⇒ no proven hard violation.
- Numbers in texts come from scripts: `evidence.json` (`scripts/build_evidence.py`), `benchmarks/*.json`.
  Rerun the script instead of editing a number. A claim needs a row in `CLAIMS_REGISTRY.md`;
  `BANNED_CLAIMS.txt` is enforced by `scripts/lint_claims.py`.
- ISO 16290 TRL 4 is a laboratory self-assessment on synthetic programmes. Not a pilot, not
  GOST R 58048 certification, not a KII attestation. Limits: `LIMITS.md`, `docs/gap-register.md`.
- No customer data in the repository: synthetic programmes, PSPLIB and RCPSP/max only.
- Documents and the interface are in plain Russian; `*.en.md` mirror the entry points.
- Before a push: `make check` (what CI runs). The delivery checks: `make wheelhouse os-check image-smoke`.

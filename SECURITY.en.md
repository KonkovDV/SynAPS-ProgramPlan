# Security

[Русская версия](SECURITY.md)

## <a id="supported-versions"></a>Supported versions

| Version | Supported |
| --- | --- |
| 0.1.x | yes |

## <a id="reporting-a-vulnerability"></a>Reporting a vulnerability

Report it through a private security advisory on GitHub:
https://github.com/KonkovDV/SynAPS-ProgramPlan/security/advisories/new

Please do not open a public issue about a vulnerability.

## <a id="data"></a>Data

The repository holds only synthetic programmes and public PSPLIB instances. Do
not commit real company plans, product names, people's names or restricted
information, and do not attach them to issues or pull requests. Anonymise an
example on your own machine first:
`python scripts/anonymize_program.py program.json --shift-days 100 --out anonymized.json`
replaces names with codes and shifts every date.

## <a id="network"></a>Network

Planning, checking, reports and the workbench make no outbound network calls,
and a report opens without internet access. There is one exception: the `ask`
command (the language note). It is off until `SYNAPS_PROGRAMPLAN_YANDEX_API_KEY`
and `SYNAPS_PROGRAMPLAN_YANDEX_FOLDER` are set; with them, facts of an accepted
plan are sent to Yandex Cloud AI Studio. Closed networks leave these variables
unset. MPP files are read locally through MPXJ.

See [security and data](docs/security-and-data.md) and the
[threat model](docs/threat-model.md) (both in Russian).

## <a id="supply-chain"></a>Supply chain

Dependency versions are pinned: `requirements.lock`, and
`requirements-hashed.txt` with SHA-256 hashes, the installer in
`requirements-pip.txt`; the component list is `sbom.cdx.json`. On every change
to `main` and weekly, `pip-audit` checks the dependencies against vulnerability
databases and gitleaks scans the whole git history for secrets, with the
reasoned exceptions of `.gitleaks.toml` (`.github/workflows/security.yml`);
CodeQL checks the code and the CI workflows (`.github/workflows/codeql.yml`). A
pull request that adds a dependency with a known high-severity vulnerability or
under GPL-3.0 or AGPL-3.0 is stopped by `.github/workflows/dependency-review.yml`.
CI actions are pinned by commit SHA and moved weekly by Dependabot. CI builds the
wheelhouse, compares its hashes with `requirements-hashed.txt` and checks the
container image without network.

"""Package / upstream version pins (explicit, reproducible)."""

from typing import Literal

NAME = "SynAPS-ProgramPlan"
VERSION = "0.1.0"

# ISO 16290 TRL 4: lab fixtures, synthetic programs and automated checks.
# Not a GOST R 58048 UGT assessment and not a customer pilot.
ISO16290_TRL = 4
CLAIM_LEVEL: Literal["experiment"] = "experiment"

# The rules a stored plan is judged by: how rows, figures and verdicts follow from its dates.
# Raise the number when a change makes an honest plan of the previous version fail the gate:
# such a plan is then refused as an old one, not as an edited one.
PLAN_RULES = 2

# SynAPS commit this SynAPS-ProgramPlan release is validated against (direct use, no fork).
# Bump deliberately together with pyproject.toml; never float on branch tips.
SYNAPS_COMMIT = "d4837ab395170f786fae40791ceda9fc4c9b191d"
SYNAPS_REPO = "https://github.com/KonkovDV/SynAPS"

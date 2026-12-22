"""What a reader of MS Project or Primavera files hands over: a project and what it lost."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from synaps_programplan.io.calendars import SourceCalendar, Units
from synaps_programplan.model import Dependency, Resource, Task, WBSNode


@dataclass
class ImportedProject:
    code: str
    name: str
    tasks: list[Task]
    wbs: list[WBSNode]
    dependencies: list[Dependency]
    resources: list[Resource]
    status_date: date | None
    start: date | None
    finish: date | None
    source_hash: str = ""
    # The calendar of the plan, None when the file has none.
    calendar: SourceCalendar | None = None
    # By resource id: its own calendar, and the days that have fewer units than its capacity.
    resource_calendars: dict[str, SourceCalendar] = field(default_factory=dict)
    fewer_units: dict[str, list[Units]] = field(default_factory=dict)


@dataclass(frozen=True)
class ImportLoss:
    """One thing the import did not carry across unchanged."""

    code: str
    object_id: str
    action: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "object_id": self.object_id,
            "action": self.action,
            "message": self.message,
        }


@dataclass
class ImportReport:
    notes: list[str] = field(default_factory=list)
    losses: list[ImportLoss] = field(default_factory=list)

    def note(
        self,
        text: str,
        *,
        code: str = "NOTE",
        object_id: str = "",
        action: str = "info",
    ) -> None:
        """``action`` is ``skipped``, ``approximated``, ``clamped`` or ``info``.

        Only ``info`` is allowed through ``--strict``. The others are losses.
        """
        self.notes.append(text)
        self.losses.append(ImportLoss(code=code, object_id=object_id, action=action, message=text))

    def rounded(
        self,
        exact: float,
        value: int,
        *,
        label: str,
        object_id: str,
        unit: str = "раб. дн.",
        code: str = "DURATION_ROUNDED",
    ) -> None:
        """Record that ``exact`` was stored as ``value``. A value that is already whole is no loss."""
        if abs(exact - value) > 1e-9:
            self.note(
                f"{object_id}: {label} {exact:g} {unit} округлено до {value} {unit}",
                code=code,
                object_id=object_id,
                action="approximated",
            )

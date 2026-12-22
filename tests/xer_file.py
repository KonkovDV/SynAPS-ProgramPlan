"""Plans of Primavera as XER text, built from short rows."""

from __future__ import annotations

from datetime import date

Row = dict[str, object]
Shifts = tuple[tuple[str, str], ...]
DAY: Shifts = (("09:00", "13:00"), ("14:00", "18:00"))
A, B = "2026-11-16", "2026-11-20"  # Monday and Friday of one week


def _shifts(shifts: Shifts) -> str:
    return "".join(f"(0||{index}(s|{a}|f|{b})())" for index, (a, b) in enumerate(shifts))


def days(week: int, exceptions: dict[str, Shifts] | None = None) -> str:
    """The ``clndr_data`` of a calendar with ``week`` working days from Monday on."""
    names = "".join(f"(0||{k}()({_shifts(DAY if (k + 5) % 7 < week else ())}))" for k in range(1, 8))
    apart = "".join(
        f"(0||{index}(d|{(date.fromisoformat(day) - date(1899, 12, 30)).days})({_shifts(shifts)}))"
        for index, (day, shifts) in enumerate((exceptions or {}).items())
    )
    return f"(0||CalendarData()((0||DaysOfWeek()({names}))(0||Exceptions()({apart}))))"


def calendar(uid: int, name: str, data: str = "", **more: object) -> Row:
    return {"clndr_id": uid, "clndr_name": name, "day_hr_cnt": 8, "clndr_data": data} | more


def task(uid: int, hours: float = 40, first: str = A, last: str = B, **more: object) -> Row:
    """It begins at 09:00 and ends at 18:00 where ``first`` and ``last`` have no time of the day."""
    return {
        "task_id": uid,
        "proj_id": 1,
        "clndr_id": 1,
        "task_code": f"T{uid}",
        "task_name": f"Работа {uid}",
        "task_type": "TT_Task",
        "status_code": "TK_NotStart",
        "target_drtn_hr_cnt": hours,
        "remain_drtn_hr_cnt": hours,
        "early_start_date": first if " " in first else f"{first} 09:00",
        "early_end_date": last if " " in last else f"{last} 18:00",
    } | more


def link(src: int, dst: int, kind: str = "FS", lag: float = 0, **more: object) -> Row:
    ends: Row = {"pred_task_id": src, "task_id": dst, "proj_id": 1, "pred_proj_id": 1}
    return ends | {"pred_type": f"PR_{kind}", "lag_hr_cnt": lag} | more


def resource(uid: int, name: str, **more: object) -> Row:
    return {"rsrc_id": uid, "rsrc_name": name, "rsrc_type": "RT_Labor"} | more


def rate(uid: int, first: str, units: float, **more: object) -> Row:
    return {"rsrc_id": uid, "start_date": f"{first} 00:00", "max_qty_per_hr": units} | more


def assignment(to: int, who: int, units: float = 1, **more: object) -> Row:
    return {"task_id": to, "rsrc_id": who, "proj_id": 1, "target_qty_per_hr": units} | more


def table(name: str, rows: list[Row]) -> str:
    fields = list(dict.fromkeys(key for row in rows for key in row))
    lines = [f"%T\t{name}", "\t".join(["%F", *fields])]
    lines += ["\t".join(["%R", *(str(row.get(key, "")) for key in fields)]) for row in rows]
    return "".join(f"{line}\r\n" for line in lines)


def plan(
    tasks: list[Row],
    links: list[Row] | None = None,
    resources: list[Row] | None = None,
    assignments: list[Row] | None = None,
    calendars: list[Row] | None = None,
    rates: list[Row] | None = None,
    lags_by: str = "",
    **more: object,
) -> str:
    """One project; ``lags_by`` is the calendar its lags are counted by."""
    head: Row = {
        "proj_id": 1,
        "proj_short_name": "okr",
        "clndr_id": 1,
        "last_recalc_date": "2026-10-05 09:00",
        "plan_start_date": "2026-10-05 09:00",
        "scd_end_date": "2027-03-31 18:00",
    }
    tables = {
        "PROJECT": [head | more],
        "CALENDAR": calendars or [calendar(1, "Стандартный", days(5))],
        "SCHEDOPTIONS": [{"proj_id": 1, "sched_calendar_on_relationship_lag": lags_by}] if lags_by else [],
        "TASK": tasks,
        "TASKPRED": links or [],
        "RSRC": resources or [],
        "RSRCRATE": rates or [],
        "TASKRSRC": assignments or [],
    }
    body = "".join(table(name, rows) for name, rows in tables.items() if rows)
    return f"ERMHDR\t19.12\t2026-10-01\tProject\tadmin\tdb\tProject Management\tRUB\r\n{body}%E\r\n"

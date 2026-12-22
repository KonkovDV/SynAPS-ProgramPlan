"""Does the old counter ever come back from a shutdown of more than 60 days?"""
import signal, subprocess, sys, types
from datetime import date, timedelta
old = types.ModuleType("old_calendar"); sys.modules["old_calendar"] = old
exec(compile(subprocess.run(["git", "show", "HEAD:src/synaps_programplan/calendar.py"], capture_output=True, text=True, check=True).stdout, "old", "exec"), old.__dict__)
from synaps_programplan.calendar import DayCounter, WorkCalendar
from synaps_programplan.model import CalendarBase
off = frozenset(date(2026, 6, 1) + timedelta(days=k) for k in range(90))
for name, mod in (("old", old), ("new", None)):
    cls, cal = (old.DayCounter, old.WorkCalendar) if mod else (DayCounter, WorkCalendar)
    c = cls(cal(CalendarBase.FIVE_DAY, off, frozenset()))
    signal.alarm(3)
    signal.signal(signal.SIGALRM, lambda *a: (_ for _ in ()).throw(TimeoutError()))
    try:
        k = c.boundary_after(date(2026, 5, 29)); print(name, "day after the shutdown:", c.date_of(k))
    except TimeoutError:
        print(name, "never comes back")
    signal.alarm(0)

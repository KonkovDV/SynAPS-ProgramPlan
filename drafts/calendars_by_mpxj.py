"""What MPXJ makes of the calendars of an MSPDI file: exceptions of each type, weeks, bases."""
import sys, jpype, mpxj
jpype.startJVM()
from java.time import LocalDate
from org.mpxj.reader import UniversalProjectReader
from org.mpxj import TimeUnit
p = UniversalProjectReader().read(sys.argv[1])
print("default", p.getDefaultCalendar().getName() if p.getDefaultCalendar() else None)
for c in p.getCalendars():
    print("==", c.getUniqueID(), c.getName(), "parent", c.getParent().getName() if c.getParent() else None, "type", c.getType())
    print("  week", [str(c.getCalendarDayType(d)) for d in c.getClass().forName("java.time.DayOfWeek").getEnumConstants()] )
    for e in c.getCalendarExceptions():
        r = e.getRecurring()
        print("  exc", e.getFromDate(), e.getToDate(), "working", e.getWorking(), e.getName(), "|", r)
    for e in c.getExpandedCalendarExceptions():
        print("     expanded", e.getFromDate(), e.getToDate(), e.getWorking())
    for w in c.getWorkWeeks():
        print("  week", w.getName(), w.getDateRange())

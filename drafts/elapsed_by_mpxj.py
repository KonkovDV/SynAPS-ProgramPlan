"""What MS Project files hold for elapsed durations and lags, by the reference library."""
import sys, jpype, mpxj
jpype.startJVM()
from java.time import LocalDateTime
from org.mpxj import ProjectFile, Duration, TimeUnit, RelationType, Relation, Priority
from org.mpxj.mspdi import MSPDIWriter
from org.mpxj.reader import UniversalProjectReader
p = ProjectFile(); p.addDefaultBaseCalendar()
p.setDefaultCalendar(p.getCalendars().get(0))
a = p.addTask(); a.setName("a"); a.setDuration(Duration.getInstance(10, TimeUnit.ELAPSED_DAYS)); a.setStart(LocalDateTime.of(2026,10,5,8,0)); a.setFinish(LocalDateTime.of(2026,10,15,8,0))
b = p.addTask(); b.setName("b"); b.setDuration(Duration.getInstance(10, TimeUnit.DAYS)); b.setStart(LocalDateTime.of(2026,10,26,8,0)); b.setFinish(LocalDateTime.of(2026,11,6,17,0))
b.addPredecessor(Relation.Builder().predecessorTask(a).type(RelationType.FINISH_START).lag(Duration.getInstance(10, TimeUnit.ELAPSED_DAYS)))
out = sys.argv[1]
MSPDIWriter().write(p, out)

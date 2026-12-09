"""Child process for the kill test: appends events until killed."""

import sys
from pathlib import Path

from gavel.core.events import EventLog

log = EventLog.create(Path(sys.argv[1]))
pad = "x" * 2048
for i in range(100_000):
    log.append("budget.tick", {"i": i, "pad": pad}, actor="harness", on_behalf_of="user:t")
    if i % 10 == 9:
        log.sync()
log.close()

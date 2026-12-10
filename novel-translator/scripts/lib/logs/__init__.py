"""Trace logs: two-tier JSONL events, the chapter report.md and the
project-wide HTML dashboard.

Facade re-exports for import convenience and API documentation only. Every
production caller and test resolves names on the defining submodule object
(logs.logger, logs.report, logs.shared, logs.dashboard, logs.dashboard.collect,
logs.dashboard.render); this facade is never a call site.
"""

from lib.logs.logger import index_line, log_event
from lib.logs.report import write_full_report
from lib.logs.dashboard import refresh, write_dashboard

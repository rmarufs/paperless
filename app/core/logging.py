import logging
from contextvars import ContextVar
from typing import Any

request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

_logging_configured = False


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get()
        return True


def configure_logging() -> None:
    global _logging_configured
    for logger_name in ("app", "app.access", "app.core.security"):
        logging.getLogger(logger_name).disabled = False

    if _logging_configured:
        return
    _logging_configured = True

    old_factory = logging.getLogRecordFactory()

    def _record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
        record = old_factory(*args, **kwargs)
        record.request_id = request_id_var.get()
        return record

    logging.setLogRecordFactory(_record_factory)

    root_logger = logging.getLogger()
    if not root_logger.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s request_id=%(request_id)s %(name)s %(message)s",
        )
    else:
        req_filter = RequestIdFilter()
        for handler in root_logger.handlers:
            handler.addFilter(req_filter)

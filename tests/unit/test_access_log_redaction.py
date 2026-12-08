"""uvicorn 访问日志不得带会话令牌。"""

from __future__ import annotations

import logging

from papernest.interfaces.api.security import (
    RedactTokenFilter,
    install_access_log_redaction,
    redact_token,
)


def test_redact_token_in_query() -> None:
    assert redact_token("/api/v1/jobs/j1/events?token=abc_DEF-1&after=3") == (
        "/api/v1/jobs/j1/events?token=REDACTED&after=3"
    )
    assert redact_token("/x?after=1&token=zzz") == "/x?after=1&token=REDACTED"
    assert redact_token("/api/v1/library") == "/api/v1/library"


def test_filter_rewrites_uvicorn_access_record_args() -> None:
    rec = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        "",
        0,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1", "GET", "/api/v1/jobs/j/events?token=SECRET", "1.1", 200),
        None,
    )
    assert RedactTokenFilter().filter(rec) is True
    assert "SECRET" not in rec.getMessage() and "token=REDACTED" in rec.getMessage()


def test_install_is_idempotent_and_applies_to_logger() -> None:
    lg = logging.getLogger("uvicorn.access")
    before = [f for f in lg.filters if isinstance(f, RedactTokenFilter)]
    try:
        install_access_log_redaction()
        install_access_log_redaction()
        mine = [f for f in lg.filters if isinstance(f, RedactTokenFilter)]
        assert len(mine) == max(1, len(before))
    finally:
        for f in [f for f in lg.filters if isinstance(f, RedactTokenFilter) and f not in before]:
            lg.removeFilter(f)

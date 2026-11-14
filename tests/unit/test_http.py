from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import pytest

from papernest.adapters.http import HttpClient
from papernest.core.errors import ErrorCode, PaperNestError
from tests.helpers.replay import SequenceTransport


class FakeClock:
    def __init__(self) -> None:
        self.t = 100.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


def make(
    transport: httpx.BaseTransport,
    clock: FakeClock,
    cache: Path | None = None,
    email: str = "",
) -> HttpClient:
    return HttpClient(
        cache_dir=cache,
        contact_email=email,
        transport=transport,
        clock=clock.now,
        sleep=clock.sleep,
    )


def ok() -> httpx.Response:
    return httpx.Response(200, json={"a": 1})


def test_user_agent_contact_from_config() -> None:
    clock = FakeClock()
    tr = SequenceTransport([ok()])
    make(tr, clock).get_json("https://api.crossref.org/x")
    ua = tr.requests[0].headers["user-agent"]
    assert ua.startswith("PaperNest/") and "mailto" not in ua
    tr2 = SequenceTransport([ok()])
    make(tr2, clock, email="someone@example.org").get_json("https://api.crossref.org/x")
    assert tr2.requests[0].headers["user-agent"].endswith("; mailto:someone@example.org")


def test_rate_limit_interval_per_host() -> None:
    clock = FakeClock()
    tr = SequenceTransport([ok(), ok(), ok()])
    c = make(tr, clock)
    c.get_json("https://api.crossref.org/a")
    c.get_json("https://api.crossref.org/b")
    assert clock.sleeps == [pytest.approx(0.2)]
    c.get_json("https://api.openalex.org/c")  # 另一主机不受影响
    assert len(clock.sleeps) == 1


def test_retry_after_429() -> None:
    clock = FakeClock()
    tr = SequenceTransport(
        [httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(503), ok()]
    )
    res = make(tr, clock).get_json("https://example.org/x")
    assert res.status == 200
    assert clock.sleeps == [7.0, 2.0]


def test_retries_exhausted_raises_without_email() -> None:
    clock = FakeClock()
    tr = SequenceTransport([httpx.Response(503)] * 4)
    c = make(tr, clock, email="someone@example.org")
    with pytest.raises(PaperNestError) as ei:
        c.get_json("https://api.crossref.org/x", {"mailto": "someone@example.org"})
    assert ei.value.code == ErrorCode.EXTERNAL_SERVICE
    assert ei.value.details == {"host": "api.crossref.org", "status": 503}
    assert "someone@example.org" not in ei.value.message
    assert clock.sleeps == [1.0, 2.0, 4.0]


def test_connection_error_retried() -> None:
    clock = FakeClock()

    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x", request=request)

    tr = SequenceTransport([boom, ok()])
    assert make(tr, clock).get_json("https://example.org/x").status == 200


def test_other_4xx_not_retried() -> None:
    clock = FakeClock()
    tr = SequenceTransport([httpx.Response(400)])
    with pytest.raises(PaperNestError):
        make(tr, clock).get_json("https://example.org/x")
    assert len(tr.requests) == 1


def test_404_returned_and_cached(tmp_path: Path) -> None:
    clock = FakeClock()
    tr = SequenceTransport([httpx.Response(404)])
    c = make(tr, clock, tmp_path)
    ttl = timedelta(days=1)
    r1 = c.get_json("https://example.org/x", cache_ttl=ttl)
    r2 = c.get_json("https://example.org/x", cache_ttl=ttl)
    assert (r1.status, r1.from_cache, r2.status, r2.from_cache) == (404, False, 404, True)
    assert len(tr.requests) == 1


def test_cache_hit_mailto_not_in_key_and_not_stored(tmp_path: Path) -> None:
    clock = FakeClock()
    tr = SequenceTransport([ok()])
    c = make(tr, clock, tmp_path)
    ttl = timedelta(days=1)
    c.get_json("https://example.org/x", {"q": "1", "mailto": "a@example.org"}, cache_ttl=ttl)
    r = c.get_json("https://example.org/x", {"q": "1", "mailto": "b@example.org"}, cache_ttl=ttl)
    assert r.from_cache and len(tr.requests) == 1
    files = list(tmp_path.rglob("*.json"))
    assert len(files) == 1
    assert files[0].relative_to(tmp_path).parts[0] == "example.org"
    assert "a@example.org" not in files[0].read_text(encoding="utf-8")


def test_no_ttl_no_cache(tmp_path: Path) -> None:
    clock = FakeClock()
    tr = SequenceTransport([ok(), ok()])
    c = make(tr, clock, tmp_path)
    c.get_json("https://example.org/x")
    c.get_json("https://example.org/x")
    assert len(tr.requests) == 2 and not list(tmp_path.rglob("*.json"))


def test_cache_expired_and_corrupt_are_misses(tmp_path: Path) -> None:
    clock = FakeClock()
    tr = SequenceTransport([ok(), ok(), ok()])
    c = make(tr, clock, tmp_path)
    ttl = timedelta(days=1)
    c.get_json("https://example.org/x", cache_ttl=ttl)
    f = next(tmp_path.rglob("*.json"))
    obj = json.loads(f.read_text(encoding="utf-8"))
    obj["fetched_at"] = (datetime.now() - timedelta(days=2)).isoformat()
    f.write_text(json.dumps(obj), encoding="utf-8")
    assert not c.get_json("https://example.org/x", cache_ttl=ttl).from_cache
    f.write_text("{not json", encoding="utf-8")
    assert not c.get_json("https://example.org/x", cache_ttl=ttl).from_cache
    assert len(tr.requests) == 3


def test_get_bytes_limit() -> None:
    clock = FakeClock()
    tr = SequenceTransport(
        [httpx.Response(200, content=b"x" * 10), httpx.Response(200, content=b"x" * 10)]
    )
    c = make(tr, clock)
    assert c.get_bytes("https://example.org/f", max_bytes=10).data == b"x" * 10
    with pytest.raises(PaperNestError):
        c.get_bytes("https://example.org/f", max_bytes=5)


def test_bad_json_is_external_error() -> None:
    clock = FakeClock()
    tr = SequenceTransport([httpx.Response(200, text="<html>")])
    with pytest.raises(PaperNestError):
        make(tr, clock).get_json("https://example.org/x")

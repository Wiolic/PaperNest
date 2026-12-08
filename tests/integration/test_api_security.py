from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest import __version__
from tests.integration.conftest import AUTH, BASE, PORT, TOKEN


def _code(resp) -> str:  # type: ignore[no-untyped-def]
    return resp.json()["error"]["code"]


def test_missing_token_401(anon: TestClient) -> None:
    resp = anon.get("/api/v1/library")
    assert resp.status_code == 401
    assert _code(resp) == "unauthorized"
    assert set(resp.json()["error"]) == {"code", "message", "details"}


def test_wrong_token_401(app: FastAPI) -> None:
    c = TestClient(app, base_url=BASE)
    for headers in (
        {"Authorization": "Bearer nope"},
        {"X-PaperNest-Token": "nope"},
        {"Authorization": f"Basic {TOKEN}"},
        {"X-PaperNest-Token": "令牌".encode()},  # 非 ASCII 不能让比较抛异常
    ):
        resp = c.get("/api/v1/library", headers=headers)
        assert resp.status_code == 401, headers


def test_both_token_headers_work(anon: TestClient) -> None:
    assert anon.get("/api/v1/library", headers=AUTH).status_code == 200
    assert anon.get("/api/v1/library", headers={"X-PaperNest-Token": TOKEN}).status_code == 200


def test_query_token_only_for_sse_path(anon: TestClient) -> None:
    # 普通路径不认 ?token=
    assert anon.get(f"/api/v1/library?token={TOKEN}").status_code == 401
    # 事件流路径（本段尚未实现）认令牌：通过校验后落到 404 而不是 401
    resp = anon.get(f"/api/v1/jobs/abc/events?token={TOKEN}")
    assert resp.status_code == 404
    assert anon.get("/api/v1/jobs/abc/events").status_code == 401


def test_unknown_api_path_needs_token(anon: TestClient, client: TestClient) -> None:
    assert anon.get("/api/v1/nope").status_code == 401
    assert client.get("/api/v1/nope").status_code == 404


def test_health_needs_no_token(anon: TestClient) -> None:
    resp = anon.get("/api/v1/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "version": __version__}


@pytest.mark.parametrize("host", ["evil.com:8765", "127.0.0.1:9999", "localhost", "127.0.0.1"])
def test_bad_host_421(app: FastAPI, host: str) -> None:
    c = TestClient(app, base_url=BASE)
    for path in ("/api/v1/health", "/api/v1/library", "/", "/assets/app.js"):
        resp = c.get(path, headers={**AUTH, "Host": host})
        assert resp.status_code == 421, (path, host)
        assert _code(resp) == "bad_host"


@pytest.mark.parametrize("host", [f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"[::1]:{PORT}"])
def test_good_hosts(app: FastAPI, host: str) -> None:
    c = TestClient(app, base_url=BASE)
    assert c.get("/api/v1/library", headers={**AUTH, "Host": host}).status_code == 200


def test_bad_host_checked_before_token(app: FastAPI) -> None:
    resp = TestClient(app, base_url=BASE).get("/api/v1/library", headers={"Host": "evil.com:8765"})
    assert resp.status_code == 421


def test_no_cors_headers(client: TestClient) -> None:
    resp = client.get("/api/v1/library", headers={"Origin": "http://evil.com"})
    assert "access-control-allow-origin" not in resp.headers
    pre = client.options(
        "/api/v1/library",
        headers={"Origin": "http://evil.com", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in pre.headers


def test_openapi_requires_token(anon: TestClient, client: TestClient) -> None:
    assert anon.get("/api/v1/openapi.json").status_code == 401
    resp = client.get("/api/v1/openapi.json")
    assert resp.status_code == 200
    assert "/api/v1/papers/{ck}" in resp.json()["paths"]


def test_index_token_injected(anon: TestClient) -> None:
    for path in ("/", "/index.html"):
        resp = anon.get(path)
        assert resp.status_code == 200
        assert f'<meta name="papernest-token" content="{TOKEN}" />' in resp.text
        assert "<!-- papernest-token -->" not in resp.text
        assert resp.headers["cache-control"] == "no-store"
    assert anon.get("/assets/app.js").text == "console.log(1)"


def test_index_token_inserted_without_placeholder(anon: TestClient, web_dist: Path) -> None:
    (web_dist / "index.html").write_text(
        "<!doctype html><html><head><title>t</title></head><body></body></html>", encoding="utf-8"
    )
    text = anon.get("/").text
    assert f'content="{TOKEN}"' in text
    assert text.index("papernest-token") < text.index("</head>")


def test_spa_routes_fall_back_to_index(anon: TestClient) -> None:
    for path in ("/library", "/settings/key", "/ingest/review/abc", "/library/"):
        resp = anon.get(path)
        assert resp.status_code == 200, path
        assert f'content="{TOKEN}"' in resp.text
        assert resp.headers["cache-control"] == "no-store"
    assert anon.get("/assets/missing.js").status_code == 404
    assert anon.get("/favicon.ico").status_code == 404

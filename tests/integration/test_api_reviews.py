from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

from papernest.core.library import sha256_file
from papernest.core.state import ReviewItem


def _err(resp: Any) -> dict[str, Any]:
    return resp.json()["error"]  # type: ignore[no-any-return]


def _add_item(app: FastAPI, kind: str = "needs_ocr", name: str = "scan.pdf") -> ReviewItem:
    """在 inbox 里放一个文件并建一个指向它的审核条目（不经过 LLM）。"""
    lib: Path = app.state.library_path
    inbox = lib / "inbox"
    inbox.mkdir(exist_ok=True)
    f = inbox / name
    f.write_bytes(b"%PDF-1.4 scanned " + name.encode())
    payload = {
        "source": {"path": str(f), "sha256": sha256_file(f), "original_name": name},
        "job_id": None,
        "extract_ref": None,
        "resolved": None,
        "si": [],
        "message": "扫描版",
        "pages": 3,
        "chars": 10,
    }
    return app.state.ctx.state.review_add(kind, payload)  # type: ignore[arg-type]


def test_list_and_show(client: TestClient, app: FastAPI) -> None:
    a = _add_item(app, name="a.pdf")
    _add_item(app, kind="non_journal", name="b.pdf")
    items = client.get("/api/v1/reviews").json()
    assert len(items) == 2
    only = client.get("/api/v1/reviews", params={"kind": "needs_ocr"}).json()
    assert [i["id"] for i in only] == [a.id]
    detail = client.get(f"/api/v1/reviews/{a.id}").json()
    assert detail["id"] == a.id and detail["status"] == "open"
    assert detail["actions"] == ["skip", "keep", "exclude"]
    assert detail["payload"]["message"] == "扫描版"


def test_list_bad_filters_422(client: TestClient) -> None:
    for params in ({"status": "weird"}, {"kind": "nope"}):
        resp = client.get("/api/v1/reviews", params=params)
        assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"


def test_show_missing_404(client: TestClient) -> None:
    resp = client.get("/api/v1/reviews/nope")
    assert resp.status_code == 404 and _err(resp)["code"] == "review_not_found"


def test_resolve_skip_closes_item_and_trashes_source(client: TestClient, app: FastAPI) -> None:
    item = _add_item(app)
    src = Path(item.payload["source"]["path"])
    resp = client.post(f"/api/v1/reviews/{item.id}/resolve", json={"action": "skip"})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["item"]["status"] == "resolved" and body["item"]["decided_by"] == "user:web"
    assert body["item"]["decision"] == {"action": "skip"}
    assert not src.exists()
    assert client.get("/api/v1/reviews").json() == []
    assert len(client.get("/api/v1/reviews", params={"status": "all"}).json()) == 1


def test_resolve_keep_dismisses(client: TestClient, app: FastAPI) -> None:
    item = _add_item(app)
    resp = client.post(f"/api/v1/reviews/{item.id}/resolve", json={"action": "keep"})
    assert resp.status_code == 200 and resp.json()["item"]["status"] == "dismissed"
    assert Path(item.payload["source"]["path"]).exists()


def test_resolve_errors(client: TestClient, app: FastAPI) -> None:
    item = _add_item(app)
    url = f"/api/v1/reviews/{item.id}/resolve"
    # 判别联合之外的 action、缺必填字段、多余字段：请求体校验就拒绝
    for bad in ({"action": "explode"}, {"action": "bind"}, {"action": "skip", "x": 1}, {}):
        resp = client.post(url, json=bad)
        assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument", bad
    # 合法的 action 但不适用于这个类型：服务层拒绝
    resp = client.post(url, json={"action": "bind", "citekey": "x"})
    assert resp.status_code == 422 and _err(resp)["code"] == "invalid_argument"
    assert client.get(f"/api/v1/reviews/{item.id}").json()["status"] == "open"
    # 不存在
    resp = client.post("/api/v1/reviews/nope/resolve", json={"action": "skip"})
    assert resp.status_code == 404 and _err(resp)["code"] == "review_not_found"
    # 已关闭
    assert client.post(url, json={"action": "skip"}).status_code == 200
    resp = client.post(url, json={"action": "skip"})
    assert resp.status_code == 409 and _err(resp)["code"] == "review_closed"


def test_resolve_source_missing_keeps_open(client: TestClient, app: FastAPI) -> None:
    item = _add_item(app, kind="non_journal")
    Path(item.payload["source"]["path"]).unlink()
    resp = client.post(f"/api/v1/reviews/{item.id}/resolve", json={"action": "ingest"})
    assert resp.status_code == 404 and _err(resp)["code"] == "source_missing"
    assert client.get(f"/api/v1/reviews/{item.id}").json()["status"] == "open"


def test_resolve_openapi_shows_discriminated_union(client: TestClient) -> None:
    spec = client.get("/api/v1/openapi.json").json()
    schema = spec["paths"]["/api/v1/reviews/{item_id}/resolve"]["post"]["requestBody"]["content"][
        "application/json"
    ]["schema"]
    assert schema["discriminator"]["propertyName"] == "action"
    assert len(schema["oneOf"]) >= 8


def test_reviews_require_token(anon: TestClient) -> None:
    assert anon.get("/api/v1/reviews").status_code == 401
    assert anon.post("/api/v1/reviews/x/resolve", json={"action": "skip"}).status_code == 401

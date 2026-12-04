"""REST 维护：每个操作 plan 不改库、apply 生效；超过 5 项无 confirm 报 422 且库不动。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from tests.helpers.maint import NEW, OTHER, X2, X, note_citekeys, put_inbox, set_characterization
from tests.helpers.mcp_env import library_digest

M = "/api/v1/maintenance"


def test_delete_plan_apply(client: TestClient, small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    plan = client.post(f"{M}/delete/plan", json={"citekeys": [OTHER]})
    assert plan.status_code == 200, plan.text
    assert plan.json()["citekeys"] == [OTHER] and plan.json()["needs_confirmation"] is False
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/delete/apply", json={"citekeys": [OTHER]})
    assert res.status_code == 200, res.text
    assert res.json()["deleted"] == [OTHER] and res.json()["trash_id"]
    assert not (small_lib_path / "notes" / f"{OTHER}.md").exists()


def test_delete_over_five_requires_confirm(client: TestClient, small_lib_path: Path) -> None:
    cks = note_citekeys(small_lib_path)[:6]
    assert client.post(f"{M}/delete/plan", json={"citekeys": cks}).json()["needs_confirmation"]
    before = library_digest(small_lib_path)
    res = client.post(f"{M}/delete/apply", json={"citekeys": cks})
    assert res.status_code == 409
    assert res.json()["error"]["code"] == "confirmation_required"
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/delete/apply", json={"citekeys": cks, "confirm": True})
    assert res.status_code == 200, res.text
    assert sorted(res.json()["deleted"]) == sorted(cks)


def test_delete_unknown_is_404(client: TestClient) -> None:
    res = client.post(f"{M}/delete/plan", json={"citekeys": ["2099-No-Such"]})
    assert res.status_code == 404 and res.json()["error"]["code"] == "citekey_not_found"


def test_rename_plan_apply(client: TestClient, small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    body = {"old": X, "new": NEW}
    plan = client.post(f"{M}/rename/plan", json=body)
    assert plan.status_code == 200 and plan.json()["renames"][0]["new"] == NEW
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/rename/apply", json=body)
    assert res.status_code == 200 and res.json()["renamed"] == [{"old": X, "new": NEW}]
    assert (small_lib_path / "notes" / f"{NEW}.md").is_file()
    clash = client.post(f"{M}/rename/plan", json={"old": OTHER, "new": X2})
    assert clash.status_code == 409 and clash.json()["error"]["code"] == "citekey_exists"


def test_merge_plan_apply(client: TestClient, small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    body = {"winner": X, "loser": X2}
    plan = client.post(f"{M}/merge/plan", json=body)
    assert plan.status_code == 200 and plan.json()["loser"] == X2
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/merge/apply", json=body)
    assert res.status_code == 200 and res.json()["trash_id"]
    assert not (small_lib_path / "notes" / f"{X2}.md").exists()


def test_rename_journal_abbr_plan_apply(client: TestClient, small_lib_path: Path) -> None:
    before = library_digest(small_lib_path)
    body = {"old_abbr": "JACS", "new_abbr": "JAmChemSoc"}
    plan = client.post(f"{M}/rename-journal-abbr/plan", json=body)
    assert plan.status_code == 200 and plan.json()["vocab"]["new_abbr"] == "JAmChemSoc"
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/rename-journal-abbr/apply", json=body)
    assert res.status_code == 200 and res.json()["vocab_changed"] is True
    assert (small_lib_path / "notes" / "2023-JAmChemSoc-Nickel-Catalyst-Selective.md").is_file()
    bad = client.post(f"{M}/rename-journal-abbr/plan", json={"old_abbr": "Nope", "new_abbr": "Foo"})
    assert bad.status_code == 422


def test_normalize_characterization_plan_apply(client: TestClient, small_lib_path: Path) -> None:
    set_characterization(small_lib_path, X, ["xrd"], [])
    before = library_digest(small_lib_path)
    body = {"selection": {"citekeys": [X]}}
    plan = client.post(f"{M}/normalize-characterization/plan", json=body)
    assert plan.status_code == 200, plan.text
    assert [e["citekey"] for e in plan.json()["edits"]] == [X]
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/normalize-characterization/apply", json=body)
    assert res.status_code == 200 and res.json()["changed"] == [X]
    # 空请求体 = 全库
    assert client.post(f"{M}/normalize-characterization/plan", json={}).status_code == 200


def test_clear_inbox_plan_apply_and_confirm(client: TestClient, small_lib_path: Path) -> None:
    files = put_inbox(small_lib_path, 6)
    before = library_digest(small_lib_path)
    plan = client.post(f"{M}/clear-inbox/plan", json={})
    assert plan.status_code == 200 and plan.json()["needs_confirmation"] is True
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/clear-inbox/apply", json={})
    assert res.status_code == 409 and res.json()["error"]["code"] == "confirmation_required"
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/clear-inbox/apply", json={"confirm": True})
    assert res.status_code == 200 and len(res.json()["moved"]) == 6
    assert not any(f.exists() for f in files)


def test_trash_list_and_restore(client: TestClient, small_lib_path: Path) -> None:
    assert client.get(f"{M}/trash").json() == []
    deleted = client.post(f"{M}/delete/apply", json={"citekeys": [OTHER]}).json()
    entries = client.get(f"{M}/trash").json()
    assert [e["trash_id"] for e in entries] == [deleted["trash_id"]]
    assert f"notes/{OTHER}.md" in entries[0]["files"]
    body = {"trash_id": deleted["trash_id"]}
    before = library_digest(small_lib_path)
    plan = client.post(f"{M}/restore/plan", json=body)
    assert plan.status_code == 200 and plan.json()["conflicts"] == []
    assert library_digest(small_lib_path) == before
    res = client.post(f"{M}/restore/apply", json=body)
    assert res.status_code == 200 and f"notes/{OTHER}.md" in res.json()["restored"]
    assert (small_lib_path / "notes" / f"{OTHER}.md").is_file()


def test_requires_token(anon: TestClient) -> None:
    assert anon.get(f"{M}/trash").status_code == 401
    assert anon.post(f"{M}/delete/apply", json={"citekeys": [OTHER]}).status_code == 401

from __future__ import annotations

import hashlib
import json
from functools import partial
from pathlib import Path

import httpx
import keyring
import pytest
from typer.testing import CliRunner

from papernest.adapters.http import HttpClient
from papernest.interfaces.cli.main import app
from tests.helpers.minipdf import write_pdf
from tests.helpers.replay import SequenceTransport, load_replay
from tests.unit.test_secrets import MemoryKeyring

runner = CliRunner()


def run(*args: str, input: str | None = None) -> tuple[int, str]:
    r = runner.invoke(app, list(args), input=input)
    return r.exit_code, r.stdout


def _patch_http(monkeypatch: pytest.MonkeyPatch, transport: httpx.BaseTransport) -> None:
    factory = partial(HttpClient, transport=transport, sleep=lambda s: None)
    monkeypatch.setattr("papernest.services.context.HttpClient", factory)
    monkeypatch.setattr("papernest.interfaces.cli.commands.debug.HttpClient", factory)


@pytest.fixture(autouse=True)
def _env(monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    monkeypatch.delenv("PAPERNEST_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PAPERNEST_LIBRARY", raising=False)
    old = keyring.get_keyring()
    keyring.set_keyring(MemoryKeyring())
    yield
    keyring.set_keyring(old)


def _snapshot(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file() and ".papernest" not in p.parts
    }


def test_key_commands() -> None:
    code, out = run("config", "key-status", "--json")
    assert code == 0 and json.loads(out) == {"source": "none"}
    code, _ = run("config", "set-key", input="sk-test-abc123\n")
    assert code == 0
    code, out = run("config", "key-status", "--json")
    assert json.loads(out) == {"source": "keyring"}
    assert "sk-test-abc123" not in out
    code, _ = run("config", "delete-key")
    assert code == 0
    assert json.loads(run("config", "key-status", "--json")[1]) == {"source": "none"}
    code, out = run("config", "set-key", "--json", input="\n")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"


def test_key_status_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERNEST_LLM_API_KEY", "sk-env")
    assert json.loads(run("config", "key-status", "--json")[1]) == {"source": "env"}


def test_debug_pdf_text(tmp_path: Path) -> None:
    pdf = write_pdf(tmp_path / "s.pdf", ["Hello sample text " * 5, ""])
    code, out = run("debug", "pdf-text", str(pdf), "--json")
    d = json.loads(out)
    assert code == 0 and d["page_count"] == 2 and d["is_scanned"] is False
    assert d["char_count"] == len(("Hello sample text " * 5).strip()) and "Hello" in d["head"]
    code, out = run("debug", "pdf-text", str(pdf), "--pages", "1", "--max-chars", "10", "--json")
    assert json.loads(out)["truncated"] is True
    code, out = run("debug", "pdf-text", str(tmp_path / "x.doc"), "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "not_supported"


def test_debug_crossref(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_http(monkeypatch, load_replay("crossref"))
    code, out = run("debug", "crossref", "--doi", "10.5555/abc.2024.001", "--json")
    d = json.loads(out)
    assert code == 0 and d["found"] and d["work"]["volume"] == "12"
    code, out = run("debug", "crossref", "--title", "Hybrid Membrane Design for Electrolysis")
    assert code == 0 and "12 / 3 / 101-110" in out
    assert run("debug", "crossref")[0] == 1


def test_debug_unpaywall_needs_email(small_lib_path: Path) -> None:
    code, out = run("debug", "unpaywall", "10.5555/x", "--library", str(small_lib_path), "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "credentials_missing"


def test_debug_llm_without_key() -> None:
    code, out = run("debug", "llm", "ok", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "credentials_missing"
    assert run("debug", "llm", "ok", "--tier", "bogus", "--json")[0] == 1


def test_usage_empty_and_bad_date(small_lib_path: Path) -> None:
    code, out = run("usage", "--library", str(small_lib_path), "--json")
    assert code == 0 and json.loads(out) == []
    code, out = run("usage", "--library", str(small_lib_path), "--since", "yesterday", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"


def test_enrich_offline_every_paper_network_error_and_files_unchanged(
    small_lib_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    _patch_http(monkeypatch, SequenceTransport([refuse] * 500))
    before = _snapshot(small_lib_path)
    code, out = run("--library", str(small_lib_path), "paper", "enrich", "--all", "--json")
    assert code == 0
    skipped = json.loads(out)["plan"]["skipped"]
    reasons = {s["reason"] for s in skipped}
    assert reasons <= {"network_error", "no_doi", "note_invalid"} and "network_error" in reasons
    assert _snapshot(small_lib_path) == before


def test_enrich_argument_check(small_lib_path: Path) -> None:
    code, out = run("--library", str(small_lib_path), "paper", "enrich", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"
    code, _ = run("--library", str(small_lib_path), "paper", "enrich", "X", "--all", "--json")
    assert code == 1


def test_enrich_preview_then_apply(small_lib_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    replay = [
        {
            "request": {
                "method": "GET",
                "url": "https://api.crossref.org/works/10.1000/fix.0009",
                "params": {},
            },
            "response": {
                "status": 200,
                "json": {
                    "message": {
                        "DOI": "10.1000/fix.0009",
                        "type": "journal-article",
                        "title": ["Solid-state battery interfaces"],
                        "volume": "7",
                        "issue": "2",
                        "page": "1-9",
                    }
                },
            },
        }
    ]
    from tests.helpers.replay import ReplayTransport

    _patch_http(monkeypatch, ReplayTransport(replay))
    ck = "2020-NatEnergy-Solid-State-Battery"
    lib = str(small_lib_path)
    note = small_lib_path / "notes" / f"{ck}.md"
    before = note.read_bytes()
    code, out = run("--library", lib, "paper", "enrich", ck, "--json")
    assert code == 0 and json.loads(out)["plan"]["changes"][0]["fields"]["pages"] == [None, "1-9"]
    assert note.read_bytes() == before  # 预览不写
    code, out = run("--library", lib, "paper", "enrich", ck, "--apply", "--json")
    d = json.loads(out)
    assert code == 0 and d["result"]["written"] == [ck]
    assert "pages: 1-9" in note.read_text(encoding="utf-8")
    code, out = run("--library", lib, "paper", "show", ck, "--json")
    assert json.loads(out)["paper"]["volume"] == "7"

"""services/settings 与 config library-*/profile、vocab 命令。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from papernest.core.errors import PaperNestError
from papernest.interfaces.cli.main import app
from papernest.services import settings
from papernest.services.context import ServiceContext

runner = CliRunner()


@pytest.fixture
def ctx(small_lib_path: Path) -> Iterator[ServiceContext]:
    c = ServiceContext.open(small_lib_path)
    yield c
    c.close()


def _snap(path: Path) -> tuple[bytes, int]:
    return path.read_bytes(), path.stat().st_mtime_ns


def _err(fn, *args) -> str:  # type: ignore[no-untyped-def]
    with pytest.raises(PaperNestError) as e:
        fn(*args)
    return e.value.code


# ---- 库配置 ----


def test_show_library_config(ctx: ServiceContext) -> None:
    info = settings.show_library_config(ctx)
    assert info.config["llm"]["max_concurrency"] == 4 and "library" in info.config


def test_library_config_plan_does_not_write(ctx: ServiceContext) -> None:
    toml = ctx.library.root / "papernest.toml"
    before = _snap(toml)
    plan = settings.plan_set_library_config(ctx, "llm.max_concurrency", "8")
    assert plan.changed and plan.old_value == 4 and plan.new_value == 8 and not plan.applied
    assert "-max_concurrency = 4" in plan.diff and "+max_concurrency = 8" in plan.diff
    assert _snap(toml) == before
    assert ctx.library.config.llm.max_concurrency == 4


def test_library_config_apply_types(ctx: ServiceContext) -> None:
    done = settings.apply_set_library_config(ctx, "llm.max_concurrency", "8")
    assert done.applied and ctx.library.config.llm.max_concurrency == 8
    settings.apply_set_library_config(ctx, "ingest.skip_non_journal", "false")
    settings.apply_set_library_config(ctx, "ingest.title_duplicate_threshold", "0.8")
    settings.apply_set_library_config(ctx, "ingest.exclude_folder_names", '["a", "b"]')
    settings.apply_set_library_config(ctx, "network.contact_email", "me@example.org")
    settings.apply_set_library_config(ctx, "llm.model_extract", "123")  # 字符串字段不按 JSON 解析
    # 重新从磁盘打开应得到同样的值
    again = ServiceContext.open(ctx.library.root)
    try:
        c = again.library.config
        assert c.llm.max_concurrency == 8 and c.ingest.skip_non_journal is False
        assert c.ingest.title_duplicate_threshold == 0.8
        assert c.ingest.exclude_folder_names == ["a", "b"]
        assert c.network.contact_email == "me@example.org" and c.llm.model_extract == "123"
    finally:
        again.close()
    raw = (ctx.library.root / "papernest.toml").read_bytes()
    assert b"\r" not in raw
    noop = settings.apply_set_library_config(ctx, "llm.max_concurrency", "8")
    assert not noop.changed and noop.applied


def test_library_config_rejections(ctx: ServiceContext) -> None:
    toml = ctx.library.root / "papernest.toml"
    before = _snap(toml)
    for key in (
        "library.format_version",
        "library.name",
        "llm",
        "llm.",
        "llm.nope",
        "nope.x",
        "llm.a.b",
    ):
        assert _err(settings.plan_set_library_config, ctx, key, "1") == "invalid_argument", key
        assert _err(settings.apply_set_library_config, ctx, key, "1") == "invalid_argument", key
    for key, value in (
        ("llm.max_concurrency", "abc"),
        ("llm.max_concurrency", "4.5"),
        ("ingest.skip_non_journal", "maybe"),
        ("ingest.exclude_folder_names", "not-a-list"),
        ("note.sections", "[1]"),
    ):
        assert _err(settings.apply_set_library_config, ctx, key, value) == "config_invalid", key
    assert _snap(toml) == before


# ---- profile ----


def test_profile_roundtrip(ctx: ServiceContext) -> None:
    p = ctx.library.root / "profile.md"
    before = _snap(p)
    shown = settings.show_profile(ctx)
    assert shown.exists and shown.text
    plan = settings.plan_set_profile(ctx, "# 新课题\r\n\r\n内容\r\n")
    assert plan.changed and not plan.applied and "+# 新课题" in plan.diff
    assert _snap(p) == before
    done = settings.apply_set_profile(ctx, "# 新课题\r\n\r\n内容\r\n")
    assert done.applied and p.read_bytes() == "# 新课题\n\n内容\n".encode()
    assert not settings.plan_set_profile(ctx, "# 新课题\n\n内容\n").changed


def test_profile_missing_file(ctx: ServiceContext) -> None:
    (ctx.library.root / "profile.md").unlink()
    s = settings.show_profile(ctx)
    assert not s.exists and s.text == ""
    settings.apply_set_profile(ctx, "x\n")
    assert settings.show_profile(ctx).text == "x\n"


# ---- 词表 ----


def test_vocab_show_and_names(ctx: ServiceContext) -> None:
    assert "电池" in settings.show_vocab(ctx, "tags").text
    assert settings.show_vocab(ctx, "tags.yaml").name == "tags.yaml"
    for bad in ("nope", "../profile", "tags.yml", ""):
        assert _err(settings.show_vocab, ctx, bad) == "invalid_argument", bad
        assert _err(settings.plan_set_vocab, ctx, bad, "tags: []\n") == "invalid_argument", bad


def test_vocab_set_rejects_bad_content_and_keeps_file(ctx: ServiceContext) -> None:
    f = ctx.library.root / "vocab" / "tags.yaml"
    before = _snap(f)
    bad = [
        "tags: [unclosed\n  - x: : :",  # 坏 YAML
        "- just\n- a list\n",  # 顶层不是映射
        "tag: []\n",  # 键名写错
        "tags:\n  - name: 1\n    aliases: not-a-list\n",  # 条目不合法
        "tags: oops\n",
    ]
    for text in bad:
        assert _err(settings.plan_set_vocab, ctx, "tags", text) == "config_invalid", text
        assert _err(settings.apply_set_vocab, ctx, "tags", text) == "config_invalid", text
        assert _snap(f) == before


def test_vocab_yaml_error_carries_line(ctx: ServiceContext) -> None:
    with pytest.raises(PaperNestError) as e:
        settings.plan_set_vocab(ctx, "tags", "tags:\n  - name: ok\n  - [unclosed\n")
    assert e.value.code == "config_invalid"
    assert isinstance(e.value.details.get("line"), int) and e.value.details["line"] >= 1
    with pytest.raises(PaperNestError) as e2:
        settings.plan_set_vocab(ctx, "tags", "tag: []\n")  # 结构性错误无行号
    assert "line" not in e2.value.details


def test_vocab_set_plan_then_apply_triggers_reparse(ctx: ServiceContext) -> None:
    f = ctx.library.root / "vocab" / "tags.yaml"
    ctx.index.sync()
    assert ctx.index.sync().added == [] and ctx.index.sync().updated == []
    new_text = f.read_text(encoding="utf-8") + "- name: 新标签\n  aliases: []\n"
    before = _snap(f)
    plan = settings.plan_set_vocab(ctx, "tags", new_text.replace("\n", "\r\n"))
    assert plan.changed and "+- name: 新标签" in plan.diff and not plan.applied
    assert _snap(f) == before
    # 内容相同则无变化
    assert not settings.plan_set_vocab(ctx, "tags", f.read_text(encoding="utf-8")).changed
    done = settings.apply_set_vocab(ctx, "tags", new_text)
    assert done.applied and f.read_text(encoding="utf-8") == new_text
    assert b"\r" not in f.read_bytes()
    assert any(t.name == "新标签" for t in ctx.vocab.tags)
    # vocab_hash 变了，下次 sync 重解析所有笔记
    report = ctx.index.sync()
    assert len(report.updated) == 12
    assert ctx.index.sync().updated == []


# ---- 用量 ----


def test_usage_summary(ctx: ServiceContext) -> None:
    assert settings.usage_summary(ctx) == []
    ctx.state.usage_add(
        at=datetime(2026, 1, 2, 3, 4, 5),
        job_id=None,
        tier="extract",
        model="m",
        prompt_tokens=10,
        completion_tokens=5,
    )
    rows = settings.usage_summary(ctx)
    assert len(rows) == 1 and rows[0].calls == 1 and rows[0].prompt_tokens == 10
    assert settings.usage_summary(ctx, datetime(2026, 2, 1)) == []


# ---- CLI ----


def _run(lib: Path, *args: str) -> tuple[int, str]:
    r = runner.invoke(app, ["--library", str(lib), *args])
    return r.exit_code, r.stdout


def test_cli_library_show_and_set(small_lib_path: Path) -> None:
    code, out = _run(small_lib_path, "config", "library-show", "--json")
    assert code == 0 and json.loads(out)["config"]["llm"]["max_concurrency"] == 4
    code, out = _run(small_lib_path, "config", "library-show")
    assert code == 0 and "[llm]" in out
    toml = small_lib_path / "papernest.toml"
    before = _snap(toml)
    code, out = _run(small_lib_path, "config", "library-set", "llm.max_concurrency", "6", "--json")
    d = json.loads(out)
    assert code == 0 and d["changed"] and not d["applied"] and _snap(toml) == before
    code, out = _run(small_lib_path, "config", "library-set", "llm.max_concurrency", "6")
    assert code == 0 and "--apply" in out and _snap(toml) == before
    code, out = _run(
        small_lib_path, "config", "library-set", "llm.max_concurrency", "6", "--apply", "--json"
    )
    assert code == 0 and json.loads(out)["applied"] is True
    assert "max_concurrency = 6" in toml.read_text(encoding="utf-8")
    code, out = _run(
        small_lib_path, "config", "library-set", "library.format_version", "2", "--json"
    )
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"
    code, out = _run(small_lib_path, "config", "library-set", "llm.max_concurrency", "x", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "config_invalid"
    code, _ = _run(small_lib_path, "config", "library-set", "llm.nope", "1")
    assert code == 1


def test_cli_profile(small_lib_path: Path, tmp_path: Path) -> None:
    p = small_lib_path / "profile.md"
    code, out = _run(small_lib_path, "config", "profile", "--json")
    assert code == 0 and json.loads(out)["text"] == p.read_text(encoding="utf-8")
    edit = tmp_path / "p.md"
    edit.write_text("# 改过的\n", encoding="utf-8")
    before = _snap(p)
    code, out = _run(small_lib_path, "config", "profile", "--edit-file", str(edit), "--json")
    assert code == 0 and json.loads(out)["changed"] and _snap(p) == before
    code, out = _run(small_lib_path, "config", "profile", "--edit-file", str(edit))
    assert code == 0 and "--apply" in out and _snap(p) == before
    code, _ = _run(small_lib_path, "config", "profile", "--edit-file", str(edit), "--apply")
    assert code == 0 and p.read_text(encoding="utf-8") == "# 改过的\n"
    code, out = _run(small_lib_path, "config", "profile", "--apply", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"
    code, out = _run(
        small_lib_path, "config", "profile", "--edit-file", str(tmp_path / "x"), "--json"
    )
    assert code == 1 and json.loads(out)["error"]["code"] == "source_missing"


def test_cli_vocab(small_lib_path: Path, tmp_path: Path) -> None:
    f = small_lib_path / "vocab" / "journals.yaml"
    code, out = _run(small_lib_path, "vocab", "show", "journals", "--json")
    assert code == 0 and json.loads(out)["text"] == f.read_text(encoding="utf-8")
    code, out = _run(small_lib_path, "vocab", "show", "nope", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"
    bad = tmp_path / "bad.yaml"
    bad.write_text("journals: [unclosed\n", encoding="utf-8")
    before = _snap(f)
    code, out = _run(small_lib_path, "vocab", "set", "journals", str(bad), "--apply", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "config_invalid"
    assert _snap(f) == before
    good = tmp_path / "good.yaml"
    good.write_text(f.read_text(encoding="utf-8") + "- name: Joule X\n  abbr: JX\n", "utf-8")
    code, out = _run(small_lib_path, "vocab", "set", "journals", str(good), "--json")
    assert code == 0 and json.loads(out)["changed"] and _snap(f) == before
    code, out = _run(small_lib_path, "vocab", "set", "journals", str(good), "--apply")
    assert code == 0 and "Joule X" in f.read_text(encoding="utf-8")
    code, out = _run(small_lib_path, "vocab", "set", "journals", str(good), "--apply")
    assert code == 0 and "无变化" in out


def test_cli_usage_via_service(small_lib_path: Path) -> None:
    code, out = _run(small_lib_path, "usage", "--json")
    assert code == 0 and json.loads(out) == []
    code, out = _run(small_lib_path, "usage", "--since", "bad", "--json")
    assert code == 1 and json.loads(out)["error"]["code"] == "invalid_argument"


# ---- discovery 词表 ----


_DISC_OK = "fields:\n  - name: 测试领域\n    queries: [a, b]\n    journals: top\n"


def test_discovery_show_missing_and_existing(ctx: ServiceContext) -> None:
    assert "虚构催化剂" in settings.show_vocab(ctx, "discovery").text
    f = ctx.library.root / "vocab" / "discovery.yaml"
    f.unlink()
    s = settings.show_vocab(ctx, "discovery.yaml")
    assert not s.exists and s.text == "fields: []\n"


def test_discovery_plan_and_apply(ctx: ServiceContext) -> None:
    f = ctx.library.root / "vocab" / "discovery.yaml"
    before = f.read_bytes()
    plan = settings.plan_set_vocab(ctx, "discovery", _DISC_OK)
    assert plan.changed and "测试领域" in plan.diff and not plan.applied
    assert f.read_bytes() == before
    res = settings.apply_set_vocab(ctx, "discovery", _DISC_OK)
    assert res.applied
    assert "测试领域" in f.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "bad",
    [
        "fields: [unclosed",
        "- a\n- b\n",
        "fields:\n  - name: x\n    queries: []\n    journals: top\n",
        "fields:\n  - name: x\n    queries: [a]\n    journals: top\n    categories:\n"
        "      - {name: Unclear, pattern: x}\n",
        "fields:\n  - {name: x, queries: [a], journals: top}\n"
        "  - {name: x, queries: [a], journals: top}\n",
        "bogus: 1\n",
    ],
)
def test_discovery_rejects_invalid(ctx: ServiceContext, bad: str) -> None:
    f = ctx.library.root / "vocab" / "discovery.yaml"
    before = _snap(f)
    assert _err(settings.plan_set_vocab, ctx, "discovery", bad) == "config_invalid"
    assert _err(settings.apply_set_vocab, ctx, "discovery", bad) == "config_invalid"
    assert _snap(f) == before


def test_config_discovery_section_editable(ctx: ServiceContext) -> None:
    ch = settings.plan_set_library_config(ctx, "discovery.overlap_days", "30")
    assert ch.old_value == 60 and ch.new_value == 30 and "overlap_days = 30" in ch.diff
    settings.apply_set_library_config(ctx, "discovery.overlap_days", "30")
    assert ctx.library.config.discovery.overlap_days == 30


def test_library_config_word_section(ctx: ServiceContext) -> None:
    settings.apply_set_library_config(ctx, "word.cite_position", "after_punct")
    settings.apply_set_library_config(ctx, "word.bibliography_heading", "参考文献")
    assert ctx.library.config.word.cite_position == "after_punct"
    assert settings.show_library_config(ctx).config["word"]["bibliography_heading"] == "参考文献"

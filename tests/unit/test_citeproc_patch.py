"""citeproc-py Group 补丁（services/word/citeproc_patch）：补丁前后行为、版本守卫、幂等。"""

from __future__ import annotations

import importlib.metadata
import logging
import subprocess
import sys
from pathlib import Path

import pytest
from citeproc import model

from papernest.services.word import citeproc_patch

# group 内一个常量 + 一个 choose；choose 的两个分支引用 medium / URL / DOI，条目一个都没有。
# 按 CSL 规范没有分支被执行 → 组内未调用变量 → 保留 "[M]"。
STYLE = """<?xml version="1.0" encoding="utf-8"?>
<style xmlns="http://purl.org/net/xbiblio/csl" class="in-text" version="1.0">
  <info><title>t</title><id>t</id><updated>2020-01-01T00:00:00+00:00</updated></info>
  <macro name="medium-id">
    <choose>
      <if variable="medium"><text variable="medium"/></if>
      <else-if variable="URL DOI" match="any"><text value="OL"/></else-if>
    </choose>
  </macro>
  <citation><layout><text variable="title"/></layout></citation>
  <bibliography>
    <layout>
      <text variable="title"/>
      <group prefix="[" suffix="]" delimiter="/">
        <text value="M"/>
        <text macro="medium-id"/>
      </group>
    </layout>
  </bibliography>
</style>
"""

SCRIPT = """
import sys
from citeproc import Citation, CitationItem, CitationStylesBibliography
from citeproc import CitationStylesStyle, formatter
from citeproc.source.json import CiteProcJSON
if sys.argv[2] == "patch":
    from papernest.services.word import citeproc_patch
    assert citeproc_patch.apply() is True
style = CitationStylesStyle(sys.argv[1], validate=False)
src = CiteProcJSON([dict(id="a", type="book", title="T", **eval(sys.argv[3]))])
bib = CitationStylesBibliography(style, src, formatter.plain)
bib.register(Citation([CitationItem("a")]))
print("".join(str(b) for b in bib.bibliography()))
"""


def _render(tmp_path: Path, mode: str, extra: str = "{}") -> str:
    csl = tmp_path / "t.csl"
    csl.write_text(STYLE, encoding="utf-8")
    r = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(csl), mode, extra],
        capture_output=True,
        text=True,
        check=True,
    )
    return r.stdout.strip()


def test_unpatched_engine_drops_group(tmp_path: Path) -> None:
    # 记录缺陷本身：若上游修复，这条失败即提示可以删补丁
    assert "[M" not in _render(tmp_path, "plain")


def test_patched_keeps_group_without_executed_variable(tmp_path: Path) -> None:
    assert _render(tmp_path, "patch").endswith("[M]")


def test_patched_still_renders_executed_branch(tmp_path: Path) -> None:
    assert _render(tmp_path, "patch", "{'DOI': '10.1/x'}").endswith("[M/OL]")


def test_patched_group_with_only_empty_executed_variable_is_dropped(tmp_path: Path) -> None:
    # 组内直接调用了变量且为空 → 仍丢弃（补丁不改这条规范行为）
    csl = tmp_path / "e.csl"
    csl.write_text(
        STYLE.replace('<text macro="medium-id"/>', '<text variable="publisher"/>'),
        encoding="utf-8",
    )
    r = subprocess.run(
        [sys.executable, "-c", SCRIPT, str(csl), "patch", "{}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "[" not in r.stdout


def test_version_mismatch_skips_patch_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(citeproc_patch, "_applied", False)
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "0.0.1")
    before = model.Group.process
    with caplog.at_level(logging.WARNING, logger=citeproc_patch.log.name):
        assert citeproc_patch.apply() is False
    assert model.Group.process is before
    assert any("0.0.1" in r.getMessage() for r in caplog.records)


def test_apply_is_idempotent() -> None:
    assert citeproc_patch.apply() is True
    patched = (model.Group.process, model.Choose.calls_variable, model.Parent.render_children)
    assert citeproc_patch.apply() is True
    assert patched == (
        model.Group.process,
        model.Choose.calls_variable,
        model.Parent.render_children,
    )

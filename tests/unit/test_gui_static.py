"""桌面界面的静态安全检查（规格 10c 第 6 节）。纯文本/AST 检查，不需要 PySide6。"""

from __future__ import annotations

import ast
import re
from pathlib import Path

from papernest.interfaces.gui.text import JOB_KIND_LABELS, JOB_STATUS_LABELS
from papernest.services.job_kinds import JOB_KIND_NAMES

GUI = Path(__file__).resolve().parents[2] / "src" / "papernest" / "interfaces" / "gui"

# (说明, 正则)：界面代码里一律不许出现
FORBIDDEN_PATTERNS: tuple[tuple[str, str], ...] = (
    ("eval(", r"\beval\("),
    ("exec(", r"(?<![.\w])exec\("),  # app.exec()、box.exec() 是 Qt 的事件循环，不算
    ("subprocess", r"\bsubprocess\b"),
    ("os.system", r"\bos\.system\b"),
    ("QWebEngine", r"QWebEngine"),
    ("setOpenExternalLinks(True)", r"setOpenExternalLinks\(\s*True\s*\)"),
    ("RichText（不可信文本一律 PlainText 或经 Markdown 转换）", r"\bRichText\b"),
)

SECRET_WORDS = re.compile(r"key|secret|token|password|密钥|institution_|username", re.I)


def _sources() -> list[Path]:
    files = sorted(GUI.rglob("*.py"))
    assert files, "找不到界面代码"
    return files


def _code_only(path: Path) -> str:
    """去掉注释与文档字符串后的源码（规则说明里可以提到被禁的词）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant):
                body[0].value.value = ""
    return ast.unparse(tree)


def test_forbidden_calls() -> None:
    violations: list[str] = []
    for path in _sources():
        code = _code_only(path)
        for what, pattern in FORBIDDEN_PATTERNS:
            if re.search(pattern, code):
                violations.append(f"{path.relative_to(GUI)}: {what}")
    assert not violations, "\n".join(violations)


def _calls(path: Path, attr: str) -> list[ast.Call]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == attr
    ]


def test_open_url_only_local_files() -> None:
    """打开文件只用 QDesktopServices.openUrl(QUrl.fromLocalFile(path))；外部网址另走确认。"""
    violations: list[str] = []
    for path in _sources():
        for call in _calls(path, "openUrl"):
            arg = ast.unparse(call.args[0]) if call.args else ""
            if not arg.startswith("QUrl.fromLocalFile("):
                violations.append(f"{path.relative_to(GUI)}:{call.lineno}: openUrl({arg})")
    assert not violations, "\n".join(violations)


def test_no_secrets_in_qsettings() -> None:
    violations: list[str] = []
    for path in _sources():
        for call in _calls(path, "setValue"):
            key = ast.unparse(call.args[0]) if call.args else ""
            if SECRET_WORDS.search(key):
                violations.append(f"{path.relative_to(GUI)}:{call.lineno}: setValue({key})")
    assert not violations, "\n".join(violations)


def test_job_kind_labels_cover_backend() -> None:
    missing = set(JOB_KIND_NAMES) - set(JOB_KIND_LABELS)
    assert not missing, f"界面缺任务种类中文名：{sorted(missing)}"


def test_job_status_labels_cover_states() -> None:
    from typing import get_args

    from papernest.core.state import JobStatus

    assert set(get_args(JobStatus)) <= set(JOB_STATUS_LABELS)


def test_flatten_scripts() -> None:
    from papernest.interfaces.gui.text import flatten_scripts

    assert flatten_scripts("Mn sites in RuO<sub>2</sub>") == "Mn sites in RuO2"
    assert flatten_scripts("Co<SUP>2+</SUP>/Co") == "Co2+/Co"
    assert flatten_scripts("RuO₂ 与 Co³⁺、¹³C NMR") == "RuO2 与 Co3+、13C NMR"
    assert flatten_scripts("没有上下标") == "没有上下标"

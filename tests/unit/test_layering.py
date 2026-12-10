"""静态检查 import 方向，规则见 docs/ARCHITECTURE.md 第 2 节。"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "papernest"

# 各层禁止 import 的层
FORBIDDEN: dict[str, set[str]] = {
    "core": {"adapters", "services", "interfaces"},
    "adapters": {"services", "interfaces"},
    "services": {"interfaces"},
    "migrate": {"adapters", "services", "interfaces"},
    "prompts": {"adapters", "services", "interfaces"},
}

# adapters 不得 import 的 core 模块
ADAPTER_FORBIDDEN_CORE = {"index", "state", "vocab", "note_io", "citekey"}
# prompts 不得 import 的 core 模块（数据由服务层传入）
PROMPTS_FORBIDDEN_CORE = {"library", "index", "state", "vocab"}
# adapters 内部允许互相 import 的模块
ADAPTER_SHARED = {"base", "http"}


def _imported_layers(path: Path) -> set[str]:
    layers: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
            # `from papernest import services`
            if node.module == "papernest":
                names = [f"papernest.{a.name}" for a in node.names]
        for name in names:
            parts = name.split(".")
            if parts[0] == "papernest" and len(parts) > 1:
                layers.add(parts[1])
    return layers


def test_layering() -> None:
    violations: list[str] = []
    for layer, forbidden in FORBIDDEN.items():
        for path in (SRC / layer).rglob("*.py"):
            bad = _imported_layers(path) & forbidden
            if bad:
                violations.append(f"{path.relative_to(SRC)} imports {sorted(bad)}")
    assert not violations, "\n".join(violations)


def _imported_modules(path: Path) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods.add(node.module)
            mods.update(f"{node.module}.{a.name}" for a in node.names)
    return mods


def test_prompts_rules() -> None:
    violations: list[str] = []
    for path in (SRC / "prompts").rglob("*.py"):
        for mod in _imported_modules(path):
            parts = mod.split(".")
            if (
                parts[:2] == ["papernest", "core"]
                and len(parts) > 2
                and parts[2] in PROMPTS_FORBIDDEN_CORE
            ):
                violations.append(f"{path.name} imports {mod}")
    assert not violations, "\n".join(violations)


def test_adapters_rules() -> None:
    violations: list[str] = []
    for path in (SRC / "adapters").glob("*.py"):
        me = path.stem
        for mod in _imported_modules(path):
            parts = mod.split(".")
            if (
                parts[:2] == ["papernest", "core"]
                and len(parts) > 2
                and parts[2] in ADAPTER_FORBIDDEN_CORE
            ):
                violations.append(f"{path.name} imports {mod}")
            if parts[:2] == ["papernest", "adapters"] and len(parts) > 2:
                other = parts[2]
                if other != me and other not in ADAPTER_SHARED:
                    violations.append(f"{path.name} imports {mod}")
    assert not violations, "\n".join(violations)


COM_MODULES = {"win32com", "pythoncom", "pywintypes"}


def test_com_modules_only_in_word_com() -> None:
    violations: list[str] = []
    for path in SRC.rglob("*.py"):
        if path.relative_to(SRC).as_posix() == "services/word/com.py":
            continue
        for mod in _imported_modules(path):
            if mod.split(".")[0] in COM_MODULES:
                violations.append(f"{path.relative_to(SRC)} imports {mod}")
    assert not violations, "\n".join(violations)


GUI_DIR = "interfaces/gui"


def test_pyside6_only_in_gui() -> None:
    """PySide6 只允许出现在 interfaces/gui/（ARCHITECTURE 第 2 节，阶段 10c）。"""
    violations: list[str] = []
    for path in SRC.rglob("*.py"):
        rel = path.relative_to(SRC).as_posix()
        if rel.startswith(GUI_DIR + "/"):
            continue
        for mod in _imported_modules(path):
            if mod.split(".")[0] == "PySide6":
                violations.append(f"{rel} imports {mod}")
    assert not violations, "\n".join(violations)


def test_gui_does_not_import_adapters() -> None:
    """界面与其他入口一样只调 services，不碰 adapters。"""
    violations: list[str] = []
    for path in (SRC / GUI_DIR).rglob("*.py"):
        bad = _imported_layers(path) & {"adapters", "migrate"}
        if bad:
            violations.append(f"{path.relative_to(SRC)} imports {sorted(bad)}")
    assert not violations, "\n".join(violations)

"""库的目录布局、打开与创建、原子写、写锁、回收区、格式迁移（ARCHITECTURE 第 4、10 节）。"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from filelock import FileLock, Timeout
from pydantic import ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import CITEKEY_RE, PERFORMANCE_COLUMNS, LibraryConfig, UserConfig

_log = logging.getLogger(__name__)

FORMAT_VERSION = 3
CONFIG_NAME = "papernest.toml"


def migrate_v1_to_v2(library: Library) -> None:
    """v2：笔记不动；journals.yaml 各条从 aliases 回填 iso_abbr（DATA_MODEL 第 10 节）。"""
    from papernest.core.vocab import Vocab  # vocab 依赖本模块，延迟导入避免循环

    vocab_dir = library.root / "vocab"
    if not (vocab_dir / "journals.yaml").is_file():
        return
    vocab = Vocab.load(vocab_dir)
    changed = False
    for j in vocab.journals:
        if j.iso_abbr:
            continue
        for alias in j.aliases:
            if "." in alias and alias != j.name:
                j.iso_abbr = alias
                changed = True
                break
    if changed:
        vocab.save()


def migrate_v2_to_v3(library: Library) -> None:
    """v3：新增可选键 note_basis 与保留小节"摘要"；缺键即全文笔记，笔记与词表都不动。"""


# 登记 v→v+1 的迁移函数（DATA_MODEL 第 10 节）
MIGRATIONS: dict[int, Callable[[Library], None]] = {
    1: migrate_v1_to_v2,
    2: migrate_v2_to_v3,
}

_DIRS = (
    "notes",
    "papers",
    "text",
    "topics",
    "data",
    "vocab",
    "inbox",
    "exports",
    ".papernest/cache",
    ".papernest/trash",
    ".papernest/backups",
    ".papernest/browser",
    ".papernest/logs",
)

_DEFAULT_VOCAB = {
    "tags.yaml": "tags: []\n",
    "journals.yaml": "journals: []\n",
    # 与 vocab.DEFAULT_PREFIXES 经 Vocab.save() 写出的内容一致（有测试守护）
    "characterization.yaml": (
        "prefixes:\n"
        "- name: in situ\n"
        "  aliases: [in-situ, insitu, 原位]\n"
        "- name: operando\n"
        "  aliases: [工况下, 工况]\n"
        "- name: ex situ\n"
        "  aliases: [ex-situ, exsitu, 非原位, 离线]\n"
        "methods: []\n"
    ),
    "discovery.yaml": "fields: []\n",
}

_REPLACE_RETRIES = 8


# ---- commit_files 的条目（事务里的一步） ----


@dataclass(frozen=True)
class WriteItem:
    """写一个文件。overwrite=False 时目标必须不存在；True 时目标必须存在，旧内容先留底。"""

    path: Path
    content: bytes | Path
    overwrite: bool = False


@dataclass(frozen=True)
class MoveItem:
    """库内移动（改名）。src 必须存在，dest 必须不存在。"""

    src: Path
    dest: Path


@dataclass(frozen=True)
class TrashItem:
    """把库内文件或目录移入本次事务的回收目录，保留相对路径。"""

    path: Path


@dataclass(frozen=True)
class TrashWriteItem:
    """直接在本次事务的回收目录里新写一个文件（如 data/performance_removed.csv）。"""

    rel: str
    content: bytes


@dataclass(frozen=True)
class HookItem:
    """库外状态（如 state.db）的一步：do 失败视为未执行，已执行的步骤失败时回滚调用 undo。"""

    label: str
    do: Callable[[], None]
    undo: Callable[[], None]


CommitItem = WriteItem | MoveItem | TrashItem | TrashWriteItem | HookItem


def _move(src: Path, dest: Path) -> None:
    shutil.move(str(src), str(dest))


def _key(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve()))


def _replace_with_retry(src: Path, dest: Path) -> None:
    # Windows 上目标被杀毒软件或索引器短暂占用时 replace 会失败，重试几次
    for attempt in range(_REPLACE_RETRIES):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if attempt == _REPLACE_RETRIES - 1:
                raise
            time.sleep(0.02 * (attempt + 1))


def atomic_write(path: Path, data: str | bytes) -> None:
    """同目录写临时文件 → flush + fsync → os.replace。文本一律 UTF-8、LF。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    try:
        if isinstance(data, str):
            with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        else:
            with open(tmp, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        # Windows 上目标文件被杀毒软件或索引器短暂占用时 replace 会失败，重试几次
        for attempt in range(_REPLACE_RETRIES):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == _REPLACE_RETRIES - 1:
                    raise
                time.sleep(0.02 * (attempt + 1))
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _toml_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, list):
        if v and all(isinstance(x, dict) for x in v):
            rows = ",\n".join(f"  {_toml_inline(x)}" for x in v)
            return f"[\n{rows},\n]"
        return "[" + ", ".join(_toml_value(x) for x in v) + "]"
    raise TypeError(f"无法写成 TOML: {v!r}")


def _toml_inline(d: dict[str, Any]) -> str:
    return "{ " + ", ".join(f"{k} = {_toml_value(v)}" for k, v in d.items()) + " }"


def render_config(config: LibraryConfig) -> str:
    parts: list[str] = []
    for name, table in config.model_dump().items():
        lines = [f"[{name}]"]
        lines += [f"{k} = {_toml_value(v)}" for k, v in table.items()]
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n"


USER_CONFIG_NAME = "config.toml"


def user_config_dir() -> Path:
    """用户级配置目录；PAPERNEST_CONFIG_DIR 优先（测试用）。"""
    override = os.environ.get("PAPERNEST_CONFIG_DIR")
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("APPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Roaming"
        return root / "PaperNest"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else Path.home() / ".config") / "papernest"


def user_config_path() -> Path:
    return user_config_dir() / USER_CONFIG_NAME


def load_user_config() -> UserConfig:
    path = user_config_path()
    if not path.is_file():
        return UserConfig()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
        return UserConfig.model_validate(raw)
    except (tomllib.TOMLDecodeError, ValidationError, UnicodeDecodeError) as e:
        raise PaperNestError(
            ErrorCode.CONFIG_INVALID,
            f"用户配置无法解析：{path}（{e}）",
            {"path": str(path)},
        ) from e


def render_user_config(cfg: UserConfig) -> str:
    data = cfg.model_dump()
    lines: list[str] = []
    if data["default_library"] is not None:
        lines.append(f"default_library = {_toml_value(data['default_library'])}")
    lines.append(f"recent_libraries = {_toml_value(data['recent_libraries'])}")
    lines += ["", "[serve]"]
    lines += [f"{k} = {_toml_value(v)}" for k, v in data["serve"].items()]
    lines += ["", "[autologin]"]
    lines += [f"{k} = {_toml_value(v)}" for k, v in data["autologin"].items()]
    return "\n".join(lines) + "\n"


def save_user_config(cfg: UserConfig) -> None:
    atomic_write(user_config_path(), render_user_config(cfg))


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "-", s).strip("-") or "op"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


class Library:
    def __init__(self, root: Path, config: LibraryConfig) -> None:
        self.root: Path = Path(root)
        self.config: LibraryConfig = config
        self._lock = FileLock(str(self.root / ".papernest" / "lock"))
        self._trash_mutex = threading.Lock()
        # 仅供测试的故障注入点：commit_files 每执行一步前以 (步序号, 描述) 调用，
        # 全部步骤做完后再以 (步数, "完成前") 调用一次；抛错即模拟该处失败。生产代码不得设置。
        self.fault_hook: Callable[[int, str], None] | None = None

    # ---- 打开与创建 ----

    @classmethod
    def open(cls, root: Path) -> Library:
        root = Path(root)
        cfg_path = root / CONFIG_NAME
        if not cfg_path.is_file():
            raise PaperNestError(
                ErrorCode.LIBRARY_NOT_FOUND,
                f"找不到文献库（缺少 {CONFIG_NAME}）：{root}",
                {"root": str(root)},
            )
        try:
            raw = tomllib.loads(cfg_path.read_text(encoding="utf-8-sig"))
            config = LibraryConfig.model_validate(raw)
        except (tomllib.TOMLDecodeError, ValidationError, UnicodeDecodeError) as e:
            raise PaperNestError(
                ErrorCode.CONFIG_INVALID,
                f"{CONFIG_NAME} 无法解析：{e}",
                {"root": str(root)},
            ) from e
        version = config.library.format_version
        if version > FORMAT_VERSION:
            raise PaperNestError(
                ErrorCode.LIBRARY_FORMAT_TOO_NEW,
                f"库格式版本 {version} 高于本软件支持的 {FORMAT_VERSION}，请升级软件。",
                {"library_version": version, "supported": FORMAT_VERSION},
            )
        lib = cls(root, config)
        if version < FORMAT_VERSION:
            lib.upgrade()
        return lib

    @classmethod
    def create(cls, root: Path, name: str) -> Library:
        root = Path(root)
        if (root / CONFIG_NAME).exists():
            raise PaperNestError(
                ErrorCode.LIBRARY_EXISTS, f"该位置已有文献库：{root}", {"root": str(root)}
            )
        config = LibraryConfig()
        config.library.name = name
        config.library.format_version = FORMAT_VERSION
        root.mkdir(parents=True, exist_ok=True)
        for d in _DIRS:
            (root / d).mkdir(parents=True, exist_ok=True)
        lib = cls(root, config)
        for fname, text in _DEFAULT_VOCAB.items():
            p = root / "vocab" / fname
            if not p.exists():
                atomic_write(p, text)
        profile = root / "profile.md"
        if not profile.exists():
            atomic_write(profile, "# 课题背景\n\n（在此描述你的研究课题，入库时会提供给 LLM。）\n")
        perf = root / "data" / "performance.csv"
        if not perf.exists():
            atomic_write(perf, ",".join(PERFORMANCE_COLUMNS) + "\n")
        lib.save_config()
        return lib

    def save_config(self) -> None:
        self.atomic_write(self.root / CONFIG_NAME, render_config(self.config))

    # ---- 路径 ----

    @property
    def notes_dir(self) -> Path:
        return self.root / "notes"

    @property
    def papers_dir(self) -> Path:
        return self.root / "papers"

    @property
    def state_dir(self) -> Path:
        return self.root / ".papernest"

    @property
    def browser_dir(self) -> Path:
        """机构下载的 Edge 配置目录（含登录会话 cookie），不进任何导出、备份、回收区。"""
        return self.state_dir / "browser"

    def _check_citekey(self, citekey: str) -> None:
        # 同时挡住路径穿越
        if not CITEKEY_RE.fullmatch(citekey):
            raise PaperNestError(
                ErrorCode.CITEKEY_INVALID, f"citekey 格式不合法：{citekey!r}", {"citekey": citekey}
            )

    def note_path(self, citekey: str) -> Path:
        self._check_citekey(citekey)
        return self.notes_dir / f"{citekey}.md"

    def text_path(self, citekey: str) -> Path:
        self._check_citekey(citekey)
        return self.root / "text" / f"{citekey}.txt"

    def _papers_listing(self) -> list[str]:
        if not self.papers_dir.is_dir():
            return []
        return sorted(p.name for p in self.papers_dir.iterdir() if p.is_file())

    def main_file(self, citekey: str) -> Path | None:
        """papers/<ck>.<ext> 精确匹配；`X-2.pdf` 不属于 `X`。有多个时优先 pdf。"""
        self._check_citekey(citekey)
        pat = re.compile(rf"^{re.escape(citekey)}\.[a-z0-9]+$")
        hits = [n for n in self._papers_listing() if pat.match(n)]
        if not hits:
            return None
        hits.sort(key=lambda n: (not n.endswith(".pdf"), n))
        return self.papers_dir / hits[0]

    def si_files(self, citekey: str) -> list[Path]:
        """papers/<ck>_SI.<ext>、_SI2 …，按序号排序（无序号视为 1）。"""
        self._check_citekey(citekey)
        pat = re.compile(rf"^{re.escape(citekey)}_SI(\d*)\.[a-z0-9]+$")
        found: list[tuple[int, str]] = []
        for n in self._papers_listing():
            m = pat.match(n)
            if m:
                found.append((int(m.group(1)) if m.group(1) else 1, n))
        found.sort()
        return [self.papers_dir / n for _, n in found]

    def files_of(self, citekey: str) -> list[Path]:
        """该文献现存的全部文件：笔记、主文件、SI、全文缓存。"""
        out: list[Path] = []
        note = self.note_path(citekey)
        if note.is_file():
            out.append(note)
        main = self.main_file(citekey)
        if main is not None:
            out.append(main)
        out.extend(self.si_files(citekey))
        text = self.text_path(citekey)
        if text.is_file():
            out.append(text)
        return out

    def list_citekeys(self) -> list[str]:
        """以 notes/*.md 为准，排序；不校验名字格式（交给 doctor 报告）。"""
        if not self.notes_dir.is_dir():
            return []
        return sorted(
            p.stem
            for p in self.notes_dir.iterdir()
            if p.suffix == ".md" and not p.name.startswith(".")
        )

    # ---- 写入 ----

    @contextlib.contextmanager
    def write_lock(self, timeout: float = 30) -> Iterator[None]:
        """库级写锁；同一线程可重入，不同线程与进程互斥。超时抛 locked。"""
        self.state_dir.mkdir(parents=True, exist_ok=True)
        try:
            ctx = self._lock.acquire(timeout=timeout)
        except Timeout as e:
            raise PaperNestError(
                ErrorCode.LOCKED, "文献库正被另一个操作占用，请稍后重试。", {"timeout": timeout}
            ) from e
        with ctx:
            yield

    def atomic_write(self, path: Path, data: str | bytes) -> None:
        atomic_write(path, data)

    def attach_main(self, citekey: str, src: Path, *, move: bool) -> Path:
        """把一份 PDF 挂成 papers/<ck>.pdf（10e 第 1.3 节）。

        该条目已有任何主文件（含非 pdf）或目标已存在 → FILE_EXISTS。`move=True` 只许源在库的
        inbox/ 内（成功后删源），否则 INVALID_ARGUMENT；库外文件一律复制。
        """
        self._check_citekey(citekey)
        src = Path(src)
        if src.suffix.lower() != ".pdf":
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, "只能挂 PDF 文件。", {"path": str(src)}
            )
        if not src.is_file():
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, f"找不到文件：{src}", {"path": str(src)}
            )
        if move:
            inbox = (self.root / "inbox").resolve()
            if not src.resolve().is_relative_to(inbox):
                raise PaperNestError(
                    ErrorCode.INVALID_ARGUMENT,
                    "只有收件箱里的文件才能移动挂入。",
                    {"path": str(src)},
                )
        dest = self.papers_dir / f"{citekey}.pdf"
        with self.write_lock():
            existing = self.main_file(citekey)
            if existing is not None or dest.exists():
                raise PaperNestError(
                    ErrorCode.FILE_EXISTS,
                    f"{citekey} 已有主文件：{(existing or dest).name}",
                    {"citekey": citekey, "path": str(existing or dest)},
                )
            self.papers_dir.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_name(f".{dest.name}.tmp")
            try:
                shutil.copyfile(src, tmp)
                _replace_with_retry(tmp, dest)
            except BaseException:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            if move:
                src.unlink()
        return dest

    def commit_files(
        self, items: Sequence[tuple[Path, bytes | Path] | CommitItem], operation: str
    ) -> Path | None:
        """库内文件事务：新建 / 覆盖 / 移动 / 移入回收区 / 库外状态钩子，全部成功或全部回滚。

        兼容旧写法：`(目标, 内容)` 元组等价于 `WriteItem(目标, 内容)`（目标必须不存在）。
        必须在 write_lock 内调用。内容先全部写成同目录 `.<name>.tmp`（fsync、回读校验），
        再按给定顺序逐步执行；任一步失败按已执行步骤逆序回滚。调用方应把"最后才能出现"
        的文件（笔记）放在最后。返回本次事务的回收目录（没有回收类条目时为 None）。
        """
        if not self._lock.is_locked:
            raise PaperNestError(ErrorCode.INTERNAL, "commit_files 必须在 write_lock 内调用")
        steps: list[CommitItem] = [
            WriteItem(Path(i[0]), i[1]) if isinstance(i, tuple) else i for i in items
        ]
        self._preflight(steps)

        trash_dir: Path | None = None
        if any(isinstance(i, TrashItem | TrashWriteItem) for i in steps):
            trash_dir = self._reserve_trash_dir(operation)

        tmps: dict[int, Path] = {}
        try:
            for idx, item in enumerate(steps):
                if isinstance(item, WriteItem):
                    tmps[idx] = self._stage(item.path, item.content)
                elif isinstance(item, TrashWriteItem):
                    assert trash_dir is not None
                    tmps[idx] = self._stage(trash_dir / item.rel, item.content)
        except BaseException:
            self._discard(tmps.values())
            self._drop_empty_trash(trash_dir)
            raise

        undo: list[Callable[[], None]] = []
        baks: list[Path] = []
        late_trash: list[Path] = []  # 本次新写、回滚时进回收区的文件
        try:
            for idx, item in enumerate(steps):
                if self.fault_hook is not None:
                    self.fault_hook(idx, type(item).__name__)
                self._run_step(item, tmps.get(idx), trash_dir, undo, baks, late_trash)
            if self.fault_hook is not None:
                self.fault_hook(len(steps), "完成前")
        except BaseException as exc:
            failures = self._rollback(undo, tmps.values(), late_trash, operation, trash_dir)
            if failures:
                raise PaperNestError(
                    ErrorCode.INTERNAL,
                    "操作失败，且回滚未能完全完成，请运行 doctor 检查：" + "；".join(failures),
                    {"failures": failures},
                ) from exc
            raise
        for bak in baks:
            with contextlib.suppress(OSError):
                bak.unlink()
        return trash_dir

    def _preflight(self, steps: list[CommitItem]) -> None:
        """在动任何文件前按顺序模拟一遍，目标冲突、源缺失一律提前报错。"""
        write_targets: set[str] = set()
        added: set[str] = set()
        removed: set[str] = set()

        def exists(p: Path) -> bool:
            k = _key(p)
            return k in added or (k not in removed and Path(p).exists())

        def add(p: Path) -> None:
            added.add(_key(p))
            removed.discard(_key(p))

        def remove(p: Path) -> None:
            removed.add(_key(p))
            added.discard(_key(p))

        for item in steps:
            if isinstance(item, WriteItem):
                self._rel(item.path)
                if _key(item.path) in write_targets:
                    raise PaperNestError(
                        ErrorCode.INVALID_ARGUMENT,
                        f"目标重复：{item.path}",
                        {"path": str(item.path)},
                    )
                write_targets.add(_key(item.path))
        for item in steps:
            if isinstance(item, WriteItem):
                if item.overwrite:
                    if not exists(item.path):
                        raise PaperNestError(
                            ErrorCode.SOURCE_MISSING,
                            f"要覆盖的文件不存在：{item.path}",
                            {"path": str(item.path)},
                        )
                else:
                    if exists(item.path):
                        raise PaperNestError(
                            ErrorCode.FILE_EXISTS,
                            "目标文件已存在，未写入任何文件。",
                            {"paths": [str(item.path)]},
                        )
                    add(item.path)
            elif isinstance(item, MoveItem):
                self._rel(item.src)
                self._rel(item.dest)
                if not exists(item.src):
                    raise PaperNestError(
                        ErrorCode.SOURCE_MISSING,
                        f"要移动的文件不存在：{item.src}",
                        {"path": str(item.src)},
                    )
                # 只改大小写时目标与源在大小写不敏感的文件系统上是同一个文件
                if exists(item.dest) and _key(item.dest) != _key(item.src):
                    raise PaperNestError(
                        ErrorCode.FILE_EXISTS,
                        "目标文件已存在，未移动任何文件。",
                        {"paths": [str(item.dest)]},
                    )
                remove(item.src)
                add(item.dest)
            elif isinstance(item, TrashItem):
                rel = self._rel(item.path)
                if rel.parts and rel.parts[0] == ".papernest":
                    raise PaperNestError(ErrorCode.INTERNAL, f"不能回收内部文件：{item.path}")
                if not exists(item.path):
                    raise PaperNestError(
                        ErrorCode.SOURCE_MISSING,
                        f"要回收的文件不存在：{item.path}",
                        {"path": str(item.path)},
                    )
                remove(item.path)
            elif isinstance(item, TrashWriteItem):
                parts = Path(item.rel).parts
                if not parts or Path(item.rel).is_absolute() or ".." in parts:
                    raise PaperNestError(
                        ErrorCode.INVALID_ARGUMENT, f"回收区相对路径不合法：{item.rel}"
                    )

    def _stage(self, target: Path, content: bytes | Path) -> Path:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.tmp")
        digest = hashlib.sha256()
        try:
            with open(tmp, "wb") as f:
                if isinstance(content, bytes):
                    digest.update(content)
                    f.write(content)
                else:
                    with open(content, "rb") as src:
                        while chunk := src.read(1024 * 1024):
                            digest.update(chunk)
                            f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            # 重读临时文件比对：在任何替换之前发现写入损坏
            if sha256_file(tmp) != digest.hexdigest():
                raise PaperNestError(
                    ErrorCode.INTERNAL,
                    f"写入校验失败（sha256 与来源不一致）：{target.name}",
                    {"path": str(target)},
                )
        except BaseException:
            with contextlib.suppress(OSError):
                tmp.unlink()
            raise
        return tmp

    @staticmethod
    def _discard(tmps: Iterable[Path]) -> None:
        for tmp in tmps:
            with contextlib.suppress(OSError):
                tmp.unlink()

    def _run_step(
        self,
        item: CommitItem,
        tmp: Path | None,
        trash_dir: Path | None,
        undo: list[Callable[[], None]],
        baks: list[Path],
        late_trash: list[Path],
    ) -> None:
        if isinstance(item, WriteItem):
            assert tmp is not None
            target = item.path
            if item.overwrite:
                bak = target.with_name(f".{target.name}.bak")
                shutil.copy2(target, bak)
                baks.append(bak)
                _replace_with_retry(tmp, target)
                undo.append(lambda t=target, b=bak: _replace_with_retry(b, t))
            else:
                if target.exists():
                    raise PaperNestError(
                        ErrorCode.FILE_EXISTS, f"目标文件已存在：{target}", {"path": str(target)}
                    )
                _replace_with_retry(tmp, target)
                undo.append(lambda t=target: late_trash.append(t))
        elif isinstance(item, MoveItem):
            item.dest.parent.mkdir(parents=True, exist_ok=True)
            _move(item.src, item.dest)
            undo.append(lambda s=item.src, d=item.dest: _move(d, s))
        elif isinstance(item, TrashItem):
            assert trash_dir is not None
            dest = trash_dir / self._rel(item.path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            _move(item.path, dest)
            undo.append(lambda s=item.path, d=dest: _move(d, s))
        elif isinstance(item, TrashWriteItem):
            assert trash_dir is not None and tmp is not None
            dest = trash_dir / item.rel
            _replace_with_retry(tmp, dest)
            undo.append(lambda d=dest: d.unlink())
        else:
            item.do()
            undo.append(item.undo)

    def _rollback(
        self,
        undo: list[Callable[[], None]],
        tmps: Iterable[Path],
        late_trash: list[Path],
        operation: str,
        trash_dir: Path | None,
    ) -> list[str]:
        failures: list[str] = []
        for fn in reversed(undo):
            try:
                fn()
            except Exception as e:
                _log.exception("回滚一步失败")
                failures.append(str(e))
        self._discard(tmps)
        live = [p for p in late_trash if p.exists()]
        if live:
            # 新写入的文件也是库内容，不直接删，进回收区
            try:
                self.trash(live, f"{operation}-rollback")
            except Exception as e:
                _log.exception("回滚时回收新写文件失败")
                failures.append(str(e))
        if not failures:
            self._drop_empty_trash(trash_dir)
        return failures

    @staticmethod
    def _drop_empty_trash(trash_dir: Path | None) -> None:
        if trash_dir is None or not trash_dir.exists():
            return
        if any(p.is_file() for p in trash_dir.rglob("*")):
            return
        shutil.rmtree(trash_dir, ignore_errors=True)

    def known_citekeys(self) -> set[str]:
        """库里出现过的全部 citekey：笔记、papers/、text/ 与回收区里的笔记（防止撞名复用）。"""
        found: set[str] = set()
        if self.notes_dir.is_dir():
            found.update(p.stem for p in self.notes_dir.glob("*.md") if not p.name.startswith("."))
        for name in self._papers_listing():
            if name.startswith("."):
                continue
            stem = name.rsplit(".", 1)[0] if "." in name else name
            found.add(re.sub(r"_SI\d*$", "", stem))
        text_dir = self.root / "text"
        if text_dir.is_dir():
            found.update(p.stem for p in text_dir.glob("*.txt") if not p.name.startswith("."))
        trash = self.state_dir / "trash"
        if trash.is_dir():
            for p in trash.glob("*/notes/*.md"):
                found.add(p.stem)
        found.discard("")
        return found

    # ---- 回收区 ----

    def _rel(self, path: Path) -> Path:
        try:
            return Path(path).resolve().relative_to(self.root.resolve())
        except ValueError as e:
            raise PaperNestError(
                ErrorCode.INTERNAL, f"路径不在库内：{path}", {"path": str(path)}
            ) from e

    def _reserve_trash_dir(self, operation: str) -> Path:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        base = self.state_dir / "trash" / f"{stamp}-{_slug(operation)}"
        with self._trash_mutex:
            target = base
            n = 2
            while target.exists():
                target = base.with_name(f"{base.name}-{n}")
                n += 1
            target.mkdir(parents=True)
        return target

    def trash(self, paths: list[Path], operation: str) -> Path:
        """把文件移入 .papernest/trash/<时间戳>-<operation>/，保留相对路径；返回回收目录。"""
        rels: list[tuple[Path, Path]] = []
        for p in paths:
            rel = self._rel(p)
            if rel.parts and rel.parts[0] == ".papernest":
                raise PaperNestError(ErrorCode.INTERNAL, f"不能回收内部文件：{p}")
            if not Path(p).exists():
                raise FileNotFoundError(str(p))
            rels.append((Path(p), rel))
        target = self._reserve_trash_dir(operation)
        for src, rel in rels:
            dest = target / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
        return target

    def remove_browser_session(self) -> int:
        """直接删除 `.papernest/browser/` 整个目录，返回删除的文件数；随后重建空目录。

        不进回收区：里面是登录会话 cookie，留在回收区等于把会话换个地方保存。
        只处理这一个固定目录，不接受任意路径。
        """
        target = self.browser_dir
        count = sum(1 for f in target.rglob("*") if f.is_file()) if target.is_dir() else 0
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        return count

    def restore(self, trash_dir: Path) -> list[Path]:
        """把回收目录里的文件放回原相对路径；任一目标已存在则整体拒绝。"""
        trash_dir = Path(trash_dir)
        trash_root = (self.state_dir / "trash").resolve()
        if not trash_dir.resolve().is_relative_to(trash_root) or trash_dir.resolve() == trash_root:
            raise PaperNestError(ErrorCode.INTERNAL, f"不是回收目录：{trash_dir}")
        if not trash_dir.is_dir():
            raise FileNotFoundError(str(trash_dir))
        moves = [
            (f, self.root / f.relative_to(trash_dir))
            for f in sorted(trash_dir.rglob("*"))
            if f.is_file()
        ]
        clash = [str(d) for _, d in moves if d.exists()]
        if clash:
            raise PaperNestError(
                ErrorCode.FILE_EXISTS, "原位置已有同名文件，无法还原。", {"paths": clash}
            )
        restored: list[Path] = []
        for src, dest in moves:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dest))
            restored.append(dest)
        shutil.rmtree(trash_dir, ignore_errors=True)
        return restored

    # ---- 格式迁移 ----

    def backup(self) -> Path:
        """迁移前备份 notes/、vocab/、papernest.toml 与 state.db 到 .papernest/backups/<时间戳>/。

        vocab/ 与配置也要备份：v1→v2 迁移会改写 journals.yaml 与 format_version。
        """
        base = self.state_dir / "backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = base
        n = 2
        while dest.exists():
            dest = base.with_name(f"{base.name}-{n}")
            n += 1
        dest.mkdir(parents=True)
        if self.notes_dir.is_dir():
            shutil.copytree(self.notes_dir, dest / "notes")
        vocab_dir = self.root / "vocab"
        if vocab_dir.is_dir():
            shutil.copytree(vocab_dir, dest / "vocab")
        config_file = self.root / CONFIG_NAME
        if config_file.is_file():
            shutil.copy2(config_file, dest / CONFIG_NAME)
        state_db = self.state_dir / "state.db"
        if state_db.is_file():
            shutil.copy2(state_db, dest / "state.db")
        return dest

    def upgrade(self) -> None:
        version = self.config.library.format_version
        if version >= FORMAT_VERSION:
            return
        missing = [v for v in range(version, FORMAT_VERSION) if v not in MIGRATIONS]
        if missing:
            raise PaperNestError(
                ErrorCode.NOT_SUPPORTED,
                f"缺少从格式 v{missing[0]} 升级的迁移函数。",
                {"from": version, "to": FORMAT_VERSION},
            )
        with self.write_lock():
            self.backup()
            for v in range(version, FORMAT_VERSION):
                MIGRATIONS[v](self)
                self.config.library.format_version = v + 1
                self.save_config()

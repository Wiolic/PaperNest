"""词表：标签、期刊、表征方法的加载、保存与归一化（DATA_MODEL 第 5 节）。

discovery.yaml 不在此处理（属于查新服务）；`save()` 也不会碰它。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import atomic_write
from papernest.core.textsim import normalize_journal_name

_ABBR_RE = re.compile(r"^[A-Za-z0-9]+$")


class _Entry(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TagEntry(_Entry):
    name: str
    aliases: list[str] = Field(default_factory=list)
    description: str = ""
    unreviewed: bool = False


class JournalEntry(_Entry):
    name: str
    abbr: str
    aliases: list[str] = Field(default_factory=list)
    top: bool = False
    unreviewed: bool = False


class PrefixEntry(_Entry):
    name: str
    aliases: list[str] = Field(default_factory=list)


DEFAULT_PREFIXES = (
    PrefixEntry(name="in situ", aliases=["in-situ", "insitu", "原位"]),
    PrefixEntry(name="operando", aliases=["工况下", "工况"]),
    PrefixEntry(name="ex situ", aliases=["ex-situ", "exsitu", "非原位", "离线"]),
)


class MethodEntry(_Entry):
    name: str
    aliases: list[str] = Field(default_factory=list)
    parent: str | None = None
    unreviewed: bool = False  # 维护归一时自动收编的候选，等用户确认


def _fold(s: str) -> str:
    return re.sub(r"\s+", " ", s.casefold()).strip()


class _FlowListDumper(yaml.SafeDumper):
    """标量列表用行内流式，映射与条目列表保持块式，让词表文件一条一段、别名一行。"""


def _represent_list(dumper: yaml.SafeDumper, data: list[Any]) -> yaml.Node:
    flow = all(not isinstance(x, dict | list) for x in data)
    return dumper.represent_sequence("tag:yaml.org,2002:seq", data, flow_style=flow)


_FlowListDumper.add_representer(list, _represent_list)


def _dump(data: dict[str, Any]) -> str:
    return yaml.dump(
        data,
        Dumper=_FlowListDumper,
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
        width=10**6,
    )


def _vocab_error(message: str, **details: Any) -> PaperNestError:
    return PaperNestError(ErrorCode.CONFIG_INVALID, message, details)


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (yaml.YAMLError, UnicodeDecodeError) as e:
        raise _vocab_error(f"词表无法解析：{path.name}：{e}", path=str(path)) from e
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise _vocab_error(f"词表格式不对（顶层应为映射）：{path.name}", path=str(path))
    return data


_T = TypeVar("_T", bound=BaseModel)


def _entries(path: Path, key: str, model: type[_T]) -> list[_T]:
    return _entries_from(_read_yaml(path), path, key, model)


def _entries_from(data: dict[str, Any], path: Path, key: str, model: type[_T]) -> list[_T]:
    raw = data.get(key) or []
    if not isinstance(raw, list):
        raise _vocab_error(f"{path.name} 的 {key} 应为列表", path=str(path))
    out: list[_T] = []
    for i, item in enumerate(raw):
        try:
            out.append(model.model_validate(item))
        except ValidationError as e:
            raise _vocab_error(
                f"{path.name} 第 {i + 1} 项不合法：{e}", path=str(path), index=i
            ) from e
    return out


class Vocab:
    def __init__(
        self,
        vocab_dir: Path,
        tags: list[TagEntry],
        journals: list[JournalEntry],
        prefixes: list[PrefixEntry],
        methods: list[MethodEntry],
    ) -> None:
        self.vocab_dir = Path(vocab_dir)
        self.tags = tags
        self.journals = journals
        self.prefixes = prefixes
        self.methods = methods
        self._reindex()

    # ---- 加载与保存 ----

    @classmethod
    def load(cls, vocab_dir: Path) -> Vocab:
        d = Path(vocab_dir)
        char = _read_yaml(d / "characterization.yaml")
        raw_prefixes = char.get("prefixes")
        if raw_prefixes is None:
            prefixes = [p.model_copy(deep=True) for p in DEFAULT_PREFIXES]
        elif not isinstance(raw_prefixes, list):
            raise _vocab_error("characterization.yaml 的 prefixes 应为列表")
        else:
            # 纯字符串等同于没有别名的映射
            normalized = [{"name": p} if isinstance(p, str) else p for p in raw_prefixes]
            prefixes = _entries_from(
                {"prefixes": normalized}, d / "characterization.yaml", "prefixes", PrefixEntry
            )
        return cls(
            d,
            _entries(d / "tags.yaml", "tags", TagEntry),
            _entries(d / "journals.yaml", "journals", JournalEntry),
            prefixes,
            _entries(d / "characterization.yaml", "methods", MethodEntry),
        )

    def render_journals(self) -> str:
        return _dump({"journals": [j.model_dump() for j in self.journals]})

    def render_characterization(self) -> str:
        methods = []
        for m in self.methods:
            d = m.model_dump()
            if not d["unreviewed"]:  # 只在待确认时写出，已有词表文件的格式不变
                del d["unreviewed"]
            methods.append(d)
        return _dump({"prefixes": [p.model_dump() for p in self.prefixes], "methods": methods})

    def save(self) -> None:
        d = self.vocab_dir
        d.mkdir(parents=True, exist_ok=True)
        atomic_write(d / "tags.yaml", _dump({"tags": [t.model_dump() for t in self.tags]}))
        atomic_write(d / "journals.yaml", self.render_journals())
        atomic_write(d / "characterization.yaml", self.render_characterization())

    def clone(self) -> Vocab:
        """深拷贝，供 plan 阶段在副本上试改而不动在用的词表。"""
        return Vocab(
            self.vocab_dir,
            [t.model_copy(deep=True) for t in self.tags],
            [j.model_copy(deep=True) for j in self.journals],
            [p.model_copy(deep=True) for p in self.prefixes],
            [m.model_copy(deep=True) for m in self.methods],
        )

    def _reindex(self) -> None:
        self._tag_map: dict[str, TagEntry] = {}
        for t in self.tags:
            for key in (t.name, *t.aliases):
                self._tag_map.setdefault(_fold(key), t)
        # 全名与别名优先于缩写，避免某期刊的缩写盖住另一期刊的别名
        self._journal_map: dict[str, JournalEntry] = {}
        for j in self.journals:
            for key in (j.name, *j.aliases):
                self._journal_map.setdefault(normalize_journal_name(key), j)
        for j in self.journals:
            self._journal_map.setdefault(normalize_journal_name(j.abbr), j)
        self._method_map: dict[str, MethodEntry] = {}
        for m in self.methods:
            for key in (m.name, *m.aliases):
                self._method_map.setdefault(_fold(key), m)
        self._prefix_res = _prefix_patterns(self.prefixes)

    # ---- 标签 ----

    def normalize_tag(self, raw: str) -> tuple[str, bool]:
        s = raw.strip()
        entry = self._tag_map.get(_fold(s))
        if entry is not None:
            return entry.name, True
        return s, False

    def add_tag(self, name: str, unreviewed: bool = True) -> None:
        name = name.strip()
        if not name:
            raise _vocab_error("标签不能为空")
        if self.normalize_tag(name)[1]:
            return
        self.tags.append(TagEntry(name=name, unreviewed=unreviewed))
        self._reindex()

    # ---- 期刊 ----

    def journal(self, name: str | None) -> JournalEntry | None:
        if not name:
            return None
        return self._journal_map.get(normalize_journal_name(name))

    def journal_key(self, name: str) -> str:
        """索引与过滤用的期刊键：表内期刊取规范全名的归一化形式，别名因此合并。"""
        entry = self.journal(name)
        return normalize_journal_name(entry.name if entry else name)

    def journal_abbr(self, name: str | None) -> str | None:
        entry = self.journal(name)
        return entry.abbr if entry else None

    def is_top_journal(self, name: str | None) -> bool:
        entry = self.journal(name)
        return bool(entry and entry.top)

    def add_journal(self, name: str, abbr: str, unreviewed: bool = True) -> None:
        name = name.strip()
        abbr = abbr.strip()
        if not name:
            raise _vocab_error("期刊名不能为空")
        if not _ABBR_RE.fullmatch(abbr):
            raise _vocab_error(f"期刊缩写只能含字母和数字：{abbr!r}", abbr=abbr)
        existing = self.journal(name)
        if existing is not None:
            if existing.abbr == abbr:
                return
            raise PaperNestError(
                ErrorCode.VOCAB_CONFLICT,
                f"期刊「{existing.name}」已有缩写 {existing.abbr}，同一期刊只能有一个缩写",
                {"name": name, "abbr": abbr, "existing_abbr": existing.abbr},
            )
        for j in self.journals:
            if j.abbr.casefold() == abbr.casefold():
                raise PaperNestError(
                    ErrorCode.VOCAB_CONFLICT,
                    f"缩写 {abbr} 已被「{j.name}」占用",
                    {"name": name, "abbr": abbr, "owner": j.name},
                )
        self.journals.append(JournalEntry(name=name, abbr=abbr, unreviewed=unreviewed))
        self._reindex()

    def rename_journal_abbr(self, old: str, new: str) -> str:
        """把缩写为 old 的期刊改成 new（大小写敏感找 old，citekey 里写的就是它）；返回期刊全名。"""
        new = new.strip()
        if not _ABBR_RE.fullmatch(new):
            raise _vocab_error(f"期刊缩写只能含字母和数字：{new!r}", abbr=new)
        target = next((j for j in self.journals if j.abbr == old), None)
        if target is None:
            raise PaperNestError(
                ErrorCode.INVALID_ARGUMENT, f"词表里没有缩写为 {old} 的期刊", {"abbr": old}
            )
        for j in self.journals:
            if j is not target and j.abbr.casefold() == new.casefold():
                raise PaperNestError(
                    ErrorCode.VOCAB_CONFLICT,
                    f"缩写 {new} 已被「{j.name}」占用",
                    {"abbr": new, "owner": j.name},
                )
        target.abbr = new
        self._reindex()
        return target.name

    # ---- 表征方法 ----

    def split_characterization_prefix(self, raw: str) -> tuple[str | None, str]:
        """去掉旧的 unmapped: 前缀后拆出 (规范前缀或 None, 余下写法)。"""
        s = raw.strip()
        # 旧系统遗留的 unmapped: 前缀不属于规范写法，读入时去掉
        if s.lower().startswith("unmapped:"):
            s = s[len("unmapped:") :].strip()
        for p, rx in self._prefix_res:
            m = rx.match(s)
            if m and s[m.end() :].strip():
                return p.name, s[m.end() :].strip()
        return None, s

    def add_method(self, name: str, unreviewed: bool = True) -> bool:
        """加入一个表征方法候选；已有同名（大小写不敏感，含别名）时不动，返回是否新增。"""
        name = name.strip()
        if not name:
            raise _vocab_error("表征方法名不能为空")
        if _fold(name) in self._method_map:
            return False
        self.methods.append(MethodEntry(name=name, unreviewed=unreviewed))
        self._reindex()
        return True

    def normalize_characterization(self, raw: str) -> tuple[str, bool]:
        s = raw.strip()
        if s.lower().startswith("unmapped:"):
            s = s[len("unmapped:") :].strip()
        prefix, rest = self.split_characterization_prefix(s)
        entry = self._method_map.get(_fold(rest))
        if entry is None:
            return s, False
        return (f"{prefix} {entry.name}" if prefix else entry.name), True

    def absorb_characterization(
        self, raws: Iterable[str]
    ) -> tuple[list[str], list[str], list[str]]:
        """逐项归一；映射不上的原文进 unmapped，去掉前缀后的方法名以 unreviewed 收编进词表。

        返回 (规范写法, 未映射原文, 新增的方法名)，前两者保持输入顺序（不去重）。
        入库、重生成、维护归一共用，保证"映射不上 → 候选"只有一套规则。
        """
        mapped: list[str] = []
        unmapped: list[str] = []
        new_candidates: list[str] = []
        for raw in raws:
            name, ok = self.normalize_characterization(raw)
            if ok:
                mapped.append(name)
                continue
            if not name:
                continue
            unmapped.append(name)
            _, rest = self.split_characterization_prefix(name)
            if rest and self.add_method(rest, unreviewed=True):
                new_candidates.append(rest)
        return mapped, unmapped, new_candidates

    def unreviewed_items(self) -> dict[str, list[str]]:
        return {
            "tags": [t.name for t in self.tags if t.unreviewed],
            "journals": [j.name for j in self.journals if j.unreviewed],
            "characterization": [m.name for m in self.methods if m.unreviewed],
        }


def _prefix_patterns(prefixes: list[PrefixEntry]) -> list[tuple[PrefixEntry, re.Pattern[str]]]:
    """每个前缀一条正则，名称与别名合并；长的写法在前，避免"原位"吃掉"非原位"的一部分。"""
    out: list[tuple[PrefixEntry, re.Pattern[str]]] = []
    for p in prefixes:
        forms = sorted({p.name, *p.aliases}, key=len, reverse=True)
        alts = []
        for form in forms:
            words = [re.escape(w) for w in form.split()]
            if not words:
                continue
            body = r"[\s\-]*".join(words)
            # 含非 ASCII（中文）的写法可与方法名粘连（"原位Raman"），其余须以空格或连字符隔开
            glued = any(ord(c) > 127 for c in form)
            alts.append(body + (r"[\s\-]*" if glued else r"[\s\-]+"))
        if alts:
            out.append((p, re.compile("(?:" + "|".join(alts) + ")", re.IGNORECASE)))
    return out

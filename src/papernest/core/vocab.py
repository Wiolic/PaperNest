"""词表：标签、期刊、表征方法的加载、保存与归一化（DATA_MODEL 第 5 节）。

discovery.yaml 由独立的 load/save 处理（`load_discovery` / `save_discovery`，规格 08 第 2.1 节）；
`Vocab.save()` 不会碰它。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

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
    iso_abbr: str | None = None  # v2：ISO 4 缩写，供引用样式用；只在非空时写出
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
        journals = []
        for j in self.journals:
            d = j.model_dump()
            if not d["iso_abbr"]:  # 只在非空时写出，没有缩写的条目格式不变
                del d["iso_abbr"]
            journals.append(d)
        return _dump({"journals": journals})

    def render_characterization(self) -> str:
        methods = []
        for m in self.methods:
            d = m.model_dump()
            if not d["unreviewed"]:  # 只在待确认时写出，已有词表文件的格式不变
                del d["unreviewed"]
            methods.append(d)
        return _dump({"prefixes": [p.model_dump() for p in self.prefixes], "methods": methods})

    def render_tags(self) -> str:
        return _dump({"tags": [t.model_dump() for t in self.tags]})

    def save(self) -> None:
        d = self.vocab_dir
        d.mkdir(parents=True, exist_ok=True)
        atomic_write(d / "tags.yaml", self.render_tags())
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

    def tag_entry(self, name: str) -> TagEntry | None:
        return self._tag_map.get(_fold(name.strip()))

    def rename_tag(self, old: str, new: str) -> bool:
        """改词表条目的名字（别名保留，新名若曾是别名则去掉）；没有该条目返回 False。"""
        entry = self.tag_entry(old)
        if entry is None:
            return False
        new = new.strip()
        entry.name = new
        entry.aliases = [a for a in entry.aliases if _fold(a) != _fold(new)]
        self._reindex()
        return True

    def remove_tag(self, name: str) -> bool:
        entry = self.tag_entry(name)
        if entry is None:
            return False
        self.tags = [t for t in self.tags if t is not entry]
        self._reindex()
        return True

    def merge_tag(self, src: str, dst: str) -> None:
        """删 src 条目，src 名与它的别名并入 dst 的别名；dst 不在词表时先以待确认加入。"""
        src_entry = self.tag_entry(src)
        if self.tag_entry(dst) is None:
            self.add_tag(dst, unreviewed=True)
        dst_entry = self.tag_entry(dst)
        assert dst_entry is not None
        names = [src, *(src_entry.aliases if src_entry else [])]
        if src_entry is not None:
            self.tags = [t for t in self.tags if t is not src_entry]
        have = {_fold(dst_entry.name), *(_fold(a) for a in dst_entry.aliases)}
        for n in names:
            if _fold(n) not in have:
                dst_entry.aliases.append(n)
                have.add(_fold(n))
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


# ---- discovery.yaml（规格 08 第 2.1 节；独立于 Vocab 对象） ----

_REGEX_MAX_LEN = 300
_QUERY_MAX_LEN = 200
_UNCLEAR = "Unclear"
DISCOVERY_FILE = "discovery.yaml"

_ELEMENT_TABLE = """
H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se
Br Kr Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb
Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm
Bk Cf Es Fm Md No Lr Rf Db Sg Bh Hs Mt Ds Rg Cn Nh Fl Mc Lv Ts Og
"""
_ELEMENT_SYMBOLS = _ELEMENT_TABLE.split()
# 规则正则里的占位符，编译时展开成"任一元素符号"（保持规则本身短于长度上限）
_EL = "@EL@"
_EL_ALT = "|".join(sorted(_ELEMENT_SYMBOLS, key=len, reverse=True))
_FORMULA_TAIL = r"(?:\d+(?:\.\d+)?)?[xδ]?"  # 化学计量数、小数、x、δ


def _expand(pattern: str) -> str:
    return pattern.replace(_EL, f"(?:{_EL_ALT})")


def _alloy(sym: str) -> str:
    # 连写合金（RuIrOx、Ru0.5Ir0.5O2）：整词须能拆成元素符号序列，其中含 sym 才算命中；
    # 靠回溯找拆法，Iron、Irradiation 拆不成，所以不中
    seg = rf"(?:{_EL}){_FORMULA_TAIL}"
    return rf"(?<![A-Za-z])(?:{seg})*?{sym}{_FORMULA_TAIL}(?:{seg})*(?![A-Za-z])"


_IR = rf"(?<![A-Za-z])(Ir|(?i:iridium))(?![a-z])|{_alloy('Ir')}"
_RU = rf"(?<![A-Za-z])(Ru|(?i:ruthenium))(?![a-z])|{_alloy('Ru')}"
_NON_PGM = (
    r"(?i)\b(cobalt|nickel|manganese|iron|non-?PGM|non-?precious|earth-abundant"
    r"|platinum-group-metal-free|PGM-free)\b|(?<![A-Za-z])(CoO|NiO|MnO|FeO)"
)


class CategoryRule(_Entry):
    name: str
    pattern: str | None = None  # 只有一条 patterns 的简写
    patterns: list[str] | None = None

    @field_validator("name")
    @classmethod
    def _name_ok(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("类别名不能为空")
        if v == _UNCLEAR:
            raise ValueError(f"类别名不得为 {_UNCLEAR}（它是「都不命中」的保留值）")
        return v

    @model_validator(mode="after")
    def _one_form(self) -> CategoryRule:
        if (self.pattern is None) == (self.patterns is None):
            raise ValueError(f"类别「{self.name}」的 pattern 与 patterns 必须二选一")
        pats = self.all_patterns
        if not pats:
            raise ValueError(f"类别「{self.name}」至少要有一条正则")
        for p in pats:
            if len(p) > _REGEX_MAX_LEN:
                raise ValueError(f"类别「{self.name}」的正则超过 {_REGEX_MAX_LEN} 字符")
            try:
                re.compile(_expand(p))
            except re.error as e:
                raise ValueError(f"类别「{self.name}」的正则无法编译：{p!r}（{e}）") from e
        return self

    @property
    def all_patterns(self) -> list[str]:
        if self.patterns is not None:
            return self.patterns
        return [self.pattern] if self.pattern is not None else []


DEFAULT_CATEGORIES = (
    CategoryRule(name="Ir-Ru-mixed", patterns=[_IR, _RU]),
    CategoryRule(name="Ir-based", pattern=_IR),
    CategoryRule(name="Ru-based", pattern=_RU),
    CategoryRule(name="Non-PGM", pattern=_NON_PGM),
)


def _default_categories() -> list[CategoryRule]:
    return [c.model_copy(deep=True) for c in DEFAULT_CATEGORIES]


class DiscoveryField(_Entry):
    name: str
    description: str = ""
    queries: list[str]
    journals: Literal["top"] | list[str]
    backfill_years: int = Field(default=5, ge=1)
    search_scope: Literal["title_abstract", "all"] = "title_abstract"
    work_types: list[str] = Field(default_factory=lambda: ["article", "review"])
    categories: list[CategoryRule] = Field(default_factory=_default_categories)
    classify_on: Literal["title", "title_abstract"] = "title"
    authors: list[str] = Field(default_factory=list)  # 预留，阶段 8 不实现

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("领域名不能为空")
        return v

    @field_validator("queries")
    @classmethod
    def _clean_queries(cls, v: list[str]) -> list[str]:
        # OpenAlex filter 值里逗号是分隔符，故换成空格
        out = [re.sub(r"\s+", " ", q.replace(",", " ")).strip() for q in v]
        if not out:
            raise ValueError("queries 至少要有 1 条检索式")
        for q in out:
            if not q:
                raise ValueError("检索式不能为空")
            if len(q) > _QUERY_MAX_LEN:
                raise ValueError(f"检索式超过 {_QUERY_MAX_LEN} 字符：{q[:30]}…")
        return out


class DiscoveryConfig(_Entry):
    fields: list[DiscoveryField] = Field(default_factory=list)
    source_overrides: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _unique_names(self) -> DiscoveryConfig:
        seen: set[str] = set()
        for f in self.fields:
            if f.name in seen:
                raise ValueError(f"领域名重复：{f.name}")
            seen.add(f.name)
        return self

    def field(self, name: str) -> DiscoveryField | None:
        return next((f for f in self.fields if f.name == name), None)


def parse_discovery(data: Any, source: str = DISCOVERY_FILE) -> DiscoveryConfig:
    """校验已解析的 YAML 内容；任何不合法都报 config_invalid（中文信息）。"""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise _vocab_error(f"{source} 格式不对（顶层应为映射）")
    try:
        return DiscoveryConfig.model_validate(data)
    except ValidationError as e:
        msgs = []
        for err in e.errors(include_url=False, include_input=False, include_context=False):
            loc = ".".join(str(x) for x in err["loc"])
            msgs.append(f"{loc}：{err['msg']}" if loc else err["msg"])
        raise _vocab_error(f"{source} 不合法：" + "；".join(msgs), errors=msgs) from e


def load_discovery(vocab_dir: Path) -> DiscoveryConfig:
    """读 <vocab_dir>/discovery.yaml；文件不存在等同 `fields: []`。"""
    path = Path(vocab_dir) / DISCOVERY_FILE
    return parse_discovery(_read_yaml(path), path.name)


def render_discovery(cfg: DiscoveryConfig) -> str:
    fields = []
    for f in cfg.fields:
        d = f.model_dump(exclude_none=True)
        fields.append(d)
    data: dict[str, Any] = {"fields": fields}
    if cfg.source_overrides:
        data["source_overrides"] = dict(cfg.source_overrides)
    return _dump(data)


def save_discovery(vocab_dir: Path, cfg: DiscoveryConfig) -> None:
    atomic_write(Path(vocab_dir) / DISCOVERY_FILE, render_discovery(cfg))


@lru_cache(maxsize=512)
def _compiled(pattern: str) -> re.Pattern[str]:
    return re.compile(_expand(pattern))


def classify(title: str, abstract: str | None, rules: list[CategoryRule], on: str) -> str:
    """自上而下，第一条 patterns 全部命中的规则名；都不中为 Unclear。"""
    text = f"{title} {abstract or ''}" if on == "title_abstract" else title
    for rule in rules:
        if all(_compiled(p).search(text) for p in rule.all_patterns):
            return rule.name
    return _UNCLEAR

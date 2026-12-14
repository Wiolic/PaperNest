"""核心数据模型。所有校验规则集中在这里（DATA_MODEL 第 2、3、4、6 节）。"""

from __future__ import annotations

import re
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import SplitResult, unquote, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from papernest.core.textsim import is_missing_doi

CITEKEY_RE = re.compile(r"^(\d{4}|unknown)-[A-Za-z0-9]+-[A-Za-z0-9]+(-[A-Za-z0-9]+)*$")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PaperType(StrEnum):
    COMPUTATIONAL = "computational"
    EXPERIMENTAL = "experimental"
    COMBINED = "combined"
    REVIEW = "review"


class Status(StrEnum):
    UNREAD = "unread"
    SKIMMED = "skimmed"
    READ = "read"


class EntryType(StrEnum):
    ARTICLE = "article"
    REVIEW = "review"
    CONFERENCE = "conference"
    PREPRINT = "preprint"
    CHAPTER = "chapter"
    BOOK = "book"
    THESIS = "thesis"
    WEBPAGE = "webpage"
    OTHER = "other"


_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_DOI_PREFIX_RE = re.compile(
    r"^(?:https?://(?:dx\.)?doi\.org/|(?:dx\.)?doi\.org/|doi\s*:\s*|doi\s+)", re.IGNORECASE
)


def _balanced_strip(s: str) -> str:
    """去尾随的 `.,;:`，以及不成对的 `)`、`]`（`S0000-0000(00)00000-0` 的括号成对，保留）。"""
    while s:
        unpaired_paren = s[-1] == ")" and s.count(")") > s.count("(")
        unpaired_bracket = s[-1] == "]" and s.count("]") > s.count("[")
        if s[-1] in ".,;:" or unpaired_paren or unpaired_bracket:
            s = s[:-1]
        else:
            break
    return s


def normalize_doi(raw: str | None) -> str | None:
    """DOI 的唯一归一化入口（DATA_MODEL 3.2）；占位值与空串返回 None。"""
    if raw is None or is_missing_doi(raw):
        return None
    s = unquote(raw).strip().strip("<>\"'").strip()
    while True:
        m = _DOI_PREFIX_RE.match(s)
        if not m:
            break
        s = s[m.end() :].strip()
    s = _balanced_strip(s.strip()).lower()
    if not s or is_missing_doi(s):
        return None
    return s


def is_valid_doi(doi: str | None) -> bool:
    return doi is not None and _DOI_RE.fullmatch(doi) is not None


_DEFAULT_PORTS = {"http": 80, "https": 443}


def normalize_url(raw: str | None) -> str | None:
    """网址的唯一归一化入口（DATA_MODEL 3.2）。

    只允许 http/https；scheme 与主机名小写；去默认端口、去 `#片段`；保留查询串；
    不去尾斜杠。空串、非 http(s)、无主机名的返回 None。
    """
    if raw is None:
        return None
    s = raw.strip().strip("<>\"'").strip()
    if not s:
        return None
    try:
        parts = urlsplit(s)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    netloc = host.lower()
    if ":" in netloc:  # IPv6 字面量要加回方括号
        netloc = f"[{netloc}]"
    if parts.username is not None:
        userinfo = parts.username + (f":{parts.password}" if parts.password is not None else "")
        netloc = f"{userinfo}@{netloc}"
    if port is not None and port != _DEFAULT_PORTS[scheme]:
        netloc = f"{netloc}:{port}"
    return urlunsplit(SplitResult(scheme, netloc, parts.path, parts.query, ""))


_STR_FIELDS = (
    "citekey",
    "title",
    "journal",
    "doi",
    "url",
    "volume",
    "issue",
    "pages",
    "methods",
    "system",
)
_LIST_FIELDS = (
    "authors",
    "tags",
    "keywords",
    "characterization",
    "characterization_unmapped",
    "related",
    "si_files",
)


class Paper(_Model):
    """笔记 frontmatter；字段声明顺序即写出顺序。"""

    citekey: str
    title: str
    authors: list[str]
    year: int | None = Field(strict=True, ge=1800, le=2100)
    journal: str | None
    doi: str | None
    # 可选键（v2）：缺省 null，只在非空时写出
    url: str | None = None
    accessed: date | None = None
    volume: str | None
    issue: str | None
    pages: str | None
    entry_type: EntryType
    type: PaperType | None
    tags: list[str]
    keywords: list[str]
    methods: str
    characterization: list[str]
    characterization_unmapped: list[str]
    system: str
    status: Status
    rating: int | None = Field(strict=True, ge=1, le=5)
    related: list[str]
    si_files: list[str]
    added: datetime
    # 可选键（v3）：笔记的来历；缺省 None = 全文笔记，只在非空时写出
    note_basis: Literal["abstract", "metadata"] | None = None

    @field_validator("note_basis", mode="before")
    @classmethod
    def _note_basis(cls, v: Any) -> Any:
        # 读入时 "fulltext" 等同缺省（写回时不写出）
        return None if v == "fulltext" else v

    @model_validator(mode="before")
    @classmethod
    def _ints_to_str(cls, data: Any) -> Any:
        """手写 `volume: 12`、`keywords: [2D, 3]` 合法：整数（非布尔）转字符串。"""
        if not isinstance(data, dict):
            return data

        def conv(v: Any) -> Any:
            return str(v) if isinstance(v, int) and not isinstance(v, bool) else v

        out = dict(data)
        for key in _STR_FIELDS:
            if key in out:
                out[key] = conv(out[key])
        for key in _LIST_FIELDS:
            if isinstance(out.get(key), list):
                out[key] = [conv(x) for x in out[key]]
        return out

    @field_validator("citekey")
    @classmethod
    def _citekey(cls, v: str) -> str:
        if not CITEKEY_RE.fullmatch(v):
            raise ValueError(f"citekey 格式不合法: {v!r}")
        return v

    @field_validator("doi")
    @classmethod
    def _doi(cls, v: str | None) -> str | None:
        return normalize_doi(v)

    @field_validator("url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        return normalize_url(v)

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        v = re.sub(r"\s*[\r\n]+\s*", " ", v).strip()
        if not v:
            raise ValueError("title 不能为空")
        return v

    @field_validator("accessed", mode="before")
    @classmethod
    def _accessed(cls, v: Any) -> Any:
        # YAML 里无引号日期读出 date；datetime 只取日期部分
        if isinstance(v, datetime):
            return v.date()
        return v

    @field_validator("added")
    @classmethod
    def _added(cls, v: datetime) -> datetime:
        # 秒精度的本地时间（naive）；带时区的换成本地时间
        if v.tzinfo is not None:
            v = v.astimezone().replace(tzinfo=None)
        return v.replace(microsecond=0)


# 保留小节标题（DATA_MODEL 3.1；10e 第 1.2 节）：按"未知小节"读写，代码特殊对待
RESEARCH_NOTE_HEADING = "研究笔记"
ABSTRACT_HEADING = "摘要"
RESERVED_HEADINGS: frozenset[str] = frozenset({RESEARCH_NOTE_HEADING, ABSTRACT_HEADING})


class SectionCfg(_Model):
    id: str
    heading: str


class Section(_Model):
    """正文小节。`id` 为 None 表示配置里没有的自定义小节；`heading=""` 表示前置内容。"""

    id: str | None = None
    heading: str
    content: str = ""

    @field_validator("heading")
    @classmethod
    def _heading(cls, v: str) -> str:
        return re.sub(r"\s*[\r\n]+\s*", " ", v).strip()

    @field_validator("content")
    @classmethod
    def _content(cls, v: str) -> str:
        # 去掉首尾的空白行（保留首行缩进），统一 LF
        lines = v.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        while lines and not lines[0].strip():
            lines.pop(0)
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join(line.rstrip() if not line.strip() else line for line in lines)


class Note(_Model):
    paper: Paper
    sections: list[Section] = Field(default_factory=list)

    def section(self, id: str) -> str:
        for s in self.sections:
            if s.id == id:
                return s.content
        return ""

    def body_markdown(self) -> str:
        """frontmatter 之后的正文；非空时以单个换行结尾。"""
        blocks: list[str] = []
        for s in self.sections:
            if s.heading == "":
                blocks.append(s.content + "\n" if s.content else "")
                continue
            blocks.append(f"## {s.heading}\n" + (s.content + "\n" if s.content else ""))
        blocks = [b for b in blocks if b]
        return "\n".join(blocks)


class Attachment(_Model):
    path: Path
    kind: Literal["main", "si"]


PERFORMANCE_COLUMNS: tuple[str, ...] = (
    "citekey",
    "row_id",
    "test_type",
    "reaction",
    "electrolyte",
    "temperature_C",
    "catalyst_loading_mg_cm2",
    "current_density_ref_mA_cm2",
    "overpotential_mV",
    "cell_voltage_V",
    "tafel_slope_mV_dec",
    "stability_duration_h",
    "degradation_rate",
    "other_metrics",
    "source_location",
    "sample",
    "sample_role",
)
# 阶段 7 第七段之前的 CSV 只有这些列；读到时 sample 两列按空处理
LEGACY_PERFORMANCE_COLUMNS: tuple[str, ...] = PERFORMANCE_COLUMNS[:15]


class PerformanceRow(_Model):
    citekey: str
    row_id: str
    test_type: Literal["half-cell", "MEA", "full-cell", "unknown"] = "unknown"
    reaction: str | None = None
    electrolyte: str | None = None
    temperature_C: float | None = None
    catalyst_loading_mg_cm2: float | None = None
    current_density_ref_mA_cm2: float | None = None
    overpotential_mV: float | None = None
    cell_voltage_V: float | None = None
    tafel_slope_mV_dec: float | None = None
    stability_duration_h: float | None = None
    degradation_rate: str | None = None
    other_metrics: str | None = None
    source_location: str | None = None
    sample: str | None = None
    sample_role: Literal["main", "control"] | None = None

    @field_validator("sample", "sample_role", mode="before")
    @classmethod
    def _blank_text_is_none(cls, v: Any) -> Any:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator(
        "temperature_C",
        "catalyst_loading_mg_cm2",
        "current_density_ref_mA_cm2",
        "overpotential_mV",
        "cell_voltage_V",
        "tafel_slope_mV_dec",
        "stability_duration_h",
        mode="before",
    )
    @classmethod
    def _blank_is_none(cls, v: Any) -> Any:
        # CSV 里的空单元格读成空串
        if isinstance(v, str) and not v.strip():
            return None
        return v


# ---- papernest.toml ----


class LibraryMeta(_Model):
    format_version: int = 1
    name: str = "我的文献库"


class LlmCfg(_Model):
    base_url: str = "https://api.deepseek.com"
    model_extract: str = "deepseek-v4-flash"
    model_summarize: str = "deepseek-v4-pro"
    max_concurrency: int = 4
    timeout_seconds: int = 120
    max_fulltext_chars: int = 200000
    # 入库时附带的 SI 文字上限；与主文合计仍受 max_fulltext_chars 限制
    max_si_chars: int = Field(default=60000, ge=0)


class IngestCfg(_Model):
    skip_non_journal: bool = True
    title_duplicate_threshold: float = 0.90
    si_filename_threshold: float = 0.82
    si_filename_min_chars: int = 10
    si_orphan_auto_threshold: float = 0.85
    si_orphan_report_threshold: float = 0.55
    crossref_title_threshold: float = 0.90
    exclude_folder_names: list[str] = Field(default_factory=list)
    max_upload_mb: int = Field(default=200, ge=1)  # API 上传单文件上限


def _default_sections() -> list[SectionCfg]:
    return [
        SectionCfg(id="summary", heading="三句话总结"),
        SectionCfg(id="problem_conclusion", heading="研究问题与核心结论"),
        SectionCfg(id="method_points", heading="方法要点"),
        SectionCfg(id="key_results", heading="关键图表与数据"),
        SectionCfg(id="relevance", heading="与我课题的关联"),
        SectionCfg(id="caveats", heading="质疑与局限"),
        SectionCfg(id="further_reading", heading="值得追的参考文献"),
    ]


class NoteCfg(_Model):
    language: str = "zh"
    readable_wrap: int = 60
    sections: list[SectionCfg] = Field(default_factory=_default_sections)

    @field_validator("sections")
    @classmethod
    def _no_reserved_headings(cls, v: list[SectionCfg]) -> list[SectionCfg]:
        # 保留小节由代码特殊对待，不允许配置占用（10e 第 1.2 节）
        for s in v:
            if s.heading in RESERVED_HEADINGS:
                raise ValueError(f"小节标题不能用保留标题“{s.heading}”")
        return v


class NetworkCfg(_Model):
    contact_email: str = ""


class AcquireCfg(_Model):
    min_interval_seconds: int = 20
    daily_limit: int = 50
    institutional: bool = False
    login_url: str = ""
    jitter_seconds: int = 10
    batch_limit: int = 20
    per_host_hourly_limit: int = 10
    challenge_wait_minutes: int = 5
    max_pdf_mb: int = 100
    watch_dir: str = ""  # 协助下载监视的目录；空 = <用户主目录>/Downloads
    extension_port: int = Field(default=47615, ge=1, le=65535)  # 扩展接收端端口（仅 127.0.0.1）
    claim_wait_seconds: int = Field(default=60, ge=1, le=600)  # 扩展 claim 最多阻塞多久


class DiscoveryCfg(_Model):
    overlap_days: int = 60
    max_results_per_query: int = 2000
    title_duplicate_threshold: float = 0.90


class WordCfg(_Model):
    default_style: str = "american-chemical-society"
    bibliography_heading: str = "References"
    cite_position: Literal["before_punct", "after_punct"] = "before_punct"
    csl_dir: str = ""  # 用户自定义 CSL 文件夹，空 = 不用


class WebCfg(_Model):
    max_page_mb: int = Field(default=10, ge=1, le=200)
    min_text_chars: int = Field(default=500, ge=0)
    per_host_interval_s: float = Field(default=2, ge=0)


class LibraryConfig(_Model):
    library: LibraryMeta = Field(default_factory=LibraryMeta)
    llm: LlmCfg = Field(default_factory=LlmCfg)
    ingest: IngestCfg = Field(default_factory=IngestCfg)
    note: NoteCfg = Field(default_factory=NoteCfg)
    network: NetworkCfg = Field(default_factory=NetworkCfg)
    acquire: AcquireCfg = Field(default_factory=AcquireCfg)
    discovery: DiscoveryCfg = Field(default_factory=DiscoveryCfg)
    word: WordCfg = Field(default_factory=WordCfg)
    web: WebCfg = Field(default_factory=WebCfg)


class ServeCfg(_Model):
    port: int = Field(default=8765, ge=1, le=65535)


_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")
_MARKER_MAX = 40
_SELECTOR_MAX = 200


def _check_markers(v: list[str], *, max_len: int, max_items: int, what: str) -> list[str]:
    if len(v) > max_items:
        raise ValueError(f"{what}至多 {max_items} 条")
    for x in v:
        if not x.strip():
            raise ValueError(f"{what}不能有空条目")
        if len(x) > max_len:
            raise ValueError(f"{what}每条至多 {max_len} 字")
    return v


class AutologinCfg(_Model):
    """扩展自动登录机构入口（规格 08c 第 2.1 节）。全部非秘密；账号密码在系统凭据库。"""

    enabled: bool = False
    auth_host: str = ""  # 学校统一认证页主机，精确匹配，只 https
    idp_entity_id: str = ""
    username_selector: str = ""
    password_selector: str = ""
    submit_mode: Literal["auto", "form", "click"] = "auto"
    submit_selector: str = ""
    submit_texts: list[str] = Field(
        default_factory=lambda: ["登录", "登 录", "log in", "login", "sign in", "登入"]
    )
    error_markers: list[str] = Field(default_factory=list)
    second_factor_markers: list[str] = Field(
        default_factory=lambda: ["短信验证码", "动态码", "二次认证", "二次验证", "captcha"]
    )
    login_wait_seconds: int = Field(default=120, ge=10, le=1800)
    form_wait_seconds: int = Field(default=10, ge=1, le=60)
    submit_settle_seconds: int = Field(default=15, ge=1, le=120)

    @field_validator("auth_host")
    @classmethod
    def _auth_host(cls, v: str) -> str:
        v = v.strip().lower()
        if v and (len(v) > 253 or not _HOST_RE.match(v)):
            raise ValueError("auth_host 只能是主机名（无协议、路径、端口、通配）")
        return v

    @field_validator("idp_entity_id")
    @classmethod
    def _idp(cls, v: str) -> str:
        v = v.strip()
        if v and not (v.startswith("https://") or v.startswith("urn:")):
            raise ValueError("idp_entity_id 必须以 https:// 或 urn: 开头")
        if len(v) > 500 or any(c.isspace() for c in v):
            raise ValueError("idp_entity_id 不合法")
        return v

    @field_validator("username_selector", "password_selector", "submit_selector")
    @classmethod
    def _selector(cls, v: str) -> str:
        v = v.strip()
        if len(v) > _SELECTOR_MAX:
            raise ValueError(f"选择器至多 {_SELECTOR_MAX} 字")
        return v

    @field_validator("submit_texts")
    @classmethod
    def _submit_texts(cls, v: list[str]) -> list[str]:
        return _check_markers(v, max_len=20, max_items=10, what="submit_texts")

    @field_validator("error_markers", "second_factor_markers")
    @classmethod
    def _markers(cls, v: list[str]) -> list[str]:
        return _check_markers(v, max_len=_MARKER_MAX, max_items=20, what="标记")

    @property
    def config_complete(self) -> bool:
        """配置里填了该填的（不含凭据）；click 模式须有 submit_selector。"""
        if not self.auth_host or not self.idp_entity_id:
            return False
        return not (self.submit_mode == "click" and not self.submit_selector)


class UserConfig(_Model):
    """用户级配置（不属于任何一个库，不含密钥）。"""

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy_keys(cls, data: Any) -> Any:
        # 网页前端退役后 serve.open_browser 已无意义：旧文件里的静默丢弃（10e 第 10 节）
        if isinstance(data, dict) and isinstance(data.get("serve"), dict):
            serve = {k: v for k, v in data["serve"].items() if k != "open_browser"}
            return {**data, "serve": serve}
        return data

    default_library: str | None = None
    recent_libraries: list[str] = Field(default_factory=list, max_length=10)
    serve: ServeCfg = Field(default_factory=ServeCfg)
    autologin: AutologinCfg = Field(default_factory=AutologinCfg)

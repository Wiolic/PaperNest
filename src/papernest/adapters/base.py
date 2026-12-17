"""适配器的 Protocol 与数据类。服务层与测试替身都以此为准（规格 04 第 2 节）。"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextvars import ContextVar
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

M = TypeVar("M", bound=BaseModel)

Tier = Literal["extract", "summarize"]

# 当前线程正在执行的任务的"取消检查"：已取消则抛 PaperNestError(CANCELLED)。
# 由任务执行器设置、适配器在长等待（如重试退避）中调用，免得适配器依赖 services。
# 不经任务执行器（测试、CLI 直调）时为 None，即不检查。
cancel_check: ContextVar[Callable[[], None] | None] = ContextVar("cancel_check", default=None)


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class UsageRecord(_Frozen):
    at: datetime
    tier: Tier
    model: str
    prompt_tokens: int
    completion_tokens: int
    job_id: str | None = None


class LLMClient(Protocol):
    def complete_json(
        self,
        tier: Tier,
        system: str,
        user: str,
        schema: type[M],
        *,
        job_id: str | None = None,
        on_event: Callable[[str], None] | None = None,
        thinking: bool = True,
        timeout: float | None = None,
    ) -> M: ...

    def complete_text(
        self, tier: Tier, system: str, user: str, *, job_id: str | None = None
    ) -> str: ...


class FetchedPage(_Frozen):
    """网页抓取结果（规格 10b 第 2 节）。content_type 已去参数并小写，charset 取自 HTTP 头。"""

    final_url: str
    status: int
    content_type: str
    charset: str | None = None
    body: bytes
    fetched_at: datetime


class WebFetcher(Protocol):
    def fetch(self, url: str) -> FetchedPage:
        """失败抛 adapters.web.WebFetchError（带机器可读的 reason）。"""
        ...


class AuthorName(_Frozen):
    given: str | None = None
    family: str | None = None
    literal: str | None = None  # 机构作者只有 literal

    def display(self) -> str:
        """ "名 姓"，写进 Paper.authors。"""
        if self.given or self.family:
            return " ".join(p for p in (self.given, self.family) if p)
        return self.literal or ""


class WorkMeta(_Frozen):
    """Crossref / OpenAlex 的统一书目记录。"""

    source: Literal["crossref", "openalex"]
    doi: str | None = None
    title: str
    authors: list[AuthorName] = []
    year: int | None = None
    journal: str | None = None
    journal_short: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    work_type: str = ""
    issn: list[str] = []
    abstract: str | None = None
    url: str | None = None
    # 以下仅 OpenAlex 转换填写（阶段 8 查新用）
    openalex_id: str | None = None
    publication_date: date | None = None
    is_oa: bool | None = None
    oa_url: str | None = None
    landing_url: str | None = None


class TitleMatch(_Frozen):
    work: WorkMeta
    similarity: float


class CrossrefClient(Protocol):
    def by_doi(self, doi: str) -> WorkMeta | None: ...

    def search_title(self, title: str, *, threshold: float) -> TitleMatch | None: ...


class PdfText(_Frozen):
    pages: list[str]
    page_count: int
    char_count: int
    is_scanned: bool
    truncated: bool = False

    def text(self) -> str:
        return "\n\n".join(self.pages)


class PdfTextExtractor(Protocol):
    def extract(
        self, path: Path, *, max_chars: int | None = None, max_pages: int | None = None
    ) -> PdfText: ...


class OaLocation(_Frozen):
    """Unpaywall 的一个开放获取位置（规格 08 第 13.1 节）。"""

    url: str | None = None
    pdf_url: str | None = None
    host_type: Literal["publisher", "repository"] | None = None
    version: str | None = None


class OaResult(_Frozen):
    doi: str
    is_oa: bool
    pdf_url: str | None = None
    landing_url: str | None = None
    license: str | None = None
    host_type: Literal["publisher", "repository"] | None = None
    # 全部位置，仓储在前、出版商在后；上面的字段取自 best_oa_location
    locations: list[OaLocation] = []


class UnpaywallClient(Protocol):
    def lookup(self, doi: str) -> OaResult | None: ...


class SourceRef(_Frozen):
    id: str
    display_name: str
    issn_l: str | None = None


class JobHandleLike(Protocol):
    def check_cancelled(self) -> None: ...


class OpenAlexClient(Protocol):
    def work_by_doi(self, doi: str) -> WorkMeta | None: ...

    def find_source(self, journal_name: str) -> SourceRef | None: ...

    def iter_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
        job: JobHandleLike | None = None,
    ) -> Iterator[WorkMeta]: ...

    def count_works(
        self,
        *,
        search: str | None,
        source_ids: list[str],
        from_date: date | None,
        to_date: date | None,
        search_scope: Literal["title_abstract", "all"] = "title_abstract",
        work_types: list[str] | None = None,
    ) -> int: ...


# ---- 机构下载的浏览器会话（阶段 8，规格 08 第 7.1 节；真实实现是 adapters/browser.py） ----

FetchOutcome = Literal[
    "ok",
    "login_required",
    "no_access",
    "challenge",
    "no_pdf_link",
    "not_pdf",
    "too_large",
    "timeout",
    "network",
]


class BrowserFetch(_Frozen):
    outcome: FetchOutcome
    data: bytes | None = None
    method: Literal["meta", "template", "click", "user"] | None = None
    host: str
    final_url: str
    http_status: int | None = None
    steps: list[str] = []  # 给 job_log 的可读步骤，不含 cookie、请求头、查询串


class BrowserSession(Protocol):
    def is_available(self) -> bool: ...

    def open_login(self, url: str | None) -> None:
        """打开/前置窗口并导航，立即返回。"""
        ...

    def fetch_pdf(
        self,
        doi: str,
        *,
        max_bytes: int,
        timeout_s: float,
        challenge_wait_s: float,
        job: JobHandleLike | None,
    ) -> BrowserFetch: ...

    def close(self) -> None: ...


# ---- 浏览器扩展的本机接收端（阶段 8b，规格 8b 第 3 节；真实实现是 adapters/receiver.py） ----

ExtItemState = Literal["pending", "claimed", "caught", "done"]
ExtMethod = Literal["meta", "template"]
ExtOutcome = Literal[
    "challenge",
    "login_required",
    "no_access",
    "no_pdf_link",
    "not_pdf",
    "too_large",
    "timeout",
    "network",
    "handoff",
]


class SessionItem(_Frozen):
    doi: str
    state: ExtItemState


class SessionPause(_Frozen):
    reason: str
    hint: str


LoginGateState = Literal["idle", "running", "done", "failed", "paused"]
LoginOutcome = Literal["ok", "failed", "second_factor", "captcha", "timeout", "no_permission"]


class SessionAutologin(_Frozen):
    """GET /v1/session 里的自动登录摘要：只有非秘密数字与状态（规格 08c 第 4.2 节）。"""

    auth_host: str
    login_wait_s: int
    state: LoginGateState
    submit_settle_s: int
    form_wait_s: int
    # 非秘密：让扩展在请求凭据前就能判二次验证/验证码
    second_factor_markers: list[str] = []
    error_markers: list[str] = []


class SessionInfo(_Frozen):
    """GET /v1/session 的内容。`rules` 是 publisher_rules.yaml 的子集（规则只有一份）。"""

    session: str
    items: list[SessionItem]
    rules: list[dict[str, Any]] = []
    max_bytes: int
    challenge_wait_s: int
    paused: SessionPause | None = None
    autologin: SessionAutologin | None = None


class LoginDecision(_Frozen):
    """POST /v1/login/begin 的结果：go（带 sso_url）| wait | stop（带原因）。"""

    go: bool
    sso_url: str | None = None
    wait: bool = False
    retry_after_s: int | None = None  # wait 时的建议重试间隔（可选）
    stop: str | None = None


class LoginSelectors(_Frozen):
    username: str
    password: str
    submit: str
    submit_mode: Literal["auto", "form", "click"]
    submit_texts: list[str]
    form_wait_ms: int
    submit_settle_ms: int


class LoginCredentials(_Frozen):
    """POST /v1/login/credentials 的响应。账号密码只存在于这个对象与接收端的响应里。"""

    username: str = Field(repr=False)
    password: str = Field(repr=False)
    selectors: LoginSelectors
    second_factor_markers: list[str]
    error_markers: list[str]


class ClaimDecision(_Frozen):
    go: bool
    retry_after_s: int | None = None
    stop: str | None = None  # 暂停原因，或 "quota"


class ExtReport(_Frozen):
    outcome: ExtOutcome
    host: str
    method: ExtMethod | None = None
    http_status: int | None = None
    detail: str | None = None  # 至多 200 字符的固定短语


class ExtDelivery(_Frozen):
    method: ExtMethod
    host: str  # PDF 地址的主机


class DeliverOutcome(_Frozen):
    result: Literal["caught", "mismatch", "duplicate"]


class ExtensionHandler(Protocol):
    """服务层实现；接收端只负责协议与安全检查，不认识清单、闸门与库。"""

    def session(self) -> SessionInfo: ...

    def claim(self, doi: str, host: str) -> ClaimDecision:
        """可阻塞至多 claim_wait_s。"""
        ...

    def report(self, doi: str, report: ExtReport) -> None: ...

    def deliver(self, doi: str, meta: ExtDelivery, data: bytes) -> DeliverOutcome: ...

    def login_begin(self, doi: str, host: str, landing: str) -> LoginDecision: ...

    def login_credentials(self, doi: str, auth_host: str) -> LoginCredentials | None:
        """条件不满足一律 None（接收端回 409 not_in_session，不说明原因）。"""
        ...

    def login_result(self, doi: str, outcome: LoginOutcome) -> None: ...


class PdfReceiver(Protocol):
    def start(self, handler: ExtensionHandler, *, token: str, port: int, max_bytes: int) -> bool:
        """开始监听 127.0.0.1:port；False = 端口被占用。"""
        ...

    def stop(self) -> None: ...

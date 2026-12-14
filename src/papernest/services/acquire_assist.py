"""协助下载（规格 08 第 13.2 节）：用户在自己的浏览器里下载，软件接住。

软件做三件事：打开落地页、监视下载目录、接住。

软件不驱动浏览器、不读浏览器的 cookie 与数据、不点击任何东西。下载目录在库外，属于用户：
只复制进 inbox，原文件不删、不动。对不上清单的 PDF 记进 `unmatched_files`，也原样不动。

阶段 8b（规格 8b 第 4 节）：已配对浏览器扩展时，任务期间在 127.0.0.1 开接收端，扩展在落地页上
自动取 PDF 交来；本模块里的内部处理器 `_ExtHandler` 实现 `ExtensionHandler`，负责闸门
（与机构路线合并计数）、审计行与校验。用户手动下载经监视目录接住的路径照常保留。
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import uuid
from collections import deque
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from papernest.adapters import secrets
from papernest.adapters.base import (
    ClaimDecision,
    DeliverOutcome,
    ExtDelivery,
    ExtItemState,
    ExtReport,
    LoginCredentials,
    LoginDecision,
    LoginOutcome,
    LoginSelectors,
    PdfReceiver,
    SessionAutologin,
    SessionInfo,
    SessionItem,
    SessionPause,
)
from papernest.adapters.browser import (
    build_sso_url,
    load_rules,
    load_sso_platforms,
    match_rule,
)
from papernest.adapters.pdf_text import find_dois
from papernest.adapters.receiver import HttpPdfReceiver
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.library import load_user_config
from papernest.core.models import AutologinCfg, normalize_doi
from papernest.core.state import AcquireMethod, AcquireOutcome, WantedItem
from papernest.services.acquire import AcquirePaused
from papernest.services.acquire_support import (
    GATED_ROUTES,
    AcquireRuntime,
    build_filename,
    default_watch_dir,
    ingest_sources_for,
    safe_url,
    scrub_urls,
    text_matches,
    validate_pdf,
)
from papernest.services.acquire_wanted import _revive, reconcile_wanted
from papernest.services.autologin import (
    autologin_missing,
    write_last_login,
)
from papernest.services.context import ServiceContext
from papernest.services.ingest import add_to_inbox
from papernest.services.jobs import JobHandle, JobKind, register

__all__ = [
    "AssistItemResult",
    "AssistLive",
    "AssistLiveExtension",
    "AssistLiveItem",
    "AssistParams",
    "AssistPlan",
    "AssistPlanItem",
    "AssistResult",
    "plan_assist",
    "run_assist",
]

_log = logging.getLogger(__name__)
POLL_SECONDS = 2.0  # 扫描下载目录的间隔
OPEN_GAP_SECONDS = 3.0  # 两次打开网址的最短间隔
STALE_SECONDS = 5  # 修改时间早于任务开始这么久的文件视为旧文件
_PARTIAL_SUFFIXES = (".crdownload", ".part", ".tmp")
EXTENSION_SUBDIR = "PaperNest"  # 扩展 download 取法落在下载目录下的这个子文件夹（5.4），只看这一层
WARN_NO_TOKEN = "扩展未配对，运行 `acquire extension pair`"
WARN_PORT_BUSY = "扩展接收端未启动（端口被占用），本次只能手动点下载"
_EXT_PAUSE_HINT = {
    "challenge": "出版商要求人机验证，请在 Edge 里处理后重新运行 `acquire assist`",
    "login_required": "出版商要求登录，请在 Edge 里登录后重新运行 `acquire assist`",
    "login_failed": "学校账号登录失败，请在 设置 → 浏览器扩展 检查账号密码后重新运行协助下载",
    "consecutive_failures": "扩展连续 3 篇失败，请检查 Edge 的登录状态后重新运行 `acquire assist`",
}
_NO_PERMISSION_HINT = "请在扩展选项页授权学校认证页，然后重新运行协助下载"
_MAX_FAILURES = 3
_MAX_LOGIN_SUBMITS = 2  # 每次会话每个认证主机至多下发凭据（即提交）的次数（规格 08c 第 1 节）
_DETAIL_MAX = 200


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssistParams(_Model):
    wanted_ids: list[str] = Field(
        default_factory=list
    )  # 空 = 全部 wanted 且有 DOI，取前 batch_limit
    watch_dir: str | None = None  # 缺省读 [acquire] watch_dir，再缺省 <用户主目录>/Downloads
    tabs: int = Field(default=3, ge=1, le=10)  # 同时打开的落地页数
    timeout_minutes: int = Field(default=30, ge=1, le=240)
    ingest_after: bool = True
    extension: bool = True  # 已配对则启动扩展接收端；False 等同旧行为（纯手动接住）
    autologin: bool = True  # 就绪时让扩展自动登录学校账号（规格 08c 第 4.1 节）；False = 不用


class AssistPlanItem(_Model):
    wanted_id: str
    doi: str
    title: str
    landing_url: str


class AssistPlan(_Model):
    items: list[AssistPlanItem]
    skipped: list[str]
    watch_dir: str
    warnings: list[str] = Field(default_factory=list)
    extension: Literal["ready", "unpaired", "disabled"] = "disabled"
    autologin: Literal["ready", "off", "incomplete"] = "off"
    batch_limit: int = 0
    min_interval_seconds: int = 0
    today_remaining: int = 0  # 今日机构额度剩余（daily_limit 减已用，不小于 0）


class AssistItemResult(_Model):
    wanted_id: str
    status: Literal["caught", "left"]
    file: str | None = None  # 下载目录里的文件名（扩展交付的没有）
    inbox_path: str | None = None  # 相对库根，正斜杠
    via: Literal["watch", "extension"] | None = None


class AssistResult(_Model):
    items: list[AssistItemResult]
    caught: int = 0
    left: int = 0
    unmatched_files: list[str] = Field(default_factory=list)  # 文件名；原样不动
    watch_dir: str = ""
    warnings: list[str] = Field(default_factory=list)
    ingest_ready: bool = False
    ingest_sources: list[str] = Field(default_factory=list)
    ingest_job_id: str | None = None
    ingest_hint: str | None = None
    extension_used: bool = False  # 接收端确实启动过
    paused: AcquirePaused | None = None  # 扩展一侧的整批暂停（人机验证、登录、连续失败）
    # 本次会话的自动登录结果；captcha 并入 second_factor、no_permission 并入 timeout（规格字面）
    autologin: Literal["unused", "ok", "failed", "second_factor", "timeout"] = "unused"


LiveItemState = Literal["waiting", "opened", "claimed", "handoff", "caught", "failed", "left"]


class AssistLiveItem(_Model):
    wanted_id: str
    doi: str
    title: str
    state: LiveItemState
    via: Literal["watch", "extension"] | None = None
    outcome: str | None = None  # 最近一次 acquire_log.outcome 或 report.outcome
    citekey: str | None = None  # 入库后回填


class AssistLiveExtension(_Model):
    status: Literal["listening", "unpaired", "disabled", "port_busy", "stopped"]
    port: int | None = None
    last_seen_at: str | None = None  # 最近一次 GET /v1/session 的时间（接收端记录）
    next_claim_at: str | None = None  # 闸门预计下次放行时间（有等待时）


class AssistLive(_Model):
    """`job.snapshot` 写给界面的协助下载实时状态（规格 09 第 8.3 节）。

    只放界面要看的状态：不含令牌、cookie、带查询串的 URL、文件内容。
    """

    kind: Literal["acquire_assist"] = "acquire_assist"
    items: list[AssistLiveItem]
    extension: AssistLiveExtension
    paused: AcquirePaused | None = None
    watch_dir: str
    deadline_at: str  # 整个 assist 的超时时刻
    today_used: int
    daily_limit: int


def _landing(doi: str) -> str:
    return f"https://doi.org/{doi}"


def _select(ctx: ServiceContext, params: AssistParams) -> tuple[list[WantedItem], list[str]]:
    """返回 (可协助的条目, skipped 说明)。可协助 = wanted/failed 且有 DOI。"""
    reconcile_wanted(ctx)
    skipped: list[str] = []
    if params.wanted_ids:
        ids = list(dict.fromkeys(params.wanted_ids))
        rows = [ctx.state.wanted_get(i) for i in ids]
        missing = [i for i, r in zip(ids, rows, strict=True) if r is None]
        if missing:
            raise PaperNestError(
                ErrorCode.NOT_FOUND, f"找不到待下载条目：{'、'.join(missing)}", {"ids": missing}
            )
        pool = [r for r in rows if r is not None]
    else:
        pool = ctx.state.wanted_list(["wanted"])
    items: list[WantedItem] = []
    limit = ctx.library.config.acquire.batch_limit
    for w in pool:
        if w.status not in ("wanted", "failed"):
            skipped.append(f"{w.id}：状态为 {w.status}，跳过")
        elif not w.doi:
            skipped.append(f"{w.id}：没有 DOI，无法按 DOI 打开与匹配")
        elif not params.wanted_ids and len(items) >= limit:
            continue  # 超出本批上限的留到下次；继续扫完，让无 DOI 的都进 skipped
        else:
            items.append(w)
    return items, skipped


def _autologin_setup(
    params: AssistParams,
) -> tuple[AutologinCfg | None, Literal["ready", "off", "incomplete"], list[str]]:
    """本次会话是否启用自动登录（规格 08c 第 4.1 节）：开关、配置、凭据都齐才 ready。"""
    if not params.autologin or not params.extension:
        return None, "off", []
    cfg = load_user_config().autologin
    if not cfg.enabled:
        return None, "off", []
    missing = autologin_missing(cfg)
    if missing:
        return None, "incomplete", missing
    return cfg, "ready", []


def plan_assist(ctx: ServiceContext, params: AssistParams) -> AssistPlan:
    items, skipped = _select(ctx, params)
    watch = default_watch_dir(ctx, params.watch_dir)
    warnings: list[str] = []
    if not watch.is_dir():
        warnings.append(
            f"监视目录不存在：{watch}（运行时会报错；可用 --watch-dir 或配置 watch_dir）"
        )
    ext: Literal["ready", "unpaired", "disabled"] = "disabled"
    if params.extension:
        # 未配对的提示由 extension 字段表达，不进 warnings
        ext = "ready" if secrets.get_extension_token() else "unpaired"
    cfg = ctx.library.config.acquire
    day = AcquireRuntime().now().replace(hour=0, minute=0, second=0, microsecond=0)
    used = ctx.state.acquire_count(GATED_ROUTES, day)
    login_cfg, login_state, login_missing = _autologin_setup(params)
    if login_state == "incomplete":
        warnings.append(f"自动登录未配置完整：缺 {'、'.join(login_missing)}")
    return AssistPlan(
        items=[
            AssistPlanItem(
                wanted_id=w.id,
                doi=w.doi or "",
                title=w.title or "",
                landing_url=_landing(w.doi or ""),
            )
            for w in items
        ],
        skipped=skipped,
        watch_dir=str(watch),
        warnings=warnings,
        extension=ext,
        autologin=login_state,
        batch_limit=cfg.batch_limit,
        min_interval_seconds=cfg.min_interval_seconds,
        today_remaining=max(0, cfg.daily_limit - used),
    )


class _CatchFn(Protocol):
    """run_assist 里的"接住"闭包签名：调用方须已持有会话锁。"""

    def __call__(
        self,
        w: WantedItem,
        data: bytes,
        name: str | None,
        *,
        via: Literal["watch", "extension"],
        row_id: int | None = None,
        method: AcquireMethod | None = None,
        pdf_host: str | None = None,
    ) -> None: ...


def _clean_detail(text: str | None, token: str) -> str | None:
    """进 acquire_log 前的清洗：去查询串、抹掉令牌、限长。"""
    if not text:
        return None
    out = scrub_urls(text)
    if token:
        out = out.replace(token, "***")
    return out[:_DETAIL_MAX] or None


def _inbox_has(ctx: ServiceContext, data: bytes) -> bool:
    """inbox 里（含子目录）是否已有相同内容的文件；`add_to_inbox` 命中时不会再写一份。"""
    digest = hashlib.sha256(data).hexdigest()
    inbox = ctx.library.root / "inbox"
    if not inbox.is_dir():
        return False
    for p in inbox.rglob("*"):
        try:
            if (
                p.is_file()
                and p.stat().st_size == len(data)
                and hashlib.sha256(p.read_bytes()).hexdigest() == digest
            ):
                return True
        except OSError:
            continue
    return False


class LoginGate:
    """一个认证主机的登录闸门（规格 08c 第 4.1 节）：同一时刻只有一篇在登录。"""

    def __init__(self, auth_host: str) -> None:
        self.auth_host = auth_host
        self.state: Literal["idle", "running", "done", "failed", "paused"] = "idle"
        self.attempts = 0  # 已下发凭据的次数
        self.owner_doi: str | None = None
        self.started_at: datetime | None = None
        self.issued = False  # 这次 running 是否已下发过凭据
        self.pause_reason: str | None = None  # paused 时的原因（second_factor / captcha）
        self.publisher = ""
        # 已登录成功的出版商规则名。学校会话按认证主机共享，但每家出版商要各走一次 SAML，
        # 所以 done 只挡同一家；换一家要另开一次 running（学校会话还在时不会再要凭据）。
        self.done_publishers: set[str] = set()


class _ExtHandler:
    """`ExtensionHandler` 的实现（规格 8b 第 4.2 节）。

    接收端的服务线程会并发调用；`lock` 保护清单状态，同时与监视目录一侧串行（pdfium 不是线程安全
    的）。claim 的等待发生在 `lock` 之外，由 `gate` 串行化，这样多个标签页的 claim 依次排队、
    间隔从上一次 claim 写下的那一行起算。
    """

    def __init__(
        self,
        ctx: ServiceContext,
        rt: AcquireRuntime,
        job: JobHandle,
        *,
        job_id: str,
        items: list[WantedItem],
        pending: dict[str, WantedItem],
        caught: dict[str, tuple[str | None, str]],
        lock: threading.RLock,
        catch: _CatchFn,
        token: str,
        warnings: list[str],
        notify: Callable[[], None] | None = None,
        autologin: AutologinCfg | None = None,
    ) -> None:
        self.ctx = ctx
        self.rt = rt
        self.job = job
        self.job_id = job_id
        self.cfg = ctx.library.config.acquire
        self.max_bytes = self.cfg.max_pdf_mb * 1024 * 1024
        self.pending = pending
        self.caught = caught
        self.lock = lock
        self.catch = catch
        self.token = token
        self.warnings = warnings
        self.notify = notify or (lambda: None)  # 状态变化时让 run_assist 写 live 快照
        self.outcomes: dict[str, str] = {}  # wanted_id -> 扩展最近一次 report/校验的结果
        self.last_seen_at: str | None = None
        self.next_claim_at: datetime | None = None
        self.session_id = uuid.uuid4().hex[:12]
        self.by_doi = {d: w for w in items if (d := normalize_doi(w.doi))}
        self.dois = list(self.by_doi)
        self.ext_state: dict[str, ExtItemState] = {w.id: "pending" for w in items}
        self.rows: dict[str, int] = {}  # wanted_id -> acquire_log 行（每次 claim 恰好一行）
        # download 取法交给浏览器的篇目：wanted_id -> (那一行, method)。
        # 监视目录在 PaperNest/ 里接住时更新这一行，不另记 route=assist/method=user
        # （用户没有点下载；8b ★ 验收）
        self.handed_off: dict[str, tuple[int, AcquireMethod | None]] = {}
        self.claims = 0
        self.last_grant: datetime | None = None
        self.consecutive_fail = 0
        self.paused: AcquirePaused | None = None
        self.closed = threading.Event()
        self.gate = threading.Lock()
        self._quota_noted = False
        # 自动登录：本会话启用时才有；闸门按认证主机各一个（配置里目前只有一个）
        self.autologin_cfg = autologin
        self.login_gates: dict[str, LoginGate] = (
            {autologin.auth_host: LoginGate(autologin.auth_host)} if autologin else {}
        )
        self.login_begun: set[str] = set()  # 已 begin 过的 DOI（每篇至多一次）
        self.login_last: LoginOutcome | None = None

    # ---- 内部辅助（调用方须持有 lock） ----

    def _state(self, w: WantedItem) -> ExtItemState:
        return "caught" if w.id in self.caught else self.ext_state.get(w.id, "done")

    def _find(self, doi: str) -> WantedItem | None:
        return self.by_doi.get(normalize_doi(doi) or "")

    def _now_iso(self) -> str:
        return self.rt.now().replace(microsecond=0).isoformat()

    def _pause(self, reason: str, wanted_id: str, hint: str | None = None) -> None:
        if self.paused is None:
            text = hint or _EXT_PAUSE_HINT[reason]
            self.paused = AcquirePaused(
                reason=reason,  # type: ignore[arg-type]
                at_wanted_id=wanted_id,
                hint=text,
            )
            self.job.log(f"扩展已暂停（{reason}）：{text}")

    def _fail(self, w: WantedItem, outcome: str) -> None:
        """一次失败：该篇 attempts+1、failure_reason 记结果；连续失败计数与整批暂停。"""
        fresh = self.ctx.state.wanted_get(w.id)
        attempts = (fresh.attempts if fresh is not None else w.attempts) + 1
        self.ctx.state.wanted_update(
            w.id, failure_reason=outcome, attempts=attempts, last_attempt_at=self._now_iso()
        )
        self.consecutive_fail += 1
        if outcome in ("challenge", "login_required", "login_failed"):
            self._pause(outcome, w.id)
        elif self.consecutive_fail >= _MAX_FAILURES:
            self._pause("consecutive_failures", w.id)

    def _note_quota(self, text: str) -> None:
        if not self._quota_noted:
            self._quota_noted = True
            self.warnings.append(text)
            self.job.log(text)

    # ---- ExtensionHandler ----

    def session(self) -> SessionInfo:
        with self.lock:
            self.last_seen_at = self._now_iso()
            items = [SessionItem(doi=d, state=self._state(w)) for d, w in self.by_doi.items()]
            paused = (
                SessionPause(reason=self.paused.reason, hint=self.paused.hint)
                if self.paused is not None
                else None
            )
        rules = [
            r.model_dump(
                include={
                    "name",
                    "hosts",
                    "pdf_url_template",
                    "prefer_template",
                    "denied_markers",
                    "login_markers",
                }
            )
            for r in load_rules()
        ]
        self.notify()
        return SessionInfo(
            session=self.session_id,
            items=items,
            rules=rules,
            max_bytes=self.max_bytes,
            challenge_wait_s=self.cfg.challenge_wait_minutes * 60,
            paused=paused,
            autologin=self._session_autologin(),
        )

    def _session_autologin(self) -> SessionAutologin | None:
        cfg = self.autologin_cfg
        if cfg is None:
            return None
        with self.lock:
            gate = self.login_gates[cfg.auth_host]
            return SessionAutologin(
                auth_host=cfg.auth_host,
                login_wait_s=cfg.login_wait_seconds,
                state=gate.state,
                submit_settle_s=cfg.submit_settle_seconds,
                form_wait_s=cfg.form_wait_seconds,
                second_factor_markers=list(cfg.second_factor_markers),
                error_markers=list(cfg.error_markers),
            )

    # ---- 自动登录（规格 08c 第 4.2、4.3 节） ----

    def autologin_outcome(self) -> Literal["unused", "ok", "failed", "second_factor", "timeout"]:
        out = self.login_last
        if out is None:
            return "unused"
        if out in ("captcha", "second_factor"):
            return "second_factor"
        if out in ("timeout", "no_permission"):
            return "timeout"
        return out

    def _sso_template(self, host: str) -> tuple[str | None, list[str], str]:
        rule = match_rule(host)
        if rule is None:
            return None, [], ""
        tpl = rule.sso_url_template or (
            load_sso_platforms().get(rule.sso_platform) if rule.sso_platform else None
        )
        return tpl, rule.hosts, rule.name

    def login_begin(self, doi: str, host: str, landing: str) -> LoginDecision:
        stop = LoginDecision(go=False, stop="login_required")
        cfg = self.autologin_cfg
        w = self._find(doi)
        with self.lock:
            if self.paused is not None:
                return LoginDecision(go=False, stop=self.paused.reason)
            if self.closed.is_set():
                return LoginDecision(go=False, stop="session_closed")
            # claimed：已领过许可、取回的不是 PDF（未登录页也带 citation_pdf_url，规格 08c 5.2）
            st = self._state(w) if w is not None else None
            if cfg is None or w is None or st not in ("pending", "claimed"):
                return stop
            tpl, rule_hosts, publisher = self._sso_template(host)
            if tpl is None or w.doi is None or normalize_doi(w.doi) in self.login_begun:
                return stop
            gate = self.login_gates[cfg.auth_host]
            if gate.state == "failed":
                return LoginDecision(go=False, stop="login_failed")
            if gate.state == "paused":
                return LoginDecision(go=False, stop=gate.pause_reason or "login_required")
            if gate.state == "running" and gate.owner_doi != w.id:
                self._reopen_claim(w)
                return LoginDecision(go=False, wait=True, retry_after_s=30)
            if gate.state == "done" and publisher in gate.done_publishers:
                self._reopen_claim(w)
                return LoginDecision(go=False, stop="already_logged_in")
            if gate.attempts >= _MAX_LOGIN_SUBMITS:
                return LoginDecision(go=False, stop="login_failed")
            land_host = (urlsplit(landing).hostname or "").lower()
            if land_host != host.strip().lower() or match_rule(land_host) is None:
                return stop
            url = build_sso_url(tpl, idp=cfg.idp_entity_id, landing=landing, rule_hosts=rule_hosts)
            if url is None:
                return stop
            self._reopen_claim(w)
            gate.state = "running"
            gate.owner_doi = w.id
            gate.started_at = self.rt.now()
            gate.issued = False
            gate.pause_reason = None
            gate.publisher = publisher
            self.login_begun.add(normalize_doi(w.doi) or "")
        self.job.log(f"自动登录：开始（{publisher}）")
        self.notify()
        return LoginDecision(go=True, sso_url=url)

    def _reopen_claim(self, w: WantedItem) -> None:
        """已领许可的篇目转去登录：那次请求记成 not_pdf（仍计入限额），放回 pending 以便登录后再领。
        调用方须持有 lock。"""
        if self._state(w) != "claimed":
            return
        row_id = self.rows.pop(w.id, None)
        if row_id is not None:
            self.ctx.state.acquire_log_update(
                row_id, outcome="not_pdf", detail="未登录，取回的不是 PDF；转自动登录"
            )
        self.ext_state[w.id] = "pending"

    def login_credentials(self, doi: str, auth_host: str) -> LoginCredentials | None:
        """唯一读取并外发学校账号密码的地方。第 4.3 节六个前提缺一不可；其余一律 None。"""
        cfg = self.autologin_cfg
        w = self._find(doi)
        with self.lock:
            if self.closed.is_set() or cfg is None or w is None:  # 前提 1、3
                return None
            gate = self.login_gates[cfg.auth_host]
            if (
                gate.state != "running"
                or gate.owner_doi != w.id
                or gate.issued
                or auth_host != cfg.auth_host  # 前提 5：逐字相等
                or gate.attempts >= _MAX_LOGIN_SUBMITS
            ):
                return None
            got = secrets.get_institution_credentials()
            if got is None:
                return None
            gate.attempts += 1
            gate.issued = True
            user, pw = got
        return LoginCredentials(
            username=user,
            password=pw,
            selectors=LoginSelectors(
                username=cfg.username_selector,
                password=cfg.password_selector,
                submit=cfg.submit_selector,
                submit_mode=cfg.submit_mode,
                submit_texts=list(cfg.submit_texts),
                form_wait_ms=cfg.form_wait_seconds * 1000,
                submit_settle_ms=cfg.submit_settle_seconds * 1000,
            ),
            second_factor_markers=list(cfg.second_factor_markers),
            error_markers=list(cfg.error_markers),
        )

    def login_result(self, doi: str, outcome: LoginOutcome) -> None:
        cfg = self.autologin_cfg
        w = self._find(doi)
        if cfg is None or w is None:
            return
        with self.lock:
            gate = self.login_gates[cfg.auth_host]
            if gate.owner_doi != w.id or gate.state not in ("running", "paused"):
                return  # 不是正在登录的那篇：忽略
            self.login_last = outcome
            if outcome == "ok":
                gate.state = "done"
                gate.done_publishers.add(gate.publisher)
            elif outcome in ("second_factor", "captcha"):
                gate.state = "paused"
                gate.pause_reason = outcome
            else:  # failed / timeout / no_permission
                gate.state = "failed"
                # 扩展不会再为该篇补发 report：这里把 owner 篇目记成结论（08c 补充）
                if outcome == "failed":
                    self._pause("login_failed", w.id)
                    verdict = "login_failed"
                else:
                    hint = _NO_PERMISSION_HINT if outcome == "no_permission" else None
                    self._pause("login_required", w.id, hint)
                    verdict = "login_required"
                if self._state(w) == "pending":
                    self._fail(w, verdict)
                    self.ext_state[w.id] = "done"
                    self.outcomes[w.id] = verdict
            self._record_login(cfg, gate, outcome)
        self.job.log(f"自动登录：{outcome}")
        self.notify()

    def _record_login(self, cfg: AutologinCfg, gate: LoginGate, outcome: LoginOutcome) -> None:
        """写 autologin.json（只记最近一次；不含账号与 URL）。写失败不影响下载。"""
        try:
            write_last_login(
                at=self.rt.now(),
                auth_host=cfg.auth_host,
                outcome=outcome,
                publisher=gate.publisher,
            )
        except Exception:  # noqa: BLE001
            _log.warning("写 autologin.json 失败", exc_info=True)

    def _pre_gate(self, w: WantedItem | None, host: str) -> ClaimDecision | None:
        """不需要等待就能定的结果；None 表示可以去等间隔。调用方须持有 lock。"""
        if self.paused is not None:
            return ClaimDecision(go=False, stop=self.paused.reason)
        if w is None or self._state(w) != "pending":
            return ClaimDecision(go=False, stop="not_in_session")
        cfg = self.cfg
        now = self.rt.now()
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        used = self.ctx.state.acquire_count(GATED_ROUTES, day)
        if used >= cfg.daily_limit:
            self._note_quota(f"今日额度已用完（{used}/{cfg.daily_limit}），剩余篇目留在清单")
            return ClaimDecision(go=False, stop="quota")
        if self.claims >= cfg.batch_limit:
            self._note_quota(f"本批扩展请求已达上限 {cfg.batch_limit}，剩余篇目留在清单")
            return ClaimDecision(go=False, stop="quota")
        hourly = self.ctx.state.acquire_count(GATED_ROUTES, now - timedelta(minutes=60), host)
        if hourly >= cfg.per_host_hourly_limit:
            return ClaimDecision(go=False, retry_after_s=60)  # 规格：至少 60 秒
        return None

    def claim(self, doi: str, host: str) -> ClaimDecision:
        cfg = self.cfg
        w = self._find(doi)
        with self.lock:
            early = self._pre_gate(w, host)
        if early is not None:
            return early
        assert w is not None
        wait_s = float(cfg.claim_wait_seconds)
        if not self.gate.acquire(timeout=wait_s):
            return ClaimDecision(go=False, retry_after_s=max(1, cfg.min_interval_seconds))
        try:
            jitter = cfg.jitter_seconds * self.rt.random()
            while True:
                if self.closed.is_set():
                    return ClaimDecision(go=False, stop="session_closed")
                with self.lock:
                    early = self._pre_gate(w, host)
                    if early is not None:
                        return early
                    last = self.ctx.state.acquire_last_at(GATED_ROUTES)  # 库里的时间只到秒
                    if self.last_grant is not None and (last is None or self.last_grant > last):
                        last = self.last_grant  # 本任务自己放行的，用不截断的时刻
                    remaining = (
                        0.0
                        if last is None
                        else (
                            last
                            + timedelta(seconds=cfg.min_interval_seconds + jitter)
                            - self.rt.now()
                        ).total_seconds()
                    )
                    if remaining <= 0:
                        return self._grant(w, host)
                if self.next_claim_at is None or self.next_claim_at < self.rt.now():
                    self.next_claim_at = self.rt.now() + timedelta(seconds=remaining)
                    self.notify()  # 闸门开始等待
                if remaining > wait_s:  # 等不到：直接告诉扩展多久之后再来
                    return ClaimDecision(go=False, retry_after_s=max(1, math.ceil(remaining)))
                self.rt.sleep(min(1.0, remaining))
        finally:
            self.gate.release()

    def _grant(self, w: WantedItem, host: str) -> ClaimDecision:
        """放行：先写那一行 acquire_log（outcome 暂记 network，扩展崩溃也计入限额）。"""
        row = self.ctx.state.acquire_log_add(
            route="extension",
            method="meta",
            outcome="network",
            job_id=self.job_id,
            wanted_id=w.id,
            host=host,
            detail="扩展请求（claim）",
            at=self.rt.now(),
        )
        self.rows[w.id] = row.id
        self.last_grant = self.rt.now()
        self.ext_state[w.id] = "claimed"
        self.claims += 1
        self.next_claim_at = self.rt.now() + timedelta(seconds=self.cfg.min_interval_seconds)
        self.notify()
        return ClaimDecision(go=True)

    def report(self, doi: str, report: ExtReport) -> None:
        w = self._find(doi)
        if w is None:
            return
        with self.lock:
            st = self._state(w)
            if st not in ("pending", "claimed"):
                return
            row_id = self.rows.get(w.id) if st == "claimed" else None  # claim 前的不写日志
            if row_id is not None:
                self.ctx.state.acquire_log_update(
                    row_id,
                    outcome=report.outcome,
                    method=report.method,
                    http_status=report.http_status,
                    detail=_clean_detail(report.detail, self.token),
                )
            self.outcomes[w.id] = report.outcome
            if report.outcome == "handoff":
                if st == "claimed":
                    self.ext_state[w.id] = "done"  # 交给浏览器下载，由监视目录接住
                    if row_id is not None:
                        self.handed_off[w.id] = (row_id, report.method)
                self.job.log(f"扩展交给浏览器下载：{w.title or w.doi}")
                self.notify()
                return
            self._fail(w, report.outcome)
            if st == "claimed":
                self.ext_state[w.id] = "done"  # 同一篇只 claim 一次；仍留在 pending 等手动下载
            self.job.log(f"扩展未能取到：{w.title or w.doi}（{report.outcome}）")
            self.notify()

    def deliver(self, doi: str, meta: ExtDelivery, data: bytes) -> DeliverOutcome:
        w = self._find(doi)
        if w is None:
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "不在本次会话清单内")
        with self.lock:
            if self._state(w) != "claimed":
                raise PaperNestError(ErrorCode.INVALID_ARGUMENT, "该篇不处于 claimed 状态")
            row_id = self.rows[w.id]
            v = validate_pdf(self.ctx, data, doi=w.doi, title=w.title, max_bytes=self.max_bytes)
            if v.outcome != "ok":
                outcome: AcquireOutcome = v.outcome
                self.ctx.state.acquire_log_update(
                    row_id,
                    outcome=outcome,
                    method=meta.method,
                    bytes=len(data),
                    detail=_clean_detail(v.note, self.token),
                )
                self._fail(w, outcome)
                self.ext_state[w.id] = "done"
                self.outcomes[w.id] = outcome
                self.job.log(f"扩展交来的文件不对：{w.title or w.doi}（{outcome}）")
                self.notify()
                return DeliverOutcome(result="mismatch")
            dup = _inbox_has(self.ctx, data)
            self.catch(
                w, data, None, via="extension", row_id=row_id, method=meta.method,
                pdf_host=meta.host,
            )  # fmt: skip
            self.consecutive_fail = 0
            self.outcomes[w.id] = "ok"
            return DeliverOutcome(result="duplicate" if dup else "caught")


def run_assist(
    ctx: ServiceContext,
    params: AssistParams,
    job: JobHandle,
    *,
    runtime: AcquireRuntime | None = None,
    receiver: PdfReceiver | None = None,
    token: str | None = None,
) -> AssistResult:
    rt = runtime or AcquireRuntime()
    cfg = ctx.library.config.acquire
    max_bytes = cfg.max_pdf_mb * 1024 * 1024
    watch = default_watch_dir(ctx, params.watch_dir)
    if not watch.is_dir():
        raise PaperNestError(
            ErrorCode.INVALID_ARGUMENT, f"监视目录不存在：{watch}", {"watch_dir": str(watch)}
        )
    job_id = job.job_id or "foreground"
    selected, _skipped = _select(ctx, params)
    # 记下原状态：failed 的先放回 wanted 才能被占用，结束时没接住的要还原，attempts 不加
    original = {w.id: w for w in selected}
    for w in selected:
        if w.status == "failed":
            _revive(ctx, w)
    claimed_ids = set(ctx.state.wanted_claim([w.id for w in selected], job_id))
    mine = [w for w in selected if w.id in claimed_ids]
    total = len(mine)
    out = AssistResult(items=[], watch_dir=str(watch))
    if not mine:
        return out

    subdir = f"acquired-{rt.now().strftime('%Y%m%d')}"
    start = rt.now()
    deadline = start + timedelta(minutes=params.timeout_minutes)
    stale_before = start - timedelta(seconds=STALE_SECONDS)
    pending: dict[str, WantedItem] = {w.id: w for w in mine}
    # wanted_id -> (下载目录里的文件名；扩展交付的为 None, inbox 相对路径)
    caught: dict[str, tuple[str | None, str]] = {}
    via_of: dict[str, Literal["watch", "extension"]] = {}
    lock = threading.RLock()  # 接收端线程与监视目录一侧共用；也让 pdfium 不被并发调用
    ext_handler: _ExtHandler | None = None
    to_open = deque(mine)
    opened: set[str] = set()
    last_open: list[datetime | None] = [None]
    sizes: dict[str, int] = {}  # 完整路径 -> 上一次扫描的大小
    handled: set[str] = set()
    unmatched: list[str] = []

    def say_progress() -> None:
        job.progress(len(caught), total, f"已接住 {len(caught)}/{total}，等你在浏览器里点下载…")

    ext_status: Literal["listening", "unpaired", "disabled", "port_busy", "stopped"] = (
        "unpaired" if params.extension else "disabled"
    )
    finished = [False]

    def live_item(w: WantedItem) -> AssistLiveItem:
        h = ext_handler
        state: LiveItemState
        outcome: str | None = None
        if w.id in caught:
            state, outcome = "caught", "ok"
        elif h is not None and w.id in h.handed_off:
            state, outcome = "handoff", "handoff"
        elif h is not None and w.id in h.outcomes:
            state, outcome = "failed", h.outcomes[w.id]
        elif h is not None and h.ext_state.get(w.id) == "claimed":
            state = "claimed"
        elif w.id in opened:
            state = "opened"
        else:
            state = "waiting"
        if finished[0] and state in ("waiting", "opened", "claimed", "handoff"):
            state = "left"  # 结束时仍未接住（outcome 保留，如 handoff）
        via = via_of.get(w.id)
        if via is None and h is not None and (w.id in h.rows or w.id in h.outcomes):
            via = "extension"
        wanted = ctx.state.wanted_get(w.id) if w.id in caught else None
        return AssistLiveItem(
            wanted_id=w.id,
            doi=w.doi or "",
            title=w.title or "",
            state=state,
            via=via,
            outcome=outcome,
            citekey=wanted.citekey if wanted is not None else None,
        )

    def snap() -> None:
        """写一份 live 快照；快照出错不应让下载任务失败。"""
        try:
            with lock:
                now = rt.now()
                h = ext_handler
                status = "stopped" if finished[0] else ext_status
                nxt = h.next_claim_at if h is not None else None
                waiting = any(
                    i for i in mine if i.id not in caught and (h is None or i.id not in h.outcomes)
                )
                day = now.replace(hour=0, minute=0, second=0, microsecond=0)
                live = AssistLive(
                    items=[live_item(w) for w in mine],
                    extension=AssistLiveExtension(
                        status=status,
                        port=cfg.extension_port if status in ("listening", "port_busy") else None,
                        last_seen_at=h.last_seen_at if h is not None else None,
                        next_claim_at=(
                            nxt.replace(microsecond=0).isoformat()
                            if nxt is not None and nxt > now and waiting and not finished[0]
                            else None
                        ),
                    ),
                    paused=h.paused if h is not None else None,
                    watch_dir=str(watch),
                    deadline_at=deadline.replace(microsecond=0).isoformat(),
                    today_used=ctx.state.acquire_count(GATED_ROUTES, day),
                    daily_limit=cfg.daily_limit,
                )
            push = getattr(job, "snapshot", None)  # 第三方 JobHandle 可能没有 snapshot
            if push is not None:
                push(live.model_dump(mode="json"))
        except Exception:  # noqa: BLE001
            _log.debug("写 live 快照失败", exc_info=True)

    def open_next() -> None:
        w = to_open.popleft()
        last = last_open[0]
        if last is not None:
            gap = OPEN_GAP_SECONDS - (rt.now() - last).total_seconds()
            if gap > 0:
                rt.sleep(gap)
        url = _landing(w.doi or "")
        try:
            rt.open_url(url)
        except Exception as e:  # noqa: BLE001 - 打不开浏览器不应让整个任务失败
            out.warnings.append(f"没能打开浏览器：{e}")
            job.log(f"没能打开 {safe_url(url)}：{e}")
        else:
            job.log(f"已在浏览器打开 {safe_url(url)}")
        last_open[0] = rt.now()
        opened.add(w.id)
        snap()

    def fill_window() -> None:
        while to_open and len(opened - set(caught)) < params.tabs:
            if to_open[0].id in caught:
                to_open.popleft()
                continue
            open_next()

    def stable_pdfs() -> list[Path]:
        """本轮"大小与上一轮一致"的新 PDF；第一次见到只记大小。"""
        ready: list[Path] = []
        # 下载目录本身，加扩展 download 取法的 PaperNest/ 子文件夹（只这一层，不递归）；
        # 子文件夹可能在任务中途才出现，所以每轮都看
        for folder in (watch, watch / EXTENSION_SUBDIR):
            try:
                entries = sorted(folder.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for p in entries:
                name = p.name
                low = name.lower()
                key = str(p)
                if key in handled or not low.endswith(".pdf") or low.endswith(_PARTIAL_SUFFIXES):
                    continue
                try:
                    if not p.is_file():
                        continue
                    st = p.stat()
                except OSError:
                    continue
                if datetime.fromtimestamp(st.st_mtime) < stale_before:
                    handled.add(key)  # 旧文件：不看，也不再扫
                    continue
                if sizes.get(key) != st.st_size:
                    sizes[key] = st.st_size
                    continue
                ready.append(p)
        return ready

    def catch(
        w: WantedItem,
        data: bytes,
        name: str | None,
        *,
        via: Literal["watch", "extension"],
        row_id: int | None = None,
        method: AcquireMethod | None = None,
        pdf_host: str | None = None,
    ) -> None:
        """接住一篇（调用方持有 lock）：入 inbox、清单置 downloaded、审计行；两条路径共用。"""
        path = add_to_inbox(ctx, build_filename(w, data), data, subdir=subdir)
        rel = path.relative_to(ctx.library.root).as_posix()
        ctx.state.wanted_update(
            w.id,
            status="downloaded",
            inbox_path=rel,
            sha256=hashlib.sha256(data).hexdigest(),
            failure_reason=None,
            detail=None,
            attempts=w.attempts + 1,
            last_attempt_at=rt.now().replace(microsecond=0).isoformat(),
        )
        if row_id is None:
            ctx.state.acquire_log_add(
                route="assist",
                method="user",
                outcome="ok",
                job_id=job_id,
                wanted_id=w.id,
                host="doi.org",
                bytes=len(data),
                detail=f"文件 {name}",
                at=rt.now(),
            )
        else:
            ctx.state.acquire_log_update(
                row_id,
                outcome="ok",
                method=method,
                bytes=len(data),
                detail=f"PDF 主机 {pdf_host}" if pdf_host else None,
            )
        del pending[w.id]
        caught[w.id] = (name, rel)
        via_of[w.id] = via
        job.log(f"已接住：{w.title or w.doi}（{name or '浏览器扩展'}）")
        say_progress()
        snap()

    def examine(p: Path) -> None:
        handled.add(str(p))
        if p.stat().st_size > max_bytes:
            out.warnings.append(f"忽略过大的文件（超过 {cfg.max_pdf_mb} MB）：{p.name}")
            return
        data = p.read_bytes()
        text = ""
        scanned = False
        if data.startswith(b"%PDF-"):
            try:
                pdf = ctx.require_pdf_text().extract(p, max_pages=2)
                text = pdf.text()
                scanned = pdf.is_scanned or not text.strip()
            except PaperNestError as e:
                job.log(f"打不开 {p.name}：{e.message}")
                unmatched.append(p.name)
                return
        else:
            unmatched.append(p.name)
            return
        if scanned:
            unmatched.append(p.name)
            msg = f"{p.name} 抽不出文字（疑似扫描件），无法匹配：请用 inbox add 手动放入"
            out.warnings.append(msg)
            job.log(msg)
            return
        # DOI 命中优先：同领域标题相近的条目不应让一份 DOI 完全对得上的 PDF 落空
        dois = set(find_dois(text))
        hits = [w for w in pending.values() if w.doi and w.doi in dois]
        if not hits:
            hits = [w for w in pending.values() if text_matches(text, doi=None, title=w.title)]
        if len(hits) != 1:
            unmatched.append(p.name)
            job.log(f"{p.name}：{'对不上清单里的任何一篇' if not hits else '同时匹配多篇'}，不处理")
            return
        w = hits[0]
        ho = ext_handler.handed_off.get(w.id) if ext_handler is not None else None
        if ho is not None and ext_handler is not None and p.parent.name == EXTENSION_SUBDIR:
            # 扩展交给浏览器下载的那份：记在扩展那一行上（route=extension），不算用户手动
            catch(w, data, p.name, via="extension", row_id=ho[0], method=ho[1])
            ext_handler.consecutive_fail = 0
        else:
            catch(w, data, p.name, via="watch")
        fill_window()

    receiver_used = False
    tok = token if token is not None else secrets.get_extension_token()
    try:
        if params.extension:
            if not tok:
                out.warnings.append(WARN_NO_TOKEN)
            else:
                login_cfg, login_state, login_missing = _autologin_setup(params)
                if login_state == "incomplete":
                    out.warnings.append(f"自动登录未配置完整：缺 {'、'.join(login_missing)}")
                ext_handler = _ExtHandler(
                    ctx, rt, job, job_id=job_id, items=mine, pending=pending, caught=caught,
                    lock=lock, catch=catch, token=tok, warnings=out.warnings, notify=snap,
                    autologin=login_cfg,
                )  # fmt: skip
                rcv = receiver if receiver is not None else HttpPdfReceiver()
                receiver = rcv
                receiver_used = rcv.start(
                    ext_handler, token=tok, port=cfg.extension_port, max_bytes=max_bytes
                )
                ext_status = "listening" if receiver_used else "port_busy"
                if not receiver_used:
                    out.warnings.append(WARN_PORT_BUSY)
        say_progress()
        snap()
        fill_window()
        while pending and rt.now() < deadline:
            job.check_cancelled()
            rt.sleep(POLL_SECONDS)
            with lock:
                for p in stable_pdfs():
                    if str(p) in handled:
                        continue
                    examine(p)
                    if not pending:
                        break
                fill_window()  # 扩展接住后腾出的名额，补开下一篇
    except PaperNestError as e:
        if e.code != ErrorCode.CANCELLED:  # 取消视为正常结束，已接住的保留
            raise
    finally:
        if ext_handler is not None:
            ext_handler.closed.set()  # 让还在等间隔的 claim 尽快退出
        if receiver is not None:
            receiver.stop()  # 仍是 claimed 未交付的篇目随清单一起放回；acquire_log 那行保留
        ctx.state.wanted_release(job_id)
        for wid in pending:  # failed 的还原为 failed（release 把它们放成了 wanted）
            old = original[wid]
            if old.status == "failed":
                ctx.state.wanted_update(
                    wid,
                    status="failed",
                    failure_reason=old.failure_reason,
                    detail=old.detail,
                )
        try:
            reconcile_wanted(ctx)
        except Exception:  # noqa: BLE001 - 回写失败不影响接住的结果
            _log.warning("待下载清单回写失败", exc_info=True)
        finished[0] = True
        snap()

    for w in mine:
        if w.id in caught:
            name, rel = caught[w.id]
            out.items.append(
                AssistItemResult(
                    wanted_id=w.id, status="caught", file=name, inbox_path=rel, via=via_of.get(w.id)
                )
            )
        else:
            out.items.append(AssistItemResult(wanted_id=w.id, status="left"))
    out.caught, out.left = len(caught), len(pending)
    out.extension_used = receiver_used
    out.paused = ext_handler.paused if ext_handler is not None else None
    if ext_handler is not None:
        out.autologin = ext_handler.autologin_outcome()
    out.unmatched_files = unmatched
    new_files = [rel for _, rel in caught.values()]
    if new_files and params.ingest_after:
        if ctx.llm is None:
            out.ingest_hint = "文件已在 inbox，设置密钥后运行入库"
        else:
            out.ingest_ready = True
            out.ingest_sources = ingest_sources_for(ctx, subdir, new_files)
    return out


register(JobKind(name="acquire_assist", params_model=AssistParams, fn=run_assist, resumable=False))

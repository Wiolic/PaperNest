"""机构下载的浏览器会话（阶段 8，规格 08 第 7 节）。

驱动系统自带的 Edge，独立持久化配置目录，永远是有界面的窗口；用户自己在窗口里登录、
自己过验证码，软件只复用登录后的会话。顶层的规则解析、页面判断、配置预处理都是纯函数，
可单测；真正驱动浏览器的 `EdgeSession` 不进覆盖率统计。

明确不做（评审时逐条核对，`tests/unit/test_browser_pure.py` 有源码文本检查）：
- 不使用隐身类插件；
- 不改浏览器标识、指纹或自动化标志；
- 不经中转服务器、不换 IP；
- 不解或绕过验证码，遇到人机验证只把窗口交给用户；
- 不在无界面模式下运行；
- 不保存、不代填密码，代码里没有任何读取或填写密码框的逻辑；
- 不批量爬取期刊目录，不顺着参考文献或推荐链接走，不预取；
- 不下载用户没有勾选的文献。
若某出版商只能靠上述手段才能工作，就不支持它，走手动路线。
"""

from __future__ import annotations

import contextlib
import copy
import importlib.resources
import importlib.util
import json
import logging
import os
import queue
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable, Iterable
from concurrent.futures import Future
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeVar, cast
from urllib.parse import quote, urljoin, urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, ValidationError

from papernest.adapters.base import BrowserFetch, FetchOutcome, JobHandleLike
from papernest.core.errors import ErrorCode, PaperNestError

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page, Playwright

T = TypeVar("T")

_NO_PLAYWRIGHT = "机构下载需要 `uv sync --extra acquire`；不需要下载浏览器内核，使用系统自带 Edge"
_NO_EDGE = "未找到系统自带的 Edge（Microsoft Edge）：机构下载需要先安装 Edge"

# ---- 出版商规则 ----


class PublisherRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    hosts: list[str]
    pdf_url_template: str | None = None
    click_selectors: list[str] = []
    denied_markers: list[str] = []
    login_markers: list[str] = []
    # 扩展取 PDF 时先试模板、后试 citation_pdf_url。Wiley 的 citation_pdf_url（/doi/pdf/）是网页版
    # 阅读器，交给浏览器下载会落成 .htm；真正的 PDF 在模板的 /doi/pdfdirect/（8b ★ 验收实测）
    prefer_template: bool = False
    calibrated: bool = False
    # 机构登录直达入口（规格 08c 第 3 节）：按平台套模板，个别出版商可用 sso_url_template 覆盖。
    # 这三个字段不下发给扩展（入口由接收端拼）
    sso_platform: str | None = None
    sso_url_template: str | None = None
    sso_calibrated: bool = False


def _invalid(msg: str) -> PaperNestError:
    return PaperNestError(ErrorCode.CONFIG_INVALID, f"出版商规则无效：{msg}")


def parse_sso_platforms(text: str) -> dict[str, str]:
    """解析平台模板：每条是 名称 -> 模板，模板至少含 {idp}。"""
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise _invalid(f"SSO 平台文件不是合法的 YAML（{e}）") from e
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _invalid("SSO 平台文件顶层必须是映射")
    out: dict[str, str] = {}
    for name, tpl in raw.items():
        if not isinstance(name, str) or not isinstance(tpl, str):
            raise _invalid("SSO 平台的名称与模板都必须是字符串")
        if "{idp}" not in tpl:
            raise _invalid(f"SSO 平台 {name} 的模板必须含 {{idp}}")
        out[name] = tpl
    return out


@lru_cache(maxsize=1)
def _load_sso_platforms_cached() -> tuple[tuple[str, str], ...]:
    res = importlib.resources.files("papernest.adapters") / "data" / "sso_platforms.yaml"
    return tuple(parse_sso_platforms(res.read_text(encoding="utf-8")).items())


def load_sso_platforms() -> dict[str, str]:
    """读包内平台模板文件（有缓存）。"""
    return dict(_load_sso_platforms_cached())


def parse_rules(text: str, platforms: dict[str, str] | None = None) -> list[PublisherRule]:
    """解析并校验规则：主机不得重复、模板含 {doi}、登录标记须是拒绝标记的子集，
    引用的 SSO 平台必须存在、覆盖模板须含 {idp}。"""
    known = load_sso_platforms() if platforms is None else platforms
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise _invalid(f"不是合法的 YAML（{e}）") from e
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise _invalid("顶层必须是列表")
    rules: list[PublisherRule] = []
    seen: dict[str, str] = {}
    for item in raw:
        try:
            rule = PublisherRule.model_validate(item)
        except ValidationError as e:
            raise _invalid(str(e)) from e
        rule.hosts = [h.strip().lower() for h in rule.hosts if h.strip()]
        if not rule.hosts:
            raise _invalid(f"{rule.name} 没有主机")
        for h in rule.hosts:
            if h in seen:
                raise _invalid(f"主机 {h} 同时出现在 {seen[h]} 与 {rule.name}")
            seen[h] = rule.name
        if rule.pdf_url_template is not None and "{doi}" not in rule.pdf_url_template:
            raise _invalid(f"{rule.name} 的 pdf_url_template 必须含 {{doi}}")
        if rule.sso_platform is not None and rule.sso_platform not in known:
            raise _invalid(f"{rule.name} 引用了不存在的 SSO 平台 {rule.sso_platform}")
        if rule.sso_url_template is not None and "{idp}" not in rule.sso_url_template:
            raise _invalid(f"{rule.name} 的 sso_url_template 必须含 {{idp}}")
        extra = set(rule.login_markers) - set(rule.denied_markers)
        if extra:
            raise _invalid(f"{rule.name} 的 login_markers 必须是 denied_markers 的子集：{extra}")
        rules.append(rule)
    return rules


@lru_cache(maxsize=1)
def _load_rules_cached() -> tuple[PublisherRule, ...]:
    res = importlib.resources.files("papernest.adapters") / "data" / "publisher_rules.yaml"
    return tuple(parse_rules(res.read_text(encoding="utf-8")))


def load_rules() -> list[PublisherRule]:
    """读包内规则文件（有缓存）。"""
    return list(_load_rules_cached())


_HOST_OK = frozenset("abcdefghijklmnopqrstuvwxyz0123456789.-")
_PLACEHOLDER = re.compile(r"\{(idp|target|target_path|host)\}")


def _host_in_rule(host: str, rule_hosts: Iterable[str]) -> bool:
    h = host.strip().lower().rstrip(".")
    return bool(h) and any(h == rh or h.endswith("." + rh) for rh in rule_hosts)


def sso_url_allowed(url: str, rule_hosts: Iterable[str]) -> bool:
    """SSO 入口地址的安全口径（规格 08c 第 3 节；扩展 `ssoUrlAllowed` 同口径，共享样例）：
    必须 https、无端口、无用户信息，主机是规则主机本身或其子域。"""
    if not isinstance(url, str) or "\\" in url or any(c.isspace() for c in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port is not None or "@" in parts.netloc:
        return False
    if not host or not set(host) <= _HOST_OK:
        return False
    return _host_in_rule(host, [h.lower() for h in rule_hosts])


def build_sso_url(
    template: str, *, idp: str, landing: str, rule_hosts: Iterable[str]
) -> str | None:
    """按模板拼机构登录直达地址；任何一步不合规都返回 None（调用方按"没有入口"处理）。"""
    hosts = [h.lower() for h in rule_hosts]
    if "{idp}" not in template or not idp:
        return None
    try:
        parts = urlsplit(landing)
        port = parts.port
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or port is not None or "@" in parts.netloc:
        return None
    if not host or not set(host) <= _HOST_OK or not _host_in_rule(host, hosts):
        return None
    path = parts.path or "/"
    target_path = path + (f"?{parts.query}" if parts.query else "")
    clean_landing = f"https://{host}{target_path}"  # 去掉片段与用户信息
    values = {
        "idp": quote(idp, safe=""),
        "target": quote(clean_landing, safe=""),
        "target_path": quote(target_path, safe=""),
        "host": host,
    }
    url = _PLACEHOLDER.sub(lambda m: values[m.group(1)], template)
    return url if sso_url_allowed(url, hosts) else None


def match_rule(host: str, rules: list[PublisherRule] | None = None) -> PublisherRule | None:
    """主机等于规则主机或是其子域；大小写不敏感；不做子串匹配。"""
    h = host.strip().lower().rstrip(".")
    if not h:
        return None
    for rule in rules if rules is not None else load_rules():
        for rh in rule.hosts:
            if h == rh or h.endswith("." + rh):
                return rule
    return None


# ---- 页面解析 ----


class _Scan(HTMLParser):
    """一次遍历收集判断人机验证、拒绝页与 PDF 声明所需的结构特征。"""

    def __init__(self) -> None:
        super().__init__()
        self.title = ""
        self.pdf_meta: str | None = None
        self.has_citation_meta = False
        self.iframe_srcs: list[str] = []
        self.script_srcs: list[str] = []
        self.widgets: list[str] = []  # 可见的验证码控件标记（class/id）
        self.text_parts: list[str] = []
        self._in_title = False
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            name = a.get("name", "").strip().lower()
            if name.startswith("citation_"):
                self.has_citation_meta = True
            if (
                name == "citation_pdf_url"
                and self.pdf_meta is None
                and a.get("content", "").strip()
            ):
                self.pdf_meta = a["content"].strip()
            return
        if tag == "title":
            self._in_title = True
        elif tag in ("script", "style", "noscript"):
            self._skip += 1
            if tag == "script" and a.get("src"):
                self.script_srcs.append(a["src"])
        elif tag == "iframe":
            self.iframe_srcs.append(a.get("src", ""))
        invisible = "invisible" in a.get("data-size", "").lower()
        tokens = {*a.get("class", "").lower().split(), a.get("id", "").lower()}
        for w in ("g-recaptcha", "h-captcha", "cf-turnstile", "px-captcha"):
            if w in tokens and not invisible:
                self.widgets.append(w)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self._in_title = False
        elif tag in ("script", "style", "noscript"):
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.text_parts.append(data)

    def text(self) -> str:
        return " ".join(" ".join(self.text_parts).split()).lower()


def _scan(html: str) -> _Scan:
    s = _Scan()
    s.feed(html)
    s.close()
    return s


_CHALLENGE_TITLES = (
    "just a moment",
    "access to this page has been limited",
    "are you a robot",
    "verify you are human",
    "verify you are a human",
)
_CHALLENGE_PHRASES = (
    "detected unusual traffic",
    "unusual traffic from your",
    "press & hold",
)
_WIDGET_FRAMES = ("/recaptcha/", "hcaptcha.com", "challenges.cloudflare.com")


def detect_challenge(html: str, url: str) -> bool:
    """人机验证页（规格 7.3 第 2 步）：只看结构特征，不因正文提到 captcha、robot 而命中。"""
    low = html.lower()
    if "__cf_chl" in url.lower() or "__cf_chl" in low or "cf_chl_opt" in low or "cf-chl-" in low:
        return True
    s = _scan(html)
    title = s.title.strip().lower()
    if any(title.startswith(t) for t in _CHALLENGE_TITLES):
        return True
    if title.startswith("attention required") and "cloudflare" in title:
        return True
    if any("orchestrate" in src or "chl_page" in src for src in s.script_srcs):
        return True
    # 带文章元数据的正常页面可能嵌着不可见的验证码徽标，不算挑战
    if s.has_citation_meta:
        return False
    if s.widgets:
        return True
    if any(w in src.lower() for src in s.iframe_srcs for w in _WIDGET_FRAMES):
        return True
    text = s.text()
    return any(p in text for p in _CHALLENGE_PHRASES)


def extract_pdf_meta(html: str, base_url: str) -> str | None:
    """`<meta name="citation_pdf_url">`：属性名大小写与顺序无关，相对地址按落地页补全。"""
    s = _Scan()
    s.feed(html)
    s.close()
    return urljoin(base_url, s.pdf_meta) if s.pdf_meta else None


def classify_denied(
    html: str, rule: PublisherRule | None, *, has_pdf_entry: bool
) -> Literal["login_required", "no_access"] | None:
    """页面无 PDF 入口且命中规则里的拒绝标记时，区分需登录与无权限。"""
    if rule is None or has_pdf_entry:
        return None
    text = _scan(html).text()
    hits = [m for m in rule.denied_markers if m.strip().lower() in text]
    if not hits:
        return None
    if any(m in rule.login_markers for m in hits):
        return "login_required"
    return "no_access"


# ---- 配置目录与环境 ----

_PROFILE_PREFS: tuple[tuple[tuple[str, ...], bool], ...] = (
    (("credentials_enable_service",), False),
    (("profile", "password_manager_enabled"), False),
    (("autofill", "profile_enabled"), False),
    (("autofill", "credit_card_enabled"), False),
)


def apply_profile_prefs(prefs: dict[str, object]) -> dict[str, object]:
    """只设置关闭密码保存与表单自动填充的四个键，保留其余键；返回新字典。"""
    out = copy.deepcopy(prefs)
    for path, value in _PROFILE_PREFS:
        node = out
        for key in path[:-1]:
            nxt = node.get(key)
            if not isinstance(nxt, dict):
                nxt = {}
                node[key] = nxt
            node = nxt
        node[path[-1]] = value
    return out


def prepare_profile(user_data_dir: Path) -> None:
    """首次启动前写好 Edge 偏好。这是 Edge 自己的配置目录，不是库内容，不走 Library。"""
    prefs_path = Path(user_data_dir) / "Default" / "Preferences"
    prefs: dict[str, object] = {}
    try:
        loaded = json.loads(prefs_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            prefs = loaded
    except (OSError, ValueError):
        prefs = {}
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = prefs_path.with_name(f"Preferences.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(apply_profile_prefs(prefs), ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, prefs_path)


def playwright_installed() -> bool:
    """只查是否装了，不 import（import 有开销，且缺失时不应报错）。"""
    try:
        return importlib.util.find_spec("playwright") is not None
    except (ImportError, ValueError):
        return False


def _edge_candidates() -> list[Path]:
    if sys.platform == "win32":
        out: list[Path] = []
        for var in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                out.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
        return out
    if sys.platform == "darwin":
        return [
            Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ]
    found = (shutil.which(n) for n in ("microsoft-edge", "microsoft-edge-stable"))
    return [Path(p) for p in found if p]


def find_edge(candidates: Iterable[Path] | None = None) -> Path | None:
    """系统自带 Edge 的可执行文件；可注入候选列表以便单测。"""
    for p in candidates if candidates is not None else _edge_candidates():
        if Path(p).is_file():
            return Path(p)
    return None


def clean_url(url: str) -> str:
    """给日志与审计用：只留主机与路径，不带查询串与片段。"""
    parts = urlsplit(url)
    if not parts.hostname:
        return ""
    return f"{parts.scheme or 'https'}://{parts.hostname}{parts.path}"


# ---- 真实会话（驱动 Playwright，不进覆盖率统计） ----

_POLL_S = 3.0
_PDF_MAGIC = b"%PDF-"


@dataclass
class _Where:
    host: str = ""
    url: str = ""
    status: int | None = None


class _UnretrievedFutureFilter(logging.Filter):
    """丢掉 asyncio 的 "Future exception was never retrieved"。

    Ctrl-C 关闭时 Playwright 内部还有没人取回的 Future，只是显示噪音，不影响结果。
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "Future exception was never retrieved" not in record.getMessage()


def silence_unretrieved_future_noise() -> None:
    log = logging.getLogger("asyncio")
    if not any(isinstance(f, _UnretrievedFutureFilter) for f in log.filters):
        log.addFilter(_UnretrievedFutureFilter())


class EdgeSession:  # pragma: no cover
    """实现 `BrowserSession`。构造时不启动任何东西；首次需要时才起专用线程与浏览器。

    Playwright 的同步接口绑定线程，所以 playwright 与 context 都只在专用线程里使用，
    公开方法把调用投递过去并等结果。同一时刻只处理一个 `fetch_pdf`。
    """

    def __init__(
        self,
        root: Path,
        *,
        login_url: str | None,
        rules: list[PublisherRule] | None = None,
    ) -> None:
        self._root = Path(root)
        self._login_url = login_url or None
        self._rules = rules
        self._fetch_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._queue: queue.Queue[tuple[Callable[[], object], Future[object]] | None] | None = None
        self._thread: threading.Thread | None = None
        # 以下只在专用线程里读写
        self._pw: Playwright | None = None
        self._ctx: BrowserContext | None = None
        self._ctx_closed = False

    # ---- 公开接口 ----

    def is_available(self) -> bool:
        return playwright_installed() and find_edge() is not None

    def open_login(self, url: str | None) -> None:
        self._require()
        target = url or self._login_url or "about:blank"

        def work() -> None:
            ctx = self._ensure_context()
            page = self._page(ctx)
            page.goto(target, wait_until="domcontentloaded")
            page.bring_to_front()

        self._call(work)

    def fetch_pdf(
        self,
        doi: str,
        *,
        max_bytes: int,
        timeout_s: float,
        challenge_wait_s: float,
        job: JobHandleLike | None,
    ) -> BrowserFetch:
        self._require()
        with self._fetch_lock:
            return self._call(lambda: self._fetch(doi, max_bytes, timeout_s, challenge_wait_s, job))

    def close(self) -> None:
        with self._state_lock:
            q, th = self._queue, self._thread
            self._queue = None
            self._thread = None
        if q is None or th is None:
            return
        q.put(None)
        th.join(timeout=20)

    # ---- 线程 ----

    def _require(self) -> None:
        if not playwright_installed():
            raise PaperNestError(ErrorCode.NOT_SUPPORTED, _NO_PLAYWRIGHT, {"adapter": "浏览器会话"})
        if find_edge() is None:
            raise PaperNestError(ErrorCode.NOT_SUPPORTED, _NO_EDGE, {"adapter": "浏览器会话"})

    def _call(self, fn: Callable[[], T]) -> T:
        with self._state_lock:
            if self._thread is None or not self._thread.is_alive() or self._queue is None:
                self._queue = queue.Queue()
                self._thread = threading.Thread(
                    target=self._run, args=(self._queue,), name="papernest-edge", daemon=True
                )
                self._thread.start()
            q = self._queue
        fut: Future[object] = Future()
        q.put((fn, fut))
        return cast(T, fut.result())

    def _run(self, q: queue.Queue[tuple[Callable[[], object], Future[object]] | None]) -> None:
        silence_unretrieved_future_noise()
        while True:
            item = q.get()
            if item is None:
                break
            fn, fut = item
            try:
                fut.set_result(fn())
            except BaseException as e:  # 原样交还给调用线程
                fut.set_exception(e)
        self._shutdown()

    def _shutdown(self) -> None:
        try:
            if self._ctx is not None and not self._ctx_closed:
                self._ctx.close()
        except Exception:
            pass
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._ctx = None
        self._pw = None

    def _ensure_context(self) -> BrowserContext:
        if self._ctx is not None and not self._ctx_closed:
            return self._ctx
        # 用户手动关掉窗口后下次调用重新启动
        if self._ctx is not None:
            self._ctx = None
        profile = self._root / "profile"
        downloads = self._root / "downloads"
        prepare_profile(profile)
        downloads.mkdir(parents=True, exist_ok=True)
        if self._pw is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
        ctx = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(profile),
            channel="msedge",
            headless=False,
            accept_downloads=True,
            downloads_path=str(downloads),
        )
        self._ctx_closed = False

        def on_close(*_: object) -> None:
            self._ctx_closed = True

        ctx.on("close", on_close)
        self._ctx = ctx
        return ctx

    @staticmethod
    def _page(ctx: BrowserContext) -> Page:
        pages = ctx.pages
        page = pages[0] if pages else ctx.new_page()
        for extra in pages[1:]:  # 同一时刻只留一个标签页
            with contextlib.suppress(Exception):
                extra.close()
        return page

    # ---- fetch_pdf（在专用线程里执行） ----

    def _fetch(
        self,
        doi: str,
        max_bytes: int,
        timeout_s: float,
        challenge_wait_s: float,
        job: JobHandleLike | None,
    ) -> BrowserFetch:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        steps: list[str] = []
        state = _Where()

        def note(text: str) -> None:
            steps.append(text)
            log = getattr(job, "log", None)
            if callable(log):
                log(text)

        def done(
            outcome: FetchOutcome,
            data: bytes | None = None,
            method: Literal["meta", "template", "click", "user"] | None = None,
        ) -> BrowserFetch:
            return BrowserFetch(
                outcome=outcome,
                data=data if outcome == "ok" else None,
                method=method if outcome == "ok" else None,
                host=state.host,
                final_url=state.url,
                http_status=state.status,
                steps=steps,
            )

        def where(page: Page) -> None:
            state.url = clean_url(page.url)
            state.host = urlsplit(page.url).hostname or state.host

        def cancelled() -> None:
            if job is not None:
                job.check_cancelled()

        try:
            ctx = self._ensure_context()
            page = self._page(ctx)
            ms = int(timeout_s * 1000)
            note("打开 DOI 落地页")
            page.goto("https://doi.org/" + quote(doi), wait_until="domcontentloaded", timeout=ms)
            self._settle(page, ms)
            where(page)
            note(f"到达 {state.url}")

            if detect_challenge(self._html(page), page.url):
                page.bring_to_front()
                note("出版商要求人机验证，请在浏览器窗口里完成")
                deadline = time.monotonic() + challenge_wait_s
                while detect_challenge(self._html(page), page.url):
                    if time.monotonic() >= deadline:
                        note("等待人机验证超时")
                        return done("challenge")
                    cancelled()
                    page.wait_for_timeout(int(_POLL_S * 1000))
                self._settle(page, ms)
                where(page)
                note("人机验证已通过")

            html = self._html(page)
            rule = match_rule(state.host, self._rules)
            meta_url = extract_pdf_meta(html, page.url)
            has_entry = bool(meta_url) or self._has_click_entry(page, rule)
            denied = classify_denied(html, rule, has_pdf_entry=has_entry)
            if denied:
                note("页面提示无权限" if denied == "no_access" else "页面提示需要登录")
                return done(denied)

            landing = page.url
            attempts: list[tuple[Literal["meta", "template"], str]] = []
            if meta_url:
                attempts.append(("meta", meta_url))
            if rule and rule.pdf_url_template:
                tpl = rule.pdf_url_template.format(doi=doi)
                if tpl != meta_url:
                    attempts.append(("template", tpl))
            for method, url in attempts:
                cancelled()
                note(f"尝试 {method}：{clean_url(url)}")
                outcome, data, status = self._request_pdf(ctx, url, landing, max_bytes, ms)
                state.status = status
                if outcome == "ok":
                    return done("ok", data, method)
                if outcome == "too_large":
                    return done("too_large")
                note(f"{method} 没有取到 PDF（{outcome}）")

            for selector in rule.click_selectors if rule else []:
                cancelled()
                got = self._click_for_pdf(ctx, page, selector, landing, max_bytes, ms, note)
                if got is not None:
                    return done("ok", got, "click")

            late = classify_denied(html, rule, has_pdf_entry=False)
            if late:
                note(
                    "没有可用的 PDF 入口，页面提示"
                    + ("无权限" if late == "no_access" else "需登录")
                )
                return done(late)

            note("没有找到 PDF 入口，请在窗口里手动点下载")
            page.bring_to_front()
            data = self._wait_user_download(ctx, page, challenge_wait_s, max_bytes, ms, cancelled)
            if data is not None:
                where(page)
                note("已接住手动下载")
                return done("ok", data, "user")
            return done("no_pdf_link")
        except PlaywrightTimeout:
            note("页面等待超时")
            return done("timeout")
        except PlaywrightError as e:
            if "closed" in str(e).lower():
                self._ctx_closed = True
            note("浏览器或网络出错")
            return done("network")

    @staticmethod
    def _settle(page: Page, ms: int) -> None:
        from playwright.sync_api import TimeoutError as PlaywrightTimeout

        with contextlib.suppress(PlaywrightTimeout):  # 有些站点永远不空闲，继续往下走
            page.wait_for_load_state("networkidle", timeout=ms)

    @staticmethod
    def _html(page: Page) -> str:
        from playwright.sync_api import Error as PlaywrightError

        for _ in range(3):
            try:
                return page.content()
            except PlaywrightError:  # 页面正在跳转
                page.wait_for_timeout(500)
        return ""

    @staticmethod
    def _has_click_entry(page: Page, rule: PublisherRule | None) -> bool:
        from playwright.sync_api import Error as PlaywrightError

        for sel in rule.click_selectors if rule else []:
            try:
                if page.locator(sel).first.is_visible():
                    return True
            except PlaywrightError:
                continue
        return False

    @staticmethod
    def _request_pdf(
        ctx: BrowserContext, url: str, referer: str, max_bytes: int, ms: int
    ) -> tuple[Literal["ok", "not_pdf", "too_large", "error"], bytes | None, int | None]:
        from playwright.sync_api import Error as PlaywrightError

        try:
            resp = ctx.request.get(url, headers={"Referer": referer}, timeout=ms)
            status = resp.status
            if not resp.ok:
                return "error", None, status
            length = resp.headers.get("content-length")
            if length and length.isdigit() and int(length) > max_bytes:
                return "too_large", None, status
            body = resp.body()
        except PlaywrightError:
            return "error", None, None
        if len(body) > max_bytes:
            return "too_large", None, status
        if not body.startswith(_PDF_MAGIC):
            return "not_pdf", None, status
        return "ok", body, status

    @staticmethod
    def _read_download(download: object, max_bytes: int) -> bytes | None:
        path_fn = getattr(download, "path", None)
        delete_fn = getattr(download, "delete", None)
        path = Path(str(path_fn())) if callable(path_fn) else None
        try:
            if path is None or not path.is_file() or path.stat().st_size > max_bytes:
                return None
            data = path.read_bytes()
        finally:
            if callable(delete_fn):
                with contextlib.suppress(Exception):
                    delete_fn()
            if path is not None:
                path.unlink(missing_ok=True)  # 读完立刻删除临时文件
        return data if data.startswith(_PDF_MAGIC) else None

    def _click_for_pdf(
        self,
        ctx: BrowserContext,
        page: Page,
        selector: str,
        landing: str,
        max_bytes: int,
        ms: int,
        note: Callable[[str], None],
    ) -> bytes | None:
        from playwright.sync_api import Error as PlaywrightError

        downloads: list[object] = []
        popups: list[Page] = []
        on_dl = downloads.append
        on_pg = popups.append
        page.on("download", on_dl)
        ctx.on("page", on_pg)
        try:
            loc = page.locator(selector).first
            if loc.count() == 0 or not loc.is_visible():
                return None
            note("点击下载入口")
            loc.scroll_into_view_if_needed()
            self._settle(page, ms)
            loc.click(timeout=ms)  # 每个选择器只点一次
            deadline = time.monotonic() + min(ms / 1000, 30)
            while time.monotonic() < deadline and not downloads and not popups:
                page.wait_for_timeout(500)
                if page.url != landing:
                    break
            if downloads:
                return self._read_download(downloads[0], max_bytes)
            target = popups[0] if popups else page
            for _ in range(10):  # 新页面的地址要等跳转落定
                if target.url not in ("", "about:blank"):
                    break
                target.wait_for_timeout(300)
            url = target.url
            if popups:
                with contextlib.suppress(PlaywrightError):
                    popups[0].close()
            if url in ("", "about:blank") or url == landing:
                return None
            outcome, data, _ = self._request_pdf(ctx, url, landing, max_bytes, ms)
            if target is page:
                page.goto(landing, wait_until="domcontentloaded", timeout=ms)
            return data if outcome == "ok" else None
        except PlaywrightError:
            return None
        finally:
            page.remove_listener("download", on_dl)
            ctx.remove_listener("page", on_pg)

    def _wait_user_download(
        self,
        ctx: BrowserContext,
        page: Page,
        wait_s: float,
        max_bytes: int,
        ms: int,
        cancelled: Callable[[], None],
    ) -> bytes | None:
        from playwright.sync_api import Error as PlaywrightError

        downloads: list[object] = []
        popups: list[Page] = []
        on_dl = downloads.append
        on_pg = popups.append
        page.on("download", on_dl)
        ctx.on("page", on_pg)
        landing = page.url
        try:
            deadline = time.monotonic() + wait_s
            while time.monotonic() < deadline:
                cancelled()
                if downloads:
                    return self._read_download(downloads[0], max_bytes)
                if popups:
                    url = popups[0].url
                    if url not in ("", "about:blank"):
                        outcome, data, _ = self._request_pdf(ctx, url, landing, max_bytes, ms)
                        if outcome == "ok":
                            return data
                page.wait_for_timeout(1000)
        except PlaywrightError:
            return None
        finally:
            page.remove_listener("download", on_dl)
            ctx.remove_listener("page", on_pg)
        return None

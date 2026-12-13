"""ServiceContext：服务函数的第一个参数，持有打开的库、索引、状态库、词表与适配器。"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypeVar

from papernest.adapters.base import (
    BrowserSession,
    CrossrefClient,
    LLMClient,
    OpenAlexClient,
    PdfTextExtractor,
    UnpaywallClient,
    UsageRecord,
    WebFetcher,
)
from papernest.adapters.http import HttpClient
from papernest.adapters.opener import open_path
from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.index import Index
from papernest.core.library import Library, load_user_config, save_user_config
from papernest.core.state import State
from papernest.core.vocab import Vocab

if TYPE_CHECKING:
    from papernest.services.word.port import WordPort

AdapterMode = Literal["none", "offline", "online"]
T = TypeVar("T")
_log = logging.getLogger(__name__)
MAX_RECENT = 10


def resolve_library_path(explicit: Path | None) -> Path:
    """显式参数 → PAPERNEST_LIBRARY → 用户配置 default_library → 报错。"""
    if explicit:
        return Path(explicit)
    env = os.environ.get("PAPERNEST_LIBRARY")
    if env:
        return Path(env)
    default = load_user_config().default_library
    if default:
        return Path(default)
    raise PaperNestError(
        ErrorCode.LIBRARY_NOT_FOUND,
        "未指定文献库：请用 --library <路径>、设置环境变量 PAPERNEST_LIBRARY，"
        "或运行 `papernest config set-library <路径>` 设置默认库。",
    )


def remember_library(root: Path) -> None:
    """把库推到最近使用列表头部；失败只记 debug 日志。"""
    try:
        norm = str(Path(root).resolve())
        key = os.path.normcase(norm)
        cfg = load_user_config()
        rest = [p for p in cfg.recent_libraries if os.path.normcase(p) != key]
        cfg.recent_libraries = [norm, *rest][:MAX_RECENT]
        save_user_config(cfg)
    except Exception:
        _log.debug("记录最近使用的库失败", exc_info=True)


@dataclass
class ServiceContext:
    library: Library
    index: Index
    state: State
    vocab: Vocab
    llm: LLMClient | None = None
    crossref: CrossrefClient | None = None
    openalex: OpenAlexClient | None = None
    unpaywall: UnpaywallClient | None = None
    pdf_text: PdfTextExtractor | None = None
    browser: BrowserSession | None = None  # online 装配时构造 EdgeSession，但不启动浏览器
    http: HttpClient | None = None
    web: WebFetcher | None = None  # 网页抓取；online 装配时构造，测试注入替身
    online: bool = False
    # 用系统程序打开文件；测试注入替身，不真的启动外部程序
    opener: Callable[[Path], None] = open_path
    # 返回 WordPort 的工厂；None 表示用 services.word.com.get_word_port（测试注入 FakeWord）
    word: Callable[[], WordPort] | None = None

    _vocab_sig: tuple[tuple[str, int], ...] = ()

    @classmethod
    def open(cls, root: Path, *, adapters: AdapterMode = "none") -> ServiceContext:
        library = Library.open(root)
        ctx = cls(
            library=library,
            index=Index(library),
            state=State(library),
            vocab=Vocab.load(library.root / "vocab"),
        )
        ctx._vocab_sig = ctx._vocab_signature()
        if adapters != "none":
            ctx._install_adapters(online=adapters == "online")
        return ctx

    def _vocab_signature(self) -> tuple[tuple[str, int], ...]:
        d = self.library.root / "vocab"
        out: list[tuple[str, int]] = []
        for name in ("tags.yaml", "journals.yaml", "characterization.yaml"):
            try:
                out.append((name, (d / name).stat().st_mtime_ns))
            except OSError:
                out.append((name, -1))
        return tuple(out)

    def reload_vocab_if_changed(self) -> bool:
        """常驻服务的上下文只在启动时读词表；CLI 或手工改了 vocab/ 后要能看到
        （阶段 10 验收：`paper enrich` 回填期刊缩写后，服务里的 Word 刷新仍印全称）。"""
        sig = self._vocab_signature()
        if sig == self._vocab_sig:
            return False
        try:
            self.vocab = Vocab.load(self.library.root / "vocab")
        except Exception:
            _log.warning("词表已改动但重读失败，继续用旧词表", exc_info=True)
            return False
        self._vocab_sig = sig
        return True

    def _install_adapters(self, *, online: bool) -> None:
        from papernest.adapters.pdf_text import PdfiumExtractor

        self.pdf_text = PdfiumExtractor()
        if not online:
            return
        from papernest.adapters.browser import EdgeSession
        from papernest.adapters.crossref import CrossrefApi
        from papernest.adapters.openalex import OpenAlexApi
        from papernest.adapters.unpaywall import UnpaywallApi
        from papernest.adapters.web import HttpWebFetcher

        email = self.library.config.network.contact_email
        http = HttpClient(cache_dir=self.library.state_dir / "cache", contact_email=email)
        self.http = http
        self.web = HttpWebFetcher(http, max_page_mb=self.library.config.web.max_page_mb)
        self.crossref = CrossrefApi(http)
        self.openalex = OpenAlexApi(http, email)
        self.unpaywall = UnpaywallApi(http, email)
        self.browser = EdgeSession(
            self.library.browser_dir, login_url=self.library.config.acquire.login_url or None
        )
        self.online = True
        self.reload_llm()

    def reload_llm(self) -> None:
        """按当前密钥（环境变量或 keyring）重新装配 LLM；非联网模式下什么都不做。"""
        if not self.online:
            return
        from papernest.adapters import secrets
        from papernest.adapters.llm import OpenAICompatLLM

        key = secrets.get_llm_api_key()
        self.llm = (
            OpenAICompatLLM(self.library.config.llm, key, usage_sink=self._record_usage)
            if key
            else None
        )

    def _record_usage(self, rec: UsageRecord) -> None:
        self.state.usage_add(
            at=rec.at,
            job_id=rec.job_id,
            tier=rec.tier,
            model=rec.model,
            prompt_tokens=rec.prompt_tokens,
            completion_tokens=rec.completion_tokens,
        )

    # ---- 适配器缺失时的统一报错 ----

    def require_llm(self) -> LLMClient:
        if self.llm is None:
            raise PaperNestError(
                ErrorCode.CREDENTIALS_MISSING,
                "未设置 LLM 密钥：运行 `papernest config set-key` 或设置环境变量 "
                "PAPERNEST_LLM_API_KEY",
            )
        return self.llm

    def require_crossref(self) -> CrossrefClient:
        return _need(self.crossref, "Crossref 客户端")

    def require_openalex(self) -> OpenAlexClient:
        return _need(self.openalex, "OpenAlex 客户端")

    def require_unpaywall(self) -> UnpaywallClient:
        return _need(self.unpaywall, "Unpaywall 客户端")

    def require_browser(self) -> BrowserSession:
        if self.browser is None:
            raise PaperNestError(
                ErrorCode.NOT_SUPPORTED,
                "机构下载需要 `uv sync --extra acquire`；不需要下载浏览器内核，使用系统自带 Edge",
                {"adapter": "浏览器会话"},
            )
        return self.browser

    def require_web(self) -> WebFetcher:
        return _need(self.web, "网页抓取")

    def require_pdf_text(self) -> PdfTextExtractor:
        return _need(self.pdf_text, "PDF 文字抽取")

    def close(self) -> None:
        if self.browser is not None:
            self.browser.close()
        if self.http is not None:
            self.http.close()
        self.index.close()
        self.state.close()


def _need(value: T | None, what: str) -> T:
    if value is None:
        raise PaperNestError(
            ErrorCode.NOT_SUPPORTED, f"当前运行方式没有装配{what}", {"adapter": what}
        )
    return value

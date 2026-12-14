"""设置页的数据整理（无 Qt）：配置项中文名与控件类型、值的显示与回写、词表预览、体检分组、用量行。

读写库都在 `services/settings` 等服务里；这里只把服务给的结构整理成界面要显示的样子。
"""

from __future__ import annotations

import json
import types
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal, Union, get_args, get_origin

import yaml
from pydantic import BaseModel

from papernest.core.models import LibraryConfig
from papernest.core.state import UsageSummaryRow
from papernest.services.doctor import DoctorIssue
from papernest.services.settings import EDITABLE_SECTIONS

# ---- 节 ----

SECTIONS: tuple[tuple[str, str, str], ...] = (
    ("library", "文献库", "db"),
    ("key", "LLM 密钥", "key"),
    ("profile", "课题说明", "user"),
    ("vocab", "词表", "vocab"),
    ("config", "库配置", "cfg"),
    ("writing", "写作", "cite"),
    ("extension", "浏览器扩展", "ext"),
    ("maintenance", "维护", "tool"),
    ("usage", "用量", "chart"),
)

# ---- 库配置表单 ----

SECTION_LABELS = {
    "llm": "LLM",
    "ingest": "入库",
    "note": "笔记",
    "network": "网络",
    "acquire": "下载",
    "discovery": "查新",
    "word": "Word",
    "web": "网页入库",
}

# 键 → (中文名, 说明)；没有的只显示键名
FIELD_LABELS: dict[str, tuple[str, str]] = {
    "llm.base_url": ("接口地址", ""),
    "llm.model_extract": ("抽取档模型", ""),
    "llm.model_summarize": ("总结档模型", ""),
    "llm.max_concurrency": ("并发数", ""),
    "llm.timeout_seconds": ("超时（秒）", ""),
    "llm.max_fulltext_chars": ("全文最多字数", ""),
    "llm.max_si_chars": ("SI 最多字数", "与主文合计仍受全文上限限制"),
    "ingest.skip_non_journal": ("跳过非期刊材料", "海报、讲义等只进审核"),
    "ingest.title_duplicate_threshold": ("标题判重阈值", ""),
    "ingest.si_filename_threshold": ("SI 文件名相似阈值", ""),
    "ingest.si_filename_min_chars": ("SI 文件名最少字数", ""),
    "ingest.si_orphan_auto_threshold": ("孤立 SI 自动配对阈值", ""),
    "ingest.si_orphan_report_threshold": ("孤立 SI 提示阈值", ""),
    "ingest.crossref_title_threshold": ("Crossref 标题匹配阈值", ""),
    "ingest.exclude_folder_names": ("跳过的文件夹名", "逗号分隔"),
    "ingest.max_upload_mb": ("单文件上传上限（MB）", ""),
    "note.language": ("笔记语言", ""),
    "note.readable_wrap": ("可读版每行字数", ""),
    "note.sections": ("笔记小节", ""),
    "network.contact_email": ("联系邮箱", "用于 Crossref 礼貌访问"),
    "acquire.min_interval_seconds": ("下载最小间隔（秒）", ""),
    "acquire.daily_limit": ("每日上限", ""),
    "acquire.institutional": ("机构下载", ""),
    "acquire.login_url": ("机构登录网址", ""),
    "acquire.jitter_seconds": ("间隔抖动（秒）", ""),
    "acquire.batch_limit": ("单批上限", ""),
    "acquire.per_host_hourly_limit": ("同站每小时上限", ""),
    "acquire.challenge_wait_minutes": ("人机验证等待（分钟）", ""),
    "acquire.max_pdf_mb": ("PDF 最大（MB）", ""),
    "acquire.watch_dir": ("协助下载监视目录", "空 = 用户的下载文件夹"),
    "acquire.extension_port": ("扩展接收端口", ""),
    "acquire.claim_wait_seconds": ("扩展等待（秒）", ""),
    "discovery.overlap_days": ("查新重叠天数", ""),
    "discovery.max_results_per_query": ("每次检索最多条数", ""),
    "discovery.title_duplicate_threshold": ("查新标题判重阈值", ""),
    "word.default_style": ("默认引用样式", ""),
    "word.bibliography_heading": ("参考文献标题", ""),
    "word.cite_position": ("引用标记位置", ""),
    "word.csl_dir": ("自定义 CSL 文件夹", "空 = 不用"),
    "web.max_page_mb": ("网页最大（MB）", ""),
    "web.min_text_chars": ("正文最少字数", ""),
    "web.per_host_interval_s": ("同站间隔（秒）", ""),
}

CHOICE_LABELS = {"before_punct": "标点前", "after_punct": "标点后"}

Kind = Literal["bool", "int", "float", "str", "choice", "list", "readonly"]


@dataclass(frozen=True)
class FieldSpec:
    key: str  # llm.model_extract
    label: str
    hint: str
    kind: Kind
    value: Any
    choices: tuple[str, ...] = ()

    @property
    def text(self) -> str:
        """当前值在输入框里的写法。"""
        return value_text(self.kind, self.value)


@dataclass(frozen=True)
class SectionSpec:
    name: str
    label: str
    fields: list[FieldSpec] = field(default_factory=list)


def _kind(annotation: Any) -> tuple[Kind, tuple[str, ...]]:
    origin = get_origin(annotation)
    if origin is Literal:
        return "choice", tuple(str(a) for a in get_args(annotation))
    if origin in (Union, types.UnionType):
        return "readonly", ()
    if annotation is bool:
        return "bool", ()
    if annotation is int:
        return "int", ()
    if annotation is float:
        return "float", ()
    if annotation is str:
        return "str", ()
    if origin is list and get_args(annotation) == (str,):
        return "list", ()
    return "readonly", ()


def value_text(kind: Kind, value: Any) -> str:
    if kind == "bool":
        return "开" if value else "关"
    if kind == "list":
        return ", ".join(str(v) for v in value or [])
    if kind == "choice":
        return CHOICE_LABELS.get(str(value), str(value))
    if kind == "readonly":
        if isinstance(value, list):
            return f"{len(value)} 项"
        return json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value
    if kind == "float":
        return f"{value:g}" if isinstance(value, float) else str(value)
    return "" if value is None else str(value)


def config_form(config: dict[str, Any]) -> list[SectionSpec]:
    """`show_library_config().config` → 按节分组的表单描述（只含可改的节）。"""
    out: list[SectionSpec] = []
    for name in EDITABLE_SECTIONS:
        info = LibraryConfig.model_fields.get(name)
        values = config.get(name)
        if info is None or not isinstance(values, dict):
            continue
        model = info.annotation
        assert isinstance(model, type) and issubclass(model, BaseModel)
        fields: list[FieldSpec] = []
        for fname, finfo in model.model_fields.items():
            key = f"{name}.{fname}"
            kind, choices = _kind(finfo.annotation)
            label, hint = FIELD_LABELS.get(key, (fname, ""))
            fields.append(FieldSpec(key, label, hint, kind, values.get(fname), choices))
        out.append(SectionSpec(name, SECTION_LABELS.get(name, name), fields))
    return out


def wire_value(kind: Kind, value: Any) -> str:
    """表单里的值 → `plan_set_library_config(key, value: str)` 的写法（非字符串按 JSON）。"""
    if kind == "str" or kind == "choice":
        return str(value)
    if kind == "bool":
        return "true" if value else "false"
    if kind == "list":
        items = value if isinstance(value, list) else split_csv(str(value))
        return json.dumps(items, ensure_ascii=False)
    return str(value).strip()


def parse_input(kind: Kind, text: str) -> Any:
    """输入框文字 → 与配置值同类型的值，供比较"改过没有"；解析不了原样返回字符串。"""
    t = text.strip()
    if kind == "int":
        try:
            return int(t)
        except ValueError:
            return text
    if kind == "float":
        try:
            return float(t)
        except ValueError:
            return text
    if kind == "list":
        return split_csv(text)
    return text


def split_csv(text: str) -> list[str]:
    return [p.strip() for p in text.replace("，", ",").split(",") if p.strip()]


def same_value(kind: Kind, a: Any, b: Any) -> bool:
    if kind == "float" and isinstance(a, int | float) and isinstance(b, int | float):
        return float(a) == float(b)
    return bool(a == b)


# ---- 词表 ----

VOCABS: tuple[tuple[str, str], ...] = (
    ("tags", "标签词表"),
    ("journals", "期刊与顶刊"),
    ("characterization", "表征方法"),
    ("discovery", "查新分类规则"),
)


@dataclass(frozen=True)
class PreviewTable:
    columns: list[str]
    rows: list[list[str]]


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, list):
        return "、".join(_cell(x) for x in v)
    if isinstance(v, dict):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def vocab_preview(text: str) -> PreviewTable:
    """YAML → 只读预览表：顶层每个列表是一组；映射项的键作列，标量项一列"值"。

    YAML 写错时抛 yaml.YAMLError（调用方只在服务校验通过后才调这里）。
    """
    data = yaml.safe_load(text) or {}
    columns: list[str] = ["分组"]
    rows: list[dict[str, str]] = []
    groups = data.items() if isinstance(data, dict) else [("", data)]
    for group, items in groups:
        seq = items if isinstance(items, list) else [items]
        for item in seq:
            row: dict[str, str] = {"分组": str(group)}
            if isinstance(item, dict):
                for k, v in item.items():
                    col = str(k)
                    if col not in columns:
                        columns.append(col)
                    row[col] = _cell(v)
            else:
                if "值" not in columns:
                    columns.append("值")
                row["值"] = _cell(item)
            rows.append(row)
    return PreviewTable(columns, [[r.get(c, "") for c in columns] for r in rows])


def error_line(details: dict[str, Any] | None) -> int | None:
    """服务 config_invalid 的 details 里的行号（从 1 起）。"""
    if not details:
        return None
    line = details.get("line")
    return line if isinstance(line, int) and line > 0 else None


_YAML_KEEP = ("expected", "found", "could not", "mapping values", "did not find")


def short_error(message: str) -> str:
    """服务的 YAML 错误常带多行上下文：只留第一行与说明原因的行。"""
    lines = [ln.strip() for ln in message.splitlines() if ln.strip()]
    if len(lines) <= 1:
        return message.strip()
    keep = [lines[0]] + [ln for ln in lines[1:] if any(k in ln for k in _YAML_KEEP)]
    return " ".join(keep)


# ---- 体检 ----

SEVERITY_LABELS = {"error": "错误", "warning": "警告", "info": "提示"}


@dataclass(frozen=True)
class IssueGroup:
    severity: str
    label: str
    issues: list[DoctorIssue]


def group_issues(issues: list[DoctorIssue], *, show_all: bool) -> list[IssueGroup]:
    out: list[IssueGroup] = []
    for sev in ("error", "warning", "info"):
        if sev == "info" and not show_all:
            continue
        items = [i for i in issues if i.severity == sev]
        if items:
            out.append(IssueGroup(sev, SEVERITY_LABELS[sev], items))
    return out


def issue_text(issue: DoctorIssue, limit: int = 3) -> str:
    """问题说明；说明里没提到涉及的 citekey 时才在后面补前几个。"""
    keys = issue.citekeys[:limit]
    if not keys or any(k in issue.message for k in keys):
        return issue.message
    more = len(issue.citekeys) - len(keys)
    tail = "：" + "、".join(keys) + (f" 等 {len(issue.citekeys)} 篇" if more > 0 else "")
    return f"{issue.message}{tail}"


# ---- 用量 ----

USAGE_RANGES: tuple[tuple[str, str, int | None], ...] = (
    ("7d", "近 7 天", 7),
    ("30d", "近 30 天", 30),
    ("all", "全部", None),
)
TIER_LABELS = {"extract": "抽取档", "summarize": "总结档"}


def usage_since(key: str, now: datetime | None = None) -> datetime | None:
    days = next((d for k, _l, d in USAGE_RANGES if k == key), None)
    if days is None:
        return None
    return (now or datetime.now()) - timedelta(days=days)


def usage_rows(rows: list[UsageSummaryRow]) -> list[list[str]]:
    """表格行：档位、模型、调用次数、输入 token、输出 token；末行合计。"""
    out = [
        [
            TIER_LABELS.get(r.tier, r.tier),
            r.model,
            f"{r.calls:,}",
            f"{r.prompt_tokens:,}",
            f"{r.completion_tokens:,}",
        ]
        for r in rows
    ]
    if rows:
        out.append(
            [
                "合计",
                "",
                f"{sum(r.calls for r in rows):,}",
                f"{sum(r.prompt_tokens for r in rows):,}",
                f"{sum(r.completion_tokens for r in rows):,}",
            ]
        )
    return out


def trash_time(iso: str | None) -> str:
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return iso


OPERATION_LABELS = {
    "delete": "删除",
    "merge": "合并",
    "rename": "改名",
    "rename-journal-abbr": "改期刊缩写",
    "clear-inbox": "清理收件夹",
    "ingest-inbox": "入库（收件夹原件）",
    "inbox-error": "移出入库失败",
    "regenerate": "重新生成",
    "paper-trash": "移到回收区",
}


def operation_label(op: str) -> str:
    return OPERATION_LABELS.get(op, op)


def trash_summary(files: list[str], limit: int = 2) -> str:
    head = "、".join(f.rsplit("/", 1)[-1] for f in files[:limit])
    more = len(files) - limit
    return head + (f" 等 {len(files)} 个文件" if more > 0 else "")

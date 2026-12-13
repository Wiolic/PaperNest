"""裁决预览：校验决定体并说明会发生什么，不改库、不调 LLM、不触网（供 MCP 的 apply=false）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from papernest.core.errors import ErrorCode, PaperNestError
from papernest.core.models import is_valid_doi, normalize_doi
from papernest.services import review
from papernest.services.context import ServiceContext

_WILL_INGEST = {"ingest", "use_doi", "no_doi", "ingest_as_paper", "bind", "retry", "attach"}
_DESCRIPTIONS = {
    "skip": "跳过：不入库，源文件在 inbox/ 内则移入回收区，台账记为已跳过（重复条目记为重复）。",
    "exclude": "排除：不入库，源文件在 inbox/ 内则移入回收区，台账记为已排除，以后不再提示。",
    "keep": "保留：不入库，关闭条目，源文件留在原处。",
    "ingest": "按当前结果入库，缺失的元数据按给出的字段补上。",
    "use_doi": "采用给定 DOI（尽量用 Crossref 核实元数据）后入库。",
    "no_doi": "不使用 DOI，按 LLM 抽取的元数据入库。",
    "bind": "把该文件绑定为已有文献的 SI。",
    "ingest_as_paper": "把该文件当作独立文献入库（需要抽取一次，会调用 LLM）。",
    "retry": "重新做内容识别并尝试归属。",
    "attach": "把这份 PDF 挂到命中的条目上（没有主文件）：citekey 与笔记不变，"
    "笔记不是全文笔记时另开「按全文重写」审核。",
    "rewrite": "按全文重写笔记：提交重生成任务（会调用一次 LLM，覆盖抽取类字段与正文小节），"
    "摘要与研究笔记保留。",
}
_FULLTEXT_DESCRIPTIONS = {
    "keep": "保留现有笔记：关闭这条审核，笔记不动。",
    "skip": "忽略：关闭这条审核，笔记不动。",
}


_META_DESCRIPTIONS = {
    "skip": "跳过：不建条目，不改查新候选状态，关闭这条审核。",
    "found": "按查到的题录建条目（只有题录，没有 PDF）",
    "candidate": "按文件里的题录建条目，去掉文件里的 DOI（只有题录，没有 PDF）",
    "plain": "仍然入库：建一条只有题录的条目（没有 PDF）",
}


def _describe(kind: str, action: str, data: dict[str, Any], payload: dict[str, Any]) -> str:
    if kind == "fulltext_rewrite" and action in _FULLTEXT_DESCRIPTIONS:
        return _FULLTEXT_DESCRIPTIONS[action]
    if kind != "meta_check":
        return _DESCRIPTIONS[action]
    if action == "skip":
        return _META_DESCRIPTIONS["skip"]
    text = _META_DESCRIPTIONS.get(str(data.get("use")), _META_DESCRIPTIONS["plain"])
    if payload.get("write_notes"):
        text += "；会调用一次 LLM，只据摘要写简版笔记"
    return text + "。"


class ResolvePreview(BaseModel):
    item_id: str
    kind: str
    action: str
    valid: bool
    will_ingest: bool  # 裁决后是否会往库里写文献
    description: str
    decision: dict[str, Any]


def preview_resolve(ctx: ServiceContext, item_id: str, decision: dict[str, Any]) -> ResolvePreview:
    """校验决定体与条目状态；与 `review.resolve` 在动手之前做的检查一致。"""
    item = review.get_item(ctx, item_id)
    dec = review.parse_decision(item, decision)
    if item.status != "open":
        raise PaperNestError(
            ErrorCode.REVIEW_CLOSED,
            f"审核条目已处理（{item.status}）：{item_id}",
            {"id": item_id, "status": item.status},
        )
    review.check_meta_decision(item, dec)
    review.check_decision(ctx, item, dec)
    data = dec.model_dump(mode="json", exclude_none=True)
    action = str(data["action"])
    if action == "use_doi":
        doi = normalize_doi(data["doi"])
        if not is_valid_doi(doi):
            raise PaperNestError(ErrorCode.INVALID_ARGUMENT, f"DOI 格式不合法：{data['doi']}")
    if action == "bind" and not ctx.library.note_path(data["citekey"]).is_file():
        raise PaperNestError(
            ErrorCode.CITEKEY_NOT_FOUND,
            f"找不到要绑定的文献：{data['citekey']}",
            {"citekey": data["citekey"]},
        )
    return ResolvePreview(
        item_id=item.id,
        kind=item.kind,
        action=action,
        valid=True,
        will_ingest=action in _WILL_INGEST,
        description=_describe(item.kind, action, data, item.payload),
        decision=data,
    )

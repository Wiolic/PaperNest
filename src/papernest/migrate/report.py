"""把 MigrationPlan 与 VerifyReport 渲染成 Markdown 与 JSON（规格 03 第 8 节）。"""

from __future__ import annotations

from typing import Any

from papernest.migrate.legacy import NOT_MIGRATED, Issue, MigrationPlan
from papernest.migrate.verify import VerifyReport

_FIX_LABELS = {
    "frontmatter_not_yaml": "旧 frontmatter 不是合法 YAML、靠容错解析读入的笔记数",
    "scalar_unquoted": "标量值带引号、已去引号的笔记数",
    "type_normalized": "类型字段归一为英文代码的笔记数",
    "doi_placeholder_cleared": "DOI 占位值清理为空的笔记数",
    "unmapped_split": "表征方法里拆出 unmapped: 项的笔记数",
    "performance_citekey_fixed": "performance.csv 里 citekey 被修正（ACIE→AngewChemIntEd）的行数",
}


def _issue_dict(i: Issue) -> dict[str, Any]:
    return {"code": i.code, "message": i.message, "citekey": i.citekey}


def plan_to_dict(plan: MigrationPlan) -> dict[str, Any]:
    return {
        "ok": plan.ok,
        "counts": dict(plan.counts),
        "blockers": [_issue_dict(i) for i in plan.blockers],
        "fixes": {k: plan.fixes.get(k, 0) for k in _FIX_LABELS},
        "warnings": [_issue_dict(i) for i in plan.warnings],
        "manual_review": [_issue_dict(i) for i in plan.manual_review],
        "decisions": plan.decisions,
        "ledger_unmapped": dict(plan.ledger_unmapped),
        "not_migrated": NOT_MIGRATED,
    }


def _issue_line(i: Issue) -> str:
    who = f"`{i.citekey}` " if i.citekey else ""
    return f"- {who}[{i.code}] {i.message}"


def render_markdown(plan: MigrationPlan, verify: VerifyReport | None = None) -> str:
    c = plan.counts
    d = plan.decisions
    out: list[str] = ["# 旧库迁移报告", ""]

    out += [
        "## 1. 数量总览",
        "",
        f"- 笔记：{c.get('notes', 0)}（可迁移 {len(plan.notes)}）",
        f"- 主文件：{c.get('main_files', 0)}；补充材料（SI）：{c.get('si_files', 0)}",
        f"- 全文缓存：{c.get('text_files', 0)}",
        f"- 性能数据行：{c.get('performance_rows', 0)}",
        f"- 综述：{c.get('reviews', 0)}",
        f"- 主题综述文件：{c.get('topics', 0)}；inbox 文件：{c.get('inbox_files', 0)}",
        f"- 词表：标签 {c.get('tags', 0)}、期刊 {c.get('journals', 0)}、"
        f"表征方法 {c.get('characterization_methods', 0)}",
        f"- 台账导入：{c.get('ledger_entries', 0)} 条；源文件已不存在而跳过："
        f"{c.get('ledger_skipped_missing_source', 0)} 条",
        "",
    ]

    out += ["## 2. 阻断级问题", ""]
    out += [_issue_line(i) for i in plan.blockers] or ["（无）"]
    out.append("")

    out += ["## 3. 自动修正统计", ""]
    out += [f"- {label}：{plan.fixes.get(k, 0)}" for k, label in _FIX_LABELS.items()]
    out.append("")

    out += ["## 4. 警告清单", ""]
    out += [_issue_line(i) for i in plan.warnings] or ["（无）"]
    out += ["", "### 需人工看一眼（列表字段走了逗号切分回退）", ""]
    out += [_issue_line(i) for i in plan.manual_review] or ["（无）"]
    if plan.ledger_unmapped:
        out += ["", "### 未导入的旧入库状态值", ""]
        out += [f"- {k}：{v}" for k, v in sorted(plan.ledger_unmapped.items())]
    out.append("")

    out += ["## 5. 需要用户决定的事项", "", "### 词表外标签（已加入 tags.yaml，标 unreviewed）", ""]
    out += [f"- {t}（{n} 篇）" for t, n in d.get("out_of_vocab_tags", [])] or ["（无）"]
    out += ["", "### 疑似同义标签", ""]
    out += [f"- {a} ≈ {b}" for a, b in d.get("similar_tags", [])] or ["（无）"]
    out += ["", "### 期刊缩写冲突（取出现最多者，citekey 不改）", ""]
    conflicts = d.get("journal_abbr_conflicts", [])
    for x in conflicts:
        others = "；".join(f"{a}：{', '.join(cks)}" for a, cks in x["others"].items())
        out.append(f"- {x['journal']}：采用 {x['chosen']}；其余 {others}")
    if not conflicts:
        out.append("（无）")
    out += ["", "### 多个期刊共用同一缩写", ""]
    out += [
        f"- {x['abbr']}：{', '.join(x['journals'])}" for x in d.get("journal_abbr_shared", [])
    ] or ["（无）"]
    out += ["", "### 顶刊名单里有、库里没出现过的期刊（abbr 留空）", ""]
    out += [f"- {n}" for n in d.get("top_journals_not_in_library", [])] or ["（无）"]
    out.append("")

    out += ["## 6. 不迁移的内容", ""]
    out += [f"- {x}" for x in NOT_MIGRATED]
    out.append("")

    if verify is not None:
        out += [render_verify(verify)]
    return "\n".join(out)


def render_verify(v: VerifyReport) -> str:
    lines = ["## 校验结果：" + ("全部通过" if v.ok else "未通过"), ""]
    for ck in v.checks:
        mark = "✓" if ck.ok else "✗"
        lines.append(f"- {mark} {ck.name}" + (f"：{ck.detail}" if ck.detail else ""))
    lines.append("")
    return "\n".join(lines)


def render_json(plan: MigrationPlan, verify: VerifyReport | None = None) -> dict[str, Any]:
    out = plan_to_dict(plan)
    if verify is not None:
        out["verify"] = verify.model_dump(mode="json")
    return out

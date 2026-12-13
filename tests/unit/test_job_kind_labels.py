"""前端 `JOB_KIND_LABELS` 必须覆盖后端全部任务种类（阶段 10b 验收发现 ingest_url 显示原始键）。"""

import re
from pathlib import Path

from papernest.services.job_kinds import JOB_KIND_NAMES

TEXT_TS = Path(__file__).resolve().parents[2] / "web" / "src" / "text.ts"


def test_frontend_job_kind_labels_cover_backend() -> None:
    src = TEXT_TS.read_text(encoding="utf-8")
    m = re.search(r"JOB_KIND_LABELS[^{]*\{(.*?)\};", src, re.S)
    assert m, "text.ts 里找不到 JOB_KIND_LABELS"
    keys = set(re.findall(r"^\s*(\w+)\s*:", m.group(1), re.M))
    missing = set(JOB_KIND_NAMES) - keys
    assert not missing, f"前端缺任务种类中文名：{sorted(missing)}"

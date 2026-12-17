# 10g 引文献：Word 里选中文字直接处理

架构档，2026-12-15。用户要求直接交执行档，第 1 节的四项裁定由架构档按保守做法定下，记入 STATUS，用户可推翻。

## 0. 背景

用户 2026-12-14 提出"引文献不够好用"：现在要把论点从 Word 复制到写作页"引文献"卡，找到文献后再点"插入所选到 Word"——插在 Word 当前光标处，复制粘贴之后光标常常已不在那句话末尾，还得回去点一下。Word 页的"自动建议"（规格 10 第 6 节）能选 `scope="selection"`，但它取的是选区末尾**整段**、走 P07 拆论点，一段多句时慢且结果多。

目标：在 Word 里选中一句（或把光标放在句中），按一下快捷键，PaperNest 弹出小窗列出这句的支持文献，回车就把引用插到**这句话的末尾**（按 `cite_position`），不复制、不切页面。

## 1. 裁定

| # | 问题 | 裁定 | 理由 |
|---|---|---|---|
| 1 | 入口形式 | **全局快捷键 + 浮动小窗**为主入口；写作页"引文献"卡加"取 Word 选中"按钮为副入口。**不做** Word 内加载项 | 加载项要 VSTO/COM 注册或 Office.js 侧载，装机与签名成本高、和"只连已打开的 Word"的约定也不合；快捷键只在 PaperNest 桌面界面运行时有效，够用 |
| 2 | 范围与候选数 | 只处理**选中的文字**；没有选区（只有光标）时取光标所在的**那一句**。按 `mode="sentence"` 当作一个论点（一次 P07 取关键词 + P06 判断），不拆成多论点。选区跨段或超过 600 字 → 拒绝并提示改用 Word 页"自动建议"。小窗列 support 前 **5** 条，contradict 折叠只读 | 一句一论点最快（约 4 次 LLM 调用），与"选中一句论点"的说法一致；多句、整段已有自动建议 |
| 3 | 直接插入还是先预览 | **先列再插，但默认一步**：小窗出结果时第一条 support 已勾上并获得焦点，回车 = 插入已勾的；双击某条 = 只插这一条；Esc 关闭不改文档。没有 support → 不勾、回车无效 | 判 support 偏松（阶段 7 第七段 4/10），不能盲插；但回车一步就能插，满足"一步插入" |
| 4 | 与"引文献"卡的关系 | 共用服务层的 `analyze_text`，结果不互通。卡片保留（贴任意文字、多论点、复制 Markdown）。卡片加"取 Word 选中"：把选中文字填进正文框、模式切到"逐句"、记住来源句；之后点"插入所选到 Word"时，若来源句仍在，插到**该句末尾**而不是光标处。快捷键的结果也写进卡片侧栏"最近"（同 `cite` 任务的记录方式） | 卡片原有用法不变；它最大的毛病"插到光标处"顺带修掉 |

## 2. 范围

做：端口读选区文字；服务 `plan/run/apply_cite_selection`；把自动建议里"在句末插一处（含合并）"抽成公用；三入口；全局快捷键与浮动小窗；卡片"取 Word 选中"与插到来源句。

不做：Word 加载项；跨段选区；一次选多句分别插（那是自动建议）；选区在脚注、页眉、表格里（拒绝，提示）；改 P06/P07 提示词。

## 3. 端口增补（`port.py`，`FakeDoc` 同步实现）

```python
class SelectionInfo(BaseModel):          # 加两个字段，其余不变
    text: str = ""                       # 选中的文字（控件内文字用 OBJECT_MARK 占位，同 ParagraphText.text）；无选区为 ""
    single_paragraph: bool = True        # 选区起止在同一主文段落

class DocPort(Protocol):                 # 新增两个方法
    def sentence_at_caret(self) -> str: ...   # 见 4.1 第 3 条
    def activate(self) -> None: ...           # 把这份文档的 Word 窗口提到前台，不改文档、不动选区
```

- COM 实现：`Selection.Range.Text` 经 `normalize_text`；控件占位与 `paragraphs()` 的处理一致（选区里每个 `papernest:` 控件的内文替换成一个 `OBJECT_MARK`）。`single_paragraph` = 选区起点与终点的 `_index_of` 相同。
- 仍不暴露偏移量：服务层用 `SelectionInfo.text` 在 `para_index` 那段文字里定位（下节）。

## 4. 服务（`services/word/selcite.py`，新模块）

```python
class SelCiteParams(BaseModel):
    doc: str | None = None
    selection: PaperSelection = Field(default_factory=PaperSelection)
    max_candidates: int = Field(default=30, ge=1, le=200)
    keywords: list[str] = Field(default_factory=list)

class SelCiteTarget(BaseModel):          # 读选区所得，同步、无 LLM
    doc_key: str
    document: str
    para_index: int
    sentence: str                        # 要找文献的文字（选区文字或光标所在句），控件占位已去掉
    anchor: str | None                   # 句末锚点（规格 10 第 6.3 节第 5 条的规则）；None = 定位不到，只能插在光标处
    already_cited: bool
    para_fingerprint: str                # 该段文字 sha256

class SelCiteResult(BaseModel):
    target: SelCiteTarget
    claim: ClaimResult                   # analyze_text 的单条结果
    support: list[Judged]                # 前 5 条
    contradict: list[Judged]
    default_keys: list[str]              # 第一条 support；没有则空
    llm_calls: int

def read_selection_target(ctx, doc: str | None) -> SelCiteTarget          # 同步，持锁读完即放
def run_cite_selection(ctx, params, job) -> SelCiteResult                  # JobKind "word_cite_selection"
def apply_cite_selection(ctx, target: SelCiteTarget, citekeys: list[str]) -> SelCiteApplyResult  # 同步写
```

### 4.1 取目标（`read_selection_target`）

1. `selection()`：`para_index == -1`（不在主文）→ `invalid_argument`"只能在正文里选"；`not single_paragraph` → `invalid_argument`"一次只选一句（选区跨段了）。整段或多段请用 Word 页的自动建议"；段落在表格内、为标题样式或在参考文献表内（同自动建议 6.2 的判断，复用 `body_paragraphs` 的判断函数，抽成公用时不改行为）→ `invalid_argument`。
2. 有选区：`text = _clean(sel.text).strip()`；为空或少于 8 字 → `invalid_argument`"选中的文字太短"；超过 600 字 → `invalid_argument`"选得太长（>600 字），请只选一句；整段用自动建议"。在段落文字里用 `locate_claim` 定位选区文字（精确优先），取命中末尾所在的句子 `sentence_at`；`sentence` 用**选中的文字**（用户选了半句也按半句检索），锚点取该句末。
3. 无选区（只有光标）：端口不给偏移，也不按段落猜句子；端口新增一个只读方法取光标所在句：

   ```python
   def sentence_at_caret(self) -> str: ...   # 光标所在句（Word 的 Selection.Sentences(1)，经 normalize_text 与控件占位处理）；不在主文为 ""
   ```

   服务拿到句子文字后与有选区时同样处理（长度校验、定位、锚点）。Word 的句子划分与 `locate.split_sentences` 不同不要紧：锚点仍按 `locate` 的规则在段落文字里算。
4. 锚点：`make_anchor`；定位不到或锚点不唯一 → `anchor=None`（结果仍给，插入时退回"插在选区末尾"，即 `insert_citation`，界面提示"没找到句末，已插在选区末尾"）。
5. `already_cited` = `has_citation`。

### 4.2 运行（`run_cite_selection`）

- `ctx.require_llm()` → `read_selection_target` → `analyze_text(ctx, target.sentence, params.selection, params.max_candidates, job, mode="sentence", keywords=params.keywords)`，取唯一一条 `ClaimResult`。不经确认关口：句子模式上限 = 1 + ⌈max_candidates/10⌉ ≤ 21，`max_candidates` 默认 30 时为 4；`max_candidates > 190` 时超阈值 → 同 `prepare_cite` 报 `confirmation_required`（复用 `cite_ops` 的阈值与文案，不另写）。
- 论点 `needs_citation=False`（P07 判"不需要引用"）照样返回，界面显示理由，不勾任何条。
- 任务结果写 state（同其他任务），并以 `cite` 同样的方式进"最近"列表：最近列表若按 `kind == "cite"` 取，改为取 `cite` 与 `word_cite_selection` 两种；显示时后者标"Word 选中"。

### 4.3 写入（`apply_cite_selection`）

- 校验 citekeys 非空、≤ `MAX_CITE_KEYS`、都在库（与 `apply_autocite` 相同的报错）。
- 文档 key 不符 → `invalid_argument`"这份文档不是取选区时的文档"。
- 有锚点：`find_anchor_paragraph(pairs, target.para_index, target.anchor)`（原段 → 前后 3 段 → 全文、唯一）；找到 → 调公用的"句末插一处"（4.4）；找不到 → `not_located=True`，**不**退回光标处（用户可能已把光标挪走），提示"那句话改动过，找不到了，请重新选中"。
- 无锚点（4.1 第 4 条）：`insert_citation(ctx, doc, keys, merge_adjacent=True)`，插在当前光标处，结果标 `at_caret=True`。
- 段落指纹变了不拒绝，加警告（同自动建议）。一条撤销记录"PaperNest：插入引用"，插完刷新一次。
- 返回 `SelCiteApplyResult{inserted: bool, at_caret: bool, not_located: bool, rendered_text: str, refresh: RefreshResult | None, warnings: list[str], document: str}`。

### 4.4 公用"句末插一处"

把 `autocite.py` 的 `_adjacent_control`、`_write_one` 移到 `services/word/sentence_insert.py`（公开名 `insert_at_sentence_end`），自动建议与本节共用，**行为不变**（自动建议既有测试原样通过即证明）。

## 5. 三入口

| 能力 | REST | CLI | MCP |
|---|---|---|---|
| 读目标 | `GET /word/selection-target?doc=` | `papernest word cite-selection --target` | `word_selection_target` |
| 找文献 | `POST /word/cite-selection` → 202 `JobAccepted` | `papernest word cite-selection [--keywords] [--tag] [--top] [--max N]`（同步跑任务、打印候选） | `word_cite_selection`（提交任务，返回 job_id） |
| 插入 | `POST /word/cite-selection/apply {target, citekeys}` | `--apply`：插第一条 support（`default_keys`），没有则不插并说明 | `word_cite_selection_apply {job_id, citekeys}`（服务端从任务结果取 target，agent 不传 target） |

REST 的 apply 请求体里 `target` 为 `run` 结果里的 `target` 原样回传；MCP 版按 job_id 取，更稳妥。

## 6. 界面

### 6.1 全局快捷键（`interfaces/gui/hotkey.py`）

- Windows `RegisterHotKey`（ctypes）+ `QAbstractNativeEventFilter` 收 `WM_HOTKEY`；非 Windows 不注册。
- 键位来自**用户级界面设置**（`gui.ini` 的 `selcite/hotkey`，默认 `Ctrl+Shift+I`（★ 验收时用户改定，原为 `Ctrl+Alt+Shift+C`）；空 = 关）。不进 `papernest.toml`（快捷键属于这台机器上的用户，不属于库）。设置页"写作"块加一行：快捷键录入框 + "恢复默认"；注册失败（被别的程序占用）在设置页红字提示"这个快捷键被占用了"，不弹窗。
- 主窗口关闭到托盘/退出时注销。

### 6.2 浮动小窗（`interfaces/gui/dialogs/selcite.py`）

- 快捷键按下：先同步 `read_selection_target`（工作线程）；失败 → 小窗只显示错误一行，3 秒后自动消失。成功 → 小窗出现在鼠标指针右下（越界则贴屏幕边），`Qt.Tool | WindowStaysOnTopHint`，宽 460。
- 内容：上方灰字一行显示句子（超两行截断）；"找文献中…"进度；结果：support 前 5 条（勾选框 + 作者年 + 标题 + 一行理由，与卡片 `CandidateRow` 同款，复用之），第一条已勾；contradict 折叠为"相反 N 条"；`already_cited` 时顶部提示"这句已有引用，插入会合并进去"；`needs_citation=False` 时显示理由。
- 按钮：`插入`（主按钮，回车）、`在写作页打开`（把结果在卡片里展开，便于看更多）、`关闭`（Esc）。双击某行 = 只插这一条。
- 插入成功后：小窗显示"已插入 [n]"1 秒后关闭，并把 Word 窗口提回前台（复用 `select_control` 的前台逻辑，端口新增 `activate()` 只做提前台、不选控件）。
- 同时只开一个小窗；任务进行中再按快捷键 → 取消旧任务、按新选区重来。
- 中文按钮文字按墨迹居中（10c 第 3 节）。

### 6.3 写作页"引文献"卡

- 正文框上方加 `取 Word 选中` 小按钮：调 `read_selection_target`，把 `sentence` 填进正文框、模式切到"逐句"，在框下显示灰字"来自 Word：<文档名> 第 n 段"；用户改了正文框文字则清掉来源。
- "插入所选到 Word"：有来源 → `apply_cite_selection(target, keys)`；没有 → 照旧 `insert_citation`（插光标处）。

## 7. 测试（pytest，全部 `FakeWord`）

- 端口：`FakeDoc.selection()` 返回 `text`、`single_paragraph`；`sentence_at_caret`、`activate` 的替身。
- `read_selection_target`：选中半句 / 一整句 / 光标在句中 / 跨段 / 太短 / 太长 / 在表格 / 在标题 / 在参考文献表 / 句子重复导致锚点不唯一 → `anchor=None`；句末已有控件 → `already_cited`。
- `run_cite_selection`：LLM 替身；只调一次 `analyze_text`，`mode="sentence"`；support 截前 5；`needs_citation=False`；`max_candidates=200` 触发确认。
- `apply_cite_selection`：插在句末（`before_punct` 与 `after_punct` 各一）；句末已有引用 → 合并；段落被改但锚点仍唯一 → 插入加警告；锚点没了 → `not_located`、文档不变；无锚点 → 插光标处；文档 key 不符；一条撤销记录。
- 公用插入抽出后，`tests/unit/test_word_autocite*.py` 不改即通过。
- 三入口：REST 三条路由、CLI `--target`/`--apply`、MCP 三个工具（含 `test_no_dangerous_tools` 名单：`word_cite_selection_apply` 写文档不写库，与 `word_insert` 同类处理）。
- GUI（pytest-qt）：快捷键字符串解析（`Ctrl+Alt+Shift+C` → 修饰键与 VK）；小窗：结果到达后第一条勾选且回车调用 apply、双击只插该条、Esc 不调用、无 support 时回车无效；卡片"取 Word 选中"填文字与来源、改文字清来源、插入走 `apply_cite_selection`。`RegisterHotKey` 本身不在测试里真注册（替身）。

## 8. ★ 验收（用户在场，本机 Word，真实稿件副本）

1. 打开稿件副本，PaperNest 界面在后台运行。
2. 选中 5 句不同论点（含一句中文、一句句末已有引用、一句只把光标放在句中不选），各按一次快捷键：每次小窗在 30 秒内出结果；对用户认可的那条，回车（或双击）后引用出现在**该句句末**（标点位置符合设置），参考文献表随之更新，Word 回到前台。
3. 一次 Ctrl+Z 撤销一处插入。
4. 写作页卡片"取 Word 选中" → 找文献 → 勾一条插入：插在来源句末尾，不在光标处（插入前先把光标挪到别处）。
5. 跨段选择按快捷键：小窗提示改用自动建议，文档不变。

通过标准：第 2 步 5 句里用户认为"插对了位置、插对了文献"的 ≥ 4 句；位置错误为 0。

## 8.1 验收后增补（架构档，2026-12-17，用户在场定）

★ 验收中用户提出、已实现并签收，以下优先于前文：

1. **默认快捷键 `Ctrl+Shift+I`**（原 Ctrl+Alt+C）。
2. **小窗**：带标题栏的置顶工具窗（可拖、可调大小、有关闭钮），弹出不夺焦点；出结果时按内容定一次高（≤ 屏高 80%），候选区滚动；用户拉过大小后不再自动改。不改为"跳回主窗口"。
3. **选区含 2～6 句（同一段、≤ 2000 字）时分句插**：`SelCiteTarget.parts` 逐句带锚点；任务逐句并行找文献（`SelCiteResult.parts`，每句候选上限 10，小窗每句列前 3 条、默认勾第 1 条）；`apply_cite_selection_parts` 一个撤销记录内由后往前逐句插到各自句末，找不到的句子跳过并提示；只刷新一次。多于 6 句提示改用自动建议。写作页卡片、REST、MCP 仍按单句（插在最后一句末），见 STATUS 待决。
4. **快速模式**：本功能的 LLM 调用关思考（仅 DeepSeek 官方接口支持该开关）、判定分小批并行（并发数 = LLM 客户端上限）、单次 12 秒超时后立即重试一次；候选上限 30→20。单句约 4–6 秒、三句约 10 秒。
5. **无锚点时不再盲插光标处**：光标已离开原段或原段被改，返回 `not_located`，提示回原句重选。
6. **候选标"文中已引 [n]"**：小窗与写作页卡片读一次文档已引文献（`document_references`），已引的候选标编号（非编号样式只标"文中已引"）；读不到文档就不标。
7. **编号折叠**：CSL 写 `collapse="citation-number"` 的编号样式，连续 3 个及以上编号合成 `a–b`（citeproc-py 不做，由 `render.collapse_numbers` 补）。

## 9. 切分（执行档 Sonnet）

1. **第 1 段 服务与端口**：第 3 节端口增补（含 COM 实现与 FakeDoc）、第 4.4 节公用插入抽出、第 4 节 `selcite.py` 全部、任务注册、"最近"列表兼容；第 7 节服务与端口测试。提交按"一次一件事"拆。
2. **第 2 段 三入口**：第 5 节；对应测试；`docs/` 里的 CLI/REST 说明若有清单则补。
3. **第 3 段 界面**：第 6 节（快捷键、小窗、设置页一行、卡片改动）；GUI 测试；截图给用户看小窗（离屏渲染存 `docs/screenshots/10g-*.png`，不含真实文献——用样例库）。
4. **第 4 段 ★ 验收**（用户在场）：第 8 节。

每段收尾按 CLAUDE.md：pytest、ruff、pyright 全过再提交，更新 STATUS。规格没写清的，选最保守做法并记入 STATUS"待架构档决定"。

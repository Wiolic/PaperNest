# 阶段 10c：桌面界面重做（PySide6 原生）

架构档 2026-12-11 定稿。方向由用户在 10 轮设计稿讨论中逐项确定，设计稿见 `docs/screens/10c-*.html`（静态样机，虚构数据）。本阶段**把界面从网页前端换成 PySide6 原生桌面程序**，视觉与交互按设计稿重做。

## 0. 用户已定的方向（不再讨论）

| 项 | 决定 |
|---|---|
| 界面技术 | **PySide6 原生窗口**（Qt Widgets），像 XAFSmith 一样双击打开自己的窗口。不用网页套壳（用户原话："网页总会在缓存等等地方出各种各样的问题"）。 |
| 与后端的关系 | 界面直接在进程内调用 `services`，**不经过本机 HTTP**。长任务用现有 `services.jobs.JobRunner`。 |
| 网页前端 | 本阶段冻结（只修阻断性错误），原生界面验收通过后退役（第 9 节）。REST API 与扩展接收端保留。 |
| 品牌 | 新 logo（折角纸 + 陶土色书签，浅蓝→浅陶渐变圆角方块）与启动画面，见 `docs/screens/10c-logo-splash.html`。 |
| 导航 | 四个入口：文献 / 收件 / 写作 / 设置。去掉"总览"，"任务"变成侧栏底部的进度卡。 |
| 文献页 | 设计稿 `10c-directions.html`（定稿 B）：图标入口侧栏 + 标签列表；列表默认全宽，点击才出详情，详情可固定，宽度可调。 |
| 收件页 | 设计稿 `10c-inbox.html` 的 **A 一个收件箱**。 |
| 写作页、设置页 | 设计稿 `10c-writing.html`。 |
| 阅读状态 | 不再在界面显示"未读/粗读/精读"（文件字段保留不动）。 |
| 新功能 | 打星、研究笔记（类似 EndNote Research Notes）、手动改标签、标签管理（改名/换色/合并/删除）。不做批量改。 |
| 风格 | 暖米白 + 浅蓝主色 + 陶土点缀，低饱和；不做暗色（以后再说）。 |
| 字居中 | 中文必须在控件里上下居中，以测量为准（第 3.3 节），用户对此非常敏感。 |

## 1. 范围

**做**：
- 新入口层 `src/papernest/interfaces/gui/`（PySide6），可执行入口 `papernest-gui` 与 `papernest gui` 子命令。
- 文献、收件、写作、设置四页，覆盖规格 09 第 6 节与规格 10 第 11 节列出的全部功能（第 9 节对照表）。
- 后端补口（第 2 节）：打星、研究笔记、改标签、标签管理、收件"待过目"、标签颜色。
- logo、图标文件、启动画面、单实例。

**不做**：
- 安装包、自动更新、首次运行向导——阶段 11（但第 1 段把 PyInstaller 能找到的资源路径约定好）。
- 暗色、多语言界面、批量编辑。
- 删除 `web/`——放到第 9 节写明的退役步骤，第 7 段做。

## 2. 后端补口（第 0 段，先于界面）

全部写在 `services/`，修改库的成对 `plan_*`/`apply_*`；CLI 同步加命令；MCP 只加只读项（不加写操作）。REST 不加（网页前端要退役）。

### 2.1 单篇编辑 `services/paper_edit.py`

```python
@dataclass(frozen=True)
class PaperEdit:
    rating: int | None | Unset = UNSET          # 0 或 None 表示清空
    tags: list[str] | Unset = UNSET             # 整体替换，保序去重
    research_note: str | Unset = UNSET          # 整节替换；空串删除该节

def plan_edit_paper(ctx, citekey: str, edit: PaperEdit) -> PaperEditPlan   # 前后值、将新建的标签
def apply_edit_paper(ctx, citekey: str, edit: PaperEdit) -> PaperEditResult
```

- 写笔记只经 `Library.atomic_write`；写完更新索引该行（不全量重建）。
- `tags` 里词表没有的标签：写进 `vocab/tags.yaml`，标 `unreviewed: true`（与入库时 LLM 新标签同口径）。
- 界面打星、改标签是即时操作：GUI 直接调 `apply_`（`plan_` 供 CLI `--dry-run` 与测试用）。研究笔记编辑器保存时调 `apply_`。
- 研究笔记的存法见 DATA_MODEL 第 3.1 节（正文里固定标题 `## 研究笔记` 的用户小节，LLM 永不写入）。`regenerate` 与重新入库必须保留它——加回归测试 `test_regenerate_keeps_research_note`。
- 研究笔记里围栏外的 `## ` 行自动降为 `###`（否则重读时被当成新小节、往返不一致），并在 plan/result 的 `warnings` 里告知（第 1 段裁决）。
- 写后同步索引用 `ctx.index.sync()`（按 size+mtime 增量）；新建标签改了词表文件时会整库重新解析一次，可接受（第 1 段裁决）。
- 研究笔记的"最近修改时间"：state 表 `research_note_meta(citekey PK, updated_at)`（纯增量），供列表按"笔记最近修改"排序。

### 2.2 标签管理 `services/tag_manage.py`

| 操作 | plan/apply | 说明 |
|---|---|---|
| 改名 `rename_tag(old, new)` | 是 | 改词表与所有用它的笔记；`new` 已存在时拒绝并提示改用合并 |
| 合并 `merge_tags(src, dst)` | 是 | 笔记里 `src` 换成 `dst`（已有 `dst` 的去重），词表删 `src`、把 `src` 加进 `dst` 的别名 |
| 删除 `delete_tag(name)` | 是 | 从所有笔记去掉；某篇因此没有标签也允许 |
| 换色 `set_tag_color(name, color)` | 否（即时） | 颜色存 state 表 `tag_colors(tag PK, color)`；未设置时按名字哈希取调色板（第 3.1 节）里的一色 |

- 撞名判定：新名已在词表（含别名）或已有文献在用 → 拒绝并提示改用合并；只改大小写放行。合并目标不在词表时以 `unreviewed` 加入。
- 有失败时：词表与颜色不收尾（旧条目保留），只保证已写笔记里的新名在词表里——改名时新条目沿用旧条目的 `unreviewed` 状态。结果带 `retry_hint`（CLI 与界面原样显示）：合并、删除重跑同一操作即可；**改名的补完方式是"把旧名合并到新名"**（新名已在词表，再改名会被判撞名，而剩下的工作恰好就是合并）。界面在失败提示里给一个"补完"按钮直接走合并的 plan 预览（第 1 段裁决）。
- plan 返回受影响的篇数与前 20 个 citekey；apply 一次性写，中途失败的已写文件保持一致（逐篇原子写，失败列出未完成的）。
- 改名、合并要同步 `tag_colors` 的键。
- CLI：`papernest tag rename|merge|delete|color`，默认预览，`--apply` 执行。

### 2.3 收件"待过目" `services/triage.py`

- state 新表 `triage(citekey PK, added_at, cleared_at NULL)`（纯增量，DATA_MODEL 第 8 节）。
- 入库提交成功（`ingest_commit`、网页入库、审核里"照常入库"）时插入一行。**旧库已有的文献不插**（升级后收件不会冒出几百篇）。
- `list_triage(ctx) -> list[TriageItem]`、`clear_triage(ctx, citekey)`（"通过"）、`restore_triage`（撤销）。删除文献时连带删行。
- "稍后"只是界面跳到下一条，不改数据。

### 2.4 收件汇总 `services/inbox_feed.py`（只读）

`list_inbox(ctx, kinds: set[InboxKind] | None) -> list[InboxEntry]`，把五种来源合成一条按时间倒序的列表：

| kind | 来源 | 详情区 |
|---|---|---|
| `new` 新入库 | `triage` 未清除的 | 阅读详情 + 通过/稍后/删掉 |
| `review` 待审核 | `review.list_items(status=open)` | 按 review kind 渲染（规格 09 第 6.4 节） |
| `hit` 查新 | 最近一次查新运行里状态为"新"的候选 | 标题、摘要、"加入待下载"/"忽略" |
| `want` 待下载 | `acquire_wanted` 未完成的 | 规格 09 第 8 节的协助下载 |
| `error` 入库失败 | 入库台账里 `outcome = error` 的行（键 = 源文件 sha256；不依赖任务记录的保留期，重试成功后台账改写、自动消失） | 原因 + "重试"（按 sha256 在 inbox 找源文件；找不到时提示"源文件已不在收件夹"）/"移到回收区" |

`hit` 取最近一次查新运行里状态为 `new` 的候选；`want` 含 `wanted / downloading / failed`（第 1 段裁决）。

`InboxEntry` 带 `kind`、`key`（各来源自己的主键）、`title`、`subtitle`、`when`、可选 `tags`、`sub_kind`（如"疑似重复"）。计数接口 `inbox_counts(ctx)` 给侧栏与入口红点。

### 2.5 "有 PDF"的口径（10b 第 3 段裁决第 7 条留下的）

**定**：筛选"有 PDF" = 主文件是 PDF（`has_pdf=1`）。网页条目（主文件 html）不算有 PDF。`SearchQuery.has_pdf` 照此实现，文档写进 09 的对应条目。

### 2.6 测试

每个 apply 有往返测试（写后重读、索引行一致）；改名/合并/删除各有一个三篇小库的测试；`triage` 的插入时机（入库、网页入库、审核照常入库）与"旧库不插"；`list_inbox` 五种来源合并排序；研究笔记节在 `regenerate`、重新入库、`note_io` 往返中保持原样。

## 3. 设计语言与 Qt 实现

### 3.1 色板与字号（`interfaces/gui/theme.py`，唯一来源）

```
窗口底   #F0EEE6（18px 点阵，点色 #E2DDD1）   卡片 #FFFFFF   面板浅底 #FAF9F5 / #FCFBF8
线       #E7E3D9 / #EBE6DB                     字 #1F1E1B   次要字 #6B6A63   弱字 #8A877E
主色     #9CC3E6（上面的字 #14324F）           选中底 #E9F2FB   选中条 #9CC3E6   深蓝字 #2C5A86
点缀     #D97757（星、红点、徽标）             研究笔记 底 #FFFAF6 虚线 #E7B59C 字 #9A5B3F
危险     #A33A3A / 底 #F6DCDC                  成功 #2D6655 / 底 #DCEFE9
结论块与详情头  左上 #FBEEE6 → #F6EFE6 → 右下 #EEF4FB 的渐变
圆角     窗口内大卡 20，卡片 14，按钮/输入 9，标签胶囊 全圆
标签调色板（底 / 字 / 色点）11 组：设计稿 10c-directions.html 的 PAL 表原样照搬
```

标签颜色（第 1 段裁决）：state 的 `tag_colors` 存 `#RRGGBB`，**存的是调色板某组的"色点"色**；界面按色点反查整组（底/字/点）。未设置时用 `services.tag_manage.default_color_index(name, len(PAL))` 落到一组（sha1 取模，同名恒定）。反查不到（手改的任意色）时以该色为点，底取它与白 12% 混合、字取它与黑 45% 混合。全部写在 `theme.tag_style(name, stored)`，界面别处不自己算。

字体（用户 2026-12-11 看过字体比较页后定，取代原先的 Sora + Unbounded）：
- 拉丁为主的文字（英文标题、期刊名、数字、citekey）：**Inter**，打开等宽数字（tnum），列表里年份、计数上下对齐。打包静态字重 400/500/600（由 Google Fonts 的可变字体切出，opsz=14），放 `interfaces/gui/assets/fonts/`，附 OFL 许可证；启动时 `QFontDatabase.addApplicationFont`。
- **Unbounded SemiBold 只用于 "PaperNest" 字标**（侧栏品牌行、启动画面）。页面标题是中文，用雅黑粗体。
- **中文为主的文字**（按钮、标签、筛选、侧栏、研究笔记、正文段落、表单）：字体族列表中文字体在前——`["Microsoft YaHei UI", "PingFang SC", "Inter"]`。不打包中文字体。研究笔记换霞鹜文楷是可选项，暂不做。
- **不画上下标**：化学式一律平排（RuO2、Co2+），同一行混进上下标会把行距撑得不齐。入库时标题的 `<sub>/<sup>` 已去掉；界面显示笔记、标题前一律经 `text.flatten_scripts`（去标签、Unicode 上下标字符换成普通字符）。
- 字号：正文 14，列表标题 14，元数据 12，按钮 12，标签 11.5，详情标题 22，页面标题 22（Unbounded）。

### 3.2 自绘控件（`interfaces/gui/widgets/`）

能用样式表（QSS）的用 QSS，下列控件自绘（`paintEvent`）以保证圆角、渐变、居中一致：
- `TagChip`（含可删除的 × 与"+ 标签"虚线态）、`KindBadge`（收件类型色块）、`StarRating`（可点击、悬停预览、点同一星清零）、`FilterChip`、`IconNavButton`（侧栏顶部四入口，带红点）、`JobCard`（侧栏底部环形进度）、`NoteBlock`（研究笔记虚线框）、`KeyBlock`（结论渐变块）。
- 文献列表与收件列表用 `QListView`/`QTableView` + 自定义 `QStyledItemDelegate` 绘制行（几千篇也流畅；不要每行一个 QWidget）。

### 3.3 文字居中（硬性要求）

- 单行控件：`QFontMetricsF` 取该串的**墨迹**上下沿（`tightBoundingRect`），按墨迹居中绘制，而不是按 ascent/descent 居中。统一写在 `widgets/text.py::draw_centered_text(painter, rect, text, font)`，所有自绘控件都用它。
- 含汉字的串只按**汉字**的墨迹居中（拉丁字母的上下伸、全角标点不参与，否则"复制 citekey"里的汉字被 y 顶高）。
- QSS 控件（`QPushButton`、`QLineEdit` 等）：实测（第 1 段）Qt 里雅黑按字体度量居中，与墨迹居中相差 ≤ 1px，**不需要 padding 补正**（网页版"顶部垫 1px"的经验不适用于 Qt，加了反而偏 0.5px）。**QSS 里不写 `min-height`**：它管的是内容框，加上边框比控件高，把字顶下 2px；高度一律在代码里 `setFixedHeight`。
- **测试** `tests/gui/test_text_centering.py`：离屏渲染各控件（按钮、标签、筛选、收件色块、侧栏行、输入框），扫描像素得文字墨迹上下沿，断言上下空隙差 ≤ 1px。用到的系统字体不存在时 `skip`（CI 的 Windows 有雅黑）。

### 3.4 Markdown 显示

笔记正文用 `QTextBrowser`：`QTextDocument.setMarkdown`（Qt 自带 md4c，不加依赖），`setOpenLinks(False)`，在 `anchorClicked` 里只处理 `papernest://paper/<citekey>`（打开那篇）与 http/https（交给系统浏览器，先确认）。`[[citekey]]` 先转成这种链接。不渲染原始 HTML：转换前把 `<` 转义。

## 4. 程序骨架（第 1 段）

```
interfaces/gui/
  __init__.py        main()：建 QApplication → 启动画面 → 打开库 → 主窗口
  app.py             单实例（QLocalServer，名字含用户名哈希；第二次启动把已有窗口提到前面）
  splash.py          启动画面
  theme.py           第 3.1 节
  session.py         GuiSession：持有 ServiceContext、JobRunner、当前库；在工作线程调服务
  worker.py          run_in_thread(fn, on_done, on_error)：QThreadPool + 信号回主线程
  jobs_bridge.py     轮询 state 里的任务（QTimer 1s；有运行中任务时 300ms）→ 信号
  main_window.py     左侧栏 + QStackedWidget 四页 + 快捷键 Ctrl+1..4
  pages/library.py  pages/inbox.py  pages/writing.py  pages/settings.py
  dialogs/           确认（plan 预览）、任务列表与日志、标签候选、标签管理菜单、首次无库
  widgets/           第 3.2 节
  assets/            logo.svg、icons/*.png、papernest.ico、fonts/
```

- **线程规则**：主线程不做文件、索引、网络、COM。读库也放工作线程；界面先显示骨架占位。Word 操作在专用单线程（COM 套间），由 `services/word` 现有入口负责 CoInitialize。
- **错误**：`PaperNestError` → 中文提示条（页面顶部，可关闭）；其他异常 → 对话框"出错了"+ 复制详情按钮，同时写日志文件（库外：`%LOCALAPPDATA%\PaperNest\logs\gui.log`，滚动 5 个 × 1MB，不写密钥）。
- **记住的界面状态**：窗口大小位置、各分隔条宽度、列宽、详情是否固定、排序——存 `QSettings`（IniFormat，`%APPDATA%\PaperNest\gui.ini`），不写注册表。不在库里存界面状态。
- **库的打开**：沿用 `papernest.toml` 发现规则与"最近的库"；找不到库时进"首次无库"对话框（打开已有 / 新建，plan/apply）。
- **启动画面**（`10c-logo-splash.html`）：560×340 无边框，米白点阵 + 右上光晕，logo 72px、名称、版本、进度条与当前步骤（读配置 → 打开库 → 检查索引 → 准备界面），左下角"Developed by Eggy"。主窗口就绪即关闭；最短显示 600ms 防闪。
- **logo**：`assets/logo.svg` 为唯一源；`tools/make_icons.py`（开发者脚本，QtSvg 渲染）生成 16/24/32/48/64/128/256 的 PNG 与多尺寸 `papernest.ico`，产物进 git。窗口图标、任务栏、启动画面都用它。
- **依赖**：可选依赖组 `gui = ["PySide6-Essentials>=6.8"]`（不含 WebEngine）；`all` 包含它。`pyproject` 加脚本 `papernest-gui = "papernest.interfaces.gui:main"`；CLI `papernest gui` 调同一个 `main`。

## 5. 各页

尺寸以 1240×800 窗口为基准，最小窗口 1024×680；侧栏固定 200px。

### 5.1 侧栏（所有页共用）

署名：侧栏最底部左侧一行 **"Developed by Eggy"**（Sora 500 11px，次要字色 #6B6A63，前面一个 5px 陶土色圆点），所有页面都显示；启动画面左下角同样一行。关于对话框（"更多"或设置页底部）写版本与同一署名。

品牌行（logo 32 + 名称 + "库名 · N 篇"）→ 四个图标入口（图标在上、字在下；收件有未处理时右上红点；悬停提示含快捷键）→ 本页的分类区（文献：筛选框 + 标签列表；收件：类型与计数；写作：Word/引文献/综述 + 最近或主题；设置：八节）→ 底部任务卡（有任务时显示环形进度与"入库 2 / 5"，点开任务对话框；无任务时隐藏）。

### 5.2 文献页

- **标签列表**：色块 + 名 + 篇数；单击筛选（再点取消）；上方"筛选标签…"过滤名称。悬停出现"⋯"→ 菜单：改名…、颜色（7 色色板）、合并到另一个标签…、只看这个标签、删除标签…（改名/合并/删除走 plan 预览对话框）。"管理"链接打开设置 → 词表 → 标签。
- **列表头**：标题"文献" + 搜索框（标题、作者、研究笔记、粘贴 DOI 直接定位）；筛选胶囊一排：全部、★4 以上、有研究笔记、仅顶刊、有 PDF、年份▾（下拉选年份范围）。**没有排序按钮，也不写"点列头排序"之类的提示**：列头悬停时整个列头格子铺浅蓝底（#E9F2FB，字 #2C5A86；直角、填满两条分隔线之间，**不压分隔线**）表明可点，点哪个列头按哪列排，再点一次反向，当前排序列头加粗带箭头。计数行"标签：析氧 · 268 / 412 篇"。
- **列表（默认全宽）**：列 = 文献（标题一行，下面一行彩色标签 + "✎ 研究笔记摘要"）、期刊、年份、星级、入库。**没有 PDF 列**。标题列占满剩余宽度；其余四列窄（初始 92/38/64/48px），列头之间的分隔线（1px #E4DFD3，拖动中变 2px #9CC3E6）可拖动调宽，点列头排序。
- **详情**：单击一行 → 右侧滑出详情（动画 150ms），列表收窄为紧凑行（标题 + 标签与期刊年份 + 星级；研究笔记摘要单独一行；不显示 PDF），上方保留一行紧凑列头（标题、年份、星级、入库），同样点击排序。右上角"固定"与 ×。未固定时 × 或 Esc 收起、列表恢复全宽；固定后常驻，单击即切换文献。↑↓ 在详情打开时切换文献。列表与详情之间的分隔条可拖（`QSplitter`），宽度分"固定""弹出"两份记住。
- **详情内容**：标签行（可删 ×、"+ 标签"弹出候选：输入即过滤词表，显示色点与篇数，末项"新建标签'…'"；回车加入，退格删最后一个；快捷键 T）→ 标题 → 期刊 年份, 卷(期), 页 · 作者 · citekey → 星级 + 一行按钮（打开 PDF、打开 SI、复制 citekey、插入到 Word、更多▾；按钮 26px 高，一行放下）→ 结论块 → 研究笔记块（虚线框，"编辑"进入多行编辑，Ctrl+Enter 保存、Esc 放弃；空时显示"写点自己的想法…"占位）→ 事实四格（类型、方法、表征、体系）→ 其余小节（研究问题与核心结论、质疑与局限…，按笔记顺序）。
- "更多"菜单：在资源管理器中显示、复制引用（当前 Word 样式）、重新生成笔记…、相关文献、移到回收区…。

### 5.3 收件页（A 一个收件箱）

- 侧栏分类：全部、新入库、待审核、查新、待下载、入库失败（带计数）。
- 列表顶部"添加文献"条：拖入 PDF（Qt 拿得到本机路径，直接走 inbox 入库，不复制）、粘贴 DOI 或网址（网址走 10b 的网页入库）、"选择文件"。拖入或粘贴后先显示 plan 摘要（几篇、预计调用次数），确认后开任务。
- 列表行：标题、类型色块（+ 子类型如"疑似重复"）、标签、来源说明、相对时间。
- 详情区按 kind（第 2.4 节表）。**新入库**：就是文献页的详情（可改标签、打星、写研究笔记），底部操作条"通过 Enter / 稍后 S / 删掉"，通过后自动跳到下一条同类。**待审核**：按 review kind 渲染（疑似重复并排对比并标出差异与相似度、DOI 待核实、SI 配对、元数据缺失给填空表单），决定项从服务端判别联合取，提交后跳下一条。**查新**：候选摘要与"加入待下载 / 忽略 / 打开原文"。**待下载**：规格 09 第 8 节的协助下载流程。**入库失败**：原因、"重试"、"移到回收区"。
- 查新的运行（新查新、运行历史、导出 xlsx）放在侧栏"查新"分类上方的"⋯"菜单里，以对话框呈现。

### 5.4 写作页

- **Word**：头部 = 文档下拉（Word 里打开的文档；默认活动文档）、样式下拉、"更新编号与参考文献"。状态四格（引用处、文献篇数、当前样式、提醒）+ 提醒条（修订模式等，规格 10 第 9 节文案）。左：文档里的参考文献（编号、标题、期刊年份、出现次数；库里已没有的标红；单击在 Word 里定位到第一次引用）。右：插入引用（搜索 → 点选进"待插入"（≤20）→ "插入到光标处"，"与光标前的引用合并"开关）；"更多"：自动建议引用位置…（规格 10 第 6 节，对话框内完成估算、进度、勾选、插入）、生成纯文本副本…、升级旧文档…（检测到 citemap 才出现）、把参考文献表移到光标处。窗口获得焦点时与每 10 秒刷新状态（仅本页可见时）。Word 未运行时整页显示说明与"重新检测"。
- **引文献**：左栏贴正文 + 范围（标签、只看顶刊、每句最多 N 篇，字段来自 `CiteRequest`）+ "找文献"（先估算，超阈值确认）；右栏逐句结果卡（论点高亮；候选带 支持/部分支持/相反 色块与一句理由；可勾选）；头部"复制为 Markdown""插入所选到 Word"。侧栏"最近"列最近 5 次任务，点回看。
- **综述**：侧栏列主题（名 · 篇数）与"新建"。主区头部：主题名、来源（标签/关键词）、上次保存；按钮 导出 docx、让 LLM 重写这一节…、保存。左编辑（`QPlainTextEdit`，等宽，`[[citekey]]` 语法高亮，找不到的标红）右预览（第 3.4 节），停顿 500ms 校验；底部状态条"引用 N 篇，K 篇找不到：…"（点名字跳到原文位置）、"有未保存的修改"。保存先显示改动（diff 对话框）再确认。离开页面或关窗有未保存修改时询问。

### 5.5 设置页

侧栏八节：文献库、LLM 密钥、课题说明、词表、库配置、浏览器扩展、维护、用量。内容与规格 09 第 6.9 节一致，交互改为：
- 表单类（库配置）：改过的项高亮并在右侧显示"原为 …"，头部"放弃 / 保存更改 · N"，保存时走 plan 预览。
- 文本类（课题说明、词表 YAML）：左编辑右预览/表格，保存走 diff 预览；YAML 校验错误标到行。
- 密钥：只显示已设置/未设置；输入框保存后立即清空；从不显示、不记录密钥。
- 文献库切换：有任务在跑时提示，可强制；切换后重建主窗口的会话（不重启进程）。
- 新建库与"最近的库"用系统目录选择对话框（原生的好处，网页版做不到）。
- 维护里的导出完成后提供"打开所在文件夹"。

### 5.6 任务对话框

由侧栏任务卡打开：左列表（种类中文名、状态色块、进度、时间；运行中置顶），右详情（参数折叠、进度、日志自动滚动且上滚时暂停、结果、错误、取消/续跑）。

## 6. 安全与静态检查（`tests/unit/test_gui_static.py`）

- `PySide6` 只能在 `interfaces/gui/` 里 import（`test_layering.py` 增加规则）；`interfaces/gui` 不得 import `adapters`（与其他入口层一致，只调 services）。
- 禁止：`eval(`、`exec(`、`subprocess`、`os.system`、`QWebEngine`、`setOpenExternalLinks(True)`、`Qt.RichText` 用于不可信文本（笔记、网页标题一律 `PlainText` 或经第 3.4 节）。
- 打开文件只用 `QDesktopServices.openUrl(QUrl.fromLocalFile(path))`，且 `path` 必须来自 `Library` 的方法（库内文件）；外部网址先确认。
- 密钥不进 `QSettings`、日志、剪贴板。

## 7. 测试

- 用 `pytest-qt`（dev 依赖）。Windows 上用**原生平台**渲染（窗口设 `WA_DontShowOnScreen`，不上屏）：offscreen 平台在 Windows 上读不到系统字体（雅黑），量居中没有意义；其他系统用 `QT_QPA_PLATFORM=offscreen`（第 1 段裁决）。全部服务用真实的 `tests/fixtures` 小库或替身，不触网、不起 Word（`FakeWord`）。
- 每页至少：空库、有数据、错误三种状态能渲染；关键交互（打星即写、加/删标签、研究笔记保存与放弃、详情弹出/固定/收起与分隔条记忆、列宽记忆、收件"通过"跳下一条、审核提交、Word 插入调用参数、综述未保存提示、设置保存走预览）。
- 第 3.3 节居中测试；启动画面与单实例的冒烟测试。
- 网页前端（vitest）在退役前保持原样通过，不再加新测试。
- CI：`uv sync --all-extras` 已含 gui；Windows 作业跑 `tests/gui`，Linux 作业 `-m "not gui"` 跳过（`tests/gui/conftest.py` 给目录下全部用例打 `gui` 标记）。

## 8. 切分（执行档 Sonnet；★ 为用户在场）

| 段 | 内容 | 完成标准 |
|---|---|---|
| 0 | 第 2 节后端补口 + CLI + 测试；DATA_MODEL 第 3.1、8 节已由架构档写好，照做 | pytest/ruff/pyright 全过；CLI 能改星级、标签、研究笔记，能改名/合并标签 |
| 1 | 第 4 节骨架：依赖、入口、单实例、启动画面、logo 与图标生成、主题与字体、侧栏与四页空壳、任务桥与任务对话框、居中工具与测试、`test_gui_static` | `papernest gui` 打开示例库，四个入口可切换，任务卡能显示一个假任务 |
| 2 | 文献页：标签列表与管理菜单、筛选排序搜索、全宽列表与可调列宽、详情弹出/固定/分隔条（只读部分） | 千篇样例库滚动流畅；详情内容与设计稿一致 |
| 3 | 文献页编辑：打星、标签候选与新建、研究笔记编辑、按钮与"更多"菜单、插入到 Word | 编辑后文件与索引正确；居中测试全过 |
| 4 | 收件页 A：添加条（拖放/DOI/网址）、五种 kind 的详情与操作、查新对话框、协助下载 | 规格 09 第 6.4、6.7、8 节功能在新界面全部可用 |
| 5 | 写作页：Word、引文献、综述 | 规格 09 第 6.5、6.6 节与规格 10 第 11 节功能全部可用（`FakeWord` 测试） |
| 6 | 设置页 + 首次无库 + 库切换 + 日志文件 | 规格 09 第 6.9 节功能全部可用 |
| 7 ★ | 用户在场逐页验收（真实库只读打开先看，再在副本上试编辑）；通过后执行第 9 节退役步骤 | 用户签字；STATUS 记录 |

每段结束更新 STATUS；遇到设计稿没画到的状态（空、加载、错误），按同一色板与组件做最简单的版本，记 STATUS 供验收时看。

## 9. 网页前端退役（第 7 段验收通过后）

1. `papernest serve` 不再挂载 `web_dist`（REST API 与 OpenAPI 保留，供脚本与扩展相关接口使用）。
2. 删除 `web/`、`src/papernest/web_dist/`、CI 的 `web` 作业、`papernest debug openapi` 对 `web/openapi.json` 的比对测试改为只比对 `docs/openapi.json`（或删，由执行档在 STATUS 说明选择）。
3. ARCHITECTURE 第 7 节"Web"小节改为"已退役（阶段 10c）"。
4. 规格 09 顶部加一句"界面部分已被 10c 取代，后端补口与扩展部分仍有效"。

## 10. 功能对照（验收用）

| 旧页面（规格 09/10） | 新位置 |
|---|---|
| 总览 | 取消；收件计数与红点、侧栏任务卡替代 |
| 文献库 + 阅读窗格 | 文献页 |
| 入库与审核 | 收件页（添加条 + 新入库/待审核） |
| 查新与下载 | 收件页（查新/待下载 + 查新对话框） |
| 引文献、综述、Word | 写作页三块 |
| 设置 | 设置页 |
| 任务 | 侧栏任务卡 + 任务对话框 |

规格 09 第 9 节"体验清单"逐条在新界面复核，第 7 段验收时逐条打勾。

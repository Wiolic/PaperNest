# 阶段 8b 规格：浏览器扩展自动下载 ★

> 架构档，2026-12-07。前置：规格 08（尤其第 6.4、6.5、13.2 节）。本规格只增不改 08 的行为；冲突处以本规格为准。

## 0. 背景与目标

★ 验收证明：软件驱动的浏览器（Playwright）被 Cloudflare 判为自动程序；协助下载（08 第 13.2 节）可用，但每篇要用户点一次。8b 让**用户日常用的 Edge** 里的 PaperNest 扩展，在 `acquire assist` 打开的落地页上读出版商声明的 PDF 地址，用用户现有会话取回 PDF，交给软件本机接收端。用户只需在 Edge 里保持登录，必要时处理人机验证。

**完成标志**（PLAN 阶段 8b）：用户日常 Edge 里一次 `acquire assist` 自动下好 ≥ 3 篇订阅文献（含 Wiley、ACS）并入库，期间用户不点下载。

## 1. 用户已定与架构档裁定的取舍

| 问题 | 决定 |
|---|---|
| 浏览器 | 只支持 Edge（Chromium，Manifest V3）。Chrome 理论可用，不测、不承诺。 |
| 安装 | 开发者模式"加载解压缩的扩展"。不上架商店（阶段 11 再议）。 |
| 工作范围 | 只在**本次 assist 会话**里、由 `doi.org/<清单里的 DOI>` 跳转来的标签页上工作；会话之外扩展什么都不做。 |
| 取 PDF | `citation_pdf_url` → 出版商规则 `pdf_url_template`，至多两次请求，第一个通过即止。不点击页面元素。 |
| 节奏 | 沿用 08 第 6.5 节闸门，由**软件**判定、扩展遵守；扩展请求与机构路线合并计数。 |
| 人机验证、登录页 | 立即停手、通知用户；超时整批暂停。 |
| 不做 | 见第 8 节，逐条进测试。 |

## 2. 仓库布局与安装

```
extension/                      仓库根下，与 web/ 平级；纯 JavaScript（ES 模块），无构建步骤、无 npm 依赖
  manifest.json
  background.js                 service worker：会话、标签页跟踪、请求编排（薄）
  lib/analyze.js                纯函数：页面判定、取 PDF 地址、主机校验
  lib/protocol.js               纯函数：与接收端的消息构造与校验、DOI 归一化
  lib/limits.js                 纯函数：有界读取（字节上限）、魔数检查
  options.html  options.js      配对：填端口与令牌，显示连接状态
  icons/                        16/48/128 px，简单图形，不用出版商或学校标识
  test/*.test.js                node --test
  README.md                     安装与配对说明（中文）
```

- 每个 `.js` 文件首行 `// @ts-check`，公开函数写 JSDoc 类型；不引入 TypeScript 构建。
- 测试：`node --test extension/test`（Node ≥ 20，本机 Node 26）。CI 加一步（Windows 与 Linux 都跑）。
- **打包**：`pyproject.toml` 用 hatch `force-include` 把 `extension/` 收进 wheel 的 `papernest/extension/`（不含 `test/`）。`papernest acquire extension path` 打印该目录（开发环境下打印仓库的 `extension/`），用户在 Edge 的"扩展 → 开发人员模式 → 加载解压缩的扩展"里选它。
- 版本：`manifest.json` 的 `version` 与 Python 包版本同步由一条测试检查（`0.x.y` 去掉预发布后缀）。

安装步骤（写进 `extension/README.md` 与 CLI `acquire extension` 的帮助）：

1. `papernest acquire extension path`，记下目录。
2. Edge 打开 `edge://extensions`，打开"开发人员模式"，"加载解压缩的扩展"选该目录。
3. `papernest acquire extension pair`：生成并显示配对令牌（只显示这一次）与端口。
4. 扩展的"选项"页粘贴令牌、确认端口；页面显示"已配对（软件未在等待）"即可。

## 3. 接收端：`adapters/receiver.py`

### 3.1 形态

- 标准库 `http.server.ThreadingHTTPServer`，**只绑 `127.0.0.1`**，端口 `[acquire] extension_port`（默认 47615）。不引入新依赖。
- **只在 assist 任务运行期间监听**：`run_assist` 开始时启动、结束（完成、超时、取消、异常）时关闭。没有常驻端口。
- 端口被占用 → 不报错，`AssistResult.warnings` 加"扩展接收端未启动（端口被占用），本次只能手动点下载"，任务照常按 13.2 监视下载目录。
- 适配器不认识清单、闸门与库：服务层传入一个处理器对象（Protocol，放 `adapters/base.py`）：

```python
class ExtensionHandler(Protocol):
    def session(self) -> SessionInfo: ...
    def claim(self, doi: str, host: str) -> ClaimDecision: ...           # 可阻塞至多 claim_wait_s
    def report(self, doi: str, report: ExtReport) -> None: ...
    def deliver(self, doi: str, meta: ExtDelivery, data: bytes) -> DeliverOutcome: ...

class PdfReceiver(Protocol):
    def start(self, handler: ExtensionHandler, *, token: str, port: int,
              max_bytes: int) -> bool: ...    # False = 端口被占用
    def stop(self) -> None: ...
```

数据类 `SessionInfo`、`ClaimDecision`、`ExtReport`、`ExtDelivery`、`DeliverOutcome` 同放 `adapters/base.py`，字段见 3.3。测试替身 `tests/helpers/fake_receiver.py` 直接调用处理器，不开端口。

### 3.2 每个请求的检查（按序，任一不过即拒绝，响应体只有 `{"error": "<code>"}`，不回显请求内容）

| 序 | 检查 | 拒绝 |
|---|---|---|
| 1 | `Host` 头恰为 `127.0.0.1:<port>`（防 DNS 重绑定） | 421 `bad_host` |
| 2 | 带 `Origin` 头时必须以 `chrome-extension://` 开头（网页发来的 `http(s)://` Origin 一律拒绝）；**无 Origin 放行到第 3 行**——★ 验收实测 Edge 扩展 service worker 的 GET 不带 Origin；网页要带 `Authorization` 必经 CORS 预检，预检必带 Origin，所以网页仍进不来（2026-12-08 改） | 403 `bad_origin` |
| 3 | `Authorization: Bearer <令牌>`，用 `hmac.compare_digest` 比较 | 401 `unauthorized` |
| 4 | 路径与方法在第 3.3 节表内 | 404 / 405 |
| 5 | 请求体：JSON 端点 ≤ 64 KiB；`/v1/pdf` 先看 `Content-Length` ≤ `max_bytes`（缺失 411），再按块读且累计不超过它 | 413 `too_large` |
| 6 | `/v1/pdf` 的体以 `%PDF-` 开头 | 415 `not_pdf` |
| 7 | 请求里的 DOI 归一化后在本次会话清单内；`/v1/claim` 要求该篇处于 `pending`，`/v1/pdf` 要求 `claimed`，`/v1/report` 接受 `pending` 或 `claimed`（见 4.2 report） | 409 `not_in_session` |

- 不设 CORS 响应头（扩展有 `http://127.0.0.1/*` 主机权限，无需 CORS；网页拿不到响应）。
- 不写访问日志到文件；`log_message` 改为只记"方法 路径 状态码"到 `logging`（不含头、不含体）。
- 令牌：`secrets.token_urlsafe(32)`，存系统凭据库键 `extension_token`（`adapters/secrets`）。从不写库目录、日志、任务记录、`acquire_log`。

### 3.3 协议（版本 `v1`，JSON 字段固定；扩展与接收端两边各有一份协议测试，见第 9 节）

| 方法 路径 | 请求 | 响应 |
|---|---|---|
| `GET /v1/session` | — | `{"session": "<id>", "items": [{"doi", "state"}], "rules": [<规则子集>], "max_bytes", "challenge_wait_s", "paused": null \| {"reason","hint"}}`；`state` ∈ `pending`·`claimed`·`caught`·`done` |
| `POST /v1/claim` | `{"doi", "host"}`（`host` = 落地页主机） | `{"go": true}` \| `{"go": false, "retry_after_s"}` \| `{"go": false, "stop": "<reason>"}`；服务端最多阻塞 `claim_wait_s`（60 s）再回 `retry_after_s` |
| `POST /v1/report` | `{"doi", "outcome", "method"?, "host", "http_status"?, "detail"?}` | `{"ok": true}` |
| `POST /v1/pdf` | 体为 PDF 字节；头 `X-PaperNest-Doi`、`X-PaperNest-Method`（`meta`·`template`）、`X-PaperNest-Host`（PDF 地址主机） | `{"result": "caught" \| "mismatch" \| "duplicate"}` |

- `rules` 是 `publisher_rules.yaml` 的子集（`name`、`hosts`、`pdf_url_template`、`prefer_template`、`denied_markers`、`login_markers`），由接收端下发——**规则只有一份**，扩展里不存副本。
- `report.outcome` 取 `acquire_log.outcome` 的现有取值：`challenge`、`login_required`、`no_access`、`no_pdf_link`、`not_pdf`、`too_large`、`timeout`、`network`，另加 `handoff`（见 5.4）。
- `detail` 至多 200 字符，扩展只填固定短语（如"人机验证未在时限内完成"），不填页面内容与 URL。

## 4. 服务层：`services/acquire_assist.py` 扩展

### 4.1 参数与结果

- `AssistParams` 加 `extension: bool = True`。为真且凭据库里有 `extension_token` 时启动接收端；没有令牌 → warning "扩展未配对，运行 `acquire extension pair`"，照常手动接住。
- `AssistPlan` 加 `extension: Literal["ready", "unpaired", "disabled"]`。
- `AssistItemResult.status` 不变（`caught`/`left`），加 `via: Literal["watch", "extension"] | None`。
- `AssistResult` 加 `extension_used: bool`、`paused: AcquirePaused | None`（复用 08 的模型）。

### 4.2 处理器实现（服务层内部类，实现 `ExtensionHandler`）

- **session**：本次选中的篇目与其状态；`rules` 取自 `browser.load_rules()`（纯函数，已在 `adapters/browser.py`）；`paused` 为批暂停状态。
- **claim**：按 08 第 6.5 节闸门判定，计数口径改为 route ∈ {`institutional`, `extension`}（`State.acquire_count` 接受多个 route）：
  - 最小间隔 + 抖动未到：服务端用注入的 `sleep` 等，至多 `claim_wait_s`，到点回 `go`，否则回 `retry_after_s`。
  - 日限额、批上限（本次会话的扩展请求数 < `batch_limit`）用尽 → `stop: "quota"`；该篇留 `wanted`。
  - 主机每小时上限 → `retry_after_s`（至少 60）。
  - 已暂停 → `stop: <暂停原因>`。
  - 同一篇只能 claim 一次（`pending` → `claimed`）；一次 claim 覆盖该篇至多 2 次 PDF 请求（meta、template）。
  - claim 通过即写一条 `acquire_log`（route `extension`，outcome 暂记 `network`，`deliver`/`report` 到达时就地更新为最终 outcome）——这样请求发出后扩展崩溃也计入限额。实现可改为"先插入后更新"，必须保证**每次 claim 恰好一行**。
- **report**：更新该行 outcome。**claim 之前的 report**（扩展在落地页判出 `challenge`/`login_required`/`no_access`/`no_pdf_link` 时尚未 claim，该篇仍是 `pending`）：不写 `acquire_log`、不计额度（扩展没有发出 PDF 请求），其余处理同下（暂停、`attempts`、`failure_reason`、连续失败计数）。（8b 第 2 段发现与 3.2 第 7 行矛盾，架构档 2026-12-07 裁定。）`challenge`、`login_required` → 整批暂停（`paused`），之后所有 claim 回 `stop`；连续 3 篇非 ok → 暂停 `consecutive_failures`。该篇回 `pending`（仍可被用户手动下载经监视目录接住），`attempts` +1、`failure_reason` 写 outcome。`handoff` 不算失败。
- **deliver**：按 08 第 6.4 节校验**这一篇**（不是全清单匹配）：通过 → 与 13.2"接住"同路径（`add_to_inbox` 子目录、`downloaded`、`sha256`），行 outcome `ok`、`bytes`、`method`；`mismatch` → 行 outcome `mismatch`，字节丢弃不落盘，计一次失败；同内容已在 inbox → `duplicate`，按已接住处理。
- 监视目录照常运行：用户手动下载的、`handoff` 交给浏览器下载的，都由 13.2 的匹配接住。`handoff` 过的篇目在 `PaperNest/` 子文件夹里接住时算扩展取到（`via="extension"`），就地更新 claim 那一行为 `ok`（带 `bytes`、`method`），不再另记 route `assist`/method `user`，并清零连续失败计数；在下载目录本身接住的仍按用户手动（`via="watch"`），扩展那行保持 `handoff`（★ 验收改，2026-12-08）。

### 4.3 结束

- 与 13.2 相同（全部接住、超时、取消）。结束时 `receiver.stop()`；仍是 `claimed` 未交付的篇目放回原状态，`acquire_log` 那行保留（请求可能已经发出）。
- `AssistResult.paused` 有值时，CLI 打印 hint："出版商要求人机验证/登录，请在 Edge 里处理后重新运行 `acquire assist`"。

## 5. 扩展行为

### 5.1 manifest

```json
{
  "manifest_version": 3,
  "name": "PaperNest 下载助手",
  "permissions": ["storage", "scripting", "webNavigation", "notifications", "downloads", "alarms"],
  "host_permissions": ["http://127.0.0.1/*", "https://doi.org/*",
                       "https://*.pubs.acs.org/*", "https://*.onlinelibrary.wiley.com/*",
                       "https://*.sciencedirect.com/*", "https://*.nature.com/*",
                       "https://*.link.springer.com/*", "https://*.pubs.rsc.org/*",
                       "https://*.science.org/*", "https://*.cell.com/*"],
  "optional_host_permissions": ["https://*/*"],
  "background": {"service_worker": "background.js", "type": "module"},
  "action": {"default_title": "PaperNest 下载助手"},
  "options_page": "options.html"
}
```

- 权限集合是**白名单**，测试逐项比对；新增任何权限要改规格。尤其不申请 `cookies`、`webRequest`、`webRequestBlocking`、`declarativeNetRequest*`、`debugger`、`proxy`、`tabs`、`history`、`management`。
- 必需主机权限 = 出版商规则覆盖的主机**及其子域**，写成 `https://*.<规则主机>/*`，与规则的"本身或子域"匹配口径一致（★ 验收：Wiley 落地页在 `advanced.onlinelibrary.wiley.com`，原写法不覆盖；随 `publisher_rules.yaml` 改动同步，测试比对）。
- `action` 只为角标（`chrome.action.setBadgeText`）而声明，不带弹出页；缺了它角标调用抛错，★ 验收中 ACS 那篇因此卡在人机验证判定后。角标失败不得打断编排。其他出版商：选项页"也在其他出版商网站工作"按钮调用 `permissions.request`，用户逐站或一次性授权。

### 5.2 跟踪标签页（只在 assist 打开的页面上工作）

1. `webNavigation.onBeforeNavigate`（过滤 `hostEquals: "doi.org"`，主框架）：取路径里的 DOI，归一化（URL 解码、小写、去尾标点，与 Python `normalize_doi` 同口径，共享测试样例）。
2. `GET /v1/session`；连不上、401、或 DOI 不在 `items` 里、或该篇不是 `pending` → **什么都不做**，也不记下这个标签页。
3. 记下 `tabId → {doi, session}`（`storage.session`，service worker 被回收后可恢复）。同一 DOI 只跟踪最先出现的那个标签页。
4. 跟踪的标签页主框架导航完成（`webNavigation.onCompleted`）且主机不是 `doi.org`：若主机不在已授权主机内 → 报 `no_pdf_link`（detail "该网站未授权"）并停止跟踪；否则进 5.3。用户关闭标签页或导航到与该篇无关的站点 → 停止跟踪。

### 5.3 判定页面与取 PDF

1. `scripting.executeScript` 在该标签页主框架取 `document.documentElement.outerHTML` 的前 2 MB 与 `location.href`，返回给 service worker。**只读 HTML 文本**，不读表单、输入框、存储、cookie。
2. 纯函数 `analyzePage(html, url, rules) -> {kind, pdfUrls}`，`kind` ∈ `challenge`·`login`·`denied`·`ok`，口径与 Python `detect_challenge`、`classify_denied`、`extract_pdf_meta` 一致（第 9 节共享样例保证）：
   - `challenge`：进 5.5。
   - `login`/`denied`（拒绝标记命中且页面无 PDF 入口）：`report(login_required | no_access)`，停止跟踪。
   - `ok`：`pdfUrls` = [`citation_pdf_url`（相对地址按页面地址解析）, 规则 `pdf_url_template` 填入 DOI]，去重；规则 `prefer_template: true` 时模板排在前面（Wiley 的 `citation_pdf_url` 是 `/doi/pdf/` 网页版阅读器，交给浏览器下载会落成 `.htm`；真 PDF 在 `/doi/pdfdirect/`）；都没有 → `report(no_pdf_link)`。
3. **主机校验**（纯函数 `pdfUrlAllowed(pdfUrl, landingUrl, rule)`）：PDF 地址必须 `https`，且主机与落地页同一可注册域，或在该规则 `hosts` 内；否则丢弃该地址。
4. `claim(doi, 落地页主机)`；`stop` → 停止跟踪（`quota` 时通知"今日额度已用完"）；`retry_after_s` → 用 `chrome.alarms` 到点再 claim（MV3 闹钟最小约 30 秒，实际间隔可能比 6.5 更长，可以接受；`alarms` 已列入 5.1 权限白名单，2026-12-07 裁定）。`challenge_wait_s` 计时同样用 `chrome.alarms`，service worker 被回收后由 `storage.session` 恢复状态。
5. 依次请求 `pdfUrls`（至多 2 个）：service worker 里 `fetch(url, {credentials: "include", redirect: "follow"})`，带落地页为 `referrer`。逐块读取，超过 `max_bytes` 立即中止（`too_large`）；读完检查 `%PDF-` 魔数（不是 → 记 `not_pdf`，试下一个）。第一个通过的 → `POST /v1/pdf`。两个都不过 → `report(最后一个 outcome)`。
6. 取 PDF 期间若该标签页出现人机验证（下次 `onCompleted` 判为 `challenge`）→ 进 5.5。

### 5.4 取法备选：交给浏览器下载（`fetch_mode = "download"`）

后台 `fetch` 能否带上出版商的会话 cookie，取决于 Edge 对扩展请求的第三方 cookie 处理。**★ 验收实测（2026-12-08）：后台 `fetch` 对 Wiley、ACS 均 403（用户已登录），默认取法定为 `download`**；`fetch` 保留为选项。`download` 模式：第 5 步改为 `chrome.downloads.download({url, filename: "PaperNest/<DOI 净化>.pdf", conflictAction: "uniquify"})`，等同用户点下载链接；然后 `report(handoff, method)`。文件落在下载目录的 `PaperNest/` 子文件夹，由监视目录接住（13.2 监视范围加这一个子文件夹，仍不递归其他子目录）。两种模式都实现、都测。**阶段 9 第 0 段修订**：`download` 模式交出后用 `downloads.onChanged` 等结果，下完且是 PDF 才报 `handoff`，被中断或不是 PDF 报 `not_pdf`（可试第二个候选），超时报 `timeout`；细则见 `specs/09-frontend.md` 第 0 节。

### 5.5 人机验证与登录页：即停

- 任何跟踪中的标签页判为 `challenge`：**全局暂停自动取 PDF**（其他标签页也不再 claim、不再请求），扩展图标角标显示"!"，`notifications.create` 通知"<出版商> 要求人机验证，请在该页面完成"。扩展**不操作页面上任何元素**。
- 之后该标签页再次 `onCompleted` 且判为非 `challenge`（用户完成了）→ 解除全局暂停，继续 5.3。
- `challenge_wait_s` 内未完成 → `report(challenge)`；接收端整批暂停，扩展收到 `paused` 后停止一切自动动作，通知"已暂停，处理后请重新运行 acquire assist"。
- 落地页被重定向到登录页（规则 `login_markers` 命中，或主机是学校统一认证）→ `report(login_required)`，同样整批暂停。扩展**不在登录页上做任何事**。
- **阶段 10d 修订**（`specs/08c-autologin.md`）：用户配置了自动登录时，判为要登录或无权访问的落地页改走机构登录流程——标签页导到接收端拼好的出版商机构登录地址，只在用户配置的学校认证主机上填账号密码并提交（表单 `requestSubmit` 或点设置里指定的那一个登录按钮）；验证码与二次验证照旧停手、交给用户，完成后自动续。未配置自动登录时本节照旧。

### 5.6 选项页

- 字段：端口（默认 47615）、令牌（密码框，存 `storage.local`）、取法（`download` 默认 / `fetch`）、"测试连接"按钮（`GET /v1/session`：200 → "已配对，软件正在等待 N 篇"；连不上 → "已配对（软件未在等待）"或"连不上"；401 → "令牌不对"）。
- "清除配对"按钮删掉令牌。没有导出、同步、遥测。

## 6. 配置与数据（已同步 DATA_MODEL、ARCHITECTURE）

- `[acquire]` 新键（带默认值，不升 `format_version`）：`extension_port = 47615`、`claim_wait_seconds = 60`。
- 凭据库新键 `extension_token`。
- `acquire_log.route` 取值加 `extension`；`outcome` 取值加 `handoff`；`method` 在 `extension` 行取 `meta`·`template`。纯增量，state `schema_version` 不变（枚举型文本列新增取值，按 DATA_MODEL 第 10 节无需迁移；若实现有校验枚举的代码则同步）。
- 机构日限额、每主机每小时的计数口径：route ∈ {`institutional`, `extension`}。`assist`（用户手动接住）仍不计。
- 出版商规则（08 第 7.5 节）新字段 `prefer_template: bool = false`：扩展先试模板、后试 `citation_pdf_url`。Wiley 为 true（★ 验收，2026-12-08）。规则随包发布，用户不改。

## 7. 三入口

| 服务 | CLI | REST | MCP |
|---|---|---|---|
| 配对 | `acquire extension pair [--reset] [--apply]`（已配对时不加 `--reset` 只显示"已配对"；`--reset` 预览后 `--apply` 换新令牌并显示一次） | 无 | 无 |
| 状态 | `acquire extension status`：是否已配对、端口、扩展目录；`acquire status` 加一行"扩展：已配对/未配对" | `GET /acquire/status` 加 `extension_paired: bool`、`extension_port` | `acquire_status` 同字段 |
| 目录 | `acquire extension path` | 无 | 无 |
| assist | `acquire assist … [--no-extension]` | `POST /acquire/assist(/plan)` 的 `extension` 参数 | 无（同 13.2） |

- 令牌**只**由 CLI 在用户终端里显示；REST、MCP、`--json` 输出都不含令牌（`pair --json` 输出 `{"paired": true, "port": …}`，令牌另打到 stderr 一行）。阶段 9 界面的配对方式已定（`specs/09-frontend.md` 第 7 节）：设置页生成令牌并在对话框显示一次，`POST /acquire/extension/pair/apply` 是唯一含令牌的 REST 响应；MCP 仍无配对。

## 8. 不做的事（写进 `extension/README.md`、`adapters/receiver.py` 文档字符串，并各有测试）

| 不做 | 测试 |
|---|---|
| 不伪装：不改 User-Agent、请求头指纹、`navigator.webdriver` | 扩展源码静态扫描：不出现 `userAgent`、`webdriver`、`declarativeNetRequest`、`setExtraHTTPHeaders`、`Object.defineProperty(navigator` |
| 不过验证码：不点、不填、不识别验证码控件 | 静态扫描：不出现 `.click(`、`dispatchEvent`、`captcha` 求解相关字样（`solve`、`2captcha`、`anti-captcha`）；`analyzePage` 判 `challenge` 后不返回 `pdfUrls`（单测） |
| 不碰密码与表单 | 静态扫描：不出现 `password`（选项页令牌输入框除外，扫描时排除 `options.*`）、`input[`、`.value =`、`form`、`.submit(`；`executeScript` 注入的函数只返回 `outerHTML` 与 `location.href`（单测比对注入函数源码） |
| 不读 cookie 与浏览数据 | manifest 权限白名单（不含 `cookies`、`history`、`tabs` 等） |
| 不自己打开或跳转页面、不批量爬目录 | 静态扫描：不出现 `tabs.create`、`windows.create`、`tabs.update`、`location.href =`、`location.assign`；每篇至多 2 次 PDF 请求（单测：编排函数对一篇只产生 ≤ 2 个 fetch） |
| 不在会话外工作 | 单测：无会话 / DOI 不在清单 / 非 `pending` 时编排函数不产生任何动作 |
| 不绕过节奏与限额 | 单测：未拿到 `go` 不 fetch；`stop` 后不再 claim；集成测试：注入时钟下两次 `go` 间隔 ≥ `min_interval_seconds` |
| 接收端不对外 | Python 测试：绑定地址恒为 `127.0.0.1`；`Origin: https://evil.example` 403；无令牌 401；错 Host 421 |

**阶段 10d 修订**：上表"不碰密码与表单""不自己打开或跳转页面"两行，在机构登录流程里按 `specs/08c-autologin.md` 第 5.6 节放宽（只在学校认证主机上填写、只导到接收端下发并校验过的地址）；"不过验证码"一行不变。

若某出版商只能靠上述手段才能取到 PDF，就不支持它，回到用户手动点下载（13.2 照常接住）。

## 9. 测试

### 9.1 扩展（`node --test`，不开浏览器、不触网）

- `analyze.test.js`：用 `tests/fixtures/browser/*.html`（已有 12 个虚构页面，Haiku 按需补：Wiley 风格带 `citation_pdf_url` 的落地页、登录跳转页、无权访问页）。期望值写在 `tests/fixtures/browser/expected.json`：`{文件名: {challenge, denied, login, pdf_meta}}`。**Python 侧加一条测试读同一份 `expected.json` 校验 `detect_challenge`/`classify_denied`/`extract_pdf_meta`**，两边口径不一致即失败。
- `protocol.test.js`：DOI 归一化（与 `tests/fixtures/doi_cases.json` 共享，Python 侧同读）；请求构造字段固定；响应校验拒绝缺字段。
- `limits.test.js`：有界读取在恰好上限、超 1 字节、分块边界上的行为；魔数检查。
- `orchestrate.test.js`：把 `chrome.*` 与 `fetch` 作为参数注入的编排函数（`background.js` 只做装配）：会话外不动作、claim 前不 fetch、两个地址依次试、`challenge` 全局暂停与解除、`paused` 后停止、`fetch_mode=download` 走 `downloads.download` 并 `report(handoff)`。
- `static.test.js`：第 8 节静态扫描；manifest 权限白名单；必需主机权限与 `publisher_rules.yaml` 的主机一致（读 YAML 用极简解析，只取 `hosts:` 行）；manifest 版本与 `pyproject.toml` 一致。

### 9.2 接收端与服务（pytest）

- `tests/integration/test_receiver.py`：真起 `ThreadingHTTPServer`（端口 0 由系统分配，测试里传入），用 `httpx` 发请求，**只连 127.0.0.1**：第 3.2 节每一行一例；`/v1/pdf` 用 `minipdf` 生成的 PDF；分块超上限中途断开；`stop()` 后端口关闭；端口被占用时 `start` 返回 False。
- `tests/unit/test_acquire_assist_extension.py`（用 `fake_receiver`，不开端口）：claim 闸门（注入时钟与随机源，间隔 + 抖动、日限额含 institutional 行、主机每小时、批上限、`retry_after_s`）；每次 claim 恰好一行 `acquire_log`；`report(challenge)`/`login_required` 整批暂停且之后 claim 全回 `stop`；连续 3 次失败暂停；`deliver` 通过 → inbox 子目录与 `downloaded`；`mismatch` 不落盘；`duplicate`；监视目录与扩展同时接住同一篇只算一次；`handoff` 后由监视目录接住；未配对 / 端口占用退化为纯 13.2；结束时 `claimed` 未交付放回；`acquire_log.detail` 不含令牌与查询串。
- 对照与 REST：`acquire status` 新字段、`acquire assist --no-extension`；`test_interface_parity.py` 补行；`pair --json` 不含令牌。
- 层级：`adapters/receiver.py` 只 import `base` 与标准库（现有层级测试覆盖）。

覆盖率：services ≥ 85% 不降；`adapters/receiver.py` ≥ 90%。

## 10. ★ 验收（用户在场，用户日常 Edge，真实网络）

前置：第 11 节第 1–2 段完成，`uv run pytest`、`node --test extension/test`、ruff、pyright 全过；`state.db` 备份到库外。

1. 安装：按第 2 节加载扩展、`acquire extension pair`（阶段 9 起也可在界面"设置 → 浏览器扩展 → 重新配对"）、选项页"测试连接"显示"已配对（软件未在等待）"。
2. 清单里准备 ≥ 3 篇订阅文献，至少 1 篇 Wiley、1 篇 ACS（用户在 Edge 里已能正常打开其 PDF）。
3. `acquire assist <ids> --apply`（默认 `fetch` 取法）：**用户不点下载**。通过判据：全部接住（`via=extension`）→ 自动入库 → `acquire list` 为 `ingested`；`acquire_log` 每篇恰好一行 route=extension、outcome=ok、method 为 meta 或 template；相邻两行时间差 ≥ 20 秒。
4. 若第 3 步因后台 `fetch` 拿不到会话（`not_pdf`/403）失败：选项页切到 `download` 取法重跑，按同一判据验收，并把默认取法改为 `download`（改规格 5.4 与扩展默认值，记 STATUS）。
5. 人机验证与登录（能复现才做，不刻意触发）：用户在 Edge 退出某出版商登录后对 1 篇运行，应报 `login_required`、整批暂停、有通知、扩展不在登录页做任何事。
6. 会话外：assist 未运行时用户在 Edge 打开一篇清单内 DOI 的落地页，扩展不发起任何请求（Edge 开发者工具的 service worker 网络面板里无 PDF 请求）。
7. 合规核对：`acquire_log` 与 job_log 无查询串、无令牌；扩展的权限页只列第 5.1 节的权限；库目录里搜令牌字符串无结果（用户在自己终端里搜）。
8. 验收用到的出版商规则（Wiley、ACS）标 `calibrated: true`（只校准 `pdf_url_template` 与 denied/login 标记）。

LLM 用量：3 篇入库约 3–6 次调用。STATUS 只记结论与数字。

## 11. 切分（执行档 Sonnet）

第 3.3 节协议是两边的契约，因此第 1、2 段可并行（各自用替身对协议编程），第 3 段合流。

0. **阶段 8 遗留**（小，可与第 1 段同会话）：分类器对连写合金（`RuIrOx`）的放宽（见 STATUS 阶段 8 裁决 3）；`acquire login` Ctrl-C 的 "Future exception was never retrieved"；CLI 在 stdout 非 UTF-8（GBK 管道）时输出中文与 `‑` 等字符崩溃（`UnicodeEncodeError`），入口统一 `sys.stdout.reconfigure(errors="replace")` 或等效；`acquire login/logout` 帮助文字标"实验性"。
1. **软件侧**：`[acquire]` 新键、凭据 `extension_token`、`adapters/base.py` 新 Protocol 与数据类、`adapters/receiver.py`、`acquire_assist` 处理器与闸门计数口径（`State.acquire_count` 收多个 route）、监视目录加 `PaperNest/` 子文件夹（5.4）、`acquire_log` 新取值、CLI `acquire extension pair|status|path`、`--no-extension`、REST/MCP 状态字段、`fake_receiver`、第 9.2 节测试、`tests/fixtures/browser/expected.json` 与 Python 侧共享样例测试、`doi_cases.json`。（Sonnet；补样例 HTML 派 Haiku）
2. **扩展侧**：`extension/` 全部、第 9.1 节测试、CI 加 `node --test`、hatch `force-include`。依赖第 1 段的 `expected.json` 与 `doi_cases.json`——若并行，第 2 段先建这两个文件、第 1 段合并时以第 2 段为准。（Sonnet）
3. **★ 验收**：第 10 节。（Opus 主持，用户在场）

每段按 `CLAUDE.md` 收尾；规格没写清的按最保守做法继续，记进 STATUS"待架构档决定"。

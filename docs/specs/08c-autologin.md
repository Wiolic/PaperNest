# 阶段 10d 规格：扩展自动登录机构入口 ★

> 架构档，2026-12-14。前置：规格 08（第 6.5、13.2 节）、08b（全文）、09 第 0 节（`download` 取法确认结果）、10c 第 6 段设置页。本规格**修订** 08b 第 5.5 节"登录页不做任何事"与第 8 节"不碰密码与表单""不自己跳转页面"三条，其余照旧；冲突处以本规格为准。
> 阶段编号 10d，文件名沿用 PLAN 建议的 `08c-autologin.md`（它是 08b 的续篇）。

## 0. 背景与目标

用户平时不在校园网，每次关掉 Edge 后出版商的机构登录就失效（会话 cookie）。8b 的扩展遇到"要登录 / 无权访问"只能整批暂停，用户得在每家出版商页面点"Institutional Login → 找学校 → 输学校账号密码"，再重跑 `acquire assist`。10e 验收再次确认：协助下载仍要手动点一次机构登录。

10d 让扩展在 assist 会话里**代用户走一遍机构登录**：落地页判为要登录或无权访问时，把该标签页导到出版商的机构登录入口（直达学校、不经"找学校"页），在学校统一认证页填入用户事先存在系统凭据库里的账号密码并提交，回到落地页后照 8b 续下。

**完成标志**（PLAN 阶段 10d）：用户关掉并重开 Edge 后，一次 assist 自动登录并下好 ≥ 3 篇订阅文献（含 Wiley、ACS）入库，期间用户不登录、不点下载。

## 1. 用户已定与架构档裁定的取舍

| 问题 | 决定 |
|---|---|
| 是否代填密码 | 用户定（2026-12-13，PLAN"机构下载的边界"修订）：可以。账号密码由用户本人在软件里输入，存系统凭据库，只写不读。 |
| 在哪里填 | 只在用户配置的**学校认证主机**（https，精确主机名）上、只在本次 assist 跟踪的标签页里填。其他任何站点一律不填。 |
| 怎么到登录页 | 用出版商的"直达机构登录"地址（WAYFless URL：出版商 SSO 入口 + 学校 IdP 的 entityID + 回跳地址），由**接收端**按出版商规则拼好下发，扩展只负责把跟踪的标签页导过去。不点页面上的"机构登录"按钮。 |
| 怎么提交 | 设置 `submit_mode` 三选一：`auto`（默认，换学校不用配）先看表单里有没有提交按钮，有就 `requestSubmit()`，没有就在同时包住账号框与密码框的最小容器里找**唯一**一个可见、可用、文字为"登录"一类的按钮点一次（规则见第 5.4 节）；`form` = 只用 `requestSubmit()`；`click` = 只点 `submit_selector` 指定的唯一按钮。都会触发页面自己的提交处理（例如先加密密码）。缘由：第 0 段摸底（第 11 节）发现用户学校的认证页是单页应用，登录按钮 `type="button"` 且在 `<form>` 外，`requestSubmit()` 无效；用户要求方法尽量通用（架构档 2026-12-14 裁定）。 |
| 验证码、二次验证 | 用户的学校认证页只需账号密码。页面上出现验证码、短信、扫码等第二道验证 → 不填或不再继续，通知用户在该页完成；用户完成后自动续下（不必重跑 assist）。不识别、不绕过任何人机验证。 |
| 失败 | 账号密码被拒 → 本次会话**不再**自动提交（防止学校账号被锁），整批暂停 `login_failed`，通知并在设置页留"上次自动登录失败"提醒。 |
| 节奏与限额 | 不变（08 第 6.5 节、08b 第 4.2 节）。登录不计入机构下载额度，但每次 assist 会话每个认证主机至多 2 次自动提交。 |
| 范围 | 首批只做规则里有 `sso_platform` 的出版商：ACS、Wiley、Springer Nature（nature.com）、AAAS（Science）（第 0 段已在用户浏览器里验证直达，第 11 节）；其余照 8b 报 `login_required`。Nature 与 Science 为用户在第 0 段追加。 |
| LLM | 登录与下载全程不调用 LLM。 |

## 2. 用户级设置与凭据

自动登录属于"这个用户和他的学校"，不属于某个库（库可能给别人用），所以**放用户级配置**，不进 `papernest.toml`，库格式与 state `schema_version` 都不变。

### 2.1 用户级配置 `[autologin]`（`UserConfig.autologin: AutologinCfg`）

```toml
[autologin]
enabled = false                  # 总开关；未配置完整时界面不让打开
auth_host = ""                   # 学校统一认证页主机，精确匹配，如 "authserver.example.edu.cn"（只 https）
idp_entity_id = ""               # 学校 IdP 的 entityID，如 "https://idp.example.edu.cn/idp/shibboleth"
username_selector = ""           # 空 = 自动找（见第 5.4 节）；第 0 段摸底后可写死
password_selector = ""
submit_mode = "auto"             # "auto" | "form" | "click"，见第 5.4 节
submit_selector = ""             # form 模式：requestSubmit 的 submitter（空 = 不传）；click 模式：必填；auto 模式：填了就当 click 用
submit_texts = ["登录", "登 录", "log in", "login", "sign in", "登入"]   # auto 模式认按钮的文字（去空白、小写后整串相等）
error_markers = []               # 认证页"账号或密码错误"一类提示的文字片段
second_factor_markers = ["短信验证码", "动态码", "二次认证", "二次验证", "captcha"]
login_wait_seconds = 120         # 从导去 SSO 入口到回到出版商页面的最长等待
form_wait_seconds = 10           # 认证页是单页应用时，等登录框渲染出来的最长时间
submit_settle_seconds = 15       # 提交后不发生导航时，过这么久再检查一次页面判成败
```

- 标记只能写**提交前不会出现**的文字。第 0 段发现：认证页常驻"微信扫码登录""二维码已失效"，空表单就显示"用户名不能为空""密码不能为空"，所以默认去掉了"扫码""验证码"，这些常驻文字也不能写进 `error_markers`。图形验证码改由 `inspectLoginPage` 按结构判（主框架里可见的、名字或占位符含 captcha/验证码的输入框，或旁边有验证码图片），不只靠文字。
- `submit_mode = "click"` 时 `submit_selector` 必填，否则视为配置不完整。`submit_texts` 每条 ≤ 20 字、至多 10 条。
- 普通用户只需填认证主机、entityID 与账号密码；选择器、提交方式、标记都在"高级"里，默认值应能覆盖常见的 CAS 表单页与单页应用认证页。
- 校验：`auth_host` 只许主机名（无协议、路径、端口、通配）；`idp_entity_id` 必须是 `https://` 或 `urn:` 开头；选择器长度 ≤ 200；标记每条 ≤ 40 字、至多 20 条。
- 这些都不是秘密，可以显示、可以出现在 REST/MCP 状态里。

### 2.2 凭据库新键（`adapters/secrets`）

| 键 | 内容 |
|---|---|
| `institution_username` | 学校账号 |
| `institution_password` | 学校密码 |

- 只写不读的含义同 LLM 密钥：界面、CLI、REST、MCP 只能看到"已设置 / 未设置"，不能取回明文。**唯一**读取明文的代码路径是接收端在第 4.3 节条件下下发给扩展。
- 不进库目录、QSettings、日志、任务记录、`acquire_log`、错误详情、剪贴板。环境变量不提供覆盖（与 `PAPERNEST_LLM_API_KEY` 不同）。

### 2.3 上次自动登录结果

`%APPDATA%\PaperNest\autologin.json`（与用户级配置同目录）：`{"at": ISO 时间, "auth_host", "outcome": "ok" | "failed" | "second_factor" | "captcha" | "timeout" | "no_permission", "publisher"}`，只记最近一次，不含账号、不含 URL 查询串。设置页与 `acquire status` 用它做"登录失效提醒"。

## 3. 出版商规则新字段：按平台给 SSO 入口

出版商的机构登录入口按**平台**分，几家出版商共用一个平台。第 0 段摸底碰到三种（第 11 节），模板按平台定义一次，出版商规则只标平台。

平台模板放新数据文件 `adapters/data/sso_platforms.yaml`（随包发布、用户不改；`publisher_rules.yaml` 仍是顶层列表，格式不变），每条出版商规则加 `sso_platform`：

```yaml
# adapters/data/sso_platforms.yaml
atypon:          "https://{host}/action/ssostart?idp={idp}&redirectUri={target_path}"
shibboleth_sp:   "https://{host}/Shibboleth.sso/Login?entityID={idp}&target={target}"
springer_nature: "https://sp.nature.com/saml/login?idp={idp}&targetUrl={target}"
```

```yaml
# publisher_rules.yaml 里的一条
- name: Wiley
  sso_platform: atypon
  sso_calibrated: false
```

- 占位符：`{idp}` = URL 编码的 `idp_entity_id`；`{target}` = URL 编码的完整落地页地址；`{target_path}` = URL 编码的落地页路径加查询串；`{host}` = 落地页主机（不编码；Wiley 期刊有 `advanced.onlinelibrary.wiley.com` 这类子域，入口须与落地页同主机）。模板至少含 `{idp}`。
- 拼出的地址必须 https、主机在该规则 `hosts`（本身或子域）内，否则视为没有入口（`login_required`）。`springer_nature` 的 `sp.nature.com` 属于 `nature.com`，所以只配给 Nature 规则。
- 规则可另写 `sso_url_template` 覆盖平台模板（平台之外的个别出版商用；首批不用）。
- 首批（第 0 段已在用户 Edge 里验证直达，见第 11 节；★ 验收跑通后才置 `sso_calibrated: true`）：

| 规则 | `sso_platform` |
|---|---|
| Wiley | `atypon` |
| AAAS（Science） | `atypon` |
| ACS | `shibboleth_sp`（ACS 已迁 Silverchair，**不认** `ssostart`） |
| Springer Nature (Nature) | `springer_nature` |
| Elsevier、SpringerLink、RSC、Cell Press | 不配（未验证。以后加出版商只需确认它属于哪个平台、标一行并在验收时试一次） |

- 规则仍只有一份、随包发布、用户不改；`/v1/session` 下发的规则子集**不含**这些字段（地址由接收端拼，见 4.2）。
- 共享样例 `tests/fixtures/sso_cases.json` 每个平台至少两条（含子域、含查询串的落地页、`idp` 为 `urn:` 形式）与若干拒绝样例（http、规则外主机、模板缺 `{idp}`）。

## 4. 接收端与服务层

### 4.1 会话装配（`services/acquire_assist.py`）

- `run_assist` 开始时：`autologin.enabled` 且 `auth_host`、`idp_entity_id` 非空且凭据库两键都在 → 本次会话启用自动登录；否则不启用（`AssistPlan.autologin: Literal["ready", "off", "incomplete"]`，`incomplete` 时 warnings 加"自动登录未配置完整：缺 …"）。
- `AssistParams` 加 `autologin: bool = True`（CLI `--no-autologin`，界面协助下载对话框加复选"自动登录学校账号"）。
- 处理器内部维护每个认证主机一个 `LoginGate`：`state ∈ idle · running · done · failed · paused`，`attempts`（已下发凭据次数），`owner_doi`（正在登录的那篇），`started_at`。

### 4.2 协议增补（仍是 `v1`，只加字段与端点；8b 的检查第 1–5 行照样适用于新端点）

| 方法 路径 | 请求 | 响应 |
|---|---|---|
| `GET /v1/session` | — | 原有字段，另加 `"autologin": null \| {"auth_host", "login_wait_s", "state"}`（`state` 即 `LoginGate.state`；不含 entityID、选择器等其他配置，更不含凭据） |
| `POST /v1/login/begin` | `{"doi", "host"}`（`host` = 判为要登录/无权访问的落地页主机），另带落地页完整地址 `"landing"` | `{"go": true, "sso_url"}` \| `{"go": false, "wait": true}`（另一篇正在登录，等 `state` 变 `done` 后重载本页）\| `{"go": false, "stop": "<reason>"}` |
| `POST /v1/login/credentials` | `{"doi", "auth_host"}` | `{"username", "password", "selectors": {"username", "password", "submit"}, "second_factor_markers", "error_markers"}`；响应头 `Cache-Control: no-store` |
| `POST /v1/login/result` | `{"doi", "outcome", "detail"?}`，`outcome` ∈ `ok`·`failed`·`second_factor`·`captcha`·`timeout`·`no_permission` | `{"ok": true}` |

**`login/begin`**（处理器）：
1. 本会话未启用自动登录、该篇不是 `pending`、主机不属于有 SSO 入口（`sso_platform` 或 `sso_url_template`）的规则、或该篇已经 begin 过一次（每篇至多一次）→ `stop: "login_required"`（扩展按 8b 原路 `report(login_required)`，整批暂停）。
2. `LoginGate.state = failed` → `stop: "login_failed"`；`paused` → `stop: <暂停原因>`；`running` 且 owner 不是本篇 → `wait`；`done` 且**本篇所属出版商规则**已登录成功过 → `stop: "already_logged_in"`（扩展把它当作"登录后仍无权访问"，报 `no_access`，不暂停）；`done` 但换了一家出版商 → 照第 4 条另开一次 running（学校会话按认证主机共享，每家出版商要各走一次 SAML；学校会话还在时不会再到认证页、不耗凭据，不在时可再下发一次，受第 3 条"至多 2 次"约束）。闸门因此另记 `done_publishers`（2026-12-14 合并第 1 段时架构档补正）。
3. `attempts ≥ 2` → `stop: "login_failed"`。
4. 否则 `state = running`、`owner_doi = doi`、拼 `sso_url`（第 3 节；`landing` 的主机必须与 `host` 一致且属于同一规则，否则 `stop`）→ `go`。

**`login/credentials`**（凭据只在这里出现）：仅当 `state = running`、`doi == owner_doi`、`auth_host` 与配置**逐字相等**、且本次 running 尚未下发过 → 读凭据库、`attempts += 1`、返回；其余一律 409 `not_in_session`，不说明原因。处理器不保留明文（读出即返回，不缓存）。接收端 `log_message` 照旧只记"方法 路径 状态码"；新增测试断言日志、`acquire_log`、job_log、任务快照里没有用户名与密码。

**`login/result`**：
- `ok` → `state = done`，写 `autologin.json`；`wait` 中的篇目由扩展重载。
- `failed` → `state = failed`，整批暂停 `login_failed`（hint："学校账号登录失败，请在 设置 → 浏览器扩展 检查账号密码后重新运行协助下载"），写 `autologin.json`。
- `second_factor` / `captcha` → `state = paused`，**不**整批暂停：等用户在该页完成；扩展随后报 `ok`（回到出版商页）或 `timeout`。
- `timeout` → 整批暂停 `login_required`（与 8b 一致），`state = failed`。
- `no_permission`（扩展没有认证主机的主机权限）→ 同 `timeout`，hint 改为"请在扩展选项页授权学校认证页"。

`AcquirePaused.reason` 加 `login_failed`。`AssistItemResult` 不变；`AssistResult` 加 `autologin: Literal["unused", "ok", "failed", "second_factor", "timeout"]`。

### 4.3 下发凭据的全部前提（缺一不可，各有测试）

1. assist 任务正在运行（接收端只在此期间监听，8b 第 3.1 节）；
2. 请求通过 8b 第 3.2 节检查（Host、Origin、配对令牌）；
3. 本会话启用了自动登录；
4. `LoginGate` 为 `running`，请求的 DOI 是 owner，且这次 running 还没下发过；
5. `auth_host` 与用户配置逐字相等；
6. 每会话每认证主机至多 2 次。

## 5. 扩展行为（修订 08b 第 5.3、5.5 节）

### 5.1 manifest

权限白名单**不变**（不加 `tabs`、`cookies`、`webRequest`；`chrome.tabs.update`/`reload` 只给 URL、不读标签页信息，不需要 `tabs` 权限）。学校认证主机不在必需主机权限里，用 `optional_host_permissions` 的 `https://*/*` 按需授权（5.6）。

### 5.2 触发

8b 第 5.3 节第 2 步：`analyzePage` 判为 `login` 或 `denied` 时，若 `session.autologin` 非空 → 不立即 report，改走 5.3；否则照 8b。

**另一条触发（★ 验收补，第 12 节）**：未登录的 ACS、Wiley 文章页照样带 `citation_pdf_url`，会被判为 `ok` 而去取 PDF，取回网页（`not_pdf`）。所以 claim 之后**取回的不是 PDF**、本篇未登录过、会话开了自动登录且未暂停 → 以 `soft` 方式 begin：`go`/`wait` 照 5.3；`already_logged_in`（本会话已登过这家，本篇是之前取的）→ 重载标签页重取一次；其余 `stop` → 照原结论报 `not_pdf`，不通知、不暂停。接收端对已 claim 的篇目 begin 时，把那次请求记成 `not_pdf`（仍计入限额）、篇目放回 pending，登录后可再 claim；所以每家出版商触发登录的那一篇在 `acquire_log` 里多一行 `not_pdf`。download 取法下标签页保持跟踪到下载有结论，才能这样转登录。

### 5.3 登录编排（纯函数 + 注入 `chrome.*`，放 `lib/autologin.js`，`background.js` 只装配）

1. `POST /v1/login/begin`：
   - `go` → 该篇 `stage = "login"`，记下 `sso_url`、开始时间，用 `chrome.alarms` 计 `login_wait_s`；`chrome.tabs.update(tabId, {url: sso_url})`。导航前再校验：https、主机在该落地页所属规则的主机内（纯函数 `ssoUrlAllowed`，与 Python 同口径、共享样例）。
   - `wait` → `stage = "login_wait"`；`session.autologin.state` 变 `done` 后 `chrome.tabs.reload(tabId)`，回到 8b 第 5.3 节判定；变 `failed`/`paused` 超时则按 8b 报 `login_required`。
   - `stop` → `already_logged_in` 报 `no_access`；其余报 `login_required`（整批暂停，同 8b）。
2. `stage = "login"` 期间，标签页可以经过任意主机（出版商 SSO、联盟发现页、学校 IdP、认证页），**不因换站点停止跟踪**；但除认证主机外什么都不做。
3. 主框架在 `auth_host`（精确相等、https）上 `onCompleted`：
   - 没有该主机的主机权限 → `login/result no_permission`，通知"请在 PaperNest 扩展选项页授权 <auth_host>"。
   - 用 `scripting.executeScript({target: {tabId, documentIds: [事件里的 documentId]}})` 注入**只读**函数 `inspectLoginPage(selectors, markers, formWaitMs)`，返回 `{hasForm, captcha, secondFactor, error}`（布尔），不返回页面文字。认证页可能是单页应用（第 11 节），`onCompleted` 时表单还没渲染：函数内部每 250 ms 查一次、至多 `form_wait_seconds`，找到密码框或超时才返回（`async`，`executeScript` 支持返回 Promise）。
   - `captcha` 或 `secondFactor` → `login/result captcha|second_factor`，角标"!"，通知"学校认证需要验证码/二次验证，请在该页完成，完成后会自动继续"；不填任何东西。之后标签页回到出版商主机即视为用户已完成 → `login/result ok`，续 5.3 第 4 步。
   - 这次 running 已经提交过一次、又回到认证页且 `hasForm` → `login/result failed`，通知"学校账号登录失败，已暂停"；不再提交。（`error` 只用于通知措辞，不作为唯一判据。）
   - 单页应用登录失败时**不发生导航**（页面用 XHR 提交后原地显示错误），不会再有 `onCompleted`。所以提交后用 `chrome.alarms` 计 `submit_settle_seconds`：到时标签页仍在同一个 `documentId`、仍在认证主机 → 再注入一次 `inspectLoginPage`：`captcha`/`secondFactor` 按上条停手等待；`hasForm` → `failed`（同上条）；都不是（例如在跳转中）→ 继续等 `login_wait_seconds`。
   - `hasForm` 且未提交过 → `POST /v1/login/credentials` → 注入 `fillAndSubmit(username, password, selectors)`（同样绑 `documentIds`）：找到账号框与密码框，赋值并派发 `input`、`change` 事件，按 `submit_mode` 提交（规则见第 5.4 节）；返回 `{submitted: boolean, reason?: "no_form" | "no_fields" | "no_submit"}`，**不回传任何字段值**。凭据只活在这一次调用的局部变量里：不写 `storage.*`、不进日志、不进 report 的 `detail`。`submitted=false` → `login/result failed`（detail"找不到登录表单"）。
4. 跟踪的标签页回到某出版商规则的主机并 `onCompleted`：只有导去入口后**离开过**出版商主机（到过认证页或其他主机）才算回来——Wiley/Science 的 `ssostart`、ACS 的 `Shibboleth.sso` 本身就在出版商主机上，加载完成不算（★ 验收实测误判，第 12 节）。若此前 `stage = "login"` → `login/result ok`，标签页**导航回登录前的文章页**（第一个回到的常是 SSO 回跳中转页，机构会话尚未生效，★ 验收实测 ACS 403、Wiley 取回网页），在那里回到落地页判定（8b 第 5.3 节第 1 步）；判为 `ok` 照常 claim 取 PDF；仍是 `login`/`denied` → 按 begin 第 2 条的口径报 `no_access`（登录成功但学校没订阅），**不再**登录。
5. `login_wait_s` 到时仍未回到出版商主机（且不处在 `captcha`/`second_factor` 等待中）→ `login/result timeout`。处在验证码等待中则用 8b 的 `challenge_wait_s` 计时，超时报 `timeout`。
6. 收到 `paused`（`/v1/session` 或 claim/begin 回 `stop`）→ 停止一切自动动作，与 8b 相同。

### 5.4 自动找登录框（选择器为空时，纯函数，放注入文件）

- 密码框：主框架里唯一可见的 `input[type=password]`（多于一个 → `no_fields`）。表单 = 它的 `form` 属性所指表单；密码框可以不在表单里（单页应用），此时"范围" = 同时包住账号框与密码框的最小祖先元素，否则"范围" = 该表单。
- 账号框：在表单内（或无表单时在整个文档里）排在密码框之前、最近的可见 `input`，类型为 `text`/`email`/`tel` 或无类型。
- 提交方式：
  - `form`：密码框必须在表单里，否则 `no_form`；`requestSubmit(submitter?)`，submitter 取 `submit_selector`（空则不传）。
  - `click`：`submit_selector` 在主框架里**唯一**匹配、可见、未禁用的元素点一次；0 个或多个 → `no_submit`。
  - `auto`：`submit_selector` 非空 → 同 `click`。否则密码框在表单里、且表单内有可见可用的 `button[type=submit]`/`input[type=submit]`/无 type 的 `button` → 同 `form`。否则找候选：可见、可用的 `button`、`input[type=button|submit]`、`[role=button]`、`a`，文字（`textContent` 或 `value`，去全部空白、转小写）与 `submit_texts` 某条去空白小写后**整串相等**。先在"范围"内找；没有候选就把"范围"换成它的父元素再找，至多向上 3 层（单页应用的按钮常在表单外一层，第 11.2 节）。某一层候选恰好一个 → 点一次；某一层候选多于一个 → `no_submit`（不再往上）；3 层都没有 → `no_submit`。不按位置、颜色或 class 猜。
  - 不论哪种，一次 running 至多提交一次；`no_submit` 时通知"找不到学校认证页的登录按钮，请在 设置 → 自动登录 → 高级 填写登录按钮选择器"，报 `login/result failed`（detail `no_submit`，不计入"密码错误"提醒条的措辞）。
- 按钮的"可用"在**填值之后**判：单页应用的登录按钮填值前是禁用的（Element UI `is-disabled`），双向绑定看到 `input` 事件后**异步**解禁（★ 验收实测）。所以选按钮时：某层可用候选恰好一个 → 用它；没有可用候选而禁用候选恰好一个 → 用它；其余照上面判歧义。填值后按钮仍禁用 → 每 100 ms 查一次、至多 3 秒（`enableWaitMs`），等到再点；等不到 → `no_submit`，不点。`fillAndSubmit` 因此是 `async`。
- 赋值用原生 setter（`Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set`）再派发 `input`、`change`：第 0 段的认证页用 Vue（Element UI）双向绑定，直接写 `.value` 不会更新页面状态。
- 找不到（无表单、多个可见密码框、账号框不唯一）→ 返回 `no_fields`，不猜。

### 5.5 选项页

在 8b 第 5.6 节基础上加"自动登录"一块：
- "学校认证主机"输入框（只用于申请权限，值存 `storage.local`，非秘密）+ "授权该网站"按钮 → `chrome.permissions.request({origins: ["https://<host>/*"]})`；显示已授权/未授权。
- 只读说明：账号密码在 PaperNest 设置页填写，扩展不保存。
- 选项页**没有**账号、密码输入框。

### 5.6 修订后的"不做的事"（替换 08b 第 8 节对应三行，其余行不变）

| 不做 | 测试 |
|---|---|
| 不在学校认证主机以外的任何页面填写或提交 | 单测：`auth_host` 不相等（含子域、大小写变体、http）时编排不调用 `credentials`、不注入 `fillAndSubmit`；注入必带 `documentIds` |
| 不识别、不绕过验证码与二次验证；看到就停手 | 单测：`inspectLoginPage` 报 `captcha`/`secondFactor` 时不请求凭据、不注入填写函数 |
| 账号密码不落地 | 静态扫描：`password`、`.value =`、`requestSubmit`、`dispatchEvent` 只许出现在 `lib/login_inject.js`（与 `options.*` 的令牌框）；`login_inject.js` 不出现 `storage`、`fetch`、`console`、`sendMessage`；`autologin.js` 里凭据变量不进 `storage.*`、`report`、`log`（单测用替身记录全部调用后搜明文）|
| 只点一个按钮 | 静态扫描：`.click(` 全扩展只出现在 `lib/login_inject.js` 一处（提交函数里，对第 5.4 节选出的唯一元素）；`dispatchEvent` 只派发 `input`、`change`。单测：一次 running 至多一次提交；`auto` 下候选 0 个或多个、`click` 下选择器匹配 0 个或多个时都不点；不在"范围"外找按钮 |
| 只在登录流程里导航，且只导到接收端给的、校验过的地址 | 静态扫描：`tabs.update`、`tabs.reload` 只出现在 `lib/autologin.js`；仍不出现 `tabs.create`、`windows.create`、`location.href =`、`location.assign`；单测：`ssoUrlAllowed` 拒绝 http、规则外主机 |
| 失败不重试 | 单测：一次 running 至多一次 `fillAndSubmit`；`failed` 后同会话不再 begin |
| 不读 cookie 与浏览数据 | manifest 白名单不变 |

## 6. 三入口与界面

| 服务（`services/autologin.py`） | CLI | REST | MCP | 桌面界面 |
|---|---|---|---|---|
| `autologin_status()` → `{enabled, auth_host, idp_entity_id, username_set, password_set, complete, last}` | `acquire autologin status`；`acquire status` 加一行"自动登录：已就绪/未配置/上次失败（时间）" | `GET /acquire/autologin`；`GET /acquire/status` 加 `autologin` 摘要 | `acquire_status` 同摘要 | 设置 → 浏览器扩展 → "自动登录学校账号" 状态行 |
| `plan_autologin_config` / `apply_autologin_config`（非秘密字段） | `acquire autologin set --auth-host … --idp … [--enable/--disable] [--apply]` | `POST /acquire/autologin/plan`、`POST /acquire/autologin` | 无 | 同上，表单 + 保存 |
| `set_institution_credentials(username, password)`、`delete_institution_credentials()` | `acquire autologin credentials`：交互提示输入账号、`getpass` 输入密码，**不接受命令行参数**；`--delete` 先确认 | **无** | **无** | 账号框 + 密码框（`EchoMode.Password`，不可复制）+"保存到系统凭据库"：取值后先清空两个输入框再在工作线程保存；"删除账号密码"先确认 |

- 设置页的"自动登录"块：状态行；认证主机、IdP entityID、"启用"开关（配置不完整时禁用并说明缺什么）；账号密码区；"高级"折叠（三个选择器、两组标记、等待秒数）；"上次自动登录：<时间> 成功 / 失败（原因）"，失败时整块顶部出黄色提醒条"上次用学校账号自动登录失败，可能是密码已改"。
- 协助下载对话框加复选"自动登录学校账号"（就绪时默认勾；未就绪时灰掉并说明）；协助下载实时面板的暂停横幅支持 `login_failed`，带"打开设置"按钮。
- 使用说明（`assets/help/`）新增"自动登录学校账号"一节：怎么找认证主机与 entityID（第 0 段摸底后按用户学校写示例，用虚构学校名）、怎么授权扩展、失败了怎么办。
- REST、MCP、`--json`、任务快照、错误详情里**永远没有**账号与密码明文；`username_set`/`password_set` 只是布尔。

## 7. 配置、数据与文档同步

- `UserConfig` 加 `autologin: AutologinCfg`（带默认，旧文件读入不报错）。用户级配置文件格式无版本号，纯增量。
- 凭据库新键 `institution_username`、`institution_password`。
- 新数据文件 `adapters/data/sso_platforms.yaml`；`publisher_rules.yaml` 规则新字段 `sso_platform`、`sso_url_template`（可选覆盖）、`sso_calibrated`。
- `acquire_log` 不新增 route：登录不是下载请求，不写 `acquire_log`；登录结果只进 `autologin.json` 与 `AssistResult`。
- DATA_MODEL 第 2 节末尾、ARCHITECTURE（`secrets` 行、扩展接收端小节）、08b 第 5.5、8 节已在写本规格时同步。

## 8. 测试

### 8.1 扩展（`node --test`）

- `autologin.test.js`：编排全路径（注入 `chrome.*`、`fetch`、时钟）：begin `go` → 导航 → 经过 IdP 主机不动作 → 认证页 inspect → credentials → fillAndSubmit → 回出版商 → `result ok` → 正常 claim；`wait` 的标签页在 `done` 后 reload；`stop` 各原因的 report；验证码/二次验证停手并在回到出版商后 `ok`；第二次回到认证页判 `failed`；`login_wait_s` 超时；无主机权限；`paused` 后无动作；凭据明文不出现在任何替身记录里（除 `fillAndSubmit` 的参数）。
- `login_inject.test.js`：用 `tests/fixtures/browser/login/*.html`（虚构学校，按第 11 节的脱敏样例清单由 Haiku 生成）在 Node 里用极简 DOM 替身（不引第三方库；若做不到，改为只测纯函数部分并在 ★ 验收里补）验证 5.4 的找框规则、`inspectLoginPage` 的四个布尔、`fillAndSubmit` 返回值不含字段值。
- `static.test.js`：第 5.6 节各行；`ssoUrlAllowed` 与 Python 共享样例 `tests/fixtures/sso_cases.json`。

### 8.2 软件侧（pytest）

- `tests/unit/test_autologin_service.py`：配置校验（各非法值）、plan/apply、凭据只写不读（`autologin_status` 无明文）、`autologin.json` 读写与不含账号。
- `tests/unit/test_acquire_assist_autologin.py`（`fake_receiver`）：第 4.2 节 begin 的每个分支；第 4.3 节六个前提各缺一个时 credentials 都是 409；一次 running 只下发一次；每会话至多 2 次；`failed` 整批暂停且之后 begin 全 `stop`；`second_factor` 不暂停整批；`done` 后另一篇 begin 得 `already_logged_in`；未启用时退化为 8b 行为；日志、`acquire_log`、job_log、任务快照、`AssistResult` 的 JSON 里搜不到替身凭据字符串。
- `tests/integration/test_receiver.py` 补新端点的 3.2 检查与 `Cache-Control: no-store`。
- 出版商规则：平台模板与覆盖模板的拼接（编码、`{target_path}`、`{host}`、主机校验）与共享样例；加载器拒绝引用不存在平台的规则。
- 三入口：`acquire autologin status/set`、`--no-autologin`；`credentials` 子命令拒绝位置参数；REST 无凭据端点（路由表扫描）；`test_interface_parity.py` 补行。
- 界面（pytest-qt）：设置页保存后两个输入框立即为空；密码框不可复制；状态行只显示已设置/未设置；提醒条在 `last.outcome = failed` 时出现；`test_gui_static` 补"凭据不进 QSettings"（键名扫描已有，补 `institution_` 前缀）。

覆盖率：services ≥ 85% 不降。

## 9. ★ 验收（用户在场，用户日常 Edge，真实网络）

前置：第 10 节第 1–3 段完成，`uv run pytest`、`node --test extension/test`、ruff、pyright 全过；`state.db` 备份到库外；在**真实库副本**上做（同 10e）；入库生成笔记的 LLM 用 deepseek-v4-flash。

**架构档不代用户输入学校密码**：第 1 步的账号密码由用户本人在设置页输入。

1. 用户在设置页填认证主机、entityID、账号密码，启用；在扩展选项页授权认证主机。`acquire autologin status` 显示就绪、无明文。
2. 用户**完全关闭 Edge 再打开**，手动打开一篇 ACS 订阅文章，确认显示未登录（无权访问）。
3. 待下载里准备 ≥ 3 篇订阅文献，至少 1 篇 ACS、1 篇 Wiley。界面"协助下载"（勾"自动登录学校账号"）：**用户不登录、不点下载**。通过判据：每家出版商至多一次自动登录、成功；全部接住（`via=extension`）→ 自动入库；`acquire_log` 每篇**最后**恰好一行 route=extension、outcome=ok（每家触发登录的那篇另有一行 `not_pdf`，见 5.2）；相邻两行时间差 ≥ 20 秒；`autologin.json` 为 `ok`。
4. 错误密码：用户在设置页把密码改成错的，关 Edge 重开，对 1 篇运行：应只提交一次、整批暂停 `login_failed`、有通知、设置页出现提醒条；之后用户改回正确密码。
5. 二次验证（能复现才做，不刻意触发）：出现时扩展停手并通知，用户完成后自动续下。
6. 合规核对：库目录、`%APPDATA%\PaperNest`、`%LOCALAPPDATA%\PaperNest\logs`、job_log 里搜用户名与密码无结果（**用户在自己的终端里搜**，架构档不接触明文）；扩展权限页只列 08b 第 5.1 节权限加用户授权的认证主机。
7. 验收中实际跑通的规则置 `sso_calibrated: true`（至少 ACS、Wiley；Nature、Science 能做就一起做）。

## 10. 切分

0. **摸底（Opus 主持，用户在场，约半小时）**：用户在 Edge 里关掉登录态后，自己走一遍 ACS、Wiley 的机构登录；架构档只看地址栏与页面结构（开发者工具 Elements，不看 Network 里的表单数据、不看 cookie），记下：出版商 SSO 入口地址形态与是否接受 `idp` 参数直达、中间经过的主机、学校 IdP 的 entityID、认证主机、登录表单结构（账号/密码框、提交方式、是否在提交时加密密码）、错误提示与二次验证的文字。产出：`publisher_rules.yaml` 两条 `sso_url_template` 初值、`tests/fixtures/browser/login/` 的**脱敏**样例清单（换成虚构学校名与主机）、`AutologinCfg` 字段是否够用的结论（不够就改本规格）。记 STATUS（不记 entityID 以外的学校信息、不记账号）。
1. **软件侧（Sonnet）**：`AutologinCfg` 与用户级配置、凭据两键、`autologin.json`、`services/autologin.py` 与三入口、规则新字段与拼接、`acquire_assist` 的 `LoginGate` 与三个新端点、`AcquirePaused.login_failed`、第 8.2 节除界面外的测试、`sso_cases.json`。
2. **扩展侧（Sonnet，可与第 1 段并行，对协议编程）**：`lib/autologin.js`、`lib/login_inject.js`、`background.js` 装配、选项页、第 8.1 节测试、静态扫描改写；`extension/README.md` 加"自动登录"说明与修订后的"不做的事"。
3. **界面与说明（Sonnet）**：设置页"自动登录学校账号"块、协助下载对话框复选、暂停横幅 `login_failed`、使用说明新节、界面测试、截图 `docs/screens/10d-*.png`。
4. **★ 验收**：第 9 节（Opus 主持，用户在场）。

每段按 `CLAUDE.md` 收尾；规格没写清的按最保守做法继续，记进 STATUS"待架构档决定"。

## 11. 第 0 段摸底结果（架构档，2026-12-14，用户在场）

用户在自己的 Edge 里（挂学校 VPN，VPN 下出版商仍要机构登录）操作；架构档只截屏看地址栏、Elements 结构与 Network 的**请求网址**（未看表单数据、cookie、响应体）；没有经手密码。账号在截屏里因浏览器自动填充出现过一次，未记录。

### 11.1 出版商入口（均在无登录态的 InPrivate 窗口验证：直达学校认证页，不经"选学校"页）

| 出版商 | 观察 | 结论 |
|---|---|---|
| Wiley | 页面"Institutional Login"即 `https://<落地页主机>/action/ssostart?redirectUri=%2Fdoi%2F…`；带 `idp=` 后直达认证页；登录回到 `…/doi/…?saml_referrer`，页面"Full Access" | 模板见第 3 节；期刊在 `advanced.onlinelibrary.wiley.com` 等子域，入口用 `{host}` |
| ACS | `ssostart` 被重定向到 `/institutional-login`（ACS 已迁 Silverchair）；选学校后第一跳是 `https://pubs.acs.org/Shibboleth.sso/Login?entityID=<entityID>`（标准 Shibboleth SP 会话发起器）；加 `&target=<完整地址>` 后登录落回该地址 | 模板见第 3 节 |
| Springer Nature（nature.com） | 文章页"Access through your institution" → `wayf.springernature.com` → `https://sp.nature.com/saml/login?idp=<entityID>&targetUrl=<完整文章地址>` → IdP → `secure.nature.com/saml2/…` → 回文章，显示"You have full access … via <学校>" | 模板见第 3 节（地址取自观察，未单独做无登录态直达测试，★ 验收时确认） |
| AAAS（Science） | `https://www.science.org/action/ssostart?idp=…&redirectUri=%2Ftoc%2Fscience%2Fcurrent` 直接回到目录页，条目显示可访问（学校会话仍在，未见选学校页） | 与 Wiley 同为 Atypon；★ 验收时在无登录态下再确认 |

中间经过的主机：学校 IdP `idpfudan…`（SAML `/idp/profile/SAML2/Redirect/SSO`、`/idp/Authn/External`、`/idp/cas/login`）、认证主机；Nature 另经 `idp.nature.com`、`wayf.springernature.com`、`sp.nature.com`、`secure.nature.com`。均符合第 5.3 节第 2 条"途经任意主机、只在认证主机动作"。

### 11.2 学校 IdP 与认证页

- 联盟：CARSI。IdP entityID：`https://idpfudan.fudan.edu.cn/idp/shibboleth`（三家直达都用它验证通过）。认证主机：`id.fudan.edu.cn`（路径 `/ac/#/index?lck=…&entityId=…`，hash 路由的单页应用）。以上两项是用户的配置值，不进代码、不进样例，只记在本节与 STATUS。
- 表单（Vue + Element UI）：`<form class="el-form login-form" autocomplete="on">` 内两个 `el-form-item`；账号框是可见 text 输入（占位"用户名（本人学工号）"）；密码框 `input[type=password][name=password]#login-password`，带 `oncut/oncopy="return false"`。
- 提交：登录按钮 `<button type="button" class="el-button content_submit submitBtnColor el-button--primary">`，**在 `</form>` 之外**，挂 `click` 监听（上层另有 `keydown`）→ `requestSubmit()` 不会触发登录 → 本规格加 `submit_mode = "click"`。按第 5.4 节 `auto` 规则：表单内没有提交按钮 → 从"范围"（这里就是表单）向上逐层找，第 1 层父元素里就有唯一文字为"登录"的按钮 → 点它。该学校不需要任何高级配置。
- 是否前端加密密码：未从结构上看出（未看网络负载，按约定不看）；`click` 方式由页面自己的处理函数提交，加密与否不影响。
- 常驻文字：右栏"微信扫码登录""二维码已失效 / 请点击下方刷新按钮"；空表单校验"用户名不能为空""密码不能为空"。都不能作为二次验证或错误标记。
- 错误密码提示与图形验证码：本次未触发，文字未知。`error_markers` 默认留空；★ 验收第 4 步（错误密码）时记下实际提示文字，补进该学校的建议配置。
- Edge 会自动填充已保存的账号密码；扩展照样覆盖赋值，不依赖自动填充。

### 11.3 `AutologinCfg` 结论

不够用，已改本规格：加 `submit_mode`（默认 `auto`，第 5.4 节）、`submit_texts`、`form_wait_seconds`、`submit_settle_seconds`；`submit_selector` 在 click 模式必填；默认 `second_factor_markers` 去掉"扫码""验证码"；`{host}` 占位符；提交后原地失败的判定（第 5.3 节第 3 步末条）；原生 setter 赋值（第 5.4 节）。其余字段不变。

### 11.4 脱敏样例清单（`tests/fixtures/browser/login/`，虚构"示例大学"、认证主机 `auth.example.edu.cn`，由 Haiku 按下表生成，不出现真实学校名、主机、学号）

| 文件 | 内容 | 期望 |
|---|---|---|
| `spa_click.html` | 仿第 11.2 节结构：表单内账号框 + 密码框，`type=button` 登录按钮在表单外一层（文字"登录"，class `content_submit`），右栏常驻"微信扫码登录""刷新二维码"按钮、"二维码已失效"，空表单校验提示"用户名不能为空" | `hasForm`；`captcha`/`secondFactor`/`error` 皆假；`auto` 点到"登录"且只点一次（"刷新二维码"不算候选）；`click` + `button.content_submit` 同样；`form` 模式 → `no_submit` 或 `requestSubmit` 无效（替身无点击） |
| `auto_far_button.html` | 登录按钮在表单外第 4 层 | `auto` → `no_submit` |
| `auto_two_buttons.html` | 同一层有"登录"和"Login"两个按钮 | `auto` → `no_submit` |
| `plain_form.html` | 传统 CAS 表单，`<button type=submit>` 在表单内 | `auto` 与 `form` 都走 `requestSubmit`，不点击 |
| `captcha.html` | 账号密码之外有"请输入验证码"输入框与验证码图片 | `captcha` 真；不填 |
| `second_factor.html` | "请输入短信验证码" + 动态码输入框 | `secondFactor` 真 |
| `error.html` | 表单 + "用户名或密码错误"（配 `error_markers`） | `error` 真、`hasForm` 真 |
| `two_passwords.html` | 两个可见密码框（改密页） | `no_fields` |
| `no_form.html` | 只有扫码区，没有密码框 | `hasForm` 假、`no_fields` |
| `click_ambiguous.html` | 两个都匹配 `submit_selector` 的按钮 | `no_submit`，不点 |
| `late_render.html` | 页面加载后 500 ms 才由脚本插入表单 | 在 `form_wait_seconds` 内 `hasForm` 真 |

## 12. ★ 验收结果（架构档，2026-12-15，用户在场，真实库副本 `D:\Dev\papernest-accept10d`）

用户在日常 Edge 里操作；架构档只读截屏，用户自己在设置页输入账号密码，合规搜索在用户自己的终端里做（无命中）。

- **正确密码**：6 篇（ACS 3、Wiley 3）分三批由扩展取到并入库，用户未登录、未点下载。每批每家至多一次自动登录、`ok`；`acquire_log` 每篇最后一行 `ok`、`route=extension`，触发登录的篇目另有一行 `not_pdf`；相邻两行间隔 23–42 秒；`autologin.json` 为 `ok`。ACS、Wiley 置 `sso_calibrated: true`。Nature、Science 本次未验。
- **错误密码**（Wiley 1 篇）：只提交一次；整批 `login_failed` 暂停；暂停横幅与"打开设置"、设置页提醒条出现。**系统通知未见弹出**（用户认为不要紧；可能是 Windows 对 Edge 的通知设置，未查）。复旦认证页的错误提示是一闪即逝的浮层，15 秒后检查时已不在，`error_markers` 仍留空，判定靠"提交后仍见表单"。
- **验收中改的**（各有测试）：① 未登录页带 PDF meta → 取回非 PDF 时 soft begin（5.2）；② 出版商主机上的登录入口页被当成"已回来"（5.3 第 4 步）；③ 登录按钮填值前禁用（5.4）；④ 登录回到的中转页上就取 PDF 失败 → 导航回原文章页（5.3 第 4 步）；⑤ 任务实时快照被节流后无新事件就不写出，暂停横幅不出现 → 心跳顺带写出；⑥ 暂停后指示灯误报"等待扩展连接" → 显示"已暂停"。
- **第 2 段留下的真实浏览器问题**：原生 setter **能**触发 Vue 绑定（按钮异步解禁）；`submit_mode=form` 在该单页应用上无效（按钮 `type=button` 在表单外）；认证主机上 `onCompleted` 带 `documentId`；ACS `Shibboleth.sso`、Wiley `ssostart` 中转页误判已修，Nature `secure.nature.com` 未验；轮询 30 秒体感可接受（`submit_settle_seconds` 15 秒实际受 `chrome.alarms` 下限约 30 秒）。
- **其他观察**：同一出版商每小时 10 次的限额把前几轮失败的请求也算进去，验收中途 ACS 被限额挡住（行为正确）；关掉 Edge 不会清掉出版商的机构登录 cookie，复验要在 `edge://settings/content/all` 删站点数据；网络不通（FlClash 规则）时 IdP 报 `ERR_CONNECTION_CLOSED`，扩展按总超时收场。

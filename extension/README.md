# PaperNest 下载助手（Edge 扩展）

在 PaperNest 的"协助下载"（`acquire assist`）会话里，用你自己 Edge 的登录状态，读出出版商页面声明的 PDF 地址并取回，交给本机的 PaperNest。你只需要在 Edge 里保持登录，必要时处理人机验证。

- 只支持 Edge（Chromium，Manifest V3）。不上架商店，用开发者模式加载。
- 只在**本次协助会话**里、由 `doi.org/<清单里的 DOI>` 跳转来的标签页上工作；会话之外什么都不做。
- 纯 JavaScript，没有构建步骤，没有 npm 依赖。

## 安装与配对

1. 终端运行 `papernest acquire extension path`，记下显示的目录。
2. Edge 打开 `edge://extensions`，打开"开发人员模式"，点"加载解压缩的扩展"，选上一步的目录。
3. 在 PaperNest 设置 → 浏览器扩展里点“重新配对”（或终端运行 `papernest acquire extension pair`），记下**只显示一次**的配对令牌与端口。
4. 在扩展的"选项"页粘贴令牌、确认端口，点"测试连接"。显示"已配对（软件未在等待）"即成功（接收端只在 `acquire assist` 运行期间监听）。

选项页还可以切换取法（`download` 交给浏览器下载到下载目录的 `PaperNest/` 子文件夹（默认）/ `fetch` 后台直接取（实测带不上出版商会话，备用））、清除配对，以及授权扩展在其他出版商网站上工作。`download` 取法会等浏览器下完并确认是 PDF 才交给软件；下载失败的网页文件（.htm）留在 下载\PaperNest\，可自行删除（扩展不会读取或删除任何下载文件）。

## 工作方式

1. 你运行 `papernest acquire assist … --apply`，软件在本机 `127.0.0.1` 开接收端并打开各篇的 `doi.org` 链接。
2. 扩展向接收端确认这篇在本次会话清单里，落地页加载完成后读取页面 HTML 文本，判断是否人机验证、登录页、无权限页。
3. 正常页面：向软件申请通行（节奏与额度由软件裁定），然后最多请求两个地址（页面声明的 `citation_pdf_url`、出版商规则的模板地址），第一个是 PDF 的交给软件。
4. 遇到人机验证：立即停手、通知你，由你在页面里处理；超时则整批暂停。遇到登录页：未启用自动登录时同样停手通知；启用后走下面"自动登录"一节。

## 自动登录学校账号（阶段 10d，规格 `docs/specs/08c-autologin.md`）

每次关掉 Edge 后出版商的机构登录会失效。在 PaperNest 设置里配好学校认证主机、IdP 的 entityID 并把账号密码存进系统凭据库后，协助下载遇到"要登录 / 无权访问"的落地页时，扩展可以代你走一遍机构登录，再回到出版商页面接着下载。

1. 在 PaperNest 设置 → 浏览器扩展 → "自动登录学校账号"填认证主机、entityID、账号密码并启用。账号密码只存在系统凭据库，**扩展不保存、选项页也没有账号密码输入框**。
2. 在扩展选项页的"学校认证主机"里填同一个主机名，点"授权该网站"（Edge 弹出权限确认）。没授权时扩展不会在认证页上动作，只通知你去授权。
3. 运行协助下载。流程：落地页判为要登录或无权访问 → 向接收端 `POST /v1/login/begin`，拿到出版商的直达登录地址（接收端按出版商规则拼好，扩展用 `ssoUrlAllowed` 再校验一遍：https、无端口、主机在该出版商规则内）→ 把**这个被跟踪的标签页**导过去 → 途经出版商 SSO、学校 IdP 时什么都不做 → 到达认证主机后先只读检查页面（是否有登录表单、图形验证码、二次验证）→ 没有验证码才向接收端取一次凭据，填写并提交一次 → 回到出版商页面后报告成功，按原流程取 PDF。
4. 页面出现验证码或二次验证：扩展不填、不识别，通知你在该页自己完成，完成后自动继续。账号或密码被拒（提交后仍停在登录表单）：本次会话不再自动提交，整批暂停，设置页留提醒。

自动登录只在协助下载会话里、只对被跟踪的标签页、只在你授权的学校认证主机上发生。

## 不做的事

扩展只做上面写的事，下列做法一概不用（每条都有静态扫描或单元测试，`test/static.test.js`、`test/autologin.test.js`）：

- 不伪装：不改 User-Agent、请求头指纹、`navigator.webdriver`。
- 不过验证码：不点、不填、不识别验证码控件；判为人机验证后不再取 PDF；学校认证页出现图形验证码或二次验证时停手，等你完成。
- 只在学校认证主机上填写：认证主机必须与配置逐字相等（https、无端口）；注入脚本一律绑定到触发它的文档（`documentIds`），其他任何站点都不填写、不提交。
- 账号密码不落地：只在一次函数调用的局部变量里经过，不写 `storage`、日志、通知、report；`password`、`.value =`、`requestSubmit`、`dispatchEvent` 只出现在 `lib/login_inject.js`，该文件没有 `storage`、`fetch`、`console`、`sendMessage`。
- 只点一个按钮：全扩展唯一的 `.click(` 在 `lib/login_inject.js`，对"登录"这一个按钮点一次；`auto` 下候选 0 个或多个、`click` 下选择器匹配 0 个或多个都不点；`dispatchEvent` 只派发 `input`、`change`。
- 只在登录流程里导航，且只导到接收端给的、校验过的地址：`tabs.update`、`tabs.reload` 只出现在 `lib/autologin.js`；仍不 `tabs.create`、不 `windows.create`、不改 `location`。
- 失败不重试：一次登录至多提交一次；失败后同会话不再自动登录。
- 不读 cookie 与浏览数据：不申请 `cookies`、`history`、`tabs`、`webRequest` 等权限；清单权限白名单不变，认证主机靠 `optional_host_permissions` 由你在选项页授权。
- 不批量爬目录：每篇至多 2 次 PDF 请求。
- 不在会话外工作：没有会话、DOI 不在清单、该篇已不是待取状态时什么都不做。
- 不绕过节奏与限额：未拿到软件的通行许可不请求；被告知停止后不再申请。

若某出版商只能靠上述手段才能取到 PDF，就不支持它，回到你手动点下载（PaperNest 照常接住）。

## 开发

```
node --test "extension/test/*.test.js"
```

测试不开浏览器、不联网；认证页用 `test/dom_stub.js`（极简 DOM 替身）读 `tests/fixtures/browser/login/*.html`。与软件之间的协议见 `docs/specs/08b-extension.md` 第 3.3 节。

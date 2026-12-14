# 登录页样例（阶段 10d）

虚构的"示例大学"统一认证页，认证主机 `auth.example.edu.cn`，不含任何真实学校名、主机或学号。
扩展的 `login_inject.test.js` 用 Node 里的极简 DOM 替身读取这些页面（不执行脚本），验证找框、找按钮与四个布尔判定。
结构依规格 `docs/specs/08c-autologin.md` 第 11.4 节。

| 文件 | 结构 |
|---|---|
| `spa_click.html` | 单页应用：账号框、密码框在表单内，`type=button` 的"登录"在表单外一层；右栏常驻扫码区与"刷新二维码" |
| `auto_far_button.html` | "登录"按钮在表单外第 4 层 |
| `auto_two_buttons.html` | 同一层有"登录"和"Login"两个按钮 |
| `plain_form.html` | 传统表单，`<button type=submit>` 在表单内 |
| `captcha.html` | 账号密码之外有验证码输入框与验证码图片 |
| `second_factor.html` | "请输入短信验证码"与动态码输入框 |
| `error.html` | 表单加"用户名或密码错误"提示 |
| `two_passwords.html` | 两个可见密码框（改密页） |
| `no_form.html` | 只有扫码区 |
| `click_ambiguous.html` | 两个同 class 的按钮（`.go-btn`） |
| `late_render.html` | 500 ms 后才插入表单 |

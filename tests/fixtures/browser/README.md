# 浏览器页面测试样例

本目录的 HTML 页面全部为虚构，仅供单元测试读取，不对应任何真实出版社或文献。

用途：`detect_challenge`（人机验证识别）、`extract_pdf_meta`（citation_pdf_url 提取）以及拒绝标记（无权限、需登录）的单测。

- `landing_meta_relative.html`：相对路径的 citation_pdf_url。
- `landing_meta_absolute.html`：绝对 URL，属性顺序与大小写不规则，测容错解析。
- `landing_no_meta.html`：无 citation 元数据，仅有 PDF 下载按钮。
- `challenge_*.html`：Cloudflare、reCAPTCHA、hCaptcha、Turnstile、PerimeterX 及出版社异常流量拦截页。
- `denied_institution.html`：无访问权限页；`login_required.html`：需登录页。
- `article_mentions_captcha.html`：反例，正文只是讨论 CAPTCHA，不应判为人机验证页。

DOI 前缀 `10.5555` 为虚构，域名 `*.example-chem.test` 与出版社名称均为示例。

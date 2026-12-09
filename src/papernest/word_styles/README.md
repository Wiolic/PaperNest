# 内置 CSL 样式

本目录的 `*.csl` 随 PaperNest 一起打包，供 Word 引用渲染使用（`services/word/render.py`）。

- 来源：<https://github.com/citation-style-language/styles>
- 固定提交：`24d8c63b2e9b38bddc3eced98b9f79e0d6943ff6`
- 许可：各样式均为独立样式（independent style），采用 Creative Commons Attribution-ShareAlike 3.0（CC BY-SA 3.0）。作者与贡献者署名见各文件 `<info>` 段。
- 本目录文件保持上游原样，不做修改；需要改样式请放到用户自定义目录（`[word] csl_dir`），同名时用户的优先。唯一例外见下方"改动"。
- 已删除 `angewandte-chemie`：上游该样式已改为 Chicago 式全刊名带标题，与 Angewandte 投稿格式不符。需要的话自备一份放进用户自定义目录。

| id（文件名去扩展名） | 显示名 | 类别 |
|---|---|---|
| `american-chemical-society` | ACS | 编号 |
| `nature` | Nature | 编号（上标） |
| `elsevier-with-titles` | Elsevier（带标题） | 编号 |
| `ieee` | IEEE | 编号 |
| `china-national-standard-gb-t-7714-2015-numeric` | GB/T 7714—2015 顺序编码 | 编号 |
| `china-national-standard-gb-t-7714-2015-author-date` | GB/T 7714—2015 著者-出版年 | 作者-年份 |
| `apa` | APA 7 | 作者-年份 |

## 改动

两份 GB/T 7714—2015 样式（`china-national-standard-gb-t-7714-2015-numeric`、`china-national-standard-gb-t-7714-2015-author-date`）已启用样式自带的英文 layout：上游把 CSL-M 的 `<layout … locale="en">` 注释掉了（注释里写"取消这部分注释可以开启 CSL-M 的多语言功能"），这里只取消了这些注释（numeric 的文献表 1 处，author-date 的正文与文献表共 2 处），别的一字未改，目的是让英文文献写 `et al.`、中文文献写"等"。这是演绎作品，许可仍为 CC BY-SA 3.0。`render` 按条目语言在各 layout 变体的输出里挑（规格 10 第 3.3a 节）。

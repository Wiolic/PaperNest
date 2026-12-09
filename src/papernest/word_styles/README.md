# 内置 CSL 样式

本目录的 `*.csl` 随 PaperNest 一起打包，供 Word 引用渲染使用（`services/word/render.py`）。

- 来源：<https://github.com/citation-style-language/styles>
- 固定提交：`24d8c63b2e9b38bddc3eced98b9f79e0d6943ff6`
- 许可：各样式均为独立样式（independent style），采用 Creative Commons Attribution-ShareAlike 3.0（CC BY-SA 3.0）。作者与贡献者署名见各文件 `<info>` 段。
- 本目录文件保持上游原样，不做修改；需要改样式请放到用户自定义目录（`[word] csl_dir`），同名时用户的优先。

| id（文件名去扩展名） | 显示名 | 类别 |
|---|---|---|
| `american-chemical-society` | ACS | 编号 |
| `nature` | Nature | 编号（上标） |
| `angewandte-chemie` | Angewandte / Wiley-VCH | 编号 |
| `elsevier-with-titles` | Elsevier（带标题） | 编号 |
| `ieee` | IEEE | 编号 |
| `china-national-standard-gb-t-7714-2015-numeric` | GB/T 7714—2015 顺序编码 | 编号 |
| `china-national-standard-gb-t-7714-2015-author-date` | GB/T 7714—2015 著者-出版年 | 作者-年份 |
| `apa` | APA 7 | 作者-年份 |

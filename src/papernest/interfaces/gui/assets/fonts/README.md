# 界面字体

用户 2026-12-11 定：拉丁文字一律 **Inter**，**Unbounded** 只用于 "PaperNest" 字标；中文不打包，
用系统的 Microsoft YaHei UI（Windows）/ PingFang SC（macOS）。两者均为 SIL OFL 1.1，许可证随附。

| 文件 | 来源 | 处理 |
|---|---|---|
| `Inter-Regular.ttf` `Inter-Medium.ttf` `Inter-SemiBold.ttf` | github.com/google/fonts `ofl/inter/Inter[opsz,wght].ttf`（sha256 `29160a80…9031`） | fontTools `varLib.instancer`：wght=400/500/600，opsz=14，`--update-name-table` |
| `Unbounded-SemiBold.ttf` | github.com/google/fonts `ofl/unbounded/Unbounded[wght].ttf`（sha256 `323b511b…3c3f`） | 同上，wght=600 |
| `Inter-OFL.txt` `Unbounded-OFL.txt` | 同目录的 `OFL.txt` | 原样 |

用静态字重而不用可变字体：Qt 在 Windows 上对可变字体的字重选择偶尔不准。
`theme.load_fonts()` 启动时加载本目录下全部 `.ttf`/`.otf`；缺文件时退回系统字体。

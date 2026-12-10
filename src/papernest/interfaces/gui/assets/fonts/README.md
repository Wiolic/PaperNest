# 界面字体

规格 10c 第 3.1 节：Sora（拉丁正文、数字）与 Unbounded（大标题）随程序打包，均为 SIL OFL 1.1。

放法：把 `Sora-*.ttf`、`Unbounded-*.ttf`（可变字体或各字重静态文件均可）与各自的 `OFL.txt`
（改名为 `Sora-OFL.txt`、`Unbounded-OFL.txt`）放在本目录。`theme.load_fonts()` 启动时加载
本目录下全部 `.ttf`/`.otf`；缺字体时退回系统字体，界面照常可用。

中文字体不打包，用系统的 Microsoft YaHei UI（Windows）/ PingFang SC（macOS）。

# AI Puzzle Bench · 大模型推理评测系列

用固定题库、可调 Token 预算和本地判分，对比大模型的数学与逻辑推理表现。

| 项目 | 任务 | 启动命令（进入子目录后执行） | 端口 |
|---|---|---|---|
| [01 数字组合计算](01-number-combo/) | 用给定数字构造目标值，每个数字恰好使用一次 | `uv run python src/web_bench.py` | 8766 |
| [02 扫雷推理](02-minesweeper/) | 判断指定格必为雷、必安全或信息不足 | `uv run python src/minesweeper_web.py` | 8767 |

两个项目可以分别下载运行。安装 uv 后，在对应目录将 `.env.example` 复制为 `.env`，填写模型配置。调用在线模型可能产生费用。各项目独立保存题库和评测报告。

在任一项目目录运行 `uv run python -m unittest discover -s tests` 可执行本地测试。

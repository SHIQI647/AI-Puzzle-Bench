# AI Puzzle Bench · 大模型推理评测系列

同样的 Token 预算下，模型能解出多少道数学题？当线索不足时，它能否识别出哪些格子无法确定？

AI Puzzle Bench 用两款小游戏测试这两种能力。每个项目都带有独立的 Web 控制台、固定题库和本地判分器，无需另一个模型裁判。你可以逐题查看模型回答，也可以对比不同预算下的正确率和 Token 消耗。

| 项目 | 示例任务 | 本地判分方式 |
| --- | --- | --- |
| [01 数字组合计算](01-number-combo/README.md) | 用 3、3、8、8 算出 24 | 检查数字使用次数和运算符，用精确分数计算结果 |
| [02 扫雷推理](02-minesweeper/README.md) | 标出必安全、必有雷和无法确定的格子 | 枚举符合可见线索的布雷方案，逐格核对 |

例如，第一题的一种解法是 `8 / (3 - 8 / 3) = 24`。扫雷则要求模型保留不确定性。如果一个格子在不同的可行方案中既可能安全也可能有雷，只有回答 `?` 才得分。

## 快速开始

准备 Git、Python 3.9 或更高版本和 [uv](https://docs.astral.sh/uv/)。两个子目录分别管理依赖，首次运行时 uv 会安装依赖。

```sh
git clone https://github.com/SHIQI647/AI-Puzzle-Bench.git
cd AI-Puzzle-Bench
```

### 先试一道题，无需 API 密钥

```sh
cd 02-minesweeper
uv run python src/minesweeper.py --difficulty medium --seed 42
cd ..
```

终端会显示盘面和标准答案。固定种子可以重复生成这道题，方便对照推理过程。

### 启动 Web 控制台

从仓库根目录选择一个项目运行。要同时打开两个控制台，请分别使用两个终端。

**数字组合计算** · [打开本地控制台](http://127.0.0.1:8766)

```sh
cd 01-number-combo
uv run python src/web_bench.py
```

**扫雷推理** · [打开本地控制台](http://127.0.0.1:8767)

```sh
cd 02-minesweeper
uv run python src/minesweeper_web.py
```

### 接入模型

在所选项目的子目录中，将 `.env.example` 复制为 `.env`，填写以下变量并重启控制台。两个项目分别读取自己的配置。

| 变量 | 用途 |
| --- | --- |
| `ARK_API_KEY` | 模型服务商提供的 API 密钥 |
| `LLM_BASE_URL` | OpenAI 兼容接口的基础地址，默认使用火山方舟 |
| `LLM_MODEL` | 单个模型 ID 或推理接入点 |
| `LLM_MODELS` | 批量评测的模型列表，格式见配置模板 |

在线评测会将题目发送给所选服务商，可能产生费用。建议先用一个模型和小题库确认配置。请勿分享 `.env`、`data/model_endpoints.local.json` 或未经检查的调用日志。

## 如何比较模型

1. 固定题库、Token 预算、思考模式和尝试次数。比较多个模型时，使用相同的题目集合。
2. 先看整题正确率，再核对逐题记录中的截断、超预算和接口错误。扫雷还可以查看模型把不确定格误判为安全的次数。
3. 保留题库版本和运行参数。数字组合的 Web 记录保存在 `01-number-combo/outputs/web_reports/`，扫雷报告保存在 `02-minesweeper/outputs/minesweeper_reports/`。

## 本地测试

在任一项目子目录中运行以下命令，检查该项目的求解和判分逻辑。

```sh
uv run python -m unittest discover -s tests
```

## 贡献与许可

欢迎提交 [Issue](https://github.com/SHIQI647/AI-Puzzle-Bench/issues) 或 Pull Request。报告判分问题时，请附上题面、模型回答和预期结果，并移除敏感信息。

本项目采用 [MIT 许可证](LICENSE)。Copyright © 2026 SHIQI647.

# AI Puzzle Bench 02 · 扫雷推理

安装 uv，复制 `.env.example` 为 `.env` 并填写模型配置。运行 `uv run python src/minesweeper_web.py` 打开控制台。


在 24 点之外新增的纯文本推理测试：只看当前已揭示的数字，给每个问号格分类。

- **S**：在所有符合可见数字的布雷方案中都安全
- **M**：在所有符合可见数字的布雷方案中都有雷
- **?**：有些方案有雷、有些方案安全，现有信息无法确定

首版不提供总雷数，不设旗帜，也不要求连续点击。按从上到下、从左到右的顺序，
只填写问号格，用空格分隔。例如大纲示例：

```text
行\列  1  2  3
  1    ?  ?  ?
  2    1  1  ?
标准答案：? ? S S
```

左下与中下的 1 已经满足，第三列两格必安全；前两格无法区分谁是雷，所以是 `?`。
判分只依据“所有与可见数字相容的布雷方案”，**不依据隐藏棋盘**：即使模型猜中实际
布雷，只要该格逻辑上不能唯一确定，就必须标 `?`，否则判错。

### 运行

```bash
# 随机出一道扫雷题，打印盘面、问号顺序和逻辑标准答案
uv run python src/minesweeper.py --difficulty medium --seed 42
uv run python src/minesweeper.py --difficulty hard --show-prompt

# 生成/查看题库（demo 1 题、quick 5 题、standard 20 题）
uv run python src/minesweeper_bank.py
uv run python src/minesweeper_bank.py --force
uv run python src/minesweeper_bank.py --quick 5 --standard 20 --seed-base 20261213

# 模型评测：默认读取 .env 的 LLM_MODELS，每题单次作答、本地判分
uv run python src/minesweeper_bench.py --preset quick
uv run python src/minesweeper_bench.py --preset standard \
  --models doubao-seed-2.0-mini,deepseek-v4.1-flash \
  --budgets 1024,2048 --workers 4 --timeout 600

# 只打印题面和标准答案，不调用模型
uv run python src/minesweeper_bench.py --preset demo --dry-run

# Web 控制台（选模型/题集/预算，实时进度、逐题盘面、历史批次）
uv run python src/minesweeper_web.py            # http://127.0.0.1:8767
uv run python src/minesweeper_web.py --port 9000 --no-open
```

Web 控制台与 24 点控制台（`web_bench.py`，端口 8766）并行运行、互不影响。
扫雷页面的「逐题」会把每个模型的 S/M/? 分类画回盘面，错误格标红；「历史分析」
读取 `outputs/minesweeper_reports/` 里的批次，可按批次回看排名和逐题结果。

结果写入 `outputs/minesweeper_reports/`：

| 文件 | 说明 |
|---|---|
| `run_*.jsonl` | 逐题结果（模型、答案、判分、token、盘面） |
| `run_*.summary.json` | 配置、排名、分类命中率、误判安全次数 |
| `run_*.calls.jsonl` | 每次模型调用的完整请求/回复日志 |
| `report_*.html` | 可读报告：排名、逐题矩阵、每题盘面与各模型作答 |

### 判分与指标

- **整题通过**：所有问号格的分类都正确。答错、格式错误、截断、超预算都计为失败；
  接口异常单列，不进入共同题交集。
- **按类别命中率**：分别统计真实类别为 S / M / ? 的格子答对比例。
- **误判安全**：真实不是 S 却答成 S 的次数；其中「真实为 ? 却答 S」单列为
  `ambiguous_as_safe`，用来观察模型是否倾向于猜安全。
- **排名**：正确率 → 平均尝试次数 → 总 token；不把耗时放进排名。
- 主榜每题只请求一次、不提供反馈；题库保存种子和生成器版本，可复现。

### 出题

从随机布雷局面出发，随机揭示一部分安全格，再用本地逻辑求解器计算每个问号格的
S/M/?。按棋盘大小、雷数、揭示数、确定/不确定格比例分层：

- `easy`：3×3，确定格比例高；
- `medium`：3×3 或 4×4，三类格子都出现；
- `hard`：4×4、4×5 或 5×5，不确定格比例更高。

生成时会丢弃数字矛盾、枚举量过大、缺少 S/M/? 类别的局面。求解器按线索连通分量
枚举所有相容布雷方案；某格在所有方案中都安全才标 S，都有雷才标 M，两种情况都
存在才标 ?。当前只实现了扫雷；关灯、图着色、背包尚未开始。



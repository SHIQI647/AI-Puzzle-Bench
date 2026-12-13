# AI Puzzle Bench 01 · 数字组合计算（24 点）

一个本地运行的 24 点（数字组合）游戏，核心特色是**内置大模型 AI 挑战**：让大模型做题，本地严格校验，并可实时查看 AI 的深度思考过程与 token 消耗。

## 功能

- **随机出题**：指定数字个数（3~6 个）、范围与目标，自动重摇保证有解
- **全部解法**：本地求解器按表达式树去重，展示和导出时再按算式文本去重，可设解法上限提前停止搜索
- **AI 挑战**：调用大模型（OpenAI 兼容接口，默认火山方舟）给出算式
  - 算式严格校验：数字必须恰好用完、运算符合法、结果精确等于目标（`Fraction` 精确分数运算，无浮点误差）
  - 提示词允许模型在确认无解时只回复「无解」；本地求解器会复核——本题有解却回答无解记为答错，本题确实无解才判对
  - 答错自动把错误反馈给模型重试，可设最大尝试次数
  - UI 底部展示每次请求的**深度思考过程**与 **token 用量**（输入/输出/思考分项）
  - 可切换**模型**（下拉框 13 个预设，含 MiniMax-M4 和 GLM-5.4）、开关**深度思考**、设置**输出上限**
- **题库管理**：维护常用题目集合（持久化到 `data/question_bank.json`）
  - 支持**添加单道题目**（数字 + 目标）、随机批量加题（自动保证有解）、删除/清空
  - **导入 / 导出 JSON**，方便分享与备份
- **批量测试**：题库 × 多个模型一键开测
  - 模型多选（默认全选），可选**并行测试**（多线程，快）或**非并行顺序测试**（稳）
  - 每题尝试次数可调，确定性进度条实时显示进度
  - 测试结束自动生成 **HTML + PDF 双格式报告**（`outputs/reports/` 目录）：模型战绩汇总（排名/正确率/平均尝试次数/总 Token/平均 Token 每题/输入输出 Token 分项/调用错误数）+ 逐题明细（每题显示各模型的算式、尝试次数与 token 消耗）
  - 按共同题正确率排名，正确率相同并列，另列尝试次数与 Token。单次截断或超预算均判负。
- **一键全模型命令行测试**：`run_all_models_test.py` 自动读取 `.env` 的 `LLM_MODELS` 全部模型跑完整题库并出报告，无需打开 UI
- **组合统计**：统计范围内所有数字组合的可解比例

## 规则与例题

所有模型使用同一套规则和 system prompt：

- 每个给定数字**必须且只能使用一次**，不可拆分、不可重复。
- 只允许 `+ - * /` 和圆括号，禁止 `^`、`√`、`!`、`%`、`÷`、`×`、小数、数字拼接等写法。
- 允许中间分数或负数，最终结果必须**精确等于**目标，不能约等于。
- 有解时只输出一行算式本身；确认无解时只输出「无解」。
- 每个请求的用户消息都会带上本次 `max_tokens` 上限；**思考过程也计入该上限**，超出会判超预算失败，提示词会要求模型控制思考长度。

参考例题（刻意避开当前题库，避免泄题）：

| 数字 | 目标 | 示例解 | 说明 |
|---|---|---|---|
| 2 5 7 | 24 | `2*(5+7)` | 先加后乘 |
| 4 4 7 | 24 | `4*7-4` | 先乘后减 |
| 3 4 4 8 | 24 | `8*(3+4-4)` | 同一数字先加后减抵消 |
| 4 4 10 10 | 24 | `(10*10-4)/4` | 括号改变运算顺序 |
| 3 3 7 7 | 24 | `7*(3+3/7)` | 允许中间分数 |
| 1 3 4 6 | 24 | `6/(1-3/4)` | 分母本身是分数 |
| 1 1 1 1 | 24 | `无解` | 确认无解时只回复「无解」 |

错误示例：`2*(5+7)=24`（不能带等号和结果）、`2*7`（数字 5 没用上）、`5*5-2+7`（数字 5 被用了两次）、`2*5+7`（结果是 17，不等于 24）。

Web 控制台侧边栏「规则与提示词」可以直接查看规则、例题和完整 system prompt。

## 标准测试和历史分析

运行 `uv run python src/web_bench.py`，在「题目」选择「标准对比」。原来的热身题仍是默认选择，避免意外增加请求。标准 20 题包含 3 道简单题、7 道中等题、7 道困难题和 3 道极难题。前 17 题参考本地不同设置下的历史单次答对和答错记录，最后三题主要依据解数和少量样本，分组不保证固定通过率。easy10 已更换原来与第 4 题重复的第 9 题。主库和原始报告不变。

选择「历史分析」可直接浏览本地已有的 Web 快测，无需发起模型请求。点选热力图格子查看题目、回答及消耗，切换关注模型查看预算曲线和平均总消耗散点图，底部条形图展示全量未通过原因。选择两个或更多数值预算（如 `512,1024,2048`）可在一次运行中比较趋势。曲线优先使用本批次，缺失档位取设置、提示词、判题版本相符且包含对应题号和相同输入的最近批次。不把不限档当作零预算。读取 `outputs/web_reports/` 顶层有明细的批次，旧报告保留原判题状态，仅重新统计排名。

**判分。** 单局、批量、Web 和稳定性测试共用 `src/grading.py`。仅忽略回复首尾空白。单行算式只接受十进制整数、二元四则运算与圆括号，另支持严格的「无解」。输出明细中的 `math_ok`、`format_ok`、`budget_ok` 分别记录数学、格式和预算，无法判断或不适用时为 null。主状态优先级为截断、超预算、格式错误、数学错误、通过。只有后两种错误允许反馈重试。桌面端预算留空采用环境配置，填 0 为不限。

**排名。** 各预算档分别计算有效参评模型的作答题号交集。截断、超预算、格式错误和数学错误均算作答。中断或调用失败的题不进交集，没有可用回答、参数不兼容或没有共同题的模型单列。正确率相同并列，同行按平均尝试次数和共同题 Token 排序。共同题指标不含额外作答，`all_solved`、`completed` 和 `all_tokens` 保留全部表现和已记录消耗。Web 顶栏为全量统计。批量报告中总 Token 为全部消耗，平均值与输入输出分项按共同题计算。

**离线测试。** 在项目根目录执行 `uv run python -m unittest discover -s tests -v`。题库体检中的 `solution_count` 为内部树计数，`display_count` 为不同算式文本数。自定义题和导入题目按排序后的数字和约分后的目标去重，首次出现的顺序与备注优先。

## 文件结构

```
01-number-combo/
├── src/                  # 全部 Python 源码
├── data/                 # 运行时题库 + 本地模型接入配置
├── outputs/              # 所有运行产物（报告 / 日志 / 探测结果）
├── web/                  # Web UI 静态文件
├── docs/                 # 方案与说明文档
├── assets/               # 图片素材
├── archive/              # 历史题库变体与解法 / 无解组合记录
├── README.md
├── .env / .env.example
├── pyproject.toml / uv.lock
└── .venv/
```

脚本通过 `Path(__file__).resolve().parent.parent` 定位项目根目录，因此**请在项目根目录运行**（`uv run python src/xxx.py`）；不要把脚本单独移出 `src/`，否则相对路径会失效。

### 源码（src/）

| 文件 | 说明 |
|---|---|
| `ui.py` | Tkinter 图形界面（入口） |
| `number_game.py` | 求解器核心：穷举所有解、判定有解、随机出题 |
| `ai_play.py` | AI 对局逻辑：提示词、算式提取、严格校验、多轮重试 |
| `llm_request.py` | LLM 请求层：OpenAI 兼容 chat/completions 调用、重试、thinking 容错 |
| `question_bank.py` | 题库管理：增删、导入导出、持久化（`data/question_bank.json`） |
| `batch_test.py` | 批量测试：题库 × 多模型，支持并行/顺序两种模式，逐组合记录 token（总/输入/输出） |
| `report.py` | 测试报告：生成 HTML + PDF（`outputs/reports/`） |
| `run_all_models_test.py` | 命令行一键测试：`.env` 中 `LLM_MODELS` 全部模型 × 完整题库，自动出报告（原始结果同时存为同名 `.json`） |
| `patch_failed_combos.py` | 修补测试：只重测报告中网络失败的组合（可加大超时），修补后重新生成报告，免整批重跑 |
| `web_bench.py` | **Token 预算快测 Web 控制台**（标准库 HTTP 服务，无需额外依赖；按题分轮、轮内并发） |
| `bench_core.py` | 快测核心：题集、接口调用与参数降级、失败分类、按预算档汇总 |
| `call_log.py` | 每次模型调用的追加日志（JSONL，线程安全，逐条 flush） |
| `probe_params.py` | 参数能力探测：逐模型测试 `thinking` / `reasoning_effort` / 采样参数是否被接口接受 |
| `update_capabilities.py` | 把探测结果写回 `.env` 的自动能力块（不改 `LLM_MODEL` / `LLM_MODELS`） |
| `stability_test.py` | 稳定性测试：同一模型 × 同一套题重复 N 次，统计正确率波动、答案一致性、token 波动 |
| `check_questions.py` | 题库体检：穷举每道题，确认有解、解数与备注一致、打印出的算式能重新校验 |
| `stats.py` | 组合可解率统计 |

### 数据（data/）

| 文件 | 说明 |
|---|---|
| `question_bank.json` | 运行时题库（UI 与批量测试直接读取） |
| `probe_questions.json` | 快测预置题集（标准对比 20 题、热身 6/8 题、快速 8/12 题、预算 6/10 题、完整 10/22 题、自定义） |
| `model_endpoints.local.json` | 每模型独立 Base URL / API Key（Web「接入设置」生成，已 gitignore，绝不提交） |

### 输出（outputs/）

| 目录 / 文件 | 说明 |
|---|---|
| `reports/` | 批量测试报告（`reports/archive/` 存早期报告） |
| `web_reports/` | Token 快测运行结果（`.jsonl` 明细 + `.summary.json`；`archive/` 存早期运行） |
| `stability_reports/` | 稳定性测试结果（`.jsonl` 明细 + `.json` 汇总） |
| `logs/` | 历史运行日志；批量/修补/单局的**逐次调用日志** `calls_*.jsonl`、`results_*.jsonl`、`patch_calls_*.jsonl`、`play_calls_*.jsonl` |
| `params_probe.jsonl` | `probe_params.py` 的能力探测输出（自动生成） |
| `question_audit.json` | `check_questions.py` 的题库体检输出（自动生成） |

### 其他目录

| 目录 | 说明 |
|---|---|
| `web/` | Web UI 静态文件（24 点：`index.html` / `style.css` / `app.js`） |
| `docs/` | 方案与说明文档 |
| `assets/` | 图片素材（图标） |
| `archive/` | 历史题库变体（`question_banks/`）与解法、无解组合记录（`solutions/`） |

## 安装与运行

依赖管理使用 [uv](https://docs.astral.sh/uv/)，第三方依赖：`requests`（LLM 调用）、`reportlab`（PDF 报告；GUI 用的 tkinter 是 Python 标准库）。

```bash
# 1. 安装依赖（自动创建虚拟环境并按 uv.lock 精确安装）
uv sync

# 2. 配置 API Key
cp .env.example .env   # Windows: copy .env.example .env
# 编辑 .env，填入 ARK_API_KEY

# 3. 启动图形界面
uv run python src/ui.py
```

### 命令行用法

```bash
uv run python src/ai_play.py                 # 随机一局，让 AI 玩
uv run python src/ai_play.py 3 8 8 3         # 指定数字算 24
uv run python src/ai_play.py -n 5 -t 36      # 5 个数算 36
uv run python src/ai_play.py --rounds 5      # 连玩 5 局看战绩

uv run python src/number_game.py             # 求解器交互模式
uv run python src/number_game.py 3 8 8 3     # 列出 3 8 8 3 算 24 的全部解法
uv run python src/stats.py --list-fail       # 统计可解率并列出无解组合
uv run python src/check_questions.py         # 题库体检：有解 / 解数 / 示例解校验

# 一键全模型批量测试（LLM_MODELS 全部模型 × 题库全部题目，自动生成 HTML+PDF 报告）
uv run python src/run_all_models_test.py                 # 默认每题最多尝试 3 次，并行 6 线程
uv run python src/run_all_models_test.py --attempts 2    # 自定义每题尝试次数
uv run python src/run_all_models_test.py --workers 4     # 自定义并行线程数
uv run python src/run_all_models_test.py --sequential    # 顺序执行（不并行）

# 只重测报告中网络失败的组合（用更大超时），修补后重新生成报告
uv run python src/patch_failed_combos.py                 # 自动取 outputs/reports/ 最新结果 JSON
uv run python src/patch_failed_combos.py --timeout 600   # 慢思考模型解难题时单请求超时放宽到 600s

# Token 预算快测 Web 控制台（浏览器里选模型 / 多预算档 / 实时看排名）
uv run python src/web_bench.py                     # 打开 http://127.0.0.1:8766
uv run python src/web_bench.py --port 9000 --no-open

# 重新探测模型能力，并刷新 .env 的 LLM_MODELS_AVAILABLE / LLM_MODEL_CAPS_JSON
uv run python src/probe_params.py --workers 4
uv run python src/update_capabilities.py
```

### Token 预算快测（Web UI）

用于回答「在限定 token 下，哪个模型更强」：

- 模型多选（读取 `.env` 的 `LLM_MODELS`），可同时跑多个模型
- **按轮运行**：一轮 = 一道题。轮内所有已选模型（及所有预算档）并发跑完，本轮全部结束后才进入下一题；排名只在轮次完成时刷新，不掺入半成品
- **实时排行榜动画**：每轮结束刷新排行榜，位次变化用滑行动画 + ▲/▼ 标注；顶部轮次条显示当前题、第几轮和本轮状态
- **温度能力闸门**：不能按本次温度调用的模型（如锁定 1.0 的 `kimi-k3.1-pro`、不支持 `temperature` 的模型）会自动跳过，不参与本次对比；事件日志与汇总顶部会列出被跳过的模型及原因
- **系统提示词可见**：侧边栏「提示词」可展开查看本次所有模型共用的 system prompt，导出 JSON 也会带上
- **按模型独立接入**：右上角「接入设置」可给每个模型单独配置 Base URL / API Key；未配置的模型自动沿用 `.env` 全局值，后台列表只显示 Key 尾号
- 题集预置：`standard20` 标准对比，`warmup3` / `warmup4` / `warmupmix` 热身，`starter8` 入门，`easy4` / `easy10` 简单，`quick8` / `quick12` 快速摸底，`budget6` / `budget10` 预算对比，`full10` / `full22` 完整难题库，另可自定义
- 默认题集改为 `warmup4`（8 道高多解 4 数字题）；`warmup3` 是 6 道纯 3 数字题，`warmupmix` 是 3~4 数字混合
- **多档 `max_tokens`**（如 `512,1024,2048`），每个档位单独排名
- **不限 token 档**：填 `0` 或「不限」（也可直接点快捷按钮「不限」）。该档请求不传 `max_tokens`，由接口默认上限决定；不判「超预算」，但接口默认上限造成的 `finish_reason=length` 仍记为「截断」。若某个接口强制要求 `max_tokens`，该档会返回 400，此时请改用具体数值
- 可调温度、深度思考开关、思考强度（`reasoning_effort`）、思考预算、尝试次数、超时、并发（1~20，轮内生效）
- **深度思考=关 的公平口径**：统一发 `reasoning_effort=none`，开跑前对每个模型做一次极小请求预检；接口拒绝该参数、或返回后仍带思考 token 的模型直接剔除，不进入排名（事件日志与汇总顶部列出原因，预检记录也写入 calls 日志）
- **实时视图**：请求走 SSE 流式，运行中可在「实时」页逐模型看到思考过程滚动、思考/输出字数与 token 估算（`≈`，接口返回后结算为精确 usage）；顶部同时显示 QPS 级别的进行中请求数
- **强制中断**：点「强制中断」会立即断开所有在途 HTTP 流，不必等当前请求返回；未完成的组合记为「中断」，不算完成，不进入通过率分母，也不计入平均尝试次数
- 默认每题只请求 1 次；答错才按「尝试次数」重试并附带错误反馈
- 实时进度、逐题明细、事件日志；结果边跑边写入 `outputs/web_reports/run_*.jsonl`
- **每次模型调用自动保存**：`outputs/web_reports/run_*.calls.jsonl` 逐条追加，包含本次请求参数、完整 messages、模型回复/思考、usage、finish_reason、校验结果或错误；每条写完立即 flush，进程被杀也不丢已完成调用
- 失败分类：**答错 / 截断（`finish_reason=length`）/ 超预算 / 格式违约 / 调用失败 / 人工中断** 分开统计
- 并发/限流容错：429、5xx 与网络错误自动**指数退避重试**（最多 5 次，优先遵守 `Retry-After`），并发高时不会一次失败就直接记错
- **token 上限会写进提示词**：每个请求的用户消息都附带本次 `max_tokens`（含思考过程），并提示模型控制思考长度，避免超预算被判负
- **参数不静默降级**：对比模式（严格）下，若关键参数被 HTTP 400 拒绝，该模型会被当场剔除，不会带着默认思考/默认采样混进排名；CLI 旧入口仍保留逐项降级行为
- 按同预算的共同作答题计算通过率，详见下文。单次截断或超预算立即结束该题，不累计前次尝试的输出判罚。

#### 逐次调用日志

每次模型尝试都会追加一行 JSONL，**写完立即 flush**，进程被杀也不会丢已完成调用：

| 入口 | 调用日志 |
|---|---|
| Web 快测 | `outputs/web_reports/run_*.calls.jsonl` |
| 命令行批量 | `outputs/logs/calls_*.jsonl`，组合结果 `results_*.jsonl` |
| 稳定性测试 | `outputs/stability_reports/*_sweep_*.calls.jsonl` |
| 修补测试 | `outputs/logs/patch_calls_*.jsonl` |
| Tkinter 单局 | `outputs/logs/play_calls_*.jsonl` |

主要字段：`run_id / attempt / model / budget / unlimited / q_index / numbers / target / request / messages / response / parsed_expr / check / elapsed / error`。底层 HTTP 自动重试（429/5xx/网络错误）算同一次尝试，不单独拆条。

### 稳定性测试

同一模型、同一套题、独立重复多次，看结果是否稳定：

```bash
# 5 次重复，高温（更容易暴露采样波动）
uv run python src/stability_test.py --model GLM-5.3 --preset quick8 --reps 5 --temperature 1.0

# 一次跑多个温度，自动输出温度对比
uv run python src/stability_test.py --model GLM-5.3-Flash --preset budget6 --reps 4 \
  --temperature 0.2,0.7,1.0 --budget 8192

# 换题集 / 换预算
uv run python src/stability_test.py --model Doubao-Seed-2.0-mini --preset budget6 --reps 5 --budget 512

# 不限 token（请求不传 max_tokens，由接口默认上限决定）
uv run python src/stability_test.py --preset full10 --reps 5 --budget 0
```

`--temperature` 支持逗号分隔多个值；每个温度单独生成汇总，并额外写一份
`temperature_comparison_*.json`。

温度能力闸门：如果模型不能自由调温（见 `.env` 的 `LLM_MODEL_CAPS_JSON`），
- 温度锁定在某个值（如 `kimi-k3.1-pro` 锁定 1.0）：自动改用锁定值；请求了多个温度时**跳过温度对比**，只跑锁定值；
- 完全不支持 `temperature`：请求多个温度会直接报错；只测一个温度时不传该参数，使用模型默认采样。
这样不会用一串 400/调用失败刷出没有意义的“温度对比”。

每次重复都是独立请求、**每题只尝试 1 次**、不共享上下文。汇总区分四类：

- **完全稳定**：每次都做对，且算式一致
- **能力稳定，答案变化**：每次都做对，但用了不同解法
- **不稳定，时对时错**：同一道题有时对有时错
- **稳定失败**：每次都做不对
- **预算不足，全部截断/超预算**：`finish_reason=length` 或单次输出超过 `max_tokens`，不能当作能力失败
- **预算边缘，截断/超预算干扰**：有时对、有时被截断或超预算，先把预算调大再判断稳定性

结果写入 `outputs/stability_reports/`（`.jsonl` 明细 + `.json` 汇总）。

## 配置说明

所有配置放在项目根目录 `.env`（参考 `.env.example`），优先级：环境变量 > `.env`：

| 变量 | 说明 | 默认 |
|---|---|---|
| `ARK_API_KEY` | 全局默认 API Key（必填；可被每模型独立配置覆盖） | — |
| `LLM_MODEL` | 默认模型 ID 或接入点 `ep-xxxx` | — |
| `LLM_MODELS` | 各入口共用的模型列表，逗号分隔。相同 ID 忽略大小写去重，DeepSeek-V4.1-Flash 和 Economy 同时出现时优先保留标准版。修改后重启相应进程并刷新页面 | 程序内置列表 |
| `LLM_MODELS_AVAILABLE` | 探测中 baseline=200 的模型清单（自动生成） | 同 `LLM_MODELS` |
| `LLM_MODELS_UNAVAILABLE` | 探测中 404 的模型（自动生成） | 空 |
| `LLM_MODEL_CAPS_JSON` | 每个模型的参数能力 JSON（思考开/关、预算、effort、温度限制等） | — |
| `LLM_BASE_URL` | 全局默认接口地址（可被每模型独立配置覆盖） | `https://ark.cn-beijing.volces.com/api/v3` |
| `LLM_THINKING` | 深度思考开关 `enabled` / `disabled` | 不传，用模型默认 |
| `LLM_MAX_TOKENS` | 单次输出 token 上限（含思考内容） | 不限制 |

UI 顶部的模型下拉框、深度思考复选框、输出上限输入框均为**运行时覆盖**，不会改写 `.env`。

### 按模型独立接入（Web 后台）

Web 控制台右上角「接入设置」可以逐个模型配置：

- **Base URL**：不同模型可以指向不同服务地址（例如方舟 Plan、Platform 或兼容网关）
- **API Key**：每个模型可以使用不同账号/Key；留空则沿用全局 `ARK_API_KEY`

优先级：**模型独立配置 > `.env` 全局配置**。配置保存在本机
`data/model_endpoints.local.json`（已在 `.gitignore`，不会进入代码仓库）。
后台接口返回的 Key 一律脱敏（只显示尾号），并拒绝浏览器跨站写入。
命令行入口（稳定性测试、参数探测、批量测试）也会按模型自动读取同一份独立配置。

## 题库格式

题库持久化在 `data/question_bank.json`，导入/导出使用同一格式：

```json
{
  "questions": [
    { "numbers": [3, 8, 8, 3], "target": "24", "note": "经典难题" },
    { "numbers": [1, 5, 5, 5], "target": "24", "note": "" }
  ]
}
```

- `numbers`：数字列表（整数，每个数字必须且只能用一次）
- `target`：目标值，字符串（支持分数目标如 `"1/2"`）
- `note`：备注，可省略

批量测试报告输出到 `outputs/reports/` 目录，每次测试生成 `report_时间戳.html` 和 `.pdf` 两个文件。

## 注意事项

- `.env` 含 API Key，已在 `.gitignore` 中排除，**不要提交**
- 逐次调用日志包含完整 system prompt、对话历史和模型回复/思考内容；日志在 `outputs/` 下，不要提交到仓库，分享前请先确认内容
- 部分模型不支持 `thinking` 参数（如 DeepSeek/GLM/Kimi 系），程序检测到 400 报错后会自动去掉该参数重试
- 深度思考时输出上限不要设太小：思考内容计入 `max_tokens`，设小了答案还没输出就被截断（UI 会提示 `finish_reason=length`）
- 部分模型不会遵守 `max_tokens`（尤其思考内容较多的豆包/DeepSeek 系，实测超到数万 token仍返回 `finish_reason=stop`）；程序按实际 `completion_tokens`（含思考 token）复核，超过预算一律记为「超预算」并判负
- 缺少 usage 时无法复核真实用量。Web 流式调用会使用估算值并标记 usage_estimated，其他入口缺少用量时预算状态为未知。
- 6 个数字的全量穷举求解较慢（实测约 1 分钟），程序会先确认
- HTTP 429（`AccountRateLimitExceeded` 等）是账号 RPM/TPM 撞顶：程序会自动退避重试最多 5 次；持续出现时请降低并发（`--workers` / Web 的「并发线程」），或错峰、申请提配额

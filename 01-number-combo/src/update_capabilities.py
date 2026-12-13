# -*- coding: utf-8 -*-
"""把 outputs/params_probe.jsonl 的能力探测结果写回 .env 的自动能力块。

流程：
  uv run python probe_params.py --workers 4
  uv run python update_capabilities.py

只替换 .env 中 >>> / <<< 标记之间的内容，不改 ARK_API_KEY / LLM_MODEL / LLM_MODELS。
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path

from llm_request import unique_models
from llm_request import load_env

BASE_DIR = Path(__file__).resolve().parent.parent
PROBE_FILE = BASE_DIR / "outputs" / "params_probe.jsonl"
ENV_FILE = BASE_DIR / ".env"
START = "# >>> 模型能力矩阵"
END = "# <<< 模型能力矩阵 <<<"


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    load_env()
    models = [m.strip() for m in os.environ.get("LLM_MODELS", "").split(",")
              if m.strip()]
    models = unique_models(models)
    if not models:
        raise SystemExit("LLM_MODELS 为空")

    if not PROBE_FILE.exists():
        raise SystemExit(f"缺少 {PROBE_FILE}，请先运行 probe_params.py")

    recs = {}
    for line in PROBE_FILE.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        recs.setdefault(r["model"], {})[r["param"]] = r

    def rec(m, p):
        return recs.get(m, {}).get(p) or {}

    def ok(m, p):
        return rec(m, p).get("status") == 200

    def detail(m, p):
        return rec(m, p).get("detail") or ""

    caps, available, unavailable, unprobed = {}, [], [], []
    for m in models:
        base = rec(m, "baseline")
        if not base:
            caps[m] = {"available": None, "error": "未探测"}
            unprobed.append(m)
            continue
        if base.get("status") != 200:
            caps[m] = {"available": False,
                       "error": str(base.get("detail") or "无响应")[:160]}
            unavailable.append(m)
            continue

        available.append(m)
        temp_ok = ok(m, "temperature")
        tlocked = 1.0 if (not temp_ok
                          and "only 1 is allowed" in detail(m, "temperature")) else None
        top_ok = ok(m, "top_p")
        top_locked = 0.95 if (not top_ok
                              and "only 0.95 is allowed" in detail(m, "top_p")) else None
        rf_ok = ok(m, "response_format")
        rf_req_json = (not rf_ok
                       and "word 'json'" in detail(m, "response_format"))
        caps[m] = {
            "available": True,
            "default_reasoning": bool(base.get("reasoning_content")
                                      or base.get("reasoning_tokens")),
            "thinking_on": ok(m, "thinking_on"),
            "thinking_off": ok(m, "thinking_off"),
            "thinking_budget": ok(m, "thinking_budget"),
            "reasoning_effort": ok(m, "reasoning_effort"),
            "temperature": temp_ok,
            "temperature_locked_to": tlocked,
            "other": {
                "top_p": top_ok,
                "top_p_locked_to": top_locked,
                "stop": ok(m, "stop"),
                "seed": ok(m, "seed"),
                "presence_penalty": ok(m, "presence_penalty"),
                "frequency_penalty": ok(m, "frequency_penalty"),
                "response_format": rf_ok,
                "response_format_requires_json_prompt": rf_req_json,
                "logprobs": ok(m, "logprobs"),
            },
        }

    yn = lambda v: "是" if v else "否"
    lines = []
    for m in models:
        c = caps[m]
        if c.get("available") is False:
            lines.append(f"# {m}: 不可用（404 / UnsupportedModel）")
            continue
        if c.get("available") is None:
            lines.append(f"# {m}: 未探测")
            continue
        extra = ""
        if c.get("temperature_locked_to") is not None:
            extra += f"；温度锁定 {c['temperature_locked_to']}"
        if c["other"].get("top_p_locked_to") is not None:
            extra += f"；top_p 锁定 {c['other']['top_p_locked_to']}"
        if c["other"].get("presence_penalty") is False:
            extra += "；presence/frequency 必须为 0"
        lines.append(
            f"# {m}: 可用 | 默认思考 {yn(c['default_reasoning'])} | "
            f"深度思考 开={yn(c['thinking_on'])} 关={yn(c['thinking_off'])} | "
            f"思考预算(接口接受)={yn(c['thinking_budget'])} | "
            f"思考强度(effort 接口接受)={yn(c['reasoning_effort'])} | "
            f"温度={yn(c['temperature'])}{extra}"
        )

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    block = [
        START + "（自动探测，勿手改本块）>>>",
        f"# 探测时间: {stamp}（GET /models 返回 404，因此只验证 LLM_MODELS 中的配置模型）",
        "# 判定口径: baseline=200 视为可用；参数=200 表示接口接受，不保证真正执行。",
        "# 深度思考: 关=否 表示 thinking.type=disabled 被 400 拒绝，程序会自动去掉参数并回退到模型默认思考。",
        "# 思考预算/思考强度: 按接口接受标记；GLM 系实测 budget_tokens 被接受但不执行。",
        "# 温度: kimi-k3.1-pro 只允许 1.0，设置其它值会 400；调用时需要按模型夹紧。",
        f"LLM_MODELS_AVAILABLE={','.join(available)}",
        f"LLM_MODELS_UNAVAILABLE={','.join(unavailable)}",
        "LLM_MODEL_CAPS_JSON=" + json.dumps(caps, ensure_ascii=False,
                                             separators=(",", ":")),
        "#",
        "# 逐模型:",
    ] + lines + [END]

    text = ENV_FILE.read_text(encoding="utf-8")
    if START in text:
        text = text[:text.index(START)].rstrip() + "\n"
    if END in text:
        text = text[:text.index(END)].rstrip() + "\n"
    ENV_FILE.write_text(text.rstrip() + "\n\n" + "\n".join(block) + "\n",
                        encoding="utf-8")

    print(f"可用（{len(available)}）: {', '.join(available) or '无'}")
    print(f"不可用（{len(unavailable)}）: {', '.join(unavailable) or '无'}")
    print(f"未探测（{len(unprobed)}）: {', '.join(unprobed) or '无'}")
    print(f"已写入 {ENV_FILE}")


if __name__ == "__main__":
    main()

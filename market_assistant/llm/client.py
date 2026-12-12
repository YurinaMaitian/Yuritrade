"""真实 LLM 客户端（OpenAI 兼容）。

配置从环境变量读：OPENAI_BASE_URL / OPENAI_API_KEY / CHEAP_MODEL。
返回 (结构化 dict, 花费 CNY)；任何失败抛错由 Analyzer 重试/记录。
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Callable



_PRICES_CACHE: dict = {"mtime": 0.0, "data": {}}


def _load_prices() -> dict:
    """config/model_prices.json（mtime 热重载）：model -> {"flat":元/次} 或
    {"in":元/百万输入token,"out":元/百万输出token}。"""
    path = os.environ.get("MA_MODEL_PRICES", "config/model_prices.json")
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _PRICES_CACHE["data"] and _PRICES_CACHE["mtime"] == mtime:
        return _PRICES_CACHE["data"]
    try:
        raw = json.load(open(path, encoding="utf-8"))
        data = {k: v for k, v in raw.items() if isinstance(v, dict)}
    except (OSError, ValueError):
        data = {}
    _PRICES_CACHE["mtime"] = mtime
    _PRICES_CACHE["data"] = data
    return data


def _compute_cost(model: str, msg) -> Decimal:
    """v82 自定义计费：价格表优先（flat 或 in/out 按量），无表走兜底。"""
    table = _load_prices()
    p = table.get(model)
    fallback = Decimal(os.environ.get("MA_LLM_FALLBACK_COST", "0.01"))
    if p is None:
        return fallback
    if "flat" in p:
        return Decimal(str(p["flat"]))
    tu = ((getattr(msg, "response_metadata", None) or {}).get("token_usage")) or {}
    inp = tu.get("prompt_tokens") or tu.get("input_tokens") or 0
    outp = tu.get("completion_tokens") or tu.get("output_tokens") or 0
    if not inp and not outp:
        return fallback
    return (Decimal(inp) / Decimal(1_000_000) * Decimal(str(p["in"]))
            + Decimal(outp) / Decimal(1_000_000) * Decimal(str(p["out"])))

def openai_compatible_client() -> Callable[[str, str, int], tuple[dict, Decimal]]:
    """call_llm(model_env, prompt, max_tokens) -> (structured_dict, cost_cny)。"""
    from langchain_openai import ChatOpenAI

    # legacy env → 新绑定名兜底（v126：v63.1 修错了层——绑定层兜底到不了 client；
    # 000823 事故夜实案：.env 只设 CHEAP_WORKER_MODEL，legacy CHEAP_MODEL 未设，
    # 19 次深研在 HTTP 之前被毙，provider dashboard 无痕）
    _FALLBACK_ENV = {"CHEAP_MODEL": "CHEAP_WORKER_MODEL",
                     "STRONG_MODEL": "REVIEWER_STRONG_MODEL",
                     "TRADER_MODEL": "TRADER_FAST_MODEL",
                     "REVIEWER_MODEL": "REVIEWER_STRONG_MODEL",
                     # 反向兜底：生产传新名、用户只配 legacy 时也work（v134.1）
                     "CHEAP_WORKER_MODEL": "CHEAP_MODEL",
                     "TRADER_FAST_MODEL": "TRADER_MODEL",
                     "REVIEWER_STRONG_MODEL": "REVIEWER_MODEL",
                     # v129：候选深研独立角色，未配置时落回 cheap 链
                     "CANDIDATE_ANALYST_MODEL": "CHEAP_WORKER_MODEL"}

    def call(model_env: str, prompt: str, max_tokens: int) -> tuple[dict, Decimal]:
        model = os.environ.get(model_env)
        if not model:
            model = os.environ.get(_FALLBACK_ENV.get(model_env, ""), "")
        if not model:
            raise RuntimeError(f"环境变量 {model_env} 未设置")
        timeout_s = float(os.environ.get("CHEAP_MODEL_TIMEOUT", "60"))
        client = ChatOpenAI(
            model=model,
            api_key=os.environ.get("OPENAI_API_KEY"),
            base_url=os.environ.get("OPENAI_BASE_URL"),
            max_tokens=max_tokens,
            temperature=0,
            timeout=timeout_s,   # 网络挂起上限，防 SSL 读取无限阻塞
        )
        msg = client.invoke(prompt)
        raw = msg.content
        text = raw if isinstance(raw, str) else str(raw)
        # 结构化输出：模型可能包 ```json 围栏，做宽容解析
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        data = json.loads(text)
        # v236：langchain ChatOpenAI 没有 get_last_run_info（hasattr 恒 False →
        # token 永远记不进账，12-12 查账实案全 NULL）——改标准 usage_metadata 取量，
        # OpenAI 风格 token_usage 兜底；analyzer 消费端按 prompt/input 多键读取
        usage = getattr(msg, "usage_metadata", None) \
            or (getattr(msg, "response_metadata", None) or {}).get("token_usage")
        # v38：token 用量挂到 call 上供 analyzer 落库（不改 2 元组返回签名）
        try:
            call.last_usage = dict(usage) if usage else None
        except Exception:
            call.last_usage = None
        cost = _compute_cost(model, msg)   # v82：config/model_prices.json 自定义计费
        return data, cost
    return call

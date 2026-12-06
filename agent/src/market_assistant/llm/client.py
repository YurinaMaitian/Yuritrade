"""真实 LLM 客户端（OpenAI 兼容）。

配置从环境变量读：OPENAI_BASE_URL / OPENAI_API_KEY / CHEAP_MODEL。
返回 (结构化 dict, 花费 CNY)；任何失败抛错由 Analyzer 重试/记录。
"""

from __future__ import annotations

import json
import os
from decimal import Decimal
from typing import Callable


def openai_compatible_client() -> Callable[[str, str, int], tuple[dict, Decimal]]:
    """call_llm(model_env, prompt, max_tokens) -> (structured_dict, cost_cny)。"""
    from langchain_openai import ChatOpenAI

    def call(model_env: str, prompt: str, max_tokens: int) -> tuple[dict, Decimal]:
        model = os.environ.get(model_env)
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
        raw = client.invoke(prompt).content
        text = raw if isinstance(raw, str) else str(raw)
        # 结构化输出：模型可能包 ```json 围栏，做宽容解析
        text = text.strip()
        if text.startswith("```"):
            text = text.split("\n", 1)[1].rsplit("```", 1)[0]
        data = json.loads(text)
        usage = client.get_last_run_info() if hasattr(client, "get_last_run_info") else None
        # v38：token 用量挂到 call 上供 analyzer 落库（不改 2 元组返回签名）
        try:
            call.last_usage = dict(usage) if usage else None
        except Exception:
            call.last_usage = None
        cost = Decimal("0.01")   # TokenPlus 免费额度期间按保底计；精确口径以 provider 账单为准
        return data, cost
    return call

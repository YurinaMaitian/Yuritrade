"""market_assistant 测试公共夹具：统一注入 import 路径。

包的真实位置是 agent/src/market_assistant——注入 agent/（供
`from src.market_assistant import` 风格）与 agent/src/（供
`from market_assistant import` 风格）。目录深度从此与导入无关
（v236.2：初版误注入"仓库根/src"（不存在）→ ModuleNotFoundError 实案）。
"""
import sys
from pathlib import Path

_AGENT = Path(__file__).resolve().parents[2]   # agent/
for _p in (_AGENT, _AGENT / "src"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

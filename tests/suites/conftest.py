"""market_assistant 测试公共夹具：统一注入 import 路径 + 抢先锁包绑定。

1) 注入仓库根（包挂在根，v239 去 agent/ 层）
2) **立即 import 真身并驻留 sys.modules**——全量收集时个别测试的模块级
   sys.path 私货会劫持包名首次绑定（pytest 9.2 实案：单跑通过、全跑
   "unknown location"）；conftest 先于一切测试模块执行，抢先绑定后
   子模块解析只认已绑定包的 __path__，对后续污染免疫
"""
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import market_assistant as _ma  # noqa: F401  锁绑定——勿删（v239.5 根治实案）
from market_assistant import forward as _fwd  # noqa: F401  v239.6：子模块同锁（pytest9.2 下该子模块对导入器隐身实案）


def pytest_collectreport(report):
    """v239.6 现场勘查器（排障后删除）：收集失败瞬间 dump 包绑定真相。"""
    if report.failed:
        import sys
        for name, mod in list(sys.modules.items()):
            if name.startswith("market_assistant"):
                print("SM:", name, "| file:", getattr(mod, "__file__", None),
                      "| path:", getattr(mod, "__path__", None), file=sys.stderr)
        print("PATHHITS:", [p for p in sys.path if "market_assistant" in p], file=sys.stderr)

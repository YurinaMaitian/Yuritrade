"""instrument 库容体检（v205）。

用法：venv/bin/python -m agent.src.market_assistant.scripts.check_instrument \
        /home/minds/yuritrade-data/assistant.db
退出码：0=干净，1=有问题（逐条打印），2=参数缺失。只报告不自动修。
"""
import sys
from pathlib import Path

from ..db import open_db
from ..symbol_guard import audit_instrument_integrity


def main() -> int:
    if len(sys.argv) < 2:
        print("用法: python -m agent.src.market_assistant.scripts.check_instrument <db路径>")
        return 2
    conn = open_db(Path(sys.argv[1]))
    try:
        probs = audit_instrument_integrity(conn)
        print(f"instrument 体检：{len(probs)} 个问题")
        for p in probs:
            print(" ", p)
        return 1 if probs else 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())

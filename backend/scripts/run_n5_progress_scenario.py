#!/usr/bin/env python3
"""运行 N5 进度迁移验收时序，并输出结构化核对结果。

用法：

    python scripts/run_n5_progress_scenario.py
    python scripts/run_n5_progress_scenario.py --db /tmp/n5-progress.sqlite3
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_ROOT))

from app.progress_scenario import run_n5_scenario  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="运行 N5 消费进度迁移验收场景")
    parser.add_argument(
        "--db",
        default=None,
        help="SQLite 数据库路径；不提供时使用临时数据库",
    )
    args = parser.parse_args()

    report = run_n5_scenario(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

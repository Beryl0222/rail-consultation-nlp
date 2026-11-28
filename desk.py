#!/usr/bin/env python3
"""坐席工作台入口（薄封装）。

用隔离模式运行：python3 -I desk.py --materials <资料目录> <子命令>
脚本目录与资料目录分离，资料路径以参数传入，不在资料目录内运行解释器。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from raildesk.cli import main  # noqa: E402

if __name__ == "__main__":
    main()

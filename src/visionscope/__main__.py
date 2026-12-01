"""允许python -m visionscope调用同一个离线命令行入口。"""

from visionscope.cli import main

raise SystemExit(main())

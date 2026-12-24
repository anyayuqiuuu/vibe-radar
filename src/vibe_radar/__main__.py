"""允许通过 `python -m vibe_radar` 直接运行 CLI。"""

from __future__ import annotations

import sys

from vibe_radar.cli import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))

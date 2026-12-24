#!/usr/bin/env python3
"""Self-contained zero-PATH launcher for Vibe Radar CLI & AI Skill.

Works both from an exported Skill bundle (`scripts/lib/vibe_radar`) and directly
from a repository checkout (`../src/vibe_radar`), with zero third-party deps.
"""

from __future__ import annotations

from pathlib import Path
import sys


def _bootstrap_import_path() -> None:
    script_dir = Path(__file__).resolve().parent
    candidates = (
        script_dir / "lib",
        script_dir.parent / "src",
    )
    for root in candidates:
        if (root / "vibe_radar" / "__init__.py").is_file():
            root_str = str(root)
            if root_str not in sys.path:
                sys.path.insert(0, root_str)
            return


def main() -> int:
    _bootstrap_import_path()
    from vibe_radar.cli import main as cli_main

    return cli_main(sys.argv[1:])


if __name__ == "__main__":
    raise SystemExit(main())

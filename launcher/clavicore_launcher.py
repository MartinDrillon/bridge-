#!/usr/bin/env python3
"""Point d'entrée du lanceur graphique « Clavicore » (Linux)."""

from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    bridge_dir = Path(__file__).resolve().parent.parent
    src_dir = bridge_dir / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))
    try:
        import tkinter  # noqa: F401
    except ImportError as exc:
        print(
            f"Clavicore : Tkinter (Python 3.11 + python3-tk) est requis : {exc}",
            file=sys.stderr,
        )
        return 1
    from clavicore_bridge.launcher_gui import main as gui_main

    return gui_main(bridge_dir=bridge_dir)


if __name__ == "__main__":
    raise SystemExit(main())

"""Ping the orchestrator on a set interval (spec pager_system, R142). The program is hive_planner.pager_pulse; this
file runs it from a checkout with nothing installed, like scripts/hive_pager.py.

    python scripts/pager_pulse.py --to lead --every 5m
    python scripts/pager_pulse.py --cluster dev --every 15m --count 8

The launcher has the same thing as the `Orchestrator ping` block in Controls. Run this from your own terminal:
the pings are sent as you, so a chat may not start it.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    if sys.version_info < (3, 11):  # the pager reads its settings with tomllib, new in 3.11
        sys.stderr.write(f"pager_pulse needs Python 3.11 or newer; this is {sys.version.split()[0]}\n")
        return 1
    sys.path.insert(0, str(REPO / "src"))
    from hive_planner import pager_pulse

    return pager_pulse.main()


if __name__ == "__main__":
    raise SystemExit(main())

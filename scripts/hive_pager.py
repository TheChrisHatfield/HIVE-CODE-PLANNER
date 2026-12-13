"""Run the hive-pager command line from this checkout, with nothing installed (spec pager_system, R124).

    python scripts/hive_pager.py --root <project> roster

The same as `python -m hive_planner.pager`, for a shell whose Python cannot import `hive_planner`: an IDE
terminal with its own virtual environment, another Python version, a machine with no `py` launcher. Like the
chat hooks, it takes the code from the checkout it sits in, so any Python 3.11 or newer can run it from any
folder. The pager prints this form in its cards and briefs when the module form does not run here.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    if sys.version_info < (3, 11):  # the pager reads its settings with tomllib, new in 3.11
        sys.stderr.write(f"hive-pager needs Python 3.11 or newer; this is {sys.version.split()[0]}\n")
        return 1
    sys.path.insert(0, str(REPO / "src"))
    from hive_planner import pager

    return pager.main()


if __name__ == "__main__":
    raise SystemExit(main())

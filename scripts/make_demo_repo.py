"""Create the sample repositories used by the demo, the tests and the evaluation lab.

Usage:
  python scripts/make_demo_repo.py demo-data/tinyshop            # TinyShop (2 commits)
  python scripts/make_demo_repo.py demo-data/ledgerly ledgerly   # Ledgerly (3 commits)
"""

from __future__ import annotations

import sys
from pathlib import Path

from codeatlas.fixtures import ledgerly, tinyshop


def make(dest: Path) -> Path:
    return tinyshop.make(Path(dest))


if __name__ == "__main__":
    target = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-data/tinyshop")
    which = sys.argv[2] if len(sys.argv) > 2 else "tinyshop"
    builder = {"tinyshop": tinyshop.make, "ledgerly": ledgerly.make}[which]
    print(f"Created {which} at {builder(target)}")

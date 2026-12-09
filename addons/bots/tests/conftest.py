"""RaceLab's own test helpers (the simulator, a fake link, the API harness) are reused, not copied: `tests` is
racelab/tests. The extension's test modules import each other by name (this folder is not a package)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "racelab"))

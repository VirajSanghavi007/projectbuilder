import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "dynamo"))

SAMPLE_DWG = ROOT / "data" / "Sample roof.dwg"


@pytest.fixture
def accoreconsole_available():
    import clean_roof
    if not Path(clean_roof.ACCORECONSOLE).exists():
        pytest.skip("AutoCAD accoreconsole.exe not installed")
    if not SAMPLE_DWG.exists():
        pytest.skip("data/Sample roof.dwg missing")
    return SAMPLE_DWG


sys.path.insert(0, str(ROOT))
PYREVIT = Path(r"C:\Program Files\pyRevit-Master\bin\pyrevit.exe")


@pytest.fixture
def revit_available():
    if not PYREVIT.exists():
        pytest.skip("pyRevit not installed")
    return PYREVIT


def _claude_credentials() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    import shutil
    import subprocess
    ant = shutil.which("ant")
    if not ant:
        return False
    out = subprocess.run([ant, "auth", "status"], capture_output=True, text=True).stdout
    return "(active)" in out


@pytest.fixture
def anthropic_available():
    """Live Claude API tests cost money: they run only with PB_LIVE=1 and working credentials."""
    if os.environ.get("PB_LIVE") != "1":
        pytest.skip("live Claude API tests need PB_LIVE=1")
    if not _claude_credentials():
        pytest.skip("no Claude API credentials (ant auth login or ANTHROPIC_API_KEY)")
    return True

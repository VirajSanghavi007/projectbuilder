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

"""General: the one model engine for every drawing.

    read.read_drawing(dxf)        -> raw: every outline per layer, texts, LEVEL labels, pitch notes, dimensions
    roles.layer_roles(raw, p)     -> {layer: wall | glass | stone | roof | solid | ignore | unassigned}
    heights.heights(raw, ls, p)   -> base and top (mm) per solid layer, with where each came from
    engine                        -> step 1 (build, verify, gate) and step 2 (scene, Revit) for every project

What General cannot draw goes to a Specialised module (projectbuilder/special): those claim outlines from the raw
drawing, General skips them, and the module adds its own elements to the same model.json.
"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for _d in (ROOT / "tools", ROOT / "dynamo"):          # the existing drawing and Revit tools
    if str(_d) not in sys.path:
        sys.path.insert(0, str(_d))

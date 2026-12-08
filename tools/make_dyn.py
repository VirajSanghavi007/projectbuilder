"""Write dynamo/BIPV_Build.dyn: input nodes -> one Python Script node -> Watch.

The Python node only puts the scripts folder on sys.path and calls bipv_revit.dynamo_main,
so all logic lives in dynamo/bipv_revit.py and dynamo/bipv_core.py (tested outside Revit).
Every input node is marked "Is Input", so the graph runs from Dynamo Player.

    python tools/make_dyn.py [--out dynamo/BIPV_Build.dyn] [--engine PythonNet3]
"""

from __future__ import annotations

import argparse
import json
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NS = uuid.UUID("6f1c9a52-3f0e-4c1b-9a8e-0b6e2a7d4c11")

PY_CODE = """# BIPV build: logic lives in bipv_revit.py / bipv_core.py in the scripts folder (IN[0]).
import sys, importlib
folder = IN[0]
if folder not in sys.path:
    sys.path.insert(0, folder)
import bipv_core, bipv_revit
importlib.reload(bipv_core)
importlib.reload(bipv_revit)
OUT = bipv_revit.dynamo_main(IN[1:])
"""

# (name, kind, default, description); order = IN[0..]
INPUTS = [
    ("Scripts folder", "string", str(ROOT / "dynamo"), "Folder holding bipv_revit.py"),
    ("Tile JSON files", "string",
     ";".join(str(ROOT / "data" / "clean" / f"{r} tiles.json") for r in ("R1", "R2", "R3", "R5")),
     "One or more fit_tiles.py JSON files, separated by ;"),
    ("Clean DWG", "string", str(ROOT / "data" / "clean" / "Sample roof clean.dwg"),
     "Cleaned drawing to link (mm, origin to origin)"),
    ("Roof level name", "string", "", "Level for the roofs; empty = top level"),
    ("Roof offset mm", "number", 0.0, "Roof base offset from the level, mm"),
    ("Roof type name", "string", "", "Roof type; empty = first roof type"),
    ("Tile family : type", "string", "", "Face-based tile family, e.g. 'BIPV Tile : 1200x420'; "
     "empty = DirectShape boxes"),
    ("Link DWG", "bool", True, "Link the clean DWG"),
    ("Make roofs", "bool", True, "Create footprint roofs"),
    ("Place tiles", "bool", True, "Place tiles on the roofs"),
    ("Replace previous run", "bool", True, "Delete elements tagged BIPV-AUTO first"),
]

CONCRETE = {
    "string": ("CoreNodeModels.Input.StringInput, CoreNodeModels", "StringInputNode"),
    "number": ("CoreNodeModels.Input.DoubleInput, CoreNodeModels", "NumberInputNode"),
    "bool": ("CoreNodeModels.Input.BoolSelector, CoreNodeModels", "BooleanInputNode"),
}


def gid(name: str) -> str:
    return uuid.uuid5(NS, name).hex


def port(name: str, label: str, desc: str) -> dict:
    return {"Id": gid(name), "Name": label, "Description": desc, "UsingDefaultValue": False,
            "Level": 2, "UseLevels": False, "KeepListStructure": False}


def input_node(i: int, name: str, kind: str, default, desc: str) -> dict:
    concrete, node_type = CONCRETE[kind]
    node = {"ConcreteType": concrete, "NodeType": node_type, "Id": gid(f"in{i}"),
            "Inputs": [], "Outputs": [port(f"in{i}.out", "", desc)],
            "Replication": "Disabled", "Description": desc, "InputValue": default}
    if kind == "number":
        node["NumberType"] = "Double"
    return node


def build(engine: str = "PythonNet3") -> dict:
    nodes, connectors, views, inputs = [], [], [], []
    for i, (name, kind, default, desc) in enumerate(INPUTS):
        n = input_node(i, name, kind, default, desc)
        nodes.append(n)
        views.append({"Id": n["Id"], "Name": name, "IsSetAsInput": True, "IsSetAsOutput": False,
                      "Excluded": False, "ShowGeometry": True, "X": 0.0, "Y": 110.0 * i})
        inputs.append({"Id": n["Id"], "Name": name,
                       "Type": {"string": "string", "number": "number", "bool": "boolean"}[kind],
                       "Type2": {"string": "string", "number": "number", "bool": "boolean"}[kind],
                       "Value": str(default).lower() if kind == "bool" else str(default),
                       "Description": desc, "SelectedIndex": 0})
    py = {"ConcreteType": "PythonNodeModels.PythonNode, PythonNodeModels",
          "NodeType": "PythonScriptNode", "Id": gid("python"), "Code": PY_CODE,
          "Engine": engine, "EngineName": engine, "VariableInputPorts": True,
          "Inputs": [port(f"py.in{i}", f"IN[{i}]", f"Input #{i}") for i in range(len(INPUTS))],
          "Outputs": [port("py.out", "OUT", "Result of the python script")],
          "Replication": "Disabled", "Description": "Runs an embedded Python script."}
    watch = {"ConcreteType": "CoreNodeModels.Watch, CoreNodeModels", "NodeType": "ExtensionNode",
             "Id": gid("watch"), "WatchWidth": 600.0, "WatchHeight": 400.0,
             "Inputs": [port("watch.in", "", "Node to show output from")],
             "Outputs": [port("watch.out", "", "Node output")],
             "Replication": "Disabled", "Description": "Visualizes a node's output"}
    nodes += [py, watch]
    views += [
        {"Id": py["Id"], "Name": "BIPV build (Revit)", "IsSetAsInput": False,
         "IsSetAsOutput": False, "Excluded": False, "ShowGeometry": True, "X": 450.0, "Y": 400.0},
        {"Id": watch["Id"], "Name": "Build report", "IsSetAsInput": False, "IsSetAsOutput": True,
         "Excluded": False, "ShowGeometry": True, "X": 750.0, "Y": 400.0},
    ]
    for i in range(len(INPUTS)):
        connectors.append({"Start": gid(f"in{i}.out"), "End": gid(f"py.in{i}"),
                           "Id": gid(f"c{i}"), "IsHidden": "False"})
    connectors.append({"Start": gid("py.out"), "End": gid("watch.in"), "Id": gid("cw"),
                       "IsHidden": "False"})
    return {
        "Uuid": gid("graph"), "IsCustomNode": False,
        "Description": "BIPV: link the clean DWG, build roofs and place tiles from fit_tiles JSON",
        "Name": "BIPV_Build", "ElementResolver": {"ResolutionMap": {}},
        "Inputs": inputs,
        "Outputs": [{"Id": watch["Id"], "Name": "Build report", "Type": "unknown",
                     "InitialValue": "", "Description": "JSON build report"}],
        "Nodes": nodes, "Connectors": connectors, "Dependencies": [],
        "NodeLibraryDependencies": [], "Bindings": [],
        "View": {"Dynamo": {"ScaleFactor": 1.0, "HasRunWithoutCrash": False,
                            "IsVisibleInDynamoLibrary": True, "Version": "3.0.0.0",
                            "RunType": "Manual", "RunPeriod": "1000"},
                 "Camera": {"Name": "Background Preview", "EyeX": -17.0, "EyeY": 24.0,
                            "EyeZ": 50.0, "LookX": 12.0, "LookY": -13.0, "LookZ": -58.0,
                            "UpX": 0.0, "UpY": 1.0, "UpZ": 0.0},
                 "NodeViews": views, "Annotations": [], "X": 0.0, "Y": 0.0, "Zoom": 0.8},
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", type=Path, default=ROOT / "dynamo" / "BIPV_Build.dyn")
    ap.add_argument("--engine", default="PythonNet3",
                    help="Python engine name in your Dynamo (PythonNet3 or CPython3)")
    a = ap.parse_args(argv)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(build(a.engine), indent=2), encoding="utf-8")
    print(a.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

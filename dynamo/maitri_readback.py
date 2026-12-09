#! python3
"""Read walls, floors, roofs and the DWG link back out of a Maitri .rvt (pyRevit, CPython engine).

    pyrevit run dynamo\\maitri_readback.py <any scratch .rvt> --revit=2027

pyrevit run needs a model argument but does not open it for CPython scripts, so this script reads a temp
copy of revit/Maitri.rvt (the global RVT or env MAITRI_READBACK_RVT picks another file) and never saves anything. Writes revit/checks/maitri_readback.json (the global OUT or env MAITRI_READBACK_OUT
overrides it); it ends with "done": true; compare with `python tools/verify_maitri.py revit ...`.
"""
import json
import math
import os
import shutil
import tempfile
import traceback

import clr
clr.AddReference("RevitAPI")
clr.AddReference("RevitAPIUI")
import Autodesk.Revit.DB as DB

FT = 304.8
ROOT = r"C:\Storage\Projects\Internship\workflow"
g = globals()   # ProjectBuilder's entry script sets RVT and OUT before exec; the env vars still work
RVT = g.get("RVT", os.environ.get("MAITRI_READBACK_RVT", os.path.join(ROOT, "revit", "Maitri.rvt")))
OUT = g.get("OUT", os.environ.get("MAITRI_READBACK_OUT", os.path.join(ROOT, "revit", "checks", "maitri_readback.json")))


def model_doc():
    """(doc, opened_here). pyrevit run does not open the model it is given (and does not pass its path
    to CPython scripts), so open a copy of revit/Maitri.rvt (or MAITRI_READBACK_RVT) here."""
    ui = __revit__   # noqa: F821  pyRevit builtin
    app = getattr(ui, "Application", ui)
    for d in app.Documents:
        if not d.IsFamilyDocument:
            return d, False
    src = RVT
    tmp = os.path.join(tempfile.gettempdir(), "maitri_readback_copy.rvt")
    shutil.copyfile(src, tmp)   # read a copy so the real file is never locked or upgraded
    return app.OpenDocumentFile(tmp), True


def mm(p):
    return [p.X * FT, p.Y * FT]


def read(doc):
    res = {"file": doc.PathName, "walls": [], "floors": [], "roofs": [], "link": [], "shapes": []}
    for w in DB.FilteredElementCollector(doc).OfClass(DB.Wall):
        c = w.Location.Curve
        p = w.get_Parameter
        res["walls"].append({
            "start": mm(c.GetEndPoint(0)), "end": mm(c.GetEndPoint(1)), "width": w.Width * FT,
            "type": w.WallType.Name,
            "base": p(DB.BuiltInParameter.WALL_BASE_OFFSET).AsDouble() * FT,
            "height": p(DB.BuiltInParameter.WALL_USER_HEIGHT_PARAM).AsDouble() * FT,
            "attached": p(DB.BuiltInParameter.WALL_TOP_IS_ATTACHED).AsInteger(),
            "bb_top": w.get_BoundingBox(None).Max.Z * FT})
    for f in DB.FilteredElementCollector(doc).OfClass(DB.Floor):
        sk = doc.GetElement(f.SketchId)
        res["floors"].append({
            "pts": [mm(c.GetEndPoint(0)) for arr in sk.Profile for c in arr],
            "top": f.get_Parameter(DB.BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM).AsDouble() * FT,
            "thick": f.get_Parameter(DB.BuiltInParameter.FLOOR_ATTR_THICKNESS_PARAM).AsDouble() * FT})
    for r in DB.FilteredElementCollector(doc).OfClass(DB.FootPrintRoof):
        pts, slopes = [], []
        for arr in r.GetProfiles():
            for mc in arr:
                pts.append(mm(mc.GeometryCurve.GetEndPoint(0)))
                if r.get_DefinesSlope(mc):
                    slopes.append(math.degrees(math.atan(r.get_SlopeAngle(mc))))
        bb = r.get_BoundingBox(None)
        res["roofs"].append({
            "pts": pts, "slopes_deg": slopes,
            "offset": r.get_Parameter(DB.BuiltInParameter.ROOF_LEVEL_OFFSET_PARAM).AsDouble() * FT,
            "thick": r.get_Parameter(DB.BuiltInParameter.ROOF_ATTR_THICKNESS_PARAM).AsDouble() * FT,
            "zmin": bb.Min.Z * FT, "zmax": bb.Max.Z * FT})
    for d in DB.FilteredElementCollector(doc).OfClass(DB.DirectShape):
        bb = d.get_BoundingBox(None)
        res["shapes"].append({"name": d.Name, "zmin": bb.Min.Z * FT if bb else None,
                              "zmax": bb.Max.Z * FT if bb else None})
    for l in DB.FilteredElementCollector(doc).OfClass(DB.ImportInstance):
        res["link"].append({"linked": l.IsLinked, "origin": mm(l.GetTotalTransform().Origin)})
    return res


try:
    doc, opened = model_doc()
    res = read(doc)
    if opened:
        doc.Close(False)
    res["done"] = True
except Exception:
    res = {"error": traceback.format_exc()}
open(OUT, "w").write(json.dumps(res, indent=1, default=str))

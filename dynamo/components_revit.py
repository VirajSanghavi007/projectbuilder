#! python3
"""Put imported BIPV panels into a Revit model as DirectShapes (pyRevit, CPython engine).

ProjectBuilder step 3 runs it through projectbuilder/revit_job.py, which sets these globals first:
  RVT_IN   the step 2 model (read from a temp copy, never written)
  RVT_OUT  where the model with panels is saved
  PANELS   panels.json from the importer: [{"id", "kind", "surface", "corners", "thickness", "watt"}, ...]
  RESULT   step log (JSON), ends with "done": true
Elements an earlier run made (Comments start with "BIPV-AUTO") are deleted first, so reruns are safe. Each panel
is one Generic Models DirectShape, an extrusion of its corner loop by its thickness, with Comments
"BIPV-AUTO <kind> <watt>W <surface>". The saved file is counted back for the step's check.
"""
import json
import os
import shutil
import sys
import tempfile
import traceback

import clr
clr.AddReference("RevitAPI")
import Autodesk.Revit.DB as DB
from System.Collections.Generic import List

ROOT = r"C:\Storage\Projects\Internship\workflow"
sys.path.insert(0, os.path.join(ROOT, "dynamo"))
import components_core as cc  # noqa: E402

g = globals()
RVT_IN = g["RVT_IN"]
RVT_OUT = g["RVT_OUT"]
PANELS = g["PANELS"]
RESULT = g["RESULT"]
res = {"errors": []}
FIXED = []


def log():
    with open(RESULT, "w") as f:
        f.write(json.dumps(res, indent=1, default=str))


class Handler(DB.IFailuresPreprocessor):
    __namespace__ = "PBComponents"

    def PreprocessFailures(self, fa):
        fixed = False
        for f in list(fa.GetFailureMessages()):
            if f.GetSeverity() == DB.FailureSeverity.Warning:
                fa.DeleteWarning(f)
            elif f.HasResolutions():
                fa.ResolveFailure(f)
                fixed = True
                FIXED.append(f.GetDescriptionText())
        return DB.FailureProcessingResult.ProceedWithCommit if fixed else DB.FailureProcessingResult.Continue


HANDLER = Handler()


def tx(doc, name, fn):
    t = DB.Transaction(doc, name)
    o = t.GetFailureHandlingOptions()
    o.SetFailuresPreprocessor(HANDLER)
    o.SetClearAfterRollback(True)
    t.SetFailureHandlingOptions(o)
    t.Start()
    try:
        r = fn()
        t.Commit()
        return r
    except Exception:
        t.RollBack()
        raise


def tagged(doc):
    bip = DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS
    out = []
    for el in DB.FilteredElementCollector(doc).WhereElementIsNotElementType():
        p = el.get_Parameter(bip)
        if p is not None and (p.AsString() or "").startswith(cc.TAG):
            out.append(el)
    return out


def remove_tagged(doc):
    ids = [e.Id for e in tagged(doc)]
    for eid in ids:
        doc.Delete(eid)
    return len(ids)


def xyz(p):
    return DB.XYZ(p[0], p[1], p[2])


def place(doc, panel):
    loop_pts, n, t = cc.panel_profile(panel)
    loop = DB.CurveLoop()
    pts = [xyz(p) for p in loop_pts]
    for a, b in zip(pts, pts[1:] + pts[:1]):
        loop.Append(DB.Line.CreateBound(a, b))
    loops = List[DB.CurveLoop]()
    loops.Add(loop)
    solid = DB.GeometryCreationUtilities.CreateExtrusionGeometry(loops, xyz(n), t)
    ds = DB.DirectShape.CreateElement(doc, DB.ElementId(DB.BuiltInCategory.OST_GenericModel))
    shape = List[DB.GeometryObject]()
    shape.Add(solid)
    ds.SetShape(shape)
    p = ds.get_Parameter(DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
    if p is not None and not p.IsReadOnly:
        p.Set(cc.comment(panel))
    return ds


def place_all(doc, panels):
    n = 0
    for panel in panels:
        try:
            place(doc, panel)
            n += 1
        except Exception as e:
            res["errors"].append({"panel": panel.get("id"), "error": str(e)})
    return n


def main():
    app = getattr(__revit__, "Application", __revit__)   # noqa: F821  pyRevit builtin
    tmp = os.path.join(tempfile.gettempdir(), "pb_bipv_in_%d.rvt" % os.getpid())
    shutil.copyfile(RVT_IN, tmp)
    doc = app.OpenDocumentFile(tmp)
    try:
        panels = json.load(open(PANELS))
        res["removed"] = tx(doc, "BIPV remove", lambda: remove_tagged(doc))
        res["placed"] = tx(doc, "BIPV place", lambda: place_all(doc, panels))
        log()
        o = DB.SaveAsOptions()
        o.OverwriteExistingFile = True
        doc.SaveAs(RVT_OUT, o)
        res["in_model"] = len(tagged(doc))
        res["revit_fixes"] = sorted(set(FIXED))
    finally:
        doc.Close(False)
        try:
            os.remove(tmp)
        except OSError:
            pass


try:
    main()
    res["done"] = True
except Exception:
    res["error"] = traceback.format_exc()
log()

"""Build the Maitri house in Revit from model.json (made by tools/arch_model.py).

Run it headless with pyRevit (preferred, no clicking):
  pyrevit run dynamo\maitri_pyrevit.py <any seed .rvt> --revit=2027
or inside Dynamo (Python node, PythonNet3) through a runner graph. Set these globals before exec,
or edit the defaults below:
  MODEL  path of model.json
  DWG    the architectural DWG to link (view-specific, into the ground plan)
  RTE    a project template (.rte) to start the new model from (default: the running Revit's own DefaultMetric.rte,
         so a run in Revit 2025 makes a 2025 file)
  RVT    where to save the new model
  RESULT where to write the step log (JSON); it ends with "done": true
  CHECKS folder for the PNG exports (default revit/checks)
  CLAD   cladding on the outside face of the masonry walls: {"name", "thickness" (mm)}, or None
         for no cladding. Which face is outside comes from "outside" in model.json.
Creates a new project: levels, materials, wall/roof/floor types (clad wall types get an exterior
finish layer; the wall's location line is the core centre line, so the drawing's wall stays put),
walls, floor slabs, sloped roofs
(one eave edge each, so the whole roof plane sits at the pitch), walls attached to the roofs,
the DWG link, a shaded 3D view and PNG exports in revit/checks.
  MESHES meshes.json from ProjectBuilder (export3d.write_meshes): solids and Specialised parts (a dome's glass,
         ...) as triangles in mm, made DirectShapes (Generic Models), one per mesh, named like the mesh. None or
         a missing file: no shapes. Every project goes through this one script (the General engine's model.json).
"""
import json, math, os, traceback
import clr
clr.AddReference("RevitAPI")
import Autodesk.Revit.DB as DB
from System.Collections.Generic import List

ROOT = r"C:\Storage\Projects\Internship\workflow"
g = globals()
MODEL = g.get("MODEL", os.path.join(ROOT, "data", "clean", "maitri_model.json"))
DWG = g.get("DWG", os.path.join(ROOT, "data", "261017_Maitri_Architectural Drawings.dwg"))
RTE = g.get("RTE")   # None: the running version's template, set once the app is known (below)
RVT = g.get("RVT", os.path.join(ROOT, "revit", "Maitri.rvt"))
RESULT = g.get("RESULT", os.path.join(ROOT, "revit", "checks", "maitri_build.json"))
CLAD = g.get("CLAD", {"name": "stone cladding", "thickness": 20.0})
CHECKS = g.get("CHECKS", os.path.join(ROOT, "revit", "checks"))   # where the PNG exports go
MESHES = g.get("MESHES")
FT = 304.8
COLORS = {"wall": (236, 230, 218), "glass": (150, 195, 225), "stone": (160, 150, 130),
          "roof": (88, 92, 98), "slab": (200, 200, 200), "clad": (176, 160, 135)}

res = {}


def log():
    open(RESULT, "w").write(json.dumps(res, indent=2, default=str))


def step(name, fn):
    try:
        res[name] = fn()
    except Exception:
        res[name] = "ERROR " + traceback.format_exc()
    log()


def xyz(p, z=0.0):
    return DB.XYZ(p[0] / FT, p[1] / FT, z / FT)


def out_call(method, args, placeholder):
    r = method(*args, placeholder)
    if isinstance(r, tuple):
        return r[0], r[-1]
    return r, placeholder


model = json.load(open(MODEL))


def revit_app():
    """The Revit Application: pyRevit (`pyrevit run`) provides __revit__, Dynamo has DocumentManager."""
    try:
        ui = __revit__   # noqa: F821 (pyRevit builtin: UIApplication)
        return getattr(ui, "Application", ui)
    except NameError:
        clr.AddReference("RevitServices")
        from RevitServices.Persistence import DocumentManager
        return DocumentManager.Instance.CurrentUIApplication.Application


app = revit_app()
RTE = RTE or r"C:\ProgramData\Autodesk\RVT {}\Templates\English\DefaultMetric.rte".format(app.VersionNumber)
doc = app.NewProjectDocument(RTE)
S = {}


FIXED = []   # Revit failure messages resolved without a dialog


def _failure_handler():
    """Resolve Revit failures in code so no modal dialog blocks an unattended run:
    warnings are dropped, errors take Revit's default resolution (unjoin, delete the bad element)."""
    try:
        class Handler(DB.IFailuresPreprocessor):
            __namespace__ = "MaitriBuild"

            def PreprocessFailures(self, fa):
                fixed = False
                for f in list(fa.GetFailureMessages()):
                    text = f.GetDescriptionText()
                    if f.GetSeverity() == DB.FailureSeverity.Warning:
                        fa.DeleteWarning(f)
                    elif f.HasResolutions():
                        fa.ResolveFailure(f); fixed = True
                        FIXED.append(text)
                return (DB.FailureProcessingResult.ProceedWithCommit if fixed
                        else DB.FailureProcessingResult.Continue)
        return Handler()
    except Exception:
        return None


HANDLER = _failure_handler()


def tx(name, fn):
    t = DB.Transaction(doc, name)
    if HANDLER is not None:
        o = t.GetFailureHandlingOptions()
        o.SetFailuresPreprocessor(HANDLER); o.SetClearAfterRollback(True)
        t.SetFailureHandlingOptions(o)
    t.Start()
    try:
        r = fn(); t.Commit(); return r
    except Exception:
        t.RollBack(); raise


def first(cls, pred=lambda x: True):
    return next(x for x in DB.FilteredElementCollector(doc).OfClass(cls) if pred(x))


def find_type(cls, name):
    return next((x for x in DB.FilteredElementCollector(doc).OfClass(cls) if x.Name == name), None)


def single_layer_source(cls, pred=lambda x: True):
    """A source type to duplicate: prefer one whose structure already has one layer."""
    ts = [x for x in DB.FilteredElementCollector(doc).OfClass(cls) if pred(x)]
    one = [x for x in ts if x.GetCompoundStructure() is not None
           and x.GetCompoundStructure().LayerCount == 1]
    return (one or ts)[0]


def set_layers(t, layers):
    """Give type t these layers [(function, width mm, material id)], exterior first, exactly one
    Structure layer. Edits t's own structure (keeps its end caps and wrapping), then falls back to
    a fresh structure. Raises if Revit takes none of them."""
    core = [f for f, _, _ in layers].index(DB.MaterialFunctionAssignment.Structure)
    errs = []

    def own():
        cs = t.GetCompoundStructure()
        if cs.LayerCount == len(layers) == 1:
            cs.SetLayerWidth(0, layers[0][1] / FT)
            cs.SetMaterialId(0, layers[0][2])
            return cs
        return fresh(cs)

    def fresh(cs=None):
        L = List[DB.CompoundStructureLayer]()
        for f, w, m in layers:
            L.Add(DB.CompoundStructureLayer(w / FT, f, m))
        if cs is None:
            cs = DB.CompoundStructure.CreateSimpleCompoundStructure(L)
        else:
            cs.SetLayers(L)
        cs.SetNumberOfShellLayers(DB.ShellLayerType.Exterior, core)
        cs.SetNumberOfShellLayers(DB.ShellLayerType.Interior, len(layers) - core - 1)
        try:
            cs.StructuralMaterialIndex = core
        except Exception:
            pass
        return cs

    for make in (own, fresh):
        try:
            t.SetCompoundStructure(make())
            return t
        except Exception as e:
            errs.append("%s: %s" % (make.__name__, e))
    raise Exception("%s: no structure accepted: %s" % (t.Name, " | ".join(errs)))


def make_type(src, name, layers):
    t = find_type(type(src), name)
    if t is not None:
        return t
    t = src.Duplicate(name)
    try:
        return set_layers(t, layers)
    except Exception:
        doc.Delete(t.Id)      # never leave a half-made type holding the name
        raise


def setup():
    lv = sorted(DB.FilteredElementCollector(doc).OfClass(DB.Level), key=lambda l: l.Elevation)
    levels = {}
    for i, (name, mm) in enumerate(sorted(model["levels"].items(), key=lambda kv: kv[1])):
        if i < len(lv):
            l = lv[i]; l.Elevation = mm / FT
        else:
            l = DB.Level.Create(doc, mm / FT)
        l.Name = name
        levels[name] = l
    S["levels"] = levels
    S["egl"] = levels["EGL"]
    mats = {}
    for k, (r, gg, b) in COLORS.items():
        mid = DB.Material.Create(doc, "Maitri " + k)
        m = doc.GetElement(mid); m.Color = DB.Color(r, gg, b)
        m.SurfaceForegroundPatternColor = DB.Color(r, gg, b)
        if k == "glass":
            m.Transparency = 60
        mats[k] = mid
    S["mats"] = mats
    S["base_wall"] = single_layer_source(DB.WallType, lambda t: t.Kind == DB.WallKind.Basic)
    S["wall_types"] = {}
    st = DB.MaterialFunctionAssignment.Structure
    S["roof_type"] = make_type(single_layer_source(DB.RoofType), "Maitri roof 150",
                               [(st, 150, mats["roof"])])
    S["floor_type"] = make_type(single_layer_source(DB.FloorType, lambda t: not t.IsFoundationSlab),
                                "Maitri slab 275", [(st, 275, mats["slab"])])
    return {"levels": list(levels), "materials": list(mats), "base_wall": S["base_wall"].Name,
            "roof_type": S["roof_type"].Name, "floor_type": S["floor_type"].Name, "clad": CLAD}


def wall_type(kind, thick, clad=False):
    key = (kind, int(thick), bool(clad))
    if key not in S["wall_types"]:
        st = DB.MaterialFunctionAssignment.Structure
        layers = [(st, thick, S["mats"][kind])]
        name = "Maitri %s %d" % (kind, int(thick))
        if clad:
            layers.insert(0, (DB.MaterialFunctionAssignment.Finish1, CLAD["thickness"], S["mats"]["clad"]))
            name += " + %s %d" % (CLAD["name"], CLAD["thickness"])
        S["wall_types"][key] = make_type(S["base_wall"], name, layers)
    return S["wall_types"][key]


def face_outside(wl, w):
    """Core centre line on the drawn line, exterior (cladding) face to the model's outside side."""
    wl.get_Parameter(DB.BuiltInParameter.WALL_KEY_REF_PARAM).Set(1)   # 1 = core centreline
    (x1, y1), (x2, y2) = w["start"], w["end"]
    want = (-(y2 - y1), x2 - x1) if w["outside"] == "left" else (y2 - y1, -(x2 - x1))
    doc.Regenerate()   # a new wall has no faces (and no Orientation) until regenerated
    o = wl.Orientation
    if o.X * want[0] + o.Y * want[1] < 0:
        wl.Flip()


def walls():
    made, fails, clad = [], [], 0
    for i, w in enumerate(model["walls"]):
        wl = None
        try:
            is_clad = bool(CLAD) and w["kind"] == "wall" and w.get("outside") in ("left", "right")
            line = DB.Line.CreateBound(xyz(w["start"]), xyz(w["end"]))
            h = (w["top"] - w["base"]) / FT
            wl = DB.Wall.Create(doc, line, wall_type(w["kind"], w["thickness"], is_clad).Id,
                                S["egl"].Id, h, w["base"] / FT, False, False)
            if is_clad:
                face_outside(wl, w); clad += 1
            made.append((wl, w))
        except Exception as e:
            fails.append("%d: %s" % (i, str(e).splitlines()[0]))
            try:
                if wl is not None and wl.IsValidObject:
                    doc.Delete(wl.Id)   # do not leave a half-set-up wall behind
            except Exception:
                pass
    S["walls"] = made
    return {"made": len(made), "clad": clad, "types": sorted(t.Name for t in S["wall_types"].values()),
            "failed": fails[:10], "n_failed": len(fails)}


def floors():
    n = 0
    for f in model["floors"]:
        loop = DB.CurveLoop()
        pts = f["outline"]
        for a, b in zip(pts, pts[1:] + pts[:1]):
            loop.Append(DB.Line.CreateBound(xyz(a), xyz(b)))
        loops = List[DB.CurveLoop](); loops.Add(loop)
        fl = DB.Floor.Create(doc, loops, S["floor_type"].Id, S["egl"].Id)
        fl.get_Parameter(DB.BuiltInParameter.FLOOR_HEIGHTABOVELEVEL_PARAM).Set(f["top"] / FT)
        n += 1
    return n


def roofs():
    out = {}
    S["roofs"] = {}
    for r in model["roofs"]:
        pts = r["outline"]
        arr = DB.CurveArray()
        for a, b in zip(pts, pts[1:] + pts[:1]):
            arr.Append(DB.Line.CreateBound(xyz(a), xyz(b)))
        roof, curves = out_call(doc.Create.NewFootPrintRoof, (arr, S["egl"], S["roof_type"]),
                                DB.ModelCurveArray())
        i = r["eave_edge"]
        ea, eb = pts[i], pts[(i + 1) % len(pts)]
        mid = ((ea[0] + eb[0]) / 2 / FT, (ea[1] + eb[1]) / 2 / FT)
        slope = math.tan(math.radians(r["pitch_deg"]))
        hit = 0
        for mc in curves:
            c = mc.GeometryCurve
            m = c.Evaluate(0.5, True)
            is_eave = math.hypot(m.X - mid[0], m.Y - mid[1]) < 0.05
            roof.set_DefinesSlope(mc, is_eave)
            if is_eave:
                roof.set_SlopeAngle(mc, slope); hit += 1
        roof.get_Parameter(DB.BuiltInParameter.ROOF_LEVEL_OFFSET_PARAM).Set(r["eave_mm"] / FT)
        S["roofs"][r["id"]] = roof
        out[r["id"]] = {"eave_edges_found": hit, "id": roof.Id.Value}
    return out


def shapes():
    """Each mesh in MESHES as a DirectShape (Generic Models); a mesh that will not build is skipped and listed."""
    if not MESHES or not os.path.isfile(MESHES):
        return {"made": 0, "failed": [], "n_failed": 0}
    data = json.load(open(MESHES))
    cat = DB.ElementId(DB.BuiltInCategory.OST_GenericModel)
    made, fails = 0, []
    for m in data.get("meshes", []):
        try:
            V = m["vertices"]
            b = DB.TessellatedShapeBuilder()
            b.OpenConnectedFaceSet(False)
            for f in m.get("polys") or m["faces"]:   # flat faces as one polygon each (a pane: one trapezium)
                pts = List[DB.XYZ]()  # CPython 3 Revit cannot build a .NET List from a Python list: Add each point
                for i in f:
                    pts.Add(DB.XYZ(V[i][0] / FT, V[i][1] / FT, V[i][2] / FT))
                b.AddFace(DB.TessellatedFace(pts, DB.ElementId.InvalidElementId))
            b.CloseConnectedFaceSet()
            b.Target = DB.TessellatedShapeBuilderTarget.AnyGeometry
            b.Fallback = DB.TessellatedShapeBuilderFallback.Mesh
            b.Build()
            ds = DB.DirectShape.CreateElement(doc, cat)
            ds.SetShape(b.GetBuildResult().GetGeometricalObjects())
            ds.SetName(m["name"])
            made += 1
        except Exception as e:
            fails.append("%s: %s" % (m.get("name"), str(e).splitlines()[0] if str(e) else type(e).__name__))
    return {"made": made, "failed": fails[:10], "n_failed": len(fails)}


def attach():
    ok, err = 0, None
    for wl, w in S["walls"]:
        rid = w.get("attach_roof")
        if not rid or rid not in S["roofs"]:
            continue
        try:
            wl.AddAttachment(S["roofs"][rid].Id, DB.AttachmentLocation.Top)
            ok += 1
        except Exception as e:
            err = str(e)
    return {"attached": ok, "last_error": err}


def link():
    opts = DB.DWGImportOptions()
    opts.Unit = DB.ImportUnit.Millimeter
    opts.Placement = DB.ImportPlacement.Origin
    opts.ThisViewOnly = True
    opts.ColorMode = DB.ImportColorMode.Preserved
    view = next(v for v in DB.FilteredElementCollector(doc).OfClass(DB.ViewPlan)
                if not v.IsTemplate and v.GenLevel is not None and v.GenLevel.Id == S["egl"].Id)
    ok, eid = out_call(doc.Link, (DWG, opts, view), DB.ElementId.InvalidElementId)
    S["plan"] = view
    ox, oy = model["origin_in_drawing"]
    inst = doc.GetElement(eid)
    pinned = inst.Pinned
    inst.Pinned = False          # Revit pins a new link; it cannot be moved while pinned
    DB.ElementTransformUtils.MoveElement(doc, eid, DB.XYZ(-ox / FT, -oy / FT, 0))
    inst.Pinned = pinned
    return {"linked": bool(ok), "view": view.Name}


def views():
    vft = next(x for x in DB.FilteredElementCollector(doc).OfClass(DB.ViewFamilyType)
               if x.ViewFamily == DB.ViewFamily.ThreeDimensional)
    made = []
    for name, eye in (("Maitri 3D SE", (1, -1, 0.8)), ("Maitri 3D NW", (-1, 1, 0.8))):
        v = DB.View3D.CreateIsometric(doc, vft.Id)
        v.Name = name
        e = DB.XYZ(*eye).Normalize()
        fwd = e.Negate()
        up = DB.XYZ(0, 0, 1).Subtract(fwd.Multiply(fwd.Z)).Normalize()
        v.SetOrientation(DB.ViewOrientation3D(DB.XYZ(e.X * 300, e.Y * 300, e.Z * 300), up, fwd))
        v.DisplayStyle = DB.DisplayStyle.ShadingWithEdges
        v.DetailLevel = DB.ViewDetailLevel.Fine
        made.append(v)
    S["views3d"] = made
    return [v.Name for v in made]


def export():
    files = []
    for v in S["views3d"] + ([S["plan"]] if "plan" in S else []):
        o = DB.ImageExportOptions()
        o.ExportRange = DB.ExportRange.SetOfViews
        ids = List[DB.ElementId](); ids.Add(v.Id)
        o.SetViewsAndSheets(ids)
        o.FilePath = os.path.join(CHECKS, v.Name.replace(":", ""))
        o.ZoomType = DB.ZoomFitType.FitToPage
        o.PixelSize = 2000
        o.HLRandWFViewsFileType = DB.ImageFileType.PNG
        o.ShadowViewsFileType = DB.ImageFileType.PNG
        o.FitDirection = DB.FitDirectionType.Horizontal
        doc.ExportImage(o)
        files.append(o.FilePath)
    return files


def counts():
    c = lambda cat: DB.FilteredElementCollector(doc).OfCategory(cat).WhereElementIsNotElementType().GetElementCount()
    return {"walls": c(DB.BuiltInCategory.OST_Walls), "roofs": c(DB.BuiltInCategory.OST_Roofs),
            "floors": c(DB.BuiltInCategory.OST_Floors),
            "shapes": DB.FilteredElementCollector(doc).OfClass(DB.DirectShape).GetElementCount()}


def save():
    o = DB.SaveAsOptions(); o.OverwriteExistingFile = True
    doc.SaveAs(RVT, o)
    return doc.PathName


os.makedirs(CHECKS, exist_ok=True)
step("setup", lambda: tx("Maitri setup", setup))
step("walls", lambda: tx("Maitri walls", walls))
step("floors", lambda: tx("Maitri floors", floors))
step("roofs", lambda: tx("Maitri roofs", roofs))
step("shapes", lambda: tx("Shapes", shapes))
step("attach", lambda: tx("Maitri attach", attach))
step("link", lambda: tx("Maitri DWG link", link))
step("views", lambda: tx("Maitri views", views))
step("export", export)
step("counts", counts)
step("revit_fixes", lambda: {"n": len(FIXED), "kinds": sorted(set(FIXED))})
step("save", save)
try:
    doc.Close(False)
except Exception:
    pass
res["done"] = True
log()
OUT = "done"

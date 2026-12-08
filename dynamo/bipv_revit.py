"""Revit side of the BIPV build, run from the Python Script node in BIPV_Build.dyn.

run(inputs, api) is plain orchestration and is unit-tested with a fake api. RevitApi holds every
Revit call; it can only run inside Revit/Dynamo and is NOT tested yet (no Revit on the build
machine). What one run does, inside one transaction:
  1. deletes elements an earlier run made (Comments start with "BIPV-AUTO"), so reruns are safe
  2. links the cleaned DWG (mm, origin to origin), unless a link to that file already exists
  3. per roof JSON: builds a footprint roof on the chosen level, only the eave edge sloped
  4. puts every tile on the roof's top face: a face-based family type if one is named, otherwise
     a thin DirectShape box (Generic Models) so it works before a product family exists; its
     thickness is the roof JSON's tile_thickness_mm, else the tile_thickness_mm input (9 mm).
     As in the section drawing, each box's lower (eave-side) edge is raised tile_lift_mm
     (JSON, else input, 11.6 mm) above the roof and its upper edge rests on it, so a row's lower
     edge clears the top of the row it overlaps. A family is placed flat on the face.
  5. writes a JSON log next to the first roof JSON for the AI and human review step

Inputs (dict): tile_jsons, dwg_path, level_name, roof_offset_mm, roof_type_name,
tile_family_type ("Family : Type" or ""), link_dwg, make_roofs, place_tiles, replace_previous,
log_path.
"""

from __future__ import annotations

import json
import math
import os
from contextlib import contextmanager

from bipv_core import TAG, MM_PER_FT, load_roof, parse_paths, tile_points_on_plane, tilt_tile

DEFAULTS = {
    "tile_jsons": "", "dwg_path": "", "level_name": "", "roof_offset_mm": 0.0,
    "roof_type_name": "", "tile_family_type": "", "link_dwg": True, "make_roofs": True,
    "place_tiles": True, "replace_previous": True, "log_path": "",
    "tile_thickness_mm": 9.0, "tile_lift_mm": 11.6,
}


def as_bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y")
    return bool(v)


def normalise(inputs: dict) -> dict:
    cfg = {**DEFAULTS, **{k: v for k, v in (inputs or {}).items() if v is not None}}
    for k in ("link_dwg", "make_roofs", "place_tiles", "replace_previous"):
        cfg[k] = as_bool(cfg[k])
    for k in ("roof_offset_mm", "tile_thickness_mm", "tile_lift_mm"):
        cfg[k] = float(cfg[k] or 0)
    cfg["tile_jsons"] = parse_paths(cfg["tile_jsons"])
    cfg["dwg_path"] = (parse_paths(cfg["dwg_path"]) or [""])[0]
    return cfg


def default_log_path(cfg: dict) -> str:
    if cfg["log_path"]:
        return cfg["log_path"]
    if cfg["tile_jsons"]:
        return os.path.join(os.path.dirname(os.path.abspath(cfg["tile_jsons"][0])),
                            "revit_build_log.json")
    return ""


def run(inputs: dict, api) -> dict:
    cfg = normalise(inputs)
    report = {"ok": True, "removed_previous": 0, "linked_dwg": None, "roofs": [], "errors": []}
    plans = []
    for path in cfg["tile_jsons"]:
        try:
            plans.append(load_roof(path))
        except Exception as exc:  # bad file: report it, build the rest
            report["errors"].append(f"{path}: {exc}")
    if not plans:
        report["errors"].append("no usable roof JSON given (tile_jsons)")

    level = api.level(cfg["level_name"]) if plans or cfg["link_dwg"] else None
    with api.transaction("BIPV build"):
        if cfg["replace_previous"]:
            report["removed_previous"] = api.delete_tagged(TAG)
        if cfg["link_dwg"] and cfg["dwg_path"]:
            try:
                report["linked_dwg"] = api.link_dwg(cfg["dwg_path"], level)
            except Exception as exc:
                report["errors"].append(f"link {cfg['dwg_path']}: {exc}")
        symbol = None
        if cfg["place_tiles"] and cfg["tile_family_type"]:
            symbol = api.tile_symbol(cfg["tile_family_type"])
            if symbol is None:
                report["errors"].append(
                    f"family type '{cfg['tile_family_type']}' not loaded: using DirectShape")
        for plan in plans:
            report["roofs"].append(build_roof(plan, cfg, api, level, symbol))

    report["ok"] = not report["errors"] and all(not r["errors"] for r in report["roofs"])
    log = default_log_path(cfg)
    if log:
        with open(log, "w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2, default=str)
        report["log"] = log
    return report


def build_roof(plan: dict, cfg: dict, api, level, symbol) -> dict:
    r = {"roof": plan["roof"], "warnings": list(plan["warnings"]), "errors": [],
         "roof_id": None, "tiles_expected": len(plan["tiles"]), "tiles_placed": 0,
         "tile_mode": None, "kwp_expected": plan["kwp"]}
    if not cfg["make_roofs"]:
        return r
    try:
        roof = api.create_roof(plan, level, cfg["roof_offset_mm"], cfg["roof_type_name"])
        r["roof_id"] = api.element_id(roof)
    except Exception as exc:
        r["errors"].append(f"roof: {exc}")
        return r
    if not cfg["place_tiles"] or not plan["tiles"]:
        return r
    try:
        top = api.top_face(roof)
    except Exception as exc:
        r["errors"].append(f"top face: {exc}")
        return r
    r["tile_mode"] = "family" if symbol is not None else "directshape"
    thick_mm = plan.get("tile_thickness_mm") or cfg["tile_thickness_mm"]
    r["tile_thickness_mm"] = thick_mm
    lift_mm = plan.get("tile_lift_mm")
    lift_mm = cfg["tile_lift_mm"] if lift_mm is None else lift_mm
    r["tile_lift_mm"] = lift_mm
    if symbol is not None and lift_mm:
        r["warnings"].append("tile family placed flat on the roof face: tile_lift_mm is only "
                             "used for DirectShape tiles")
    for i, tile in enumerate(plan["tiles"], 1):
        pts = tile_points_on_plane(tile, top["origin"], top["normal"])
        tag = f"{plan['tag']} T{i:03d}"
        try:
            if symbol is not None:
                api.place_family(symbol, top, pts["centre"], plan["along_eave"], tag,
                                 plan["tile_watt"])
            else:
                tilted = tilt_tile(pts, top["normal"], lift_mm / MM_PER_FT)
                api.place_directshape(tilted["corners"], tilted["normal"],
                                      thick_mm / MM_PER_FT, tag)
            r["tiles_placed"] += 1
        except Exception as exc:
            r["errors"].append(f"tile {i}: {exc}")
            if len(r["errors"]) >= 5:
                r["errors"].append("stopped after 5 tile errors")
                break
    return r


# --------------------------------------------------------------------- Revit adapter

class RevitApi:  # pragma: no cover - needs Revit
    """Thin wrapper over the Revit API as seen from a Dynamo Python node (PythonNet3)."""

    def __init__(self):
        import clr
        clr.AddReference("RevitAPI")
        clr.AddReference("RevitServices")
        import Autodesk.Revit.DB as DB
        from RevitServices.Persistence import DocumentManager
        from RevitServices.Transactions import TransactionManager
        self.clr, self.DB = clr, DB
        self.doc = DocumentManager.Instance.CurrentDBDocument
        self.tm = TransactionManager.Instance

    # -- helpers
    def _xyz(self, p):
        return self.DB.XYZ(p[0], p[1], p[2] if len(p) > 2 else 0.0)

    def _out(self, method, args, placeholder):
        """Call a method with a trailing out parameter under PythonNet3 or IronPython."""
        try:
            res = method(*args, placeholder)
            if isinstance(res, tuple):
                return res[0], res[-1]
            return res, placeholder
        except TypeError:
            ref = self.clr.Reference[type(placeholder)](placeholder)
            res = method(*args, ref)
            return res, ref.Value

    def _collect(self, cls):
        return list(self.DB.FilteredElementCollector(self.doc).OfClass(cls))

    def _comment(self, el, text):
        p = el.get_Parameter(self.DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS)
        if p is not None and not p.IsReadOnly:
            p.Set(text)

    def element_id(self, el):
        eid = el.Id
        return getattr(eid, "Value", None) or getattr(eid, "IntegerValue", None)

    @contextmanager
    def transaction(self, name):
        self.tm.EnsureInTransaction(self.doc)
        try:
            yield
        finally:
            self.tm.TransactionTaskDone()

    # -- lookups
    def level(self, name):
        levels = sorted(self._collect(self.DB.Level), key=lambda lv: lv.Elevation)
        if not levels:
            raise RuntimeError("the project has no levels")
        if name:
            for lv in levels:
                if lv.Name == name:
                    return lv
            raise RuntimeError(f"level '{name}' not found")
        return levels[-1]  # default: the top level, where roofs usually sit

    def tile_symbol(self, family_type):
        fam, _, typ = (s.strip() for s in family_type.partition(":"))
        for sym in self._collect(self.DB.FamilySymbol):
            if sym.Family.Name == fam and (not typ or sym.Name == typ):
                if not sym.IsActive:
                    sym.Activate()
                    self.doc.Regenerate()
                return sym
        return None

    # -- steps
    def delete_tagged(self, prefix):
        bip = self.DB.BuiltInParameter.ALL_MODEL_INSTANCE_COMMENTS
        ids = []
        for el in self.DB.FilteredElementCollector(self.doc).WhereElementIsNotElementType():
            p = el.get_Parameter(bip)
            if p is not None and (p.AsString() or "").startswith(prefix):
                ids.append(el.Id)
        for eid in ids:
            self.doc.Delete(eid)
        return len(ids)

    def link_dwg(self, path, level):
        name = os.path.basename(path).lower()
        for t in self._collect(self.DB.CADLinkType):
            if t.Name.lower() == name:
                return f"already linked: {t.Name}"
        opts = self.DB.DWGImportOptions()
        opts.Unit = self.DB.ImportUnit.Millimeter
        opts.Placement = self.DB.ImportPlacement.Origin
        opts.ThisViewOnly = False
        view = next((v for v in self._collect(self.DB.ViewPlan)
                     if not v.IsTemplate and v.GenLevel is not None
                     and v.GenLevel.Id == level.Id), None)
        if view is None:
            raise RuntimeError(f"no plan view for level {level.Name}")
        ok, eid = self._out(self.doc.Link, (path, opts, view), self.DB.ElementId.InvalidElementId)
        if not ok:
            raise RuntimeError("Revit refused the link")
        return f"linked: {os.path.basename(path)} (id {getattr(eid, 'Value', eid)})"

    def create_roof(self, plan, level, offset_mm, roof_type_name):
        DB = self.DB
        types = self._collect(DB.RoofType)
        rtype = next((t for t in types if t.Name == roof_type_name), None) if roof_type_name \
            else None
        rtype = rtype or (types[0] if types else None)
        if rtype is None:
            raise RuntimeError("no roof type in the project")
        loop = DB.CurveArray()
        for a, b in plan["segments"]:
            loop.Append(DB.Line.CreateBound(self._xyz(a), self._xyz(b)))
        roof, curves = self._out(self.doc.Create.NewFootPrintRoof,
                                 (loop, level, rtype), DB.ModelCurveArray())
        eave = plan["segments"][plan["eave_index"]] if plan["eave_index"] is not None else None
        from bipv_core import same_segment
        for mc in curves:
            c = mc.GeometryCurve
            seg = ((c.GetEndPoint(0).X, c.GetEndPoint(0).Y), (c.GetEndPoint(1).X, c.GetEndPoint(1).Y))
            is_eave = eave is not None and plan["slope"] > 0 and same_segment(seg, eave)
            self._set_indexed(roof, "DefinesSlope", mc, is_eave)
            if is_eave:
                self._set_indexed(roof, "SlopeAngle", mc, plan["slope"])
        p = roof.get_Parameter(DB.BuiltInParameter.ROOF_LEVEL_OFFSET_PARAM)
        if p is not None and not p.IsReadOnly:
            p.Set(offset_mm / MM_PER_FT)
        self._comment(roof, plan["tag"])
        self.doc.Regenerate()
        return roof

    def _set_indexed(self, obj, prop, key, value):
        setter = getattr(obj, "set_" + prop, None)
        if setter is not None:
            setter(key, value)
        else:
            getattr(obj, prop)[key] = value

    def top_face(self, roof):
        DB = self.DB
        opt = DB.Options()
        opt.ComputeReferences = True
        best = None
        for g in roof.get_Geometry(opt):
            for face in getattr(g, "Faces", []) or []:
                n = getattr(face, "FaceNormal", None)
                if n is not None and n.Z > 0.1 and (best is None or face.Area > best.Area):
                    best = face
        if best is None:
            raise RuntimeError("roof has no upward face")
        o, n = best.Origin, best.FaceNormal
        return {"origin": (o.X, o.Y, o.Z), "normal": (n.X, n.Y, n.Z), "face": best}

    def place_family(self, symbol, top, centre, along, tag, watt):
        DB = self.DB
        inst = self.doc.Create.NewFamilyInstance(
            top["face"].Reference, self._xyz(centre), DB.XYZ(along[0], along[1], 0), symbol)
        self._comment(inst, tag)
        if watt is not None:
            p = inst.LookupParameter("BIPV_Watt")
            if p is not None and not p.IsReadOnly:
                p.Set(float(watt))
        return inst

    def place_directshape(self, corners, normal, thickness_ft, tag):
        DB = self.DB
        from System.Collections.Generic import List
        loop = DB.CurveLoop()
        pts = [self._xyz(p) for p in corners]
        for a, b in zip(pts, pts[1:] + pts[:1]):
            loop.Append(DB.Line.CreateBound(a, b))
        loops = List[DB.CurveLoop]()
        loops.Add(loop)
        solid = DB.GeometryCreationUtilities.CreateExtrusionGeometry(
            loops, self._xyz(normal), thickness_ft)
        ds = DB.DirectShape.CreateElement(self.doc, DB.ElementId(DB.BuiltInCategory.OST_GenericModel))
        shape = List[DB.GeometryObject]()
        shape.Add(solid)
        ds.SetShape(shape)
        try:
            ds.SetName(tag)
        except Exception:
            pass
        self._comment(ds, tag)
        return ds


def dynamo_main(IN):  # pragma: no cover - entry point used by the .dyn Python node
    keys = ["tile_jsons", "dwg_path", "level_name", "roof_offset_mm", "roof_type_name",
            "tile_family_type", "link_dwg", "make_roofs", "place_tiles", "replace_previous"]
    inputs = dict(zip(keys, IN))
    return json.dumps(run(inputs, RevitApi()), indent=2, default=str)

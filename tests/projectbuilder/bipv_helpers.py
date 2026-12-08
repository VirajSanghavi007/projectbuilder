"""Test helper: stand in for the partner by laying roof tiles with fit_tiles and writing them in the import format."""

import math

from projectbuilder.bipv import importer

TILE_SPEC = {"name": "Tile 1200x420", "watt": 100, "thickness_mm": 9}


def fitted_tiles(model: dict, roof_id: str, margin=300.0, overlap=10.0) -> list[dict]:
    """fit_tiles.fit on the model's roof outline (model frame), as import components."""
    import fit_tiles
    r = next(x for x in model["roofs"] if x["id"] == roof_id)
    pts, i = r["outline"], r["eave_edge"]
    (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % len(pts)]
    downslope = math.degrees(math.atan2(y2 - y1, -(x2 - x1))) % 360
    res = fit_tiles.fit(pts, r["pitch_deg"], margin=margin, downslope_deg=downslope, overlap=overlap)
    lay = fit_tiles.layout(pts, res)
    return [{"id": f"{roof_id}-{k + 1}", "type": "roof_tiles", "host": roof_id,
             "outline": [[float(x), float(y)] for x, y in t["corners_mm"]], "spec": dict(TILE_SPEC)}
            for k, t in enumerate(lay["tiles"])]


def import_doc(components: list, frame="model") -> dict:
    return {"format": importer.FORMAT, "units": "mm", "frame": frame, "components": components}

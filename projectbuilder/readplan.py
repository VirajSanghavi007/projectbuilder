"""The step 1 review picture of what was read from the drawing: roofs with their id, pitch and drain arrow,
walls by kind, floors. The raw drawing (plan.png) shows what the DWG holds; this one shows what the tools made of
it, so the reviewer can judge the reading (Viraj's audit, 2026-12-08).

    render_read(model, out_png, north_deg=0, missing=[...]) -> {"png", "roofs", "walls", "glass", "stone", ...}

Pure drawing of model.json (model frame, mm); it never changes geometry.
"""

from __future__ import annotations

import math
from pathlib import Path

WALL_COLORS = {"wall": "#4b5563", "glass": "#2b8cc4", "stone": "#a16207"}
COMPASS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]


def _centroid(pts: list) -> tuple[float, float]:
    """Area centroid of a simple polygon (vertex mean if it has no area)."""
    a = cx = cy = 0.0
    n = len(pts)
    for i in range(n):
        (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % n]
        c = x0 * y1 - x1 * y0
        a += c
        cx += (x0 + x1) * c
        cy += (y0 + y1) * c
    if abs(a) < 1e-9:
        return sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
    return cx / (3 * a), cy / (3 * a)


def drain_arrow(roof: dict) -> tuple[tuple[float, float], tuple[float, float]]:
    """From the roof's centre to the middle of its eave edge: the way the water runs."""
    pts = roof["outline"]
    i = roof["eave_edge"]
    (x1, y1), (x2, y2) = pts[i], pts[(i + 1) % len(pts)]
    return _centroid(pts), ((x1 + x2) / 2, (y1 + y2) / 2)


def compass(dx: float, dy: float, north_deg: float = 0.0) -> str:
    """8-point compass name of a drawing direction; north_deg is drawing up to true north, clockwise."""
    az = (math.degrees(math.atan2(dx, dy)) - north_deg) % 360
    return COMPASS[int((az + 22.5) // 45) % 8]


def roof_label(roof: dict, north_deg: float = 0.0) -> str:
    (x0, y0), (x1, y1) = drain_arrow(roof)
    return f"{roof['id']}  {roof['pitch_deg']:g} deg, drains {compass(x1 - x0, y1 - y0, north_deg)}"


def render_read(model: dict, out_png: Path, north_deg: float = 0.0, missing: list | None = None,
                dpi: int = 110) -> dict:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Polygon

    out_png = Path(out_png)
    fig, ax = plt.subplots(figsize=(11, 8))
    counts = {"wall": 0, "glass": 0, "stone": 0}
    for f in model.get("floors", []):
        ax.add_patch(Polygon(f["outline"], closed=True, facecolor="#e5e7eb", edgecolor="#9ca3af", lw=0.6,
                             zorder=1))
    for w in model.get("walls", []):
        kind = w.get("kind", "wall")
        counts[kind] = counts.get(kind, 0) + 1
        (x0, y0), (x1, y1) = w["start"], w["end"]
        ax.plot([x0, x1], [y0, y1], color=WALL_COLORS.get(kind, "#111827"), lw=1.0 + w.get("thickness", 200) / 150,
                solid_capstyle="butt", zorder=3)
    labels = []
    for r in model.get("roofs", []):
        ax.add_patch(Polygon(r["outline"], closed=True, facecolor="#f59e0b", alpha=0.25, edgecolor="#b45309",
                             lw=1.4, zorder=2))
        (x0, y0), (x1, y1) = drain_arrow(r)
        ax.annotate("", xy=(x0 + (x1 - x0) * 0.8, y0 + (y1 - y0) * 0.8), xytext=(x0, y0),
                    arrowprops={"arrowstyle": "-|>", "color": "#1d4ed8", "lw": 2}, zorder=5)
        text = roof_label(r, north_deg)
        labels.append(text)
        ax.text(x0, y0, text, ha="center", va="bottom", fontsize=9, zorder=6,
                bbox={"boxstyle": "round,pad=0.2", "fc": "white", "ec": "#b45309", "alpha": 0.9})
    # north arrow in the top right corner of the axes, turned by north_deg
    nx, ny = math.sin(math.radians(north_deg)), math.cos(math.radians(north_deg))
    ax.annotate("", xy=(0.95 + nx * 0.035, 0.88 + ny * 0.05), xytext=(0.95, 0.88), xycoords="axes fraction",
                arrowprops={"arrowstyle": "-|>", "color": "#c0392b", "lw": 2})
    ax.text(0.95 + nx * 0.055, 0.88 + ny * 0.075, "N", transform=ax.transAxes, ha="center", va="center",
            color="#c0392b", fontsize=11, fontweight="bold")
    title = (f"What was read: {len(labels)} roofs, {counts['wall']} walls, {counts['glass']} glass, "
             f"{counts['stone']} stone, {len(model.get('floors', []))} floors")
    if missing:
        title += "\nNot modelled: " + ", ".join(missing)
    ax.set_title(title, fontsize=11)
    ax.set_aspect("equal")
    ax.autoscale_view()
    ax.margins(0.08)
    ax.set_xlabel("mm (model frame)")
    ax.grid(True, lw=0.3, color="#d1d5db")
    out_png.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out_png, dpi=dpi, bbox_inches="tight")
    plt.close(fig)
    return {"png": str(out_png), "roofs": labels, "walls": counts["wall"], "glass": counts["glass"],
            "stone": counts["stone"], "floors": len(model.get("floors", [])), "missing": list(missing or [])}

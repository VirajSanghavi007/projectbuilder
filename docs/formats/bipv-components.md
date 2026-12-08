# BIPV components import format (interim)

Viraj's partner places the BIPV components in the 2D preprocessing step. ProjectBuilder step 3 imports them onto
the 3D model. The partner's real file format is not known yet, so this small JSON format stands in for it.
**Only `projectbuilder/bipv/importer.py` reads it.** When the real format arrives, change that module (and this
page); nothing else in ProjectBuilder knows the file layout.

Put the file in the project's `input/` folder (any name ending `.json`, default `input/components.json`).

```json
{
  "format": "projectbuilder-bipv/1",
  "units": "mm",
  "frame": "drawing",
  "shift": [0, 0],
  "components": [
    {"id": "T1", "type": "roof_tiles", "host": "R1",
     "outline": [[x, y], [x, y], [x, y], [x, y]], "orientation": "landscape",
     "spec": {"name": "Tile 1200x420", "watt": 100, "thickness_mm": 9, "price_key": "tile-1200"}},
    {"id": "S1", "type": "spandrel", "host": null,
     "line": [[x0, y0], [x1, y1]], "z": [2825, 3100], "orientation": "landscape",
     "spec": {"name": "Spandrel 1200x600", "watt": 120, "thickness_mm": 12}},
    {"id": "L1", "type": "louvers", "host": "wall:12",
     "outline": [[x, y], [x, y], [x, y], [x, y]], "z": [2900], "orientation": "horizontal",
     "spec": {"name": "Louver blade", "watt": 60, "thickness_mm": 30}}
  ]
}
```

## Top level

| Key | Required | Meaning |
|---|---|---|
| `format` | yes | `"projectbuilder-bipv/1"` |
| `units` | no | only `"mm"` |
| `frame` | no | `"drawing"` (default: DWG coordinates of the ground plan) or `"model"` (the `model.json` frame, origin already taken off) |
| `shift` | no | `[dx, dy]` mm added to every point first, for components drawn on a separate sheet (for example on the roof plan) |
| `components` | yes | list of components |

## Component

| Key | Required | Meaning |
|---|---|---|
| `id` | yes | unique text |
| `type` | yes | `roof_tiles`, `spandrel`, `facade`, `railing`, `floor`, `fins`, `louvers` |
| `host` | no | `R1` (a roof id), `F-R1` (a floor id) or `wall:<index into model walls>`; `null` or missing = found from the geometry |
| `outline` | by type | plan polygon, 3 or more `[x, y]` points |
| `line` | by type | plan segment `[[x0, y0], [x1, y1]]` |
| `z` | by type | heights above EGL in mm: `[z0, z1]` for vertical pieces, `[z]` for louvers |
| `orientation` | no | `portrait` / `landscape` for flat panels (shown only); fins are always `vertical`, louvers always `horizontal` (a different value is rejected) |
| `spec` | yes | `name` (text), `watt` (> 0), `thickness_mm` (> 0); optional `price_key` (text, default `<type>:<name>`), `placeholder` (true when the values are not a real product) |

## How each type is lifted onto the model

| Type | Geometry | Host (when not given) | 3D result |
|---|---|---|---|
| `roof_tiles` | `outline` | the roof that contains the outline's centre | outline laid on the roof's top plane (underside + roof thickness) |
| `floor` | `outline` | the floor slab that contains the centre | outline at the slab top |
| `spandrel`, `facade` | `line` + `z [z0, z1]` | the outside wall nearest the line (within its thickness plus 100 mm) | vertical rectangle on the wall's outside face |
| `railing` | `line` + `z [z0, z1]` | the floor whose edge is nearest the line (within 300 mm) | vertical rectangle |
| `fins` | `line` + `z [z0, z1]` | the wall nearest the line's first point (within 500 mm) | vertical blade along the line |
| `louvers` | `outline` + `z [z]` | the wall nearest the outline (within 500 mm) | horizontal blade at height z |

A component is **rejected** (listed with the reason in the gate, never placed) when its type is unknown, its
geometry keys are missing or malformed, its spec is incomplete, its host does not exist in the model, or no host
is near enough. Kinds the project does not use (`components` param) are skipped with a note.

The panel's tilt and azimuth (for the yield) come from its own plane: roof tiles from the roof, wall pieces from
the wall's outward side, railing facing away from its floor, floors and louvers facing up, fins facing the side
nearer south (northern hemisphere sites).

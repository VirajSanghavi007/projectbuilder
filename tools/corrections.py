"""The corrections sheet: reviewers record what a fit used and what it should have been.

One workbook (default corrections/corrections.xlsx), sheet "Corrections", one row per
project / roof / setting:

  Project | Roof | Setting | Value used | Correct value | Applies to | Reason | Reviewer | Date | Last run

After each run, fit_all.py writes "Value used" and "Last run" (it never touches the reviewer's
columns). A reviewer fills "Correct value" and "Applies to":
  this roof     - only this roof of this project
  this project  - every roof of this project
  all projects  - becomes the new default everywhere
Most specific wins: this roof > this project > all projects > built-in default. Two filled rows
at the same level for the same setting: the later Date wins (else the lower row), with a warning.
"expected_tiles" is never applied, only checked: a different tile count is flagged for review.
gap_mm and overlap_mm cannot both be above 0, and overlap_mm must be smaller than the tile's
up-slope size, and with an overlap tile_lift_mm must be at least tile_thickness_mm (else a
row's raised lower edge cuts into the row below): a roof whose settings break this is skipped and
listed for review.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

SHEET = "Corrections"
HELP = "How to use"
HEADERS = ["Project", "Roof", "Setting", "Value used", "Correct value", "Applies to", "Reason",
           "Reviewer", "Date", "Last run"]
SCOPES = ("this roof", "this project", "all projects")
RANK = {"this roof": 3, "this project": 2, "all projects": 1}
COMPASS = {"N": 0, "NE": 45, "E": 90, "SE": 135, "S": 180, "SW": 225, "W": 270, "NW": 315}

# setting: (kind, default, description)
SETTINGS = {
    "include": ("bool", True, "Fit tiles on this roof at all (yes / no)"),
    "downslope_deg": ("bearing", 180.0, "Direction the roof slopes DOWN to: degrees or N/E/S/W"),
    "pitch_deg": ("float", None, "Roof pitch in degrees (empty = from the drawing)"),
    "margin_mm": ("float", 300.0, "Clear band kept along every roof edge, mm"),
    "gap_mm": ("float", 0.0, "Gap between tiles, mm (0 when tiles overlap)"),
    "overlap_mm": ("float", 10.0, "How much each row laps over the row below, mm "
                   "(up the slope only; tiles side by side do not overlap)"),
    "tile_along_eave_mm": ("float", 1200.0, "Tile size along the eave, mm"),
    "tile_up_slope_mm": ("float", 420.0, "Tile size up the slope, mm"),
    "tile_watt": ("float", 100.0, "Peak watts per tile"),
    "tile_thickness_mm": ("float", 9.0, "Tile thickness, mm (used for the Revit tiles)"),
    "tile_lift_mm": ("float", 11.6, "How far each tile's lower (eave-side) edge sits above the "
                     "roof on its clip, mm; the upper edge rests on the roof (Revit tiles)"),
    "expected_tiles": ("int", None, "What the count should be (checked only, never applied)"),
}
CHECK_ONLY = {"expected_tiles"}


def parse_value(setting: str, raw):
    """Turn a cell into a typed value; None for an empty cell."""
    if setting not in SETTINGS:
        raise ValueError(f"unknown setting '{setting}'")
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    kind = SETTINGS[setting][0]
    text = str(raw).strip()
    if kind == "bool":
        if isinstance(raw, bool):
            return raw
        low = text.lower()
        if low in ("yes", "y", "true", "1"):
            return True
        if low in ("no", "n", "false", "0"):
            return False
        raise ValueError(f"{setting}: '{raw}' is not yes/no")
    if kind == "bearing" and text.upper() in COMPASS:
        return float(COMPASS[text.upper()])
    try:
        num = float(text)
    except ValueError:
        raise ValueError(f"{setting}: '{raw}' is not a number") from None
    if kind == "int":
        if num != int(num) or num < 0:
            raise ValueError(f"{setting}: '{raw}' is not a whole number")
        return int(num)
    if kind == "bearing":
        return num % 360
    if setting in ("pitch_deg",) and not 0 <= num < 90:
        raise ValueError(f"{setting}: {num} is outside 0-90")
    if setting in ("tile_along_eave_mm", "tile_up_slope_mm", "tile_watt",
                   "tile_thickness_mm") and num <= 0:
        raise ValueError(f"{setting}: must be above 0")
    if setting in ("margin_mm", "gap_mm", "overlap_mm", "tile_lift_mm") and num < 0:
        raise ValueError(f"{setting}: must not be negative")
    return num


def combination_errors(values: dict) -> list[str]:
    """Problems between settings that each look fine alone (empty list = all good)."""
    errors = []
    gap, overlap = values["gap_mm"], values["overlap_mm"]
    if gap > 0 and overlap > 0:
        errors.append(f"gap_mm {gap:g} and overlap_mm {overlap:g} both set: tiles either have "
                      "a gap or overlap, set the other to 0")
    depth = values["tile_up_slope_mm"]
    if overlap >= depth:
        errors.append(f"overlap_mm {overlap:g} must be smaller than tile_up_slope_mm "
                      f"({depth:g} mm)")
    lift, thick = values["tile_lift_mm"], values["tile_thickness_mm"]
    if overlap > 0 and lift < thick:
        errors.append(f"tile_lift_mm {lift:g} is less than tile_thickness_mm {thick:g}: "
                      "overlapping rows would cut into each other")
    return errors


def _date_key(v):
    if isinstance(v, dt.datetime):
        return v
    if isinstance(v, dt.date):
        return dt.datetime(v.year, v.month, v.day)
    if isinstance(v, str) and v.strip():
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
            try:
                return dt.datetime.strptime(v.strip(), fmt)
            except ValueError:
                pass
    return dt.datetime.min


@dataclass
class Row:
    line: int
    project: str
    roof: str
    setting: str
    used: object
    correct: object
    scope: str
    reason: str
    date: object


def read_rows(path: Path) -> list[Row]:
    """All data rows of the Corrections sheet (none if the file does not exist yet)."""
    path = Path(path)
    if not path.exists():
        return []
    from openpyxl import load_workbook
    ws = load_workbook(path)[SHEET]
    rows = []
    for i, vals in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        vals = list(vals) + [None] * (len(HEADERS) - len(vals))
        if not any(v not in (None, "") for v in vals):
            continue
        p, r, s, used, correct, scope, reason, _, date, _ = vals[:len(HEADERS)]
        rows.append(Row(i, str(p or "").strip(), str(r or "").strip(), str(s or "").strip(),
                        used, correct, str(scope or "").strip().lower(), str(reason or ""), date))
    return rows


def resolve(rows: list[Row], project: str, roof: str):
    """Settings for one roof: (values, sources, warnings). values has every setting."""
    values = {k: v[1] for k, v in SETTINGS.items()}
    sources = {k: "default" for k in SETTINGS}
    warnings = []
    best = {}  # setting -> (rank, date, line, value, scope)
    for row in rows:
        if row.correct is None or (isinstance(row.correct, str) and not row.correct.strip()):
            continue
        where = f"row {row.line}"
        if row.scope not in RANK:
            warnings.append(f"{where}: 'Applies to' must be one of {', '.join(SCOPES)}")
            continue
        if row.scope == "this roof" and (row.project != project or row.roof != roof):
            continue
        if row.scope == "this project" and row.project != project:
            continue
        try:
            value = parse_value(row.setting, row.correct)
        except ValueError as exc:
            warnings.append(f"{where}: {exc}")
            continue
        key = (RANK[row.scope], _date_key(row.date), row.line)
        old = best.get(row.setting)
        if old is not None and old[0][0] == key[0] and old[1] != value:
            warnings.append(f"{where}: two '{row.scope}' corrections for {row.setting}; "
                            "using the later one")
        if old is None or key > old[0]:
            best[row.setting] = (key, value, row.scope)
    for setting, (_, value, scope) in best.items():
        values[setting] = value
        sources[setting] = scope
    return values, sources, warnings


def _fmt(v):
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _new_workbook():
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation
    wb = Workbook()
    ws = wb.active
    ws.title = SHEET
    ws.append(HEADERS)
    for c in ws[1]:
        c.font = Font(bold=True)
    for col in ("E", "F", "G", "H", "I"):
        ws[f"{col}1"].fill = PatternFill("solid", fgColor="FFF2CC")   # reviewer columns
    widths = [16, 8, 20, 12, 14, 14, 40, 14, 12, 18]
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    ws.freeze_panes = "A2"
    scope_dv = DataValidation(type="list", formula1='"' + ",".join(SCOPES) + '"',
                              allow_blank=True)
    setting_dv = DataValidation(type="list", formula1=_setting_list(), allow_blank=False)
    ws.add_data_validation(scope_dv)
    ws.add_data_validation(setting_dv)
    scope_dv.add("F2:F5000")
    setting_dv.add("C2:C5000")
    _write_help(wb)
    return wb


def _setting_list() -> str:
    return '"' + ",".join(SETTINGS) + '"'


def _write_help(wb) -> None:
    """(Re)write the help sheet so it lists every current setting."""
    if HELP in wb.sheetnames:
        del wb[HELP]
    help_ws = wb.create_sheet(HELP)
    for line in (__doc__ or "").strip().splitlines():
        help_ws.append([line])
    help_ws.append([])
    help_ws.append(["Setting", "Default", "Meaning"])
    for k, (_, default, desc) in SETTINGS.items():
        help_ws.append([k, _fmt(default) if default is not None else "", desc])
    help_ws.column_dimensions["A"].width = 22
    help_ws.column_dimensions["C"].width = 70


def refresh_lists(wb) -> None:
    """An older sheet's Setting dropdown and help miss newer settings: bring them up to date."""
    for dv in wb[SHEET].data_validations.dataValidation:
        if "C2:" in str(dv.sqref):
            dv.formula1 = _setting_list()
    _write_help(wb)


def update_sheet(path: Path, project: str, used: dict[str, dict], when: str | None = None) -> int:
    """Write the values each roof used ({roof: {setting: value}}); keep reviewer columns.
    Returns how many rows were added."""
    from openpyxl import load_workbook
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        wb = load_workbook(path)
        refresh_lists(wb)
    else:
        wb = _new_workbook()
    ws = wb[SHEET]
    when = when or dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    index = {}
    for r in range(2, ws.max_row + 1):
        key = tuple(str(ws.cell(r, c).value or "").strip() for c in (1, 2, 3))
        index.setdefault(key, r)
    added = 0
    for roof, settings in used.items():
        for setting in SETTINGS:
            value = settings.get(setting)
            r = index.get((project, roof, setting))
            if r is None:
                ws.append([project, roof, setting])
                r = ws.max_row
                index[(project, roof, setting)] = r
                added += 1
            ws.cell(r, 4).value = _fmt(value) if value is not None else None
            ws.cell(r, 10).value = when
    wb.save(path)
    return added


def add_correction(path: Path, project: str, roof: str, setting: str, value, applies_to: str,
                   reason: str, reviewer: str = "ProjectBuilder", when: str | None = None) -> None:
    """Append one filled-in reviewer row (used by ProjectBuilder when a saved lesson is a setting)."""
    from openpyxl import load_workbook
    if setting not in SETTINGS:
        raise ValueError(f"unknown setting {setting!r}")
    if applies_to not in RANK:
        raise ValueError(f"'Applies to' must be one of {', '.join(SCOPES)}")
    parse_value(setting, value)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        wb = load_workbook(path)
        refresh_lists(wb)
    else:
        wb = _new_workbook()
    when = when or dt.datetime.now().strftime("%Y-%m-%d")
    wb[SHEET].append([project, roof, setting, None, _fmt(value), applies_to, reason, reviewer, when])
    wb.save(path)

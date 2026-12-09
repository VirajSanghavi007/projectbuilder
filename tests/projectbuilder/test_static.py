"""The web page: pinned three.js, gate controls, API paths that exist, no em dashes, and the viewer's sun math
(run in Node when it is installed)."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fakes import local_client
from fastapi.testclient import TestClient  # noqa: F401

from projectbuilder import server

STATIC = Path(server.__file__).resolve().parent / "static"
FILES = ("index.html", "app.js", "viewer.js", "sunmath.js", "style.css")


def read(name):
    return (STATIC / name).read_text(encoding="utf-8")


def test_static_files_exist():
    assert all((STATIC / f).is_file() for f in FILES)


def test_index_has_import_map_pinned_three_0_170_0():
    html = read("index.html")
    m = re.search(r'<script type="importmap">(.*?)</script>', html, re.S)
    imports = json.loads(m.group(1))["imports"]
    assert imports["three"] == "https://unpkg.com/three@0.170.0/build/three.module.js"
    assert imports["three/addons/"] == "https://unpkg.com/three@0.170.0/examples/jsm/"
    assert '<script type="module" src="/static/app.js">' in html


def test_index_has_gate_controls():
    html = read("index.html")
    for id_ in ("approve", "fix-text", "apply-fix", "answer-text", "send-answer", "lesson-card", "lesson-rule",
                "lesson-scope", "save-lesson", "skip-lesson", "rerun", "viewer", "steps", "gate", "projects",
                "new-project", "health", "lessons-table", "color-mode", "sun-date", "sun-time", "legend"):
        assert re.search(rf'id="{id_}"', html), id_


def test_lesson_scope_offers_the_three_scopes():
    html = read("index.html")
    sel = re.search(r'<select id="lesson-scope".*?</select>', html, re.S).group(0)
    assert re.findall(r'value="(\w+)"', sel) == ["surface", "project", "all"]


def test_no_em_dash_in_static_files():
    for f in FILES:
        assert "—" not in read(f), f


def test_viewer_uses_the_addons_it_needs():
    js = read("viewer.js")
    assert "three/addons/loaders/GLTFLoader.js" in js and "three/addons/controls/OrbitControls.js" in js
    assert "DirectionalLight" in js and "castShadow" in js and "shadowMap.enabled = true" in js
    # the glb has no normals (export3d writes POSITION and COLOR_0 only): lit materials need flat shading
    assert js.count("flatShading: true") + js.count("flatShading = true") >= 2


def test_every_api_path_in_app_js_is_a_server_route(tmp_path):
    app = server.create_app(tmp_path, client_factory=lambda: None, revit_factory=lambda: None,
                            pipeline_factory=lambda *a: None)
    routes = [(r.path, sorted(getattr(r, "methods", None) or [])) for r in app.routes]
    regexes = [re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", p.replace("{path:path}", ".+")) + "$")
               for p, _ in routes if p.startswith("/api/")]
    js = read("app.js")
    used = set(re.findall(r"`(/api/[^`?]*)", js)) | set(re.findall(r'"(/api/[^"?]*)"', js))
    assert len(used) >= 10
    for u in used:
        concrete = re.sub(r"\$\{[^}]+\}", "x", u)
        # a prefix the page completes with a suffix (e.g. `${step()}/approve`) counts when a route continues it
        assert any(rx.match(concrete) or rx.match(concrete + "/approve") for rx in regexes), u


def test_app_listens_to_the_event_stream_and_refetches():
    js = read("app.js")
    assert "new EventSource(" in js and "/events" in js
    assert re.search(r"addEventListener\(\s*\"status\"", js)


def test_static_is_served(tmp_path):
    c = local_client(server.create_app(tmp_path, client_factory=lambda: None, revit_factory=lambda: None,
                                     pipeline_factory=lambda *a: None))
    assert "importmap" in c.get("/").text
    r = c.get("/static/viewer.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"]


# ---------- the viewer's math, run in Node ----------
node = pytest.mark.skipif(shutil.which("node") is None, reason="Node is not installed")


def run_node(code: str):
    url = (STATIC / "sunmath.js").as_uri()
    js = f"import * as m from {json.dumps(url)};\nconsole.log(JSON.stringify(await (async () => {{ {code} }})()));"
    out = subprocess.run(["node", "--input-type=module", "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@node
@pytest.mark.parametrize("az,el,north,expect", [
    (0, 0, 0, [0, 0, -1]),        # due north, horizon: drawing +y -> scene -z
    (90, 0, 0, [1, 0, 0]),        # east: drawing +x -> scene +x
    (180, 0, 0, [0, 0, 1]),
    (0, 90, 0, [0, 1, 0]),        # zenith
    (90, 0, 90, [0, 0, -1]),      # north is 90 deg clockwise from drawing up: true east is drawing up
])
def test_sun_direction(az, el, north, expect):
    got = run_node(f"return m.sunDirection({az}, {el}, {north});")
    assert got == pytest.approx(expect, abs=1e-9)


@node
def test_sun_direction_matches_the_surface_azimuth_convention():
    """A surface whose outward normal points at the sun has the sun's azimuth (bipv/surfaces.tilt_azimuth)."""
    from projectbuilder.bipv.surfaces import tilt_azimuth
    for north in (0.0, 12.0, 250.0):
        for az in (30.0, 135.0, 300.0):
            x, y, z = run_node(f"return m.sunDirection({az}, 0, {north});")
            drawing_normal = (x, -z, y)            # scene (x, y, z) back to drawing (x, -z, y)
            assert tilt_azimuth(drawing_normal, north)[1] == pytest.approx(az, abs=1e-6)


@node
def test_ramp_ends_and_clamps():
    lo, mid, hi, under, flat = run_node(
        "return [m.ramp(0, 0, 10), m.ramp(5, 0, 10), m.ramp(10, 0, 10), m.ramp(-3, 0, 10), m.ramp(4, 4, 4)];")
    assert lo == [0.19, 0.31, 0.74] and hi == [0.96, 0.82, 0.16]
    assert under == lo and flat == hi and lo != mid != hi


@node
def test_dome_points_skip_below_horizon_and_scale():
    pts = run_node('return m.domePoints([{"az": 90, "el": 0}, {"az": 0, "el": 90}], 3, 0);')
    assert pts == [pytest.approx([3, 0, 0], abs=1e-9), pytest.approx([0, 3, 0], abs=1e-9)]


@node
def test_sun_at_interpolates_the_day_path():
    day = [{"t": "2026-06-21T06:00:00+05:30", "az": 60, "el": 0},
           {"t": "2026-06-21T12:00:00+05:30", "az": 180, "el": 80},
           {"t": "2026-06-21T18:00:00+05:30", "az": 300, "el": 0}]
    got = run_node(f"return [m.sunAt({json.dumps(day)}, 9), m.sunAt({json.dumps(day)}, 3)];")
    assert got[0] == {"az": 120, "el": 40} and got[1] is None


@node
def test_panel_colour_by_yield_uses_the_surface_and_kind_row():
    rows = [{"surface": "R1", "kind": "roof_tiles", "kwh_per_kwp": 1500},
            {"surface": "W2", "kind": "facade", "kwh_per_kwp": 700}]
    panels = [{"id": "a", "surface": "R1", "kind": "roof_tiles"}, {"id": "b", "surface": "W2", "kind": "facade"},
              {"id": "c", "surface": "W9", "kind": "facade"}]
    got = run_node(f"return m.yieldByPanel({json.dumps(panels)}, {json.dumps(rows)});")
    assert got == {"values": {"a": 1500, "b": 700}, "min": 700, "max": 1500}


def test_hidden_attribute_wins_over_display_rules():
    """#work is display: grid; without this rule the Lessons tab could not hide it."""
    css = read("style.css")
    assert re.search(r"\[hidden\]\s*\{\s*display:\s*none\s*!important;?\s*\}", css)


def test_plan_view_hides_the_3d_legend_and_tools():
    js = read("app.js")
    assert re.search(r'\$\("legend"\)\.hidden = !!plan', js) and re.search(r'\$\("viewer-tools"\)\.hidden = !!plan', js)


def test_gate_charts_are_drawn_as_svg_bars():
    js = read("app.js")
    assert "function barChart(" in js and "g.charts" in js
    assert "#257de0" in js            # the default single-series blue
    assert re.search(r"Math\.min\(24,", read("sunmath.js"))   # columns capped at 24 px


def test_header_shows_provider_model_and_project_cost():
    html, js = read("index.html"), read("app.js")
    assert 'id="llm-info"' in html and 'id="project-cost"' in html
    assert "h.models" in js and "cost_usd" in js


@node
def test_bar_chart_svg_geometry():
    """barChart lives in app.js (DOM code); its geometry helper is in sunmath.js so Node can test it."""
    got = run_node("return m.barLayout([10, 20, 5], 300, 120);")
    assert len(got["bars"]) == 3 and got["max"] == 20
    assert all(b["w"] <= 24 for b in got["bars"])
    tall = max(got["bars"], key=lambda b: b["h"])
    assert tall["h"] == pytest.approx(got["plotH"]) and tall["y"] + tall["h"] == pytest.approx(got["base"])
    assert got["bars"][2]["h"] == pytest.approx(got["plotH"] / 4)
    xs = [b["x"] for b in got["bars"]]
    assert xs == sorted(xs) and xs[0] >= 0 and xs[-1] + got["bars"][-1]["w"] <= 300


@node
def test_dome_points_drop_points_below_the_horizon():
    assert run_node('return m.domePoints([{"az": 90, "el": -4}, {"az": 90, "el": 10}], 1, 0);').__len__() == 1


@node
def test_sun_at_wraps_azimuth_through_north():
    day = [{"t": "2026-12-21T11:00:00+05:30", "az": 350, "el": 40},
           {"t": "2026-12-21T13:00:00+05:30", "az": 10, "el": 40}]
    assert run_node(f"return m.sunAt({json.dumps(day)}, 12);") == {"az": 0, "el": 40}
    back = [dict(day[0], az=10), dict(day[1], az=350)]
    assert run_node(f"return m.sunAt({json.dumps(back)}, 12);") == {"az": 0, "el": 40}


@node
def test_yield_by_panel_averages_several_rows_of_one_surface_and_kind():
    rows = [{"surface": "R1", "kind": "roof_tiles", "kwh_per_kwp": 1000},
            {"surface": "R1", "kind": "roof_tiles", "kwh_per_kwp": 1400}]
    got = run_node(f'return m.yieldByPanel([{{"id": "a", "surface": "R1", "kind": "roof_tiles"}}], {json.dumps(rows)});')
    assert got["values"] == {"a": 1200}


@node
def test_bar_columns_are_centred_in_equal_bands():
    got = run_node("return m.barLayout([1, 2, 3, 4], 300, 120);")
    band = (300 - 44 - 4) / 4
    centres = [b["x"] + b["w"] / 2 for b in got["bars"]]
    assert centres == pytest.approx([44 + band * (i + 0.5) for i in range(4)])


# ---------- audit fixes A5, A7, A8 ----------
@node
def test_next_step_after_approve():
    got = run_node('const S = ["drawing", "model", "bipv", "sun", "costing"];'
                   'return [m.nextStep(S, "drawing"), m.nextStep(S, "sun"), m.nextStep(S, "costing")];')
    assert got == ["model", "costing", "costing"]


def test_approve_moves_the_gate_to_the_next_step():
    js = read("app.js")
    assert re.search(r'\$\("approve"\)\.onclick = .*nextStep\(STEPS, shownStep\)', js)


@node
def test_versioned_url_changes_with_the_run():
    got = run_node('return [m.versioned("/a/model.glb", "2026-12-08T10:00:00"), m.versioned("/a/model.glb", null),'
                   ' m.versioned("/a/model.glb?x=1", "t")];')
    assert got == ["/a/model.glb?v=2026-12-08T10%3A00%3A00", "/a/model.glb", "/a/model.glb?x=1&v=t"]


def test_viewer_loads_the_glb_by_its_run_stamp():
    js = read("app.js")
    assert re.search(r"viewer\.load\(versioned\(fileUrl\(g\.glb\), runStamp\(", js)


@node
def test_compass_points_follow_north():
    got = run_node("return [m.compassPoints(10, 0), m.compassPoints(10, 90)];")
    north0 = {p["label"]: p["pos"] for p in got[0]}
    assert set(north0) == {"N", "E", "S", "W"}
    assert north0["N"] == pytest.approx([0, 0, -10]) and north0["E"] == pytest.approx([10, 0, 0])
    north90 = {p["label"]: p["pos"] for p in got[1]}
    assert north90["E"] == pytest.approx([0, 0, -10])      # true east is drawing up when north is 90 deg


@node
def test_camera_backs_off_to_show_the_whole_dome():
    near, far = run_node("return [m.cameraDistance(20, false), m.cameraDistance(20, true)];")
    assert far > 1.5 * 20 * 1.8 and near < far       # outside the dome (radius 1.5 x size) with room to see it


def test_viewer_draws_compass_labels_and_a_sun_marker():
    js = read("viewer.js")
    assert "compassPoints(" in js and "cameraDistance(" in js
    assert "this.sunMarker" in js and "this.sunMarker.visible = up" in js


def test_fix_result_says_when_a_restart_is_needed():
    js = read("app.js")
    assert "fr.restart" in js and "kept_commit" in js


@node
def test_camera_distance_fits_the_dome_in_a_narrow_view():
    """The dome (radius 1.5 x size) must fit the narrower of the two field-of-view angles."""
    import math
    wide, narrow = run_node("return [m.cameraDistance(20, true, 1.6, 45), m.cameraDistance(20, true, 0.57, 45)];")
    r = 1.5 * 20
    half_h = math.radians(45 / 2)
    half_w = math.atan(math.tan(half_h) * 0.57)
    assert narrow >= r / math.sin(half_w) and narrow > wide
    assert wide >= r / math.sin(half_h)


def test_static_files_are_revalidated_every_load(tmp_path):
    """After an update the browser must not run an old viewer.js next to a new sunmath.js (seen in the audit)."""
    app = server.create_app(tmp_path, client_factory=lambda: None, revit_factory=lambda: None)
    c = local_client(app)
    for name in ("app.js", "viewer.js", "sunmath.js", "style.css"):
        r = c.get(f"/static/{name}")
        assert r.status_code == 200 and r.headers["cache-control"] == "no-cache", name
    assert c.get("/").headers["cache-control"] == "no-cache"


def test_page_loads_every_local_script_by_a_content_versioned_url(tmp_path):
    """A browser that cached viewer.js before no-cache existed kept running it (seen in the browser pane): the page
    must name each local file by a URL that changes with its content, scripts imported by app.js included."""
    import hashlib
    import re
    app = server.create_app(tmp_path, client_factory=lambda: None, revit_factory=lambda: None)
    c = local_client(app)
    page = c.get("/").text
    for name in ("app.js", "viewer.js", "sunmath.js", "style.css"):
        v = hashlib.sha256((server.STATIC / name).read_bytes()).hexdigest()[:12]
        assert f"/static/{name}?v={v}" in page, name
        assert c.get(f"/static/{name}?v={v}").status_code == 200
    imports = json.loads(re.search(r'<script type="importmap">(.*?)</script>', page, re.S).group(1))["imports"]
    assert imports["/static/viewer.js"].startswith("/static/viewer.js?v=")
    assert imports["/static/sunmath.js"].startswith("/static/sunmath.js?v=")
    assert imports["three"].startswith("https://unpkg.com/three@")


@node
@pytest.mark.parametrize("secs,expect", [(0, "0 s"), (8.4, "8 s"), (59.6, "1 min 0 s"), (72, "1 min 12 s"),
                                         (-3, "0 s")])
def test_elapsed(secs, expect):
    assert run_node(f"return m.elapsed({secs});") == expect


@node
@pytest.mark.parametrize("usd,expect", [(0, "$0.00"), (0.004, "under $0.01"), (0.021, "$0.02"), (3.456, "$3.46")])
def test_money_never_shows_zero_once_spent(usd, expect):
    assert run_node(f"return m.money({usd});") == expect


def test_page_has_the_activity_feed():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'id="now"' in html and 'id="activity-list"' in html
    assert "/activity?step=" in js and "setInterval(tickNow" in js and "Working..." not in js


def test_apply_fix_works_while_a_step_asks_a_question():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert 'id="question-skip"' in html
    assert 's.status === "waiting_human" && s.mode !== "fix"' in js and "|| asking" in js


@node
@pytest.mark.parametrize("hash_,expect", [("#project=yugee-run", "yugee-run"), ("#project=Yugee%20Run2", "Yugee Run2"),
                                          ("", None), ("#other=x", None), ("#project=", None), ("#project=%E0%A4", None)])
def test_project_from_hash(hash_, expect):
    assert run_node(f"return m.projectFromHash({json.dumps(hash_)});") == expect


def test_page_opens_the_project_named_in_the_link():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "projectFromHash(location.hash)" in js and "if (name) openProject(name)" in js

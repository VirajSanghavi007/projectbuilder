"""End to end: the real server, Pipeline and step tools on data/Sample roof.dwg, driven by a scripted fake LLM
through all five gates (Revit off, PVGIS offline so yields are clear-sky). A live run on the Maitri drawing is
gated by PB_LIVE, the language model's key and Revit."""

import io
import json
import os
import time
from pathlib import Path

import httpx
import pytest
from fakes import local_client
from fastapi.testclient import TestClient  # noqa: F401

from fakes import FakeClient, msg, tool
from bipv_helpers import fitted_tiles, import_doc
from projectbuilder import server
from projectbuilder.project import STEPS
from projectbuilder.runner import Pipeline
from projectbuilder.steps import sun as sun_step

ROOT = Path(__file__).resolve().parents[2]
MAITRI_DWG = ROOT / "data" / "261017_Maitri_Architectural Drawings.dwg"
SAMPLE_PARAMS = {"roof_layers": ["A Roof", "A Elevation 03"], "north_deg": 0.0,
                 "levels": {"EGL": 0, "Roof eave": 3900}, "layer_map": {"wall": [], "glass": [], "stone": []},
                 "slope_down": {"R1": "S", "R2": "E", "R3": "N", "R5": "S"}}


def turns(*calls, summary):
    """One tool call per assistant turn, then finish_step."""
    return [msg(tool(name, args)) for name, args in calls] + [msg(tool("finish_step", {"summary": summary}))]


SCRIPT = (
    turns(("dwg_to_dxf", {}), ("list_layers", {}), ("read_labels", {}),
          ("set_params", {"params_json": json.dumps(SAMPLE_PARAMS)}), ("clean_roofs", {}), ("build_model", {}),
          ("verify_drawing", {}), ("render_plan", {}), summary="4 pitched roofs modelled, no walls")
    + turns(("build_revit", {}), ("export_3d", {}), summary="Revit not available: glb, obj and dae made")
    + turns(("list_inputs", {}), ("import_components", {"file": "tiles.json"}), ("export_3d", {}),
            summary="roof tiles imported")
    + turns(("set_site", {"lat": 23.03, "lon": 72.58, "tz": "Asia/Kolkata"}), ("compute_sun_path", {}),
            ("compute_yields", {}), summary="yields computed (clear-sky estimate)")
    + turns(("build_costing", {}), summary="costing sheet written with placeholder rates")
)


def wait_for(c, name, step, statuses=("at_gate", "failed", "waiting_human"), timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = c.get(f"/api/projects/{name}").json()["steps"][step]
        if st["status"] in statuses:
            return st
        time.sleep(0.1)
    raise AssertionError(f"{step} still {st['status']} after {timeout} s")


def test_e2e_fake_llm_runs_all_steps_on_sample_roof(accoreconsole_available, tmp_path, monkeypatch):
    def offline(*a, **k):
        raise httpx.ConnectError("offline in tests")
    monkeypatch.setattr(sun_step, "GET", offline)
    monkeypatch.setattr(server, "notify", lambda *a: None)
    client = FakeClient(SCRIPT)
    app = server.create_app(tmp_path, client_factory=lambda: client, revit_factory=lambda: None,
                            pipeline_factory=Pipeline)
    c = local_client(app)
    r = c.post("/api/projects", data={"name": "sample", "prompt": "Sample roof, Ahmedabad, roof tiles only"},
               files={"dwg": ("Sample roof.dwg", io.BytesIO(accoreconsole_available.read_bytes()), "application/x")})
    assert r.status_code == 200
    proj = tmp_path / "projects" / "sample"
    c.post("/api/projects/sample/start")

    for i, step in enumerate(STEPS):
        st = wait_for(c, "sample", step)
        assert st["status"] == "at_gate", (step, st.get("problems"))
        assert st["problems"] == [], step
        if step == "drawing":
            # what was read comes first in the gate, and the page can fetch it
            assert st["gate"]["images"][0] == "drawing/read.png"
            png = c.get("/api/projects/sample/files/drawing/read.png")
            assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n" and len(png.content) > 5000
            # the partner places tiles on the cleaned roofs; here fit_tiles stands in for them
            model = json.loads((proj / "drawing" / "model.json").read_text())
            comps = [x for roof in model["roofs"] for x in fitted_tiles(model, roof["id"])]
            up = c.post("/api/projects/sample/inputs", files={"file": ("tiles.json", io.BytesIO(
                json.dumps(import_doc(comps)).encode()), "application/json")})
            assert up.json()["path"] == "input/tiles.json"
        assert c.post(f"/api/projects/sample/steps/{step}/approve").status_code == 200
        wait_for(c, "sample", step, statuses=("approved",))

    state = c.get("/api/projects/sample").json()
    assert all(state["steps"][s]["status"] == "approved" for s in STEPS)
    assert (proj / "costing" / "costing.xlsx").is_file()
    panels = json.loads((proj / "bipv" / "panels.json").read_text())
    assert len(panels) == len(comps) > 0
    assert state["steps"]["bipv"]["gate"]["metrics"]["panels"] == len(comps)
    assert state["steps"]["sun"]["gate"]["charts"][0]["labels"][0] == "Jan"
    assert state["steps"]["model"]["gate"]["glb"] == "model/model.glb"
    assert c.get("/api/projects/sample/files/bipv/model.glb").status_code == 200
    rows = [json.loads(x) for x in (proj / "log" / "usage.jsonl").read_text().splitlines()]
    assert {r["step"] for r in rows} == set(STEPS) and len(rows) == len(SCRIPT)
    assert client.script == []


# ---------- live: the real agent on the Maitri drawing (costs money, needs Revit) ----------
ANSWERS = {
    "north": "North is drawing up (0 degrees).",
    "level": "EGL 0, slab top 275, lintel 2825, roof eave 3900 mm.",
    "slope": "R1 drains to the south, R2 east, R3 north, R5 south.",
    "site": "Ahmedabad, India: lat 23.03, lon 72.58, time zone Asia/Kolkata.",
}


def answer_for(question: str) -> str:
    q = question.lower()
    for key, a in ANSWERS.items():
        if key in q:
            return a
    return "Use your best reading of the drawing and say what you assumed."


@pytest.fixture
def llm_live():
    from projectbuilder import llm
    if os.environ.get("PB_LIVE") != "1":
        pytest.skip("live LLM tests need PB_LIVE=1")
    prov = llm.provider()
    key = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY"}[prov]
    if not os.environ.get(key):
        pytest.skip(f"{key} not set")
    return llm.client_for(prov)


def test_e2e_live_maitri(llm_live, revit_available, tmp_path, monkeypatch):
    if not MAITRI_DWG.exists():
        pytest.skip("Maitri DWG missing")
    from projectbuilder.revit_job import RevitRunner
    monkeypatch.setattr(server, "notify", lambda *a: None)
    app = server.create_app(tmp_path, client_factory=lambda: llm_live, revit_factory=lambda: RevitRunner(ROOT))
    c = local_client(app)
    c.post("/api/projects", data={"name": "maitri", "prompt": "Maitri house, Ahmedabad, roof tiles only"},
           files={"dwg": (MAITRI_DWG.name, io.BytesIO(MAITRI_DWG.read_bytes()), "application/x")})
    proj = tmp_path / "projects" / "maitri"
    c.post("/api/projects/maitri/start")
    for step in STEPS:
        while True:
            st = wait_for(c, "maitri", step, timeout=1800)
            if st["status"] != "waiting_human":
                break
            c.post(f"/api/projects/maitri/steps/{step}/answer", json={"text": answer_for(st["question"])})
            wait_for(c, "maitri", step, statuses=("running", "at_gate", "failed"))
        assert st["status"] == "at_gate" and st["problems"] == [], (step, st.get("problems"))
        if step == "drawing":
            m = json.loads((proj / "drawing" / "model.json").read_text())
            assert len(m["roofs"]) == 4
            comps = fitted_tiles(m, "R1")
            (proj / "input" / "tiles.json").write_text(json.dumps(import_doc(comps)))
        if step == "model":
            assert st["gate"]["metrics"]["revit"]["walls"] == 137
        c.post(f"/api/projects/maitri/steps/{step}/approve")
        wait_for(c, "maitri", step, statuses=("approved",))
    assert len(json.loads((proj / "bipv" / "panels.json").read_text())) == len(comps)
    assert (proj / "costing" / "costing.xlsx").is_file()

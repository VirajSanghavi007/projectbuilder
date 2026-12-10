"""RevitRunner: entry script, seed copy, the silent no-op check (all with a fake pyrevit runner)."""

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from projectbuilder.revit_job import RevitRunError, RevitRunner


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "revit").mkdir(parents=True)
    (root / "revit" / "BIPV sample.rvt").write_bytes(b"seed")
    return root


def fake_runner(write=None, calls=None):
    """A subprocess.run stand-in; write(result_path) plays the Revit script."""
    def run(cmd, **kw):
        if calls is not None:
            calls.append((cmd, kw))
        if write:
            write()
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    return run


def test_runner_writes_entry_with_absolute_script_and_globals(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    res = out / "build.json"
    calls = []
    script = repo / "dynamo" / "x.py"
    r = RevitRunner(repo, pyrevit=Path("pyrevit.exe"), runner=fake_runner(
        lambda: res.write_text(json.dumps({"done": True, "n": 3})), calls), log_root=tmp_path / "logs")
    got = r.run(script, {"MODEL": str(out / "model.json"), "CLAD": {"name": "s", "thickness": 20.0}}, res)
    assert got == {"done": True, "n": 3}
    cmd = calls[0][0]
    assert cmd[0] == "pyrevit.exe" and cmd[1] == "run" and cmd[-1] == "--revit=2027"
    entry = Path(cmd[2])
    assert entry.is_absolute() and entry.parent == out and entry.name.startswith("entry_")
    text = entry.read_text(encoding="utf-8")
    assert text.startswith("#! python3")
    ns = {}
    exec(text.split("exec(")[0], ns)              # the globals part of the entry, without running the script
    assert ns["MODEL"] == str(out / "model.json") and ns["CLAD"] == {"name": "s", "thickness": 20.0}
    assert repr(str(script.resolve())) in text


def test_missing_result_raises_with_log_path(repo, tmp_path):
    logs = tmp_path / "logs" / "guid1"
    logs.mkdir(parents=True)
    log = logs / "PyRevitRunner_1.log"
    log.write_text("boom")
    out = tmp_path / "step"
    out.mkdir()
    r = RevitRunner(repo, runner=fake_runner(), log_root=tmp_path / "logs")
    with pytest.raises(RevitRunError) as e:
        r.run(repo / "s.py", {}, out / "build.json")
    assert str(log) in str(e.value) and e.value.log == log


def test_stale_result_from_an_earlier_run_raises(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    res = out / "build.json"
    res.write_text(json.dumps({"done": True}))
    old = time.time() - 3600
    os.utime(res, (old, old))
    r = RevitRunner(repo, runner=fake_runner(), log_root=tmp_path / "logs")
    with pytest.raises(RevitRunError, match="did not write"):
        r.run(repo / "s.py", {}, res)


def test_result_without_done_raises(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    res = out / "build.json"
    r = RevitRunner(repo, runner=fake_runner(lambda: res.write_text(json.dumps({"walls": "ok"}))),
                    log_root=tmp_path / "logs")
    with pytest.raises(RevitRunError, match="done"):
        r.run(repo / "s.py", {}, res)


def test_unreadable_result_raises(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    res = out / "build.json"
    r = RevitRunner(repo, runner=fake_runner(lambda: res.write_text("{not json")), log_root=tmp_path / "logs")
    with pytest.raises(RevitRunError, match="not valid JSON"):
        r.run(repo / "s.py", {}, res)


def test_never_uses_project_rvt_as_seed(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    res = out / "build.json"
    calls = []
    r = RevitRunner(repo, runner=fake_runner(lambda: res.write_text('{"done": true}'), calls),
                    log_root=tmp_path / "logs")
    r.run(repo / "s.py", {"RVT": str(out / "model.rvt")}, res)
    seed = Path(calls[0][0][3])
    assert seed.name.startswith("pb_seed_") and seed.suffix == ".rvt"
    assert seed.parent == Path(os.environ.get("TEMP", seed.parent))
    assert seed != out / "model.rvt"
    assert not seed.exists()                        # the temp seed copy is removed after the run


def test_seed_that_is_a_project_file_is_refused(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    r = RevitRunner(repo, runner=fake_runner(), log_root=tmp_path / "logs", seed=out / "model.rvt")
    (out / "model.rvt").write_bytes(b"x")
    with pytest.raises(RevitRunError, match="seed"):
        r.run(repo / "s.py", {"RVT": str(out / "model.rvt")}, out / "build.json")


def test_timeout_becomes_revit_run_error(repo, tmp_path):
    import subprocess

    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"))
    out = tmp_path / "step"
    out.mkdir()
    r = RevitRunner(repo, runner=slow, log_root=tmp_path / "logs")
    with pytest.raises(RevitRunError, match="timed out"):
        r.run(repo / "s.py", {}, out / "build.json", timeout=5)


def test_runs_one_at_a_time(repo, tmp_path):
    import threading
    out = tmp_path / "step"
    out.mkdir()
    active, peak = [0], [0]

    def run(cmd, **kw):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        active[0] -= 1
        return SimpleNamespace(returncode=0)

    def go(i):
        r = RevitRunner(repo, runner=run, log_root=tmp_path / "logs")
        try:
            r.run(repo / "s.py", {}, out / f"r{i}.json")
        except RevitRunError:
            pass
    ts = [threading.Thread(target=go, args=(i,)) for i in range(3)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert peak[0] == 1


def test_relative_script_path_becomes_absolute_in_entry(repo, tmp_path, monkeypatch):
    monkeypatch.chdir(repo)
    out = tmp_path / "step"
    out.mkdir()
    res = out / "r.json"
    calls = []
    r = RevitRunner(repo, runner=fake_runner(lambda: res.write_text('{"done": true}'), calls),
                    log_root=tmp_path / "logs")
    r.run(Path("dynamo/x.py"), {}, res)
    text = Path(calls[0][0][2]).read_text(encoding="utf-8")
    assert repr(str(repo / "dynamo" / "x.py")) in text


def test_error_names_the_newest_log(repo, tmp_path):
    root = tmp_path / "logs"
    for i, age in ((1, 500), (2, 10), (3, 900)):
        d = root / f"g{i}"
        d.mkdir(parents=True)
        f = d / f"PyRevitRunner_{i}.log"
        f.write_text("x")
        t = time.time() - age
        os.utime(f, (t, t))
    assert RevitRunner(repo, log_root=root).newest_log() == root / "g2" / "PyRevitRunner_2.log"


def test_seed_equal_to_a_project_rvt_elsewhere_is_refused(repo, tmp_path):
    out = tmp_path / "step"
    out.mkdir()
    other = tmp_path / "elsewhere" / "proj.rvt"
    other.parent.mkdir()
    other.write_bytes(b"x")
    r = RevitRunner(repo, runner=fake_runner(), log_root=tmp_path / "logs", seed=other)
    with pytest.raises(RevitRunError, match="seed"):
        r.run(repo / "s.py", {"RVT_IN": str(other)}, out / "b.json")


def test_revit_version_defaults_to_2027(repo, tmp_path, monkeypatch):
    monkeypatch.delenv("PB_REVIT", raising=False)
    (tmp_path / "step").mkdir()
    res = tmp_path / "step" / "build.json"
    calls = []
    r = RevitRunner(repo, runner=fake_runner(lambda: res.write_text('{"done": true}'), calls),
                    log_root=tmp_path / "logs")
    r.run(repo / "s.py", {}, res)
    assert calls[0][0][4] == "--revit=2027"
    assert Path(calls[0][0][3]).suffix == ".rvt"     # 2027 starts from the BIPV sample seed


def test_pb_revit_picks_the_version_and_its_template_as_seed(repo, tmp_path, monkeypatch):
    rte = tmp_path / "RVT 2025" / "DefaultMetric.rte"
    rte.parent.mkdir()
    rte.write_bytes(b"template")
    monkeypatch.setenv("PB_REVIT", "2025")
    monkeypatch.setattr("projectbuilder.revit_job.TEMPLATE", str(tmp_path / "RVT {v}" / "DefaultMetric.rte"))
    (tmp_path / "step").mkdir()
    res = tmp_path / "step" / "build.json"
    seen = []
    r = RevitRunner(repo, runner=fake_runner(lambda: (seen.append(Path(calls[0][0][3]).read_bytes()),
                                                      res.write_text('{"done": true}')), calls := []),
                    log_root=tmp_path / "logs")
    r.run(repo / "s.py", {}, res)
    assert r.revit == "2025"
    assert calls[0][0][4] == "--revit=2025"
    assert Path(calls[0][0][3]).suffix == ".rte" and seen == [b"template"]
    assert not Path(calls[0][0][3]).exists()


def test_explicit_version_beats_pb_revit(repo, monkeypatch):
    monkeypatch.setenv("PB_REVIT", "2025")
    assert RevitRunner(repo, revit="2027").revit == "2027"


def test_template_path_names_the_version():
    from projectbuilder.revit_job import template_path
    assert template_path("2025") == Path(r"C:\ProgramData\Autodesk\RVT 2025\Templates\English\DefaultMetric.rte")

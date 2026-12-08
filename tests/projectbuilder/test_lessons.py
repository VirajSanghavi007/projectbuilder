import json
from pathlib import Path

import pytest

import corrections as corr
from projectbuilder.lessons import SEED_PATH, LessonStore


@pytest.fixture
def store(tmp_path):
    return LessonStore(tmp_path / "lessons.json", corrections_path=tmp_path / "c.xlsx")


def test_match_orders_surface_project_all_then_newest(store):
    a = store.add("all old", "bipv", "all", created="2026-01-01T00:00:00")
    b = store.add("all new", "bipv", "all", created="2026-02-01T00:00:00")
    c = store.add("proj", "bipv", "project", project="P", created="2026-01-01T00:00:00")
    d = store.add("surf", "bipv", "surface", project="P", surface="R1", created="2025-01-01T00:00:00")
    e = store.add("any step", "*", "all", created="2026-03-01T00:00:00")
    ids = [x.id for x in store.match("bipv", "P")]
    assert ids == [d.id, c.id, e.id, b.id, a.id]


def test_match_excludes_other_projects_steps_and_retired(store):
    store.add("other proj", "bipv", "project", project="Q")
    store.add("other step", "model", "all")
    r = store.add("retired", "bipv", "all")
    store.retire(r.id)
    keep = store.add("keep", "bipv", "all")
    assert [x.id for x in store.match("bipv", "P")] == [keep.id]


def test_store_persists(tmp_path, store):
    store.add("rule one", "drawing", "all")
    again = LessonStore(tmp_path / "lessons.json")
    assert [x.rule for x in again.match("drawing", "P")] == ["rule one"]


def test_bad_scope_or_missing_project_rejected(store):
    with pytest.raises(ValueError):
        store.add("x", "bipv", "everywhere")
    with pytest.raises(ValueError):
        store.add("x", "bipv", "project")
    with pytest.raises(ValueError):
        store.add("x", "bipv", "surface", project="P")
    with pytest.raises(ValueError):
        store.add("x", "nostep", "all")


def test_prompt_block_respects_budget_and_lists_failed_attempts_separately(store):
    for i in range(50):
        store.add(f"rule number {i} " + "word " * 40, "bipv", "all", created=f"2026-01-{1 + i % 28:02d}T{i % 24:02d}:00:00")
    store.record_failure("bipv", "P", "make fins red", "diff --git a b", "1 failed")
    text, ids = store.prompt_block("bipv", "P", budget_tokens=500)
    assert len(text) / 4 <= 500 + 100
    assert "Tried before and failed" in text and "make fins red" in text
    assert 0 < len(ids) < 51
    used = {x.id: x.used for x in store.all()}
    assert all(used[i] == 1 for i in ids)


def test_prompt_block_empty_when_no_lessons(store):
    assert store.prompt_block("sun", "P") == ("", [])


def test_conflict_same_setting_key_different_value(store):
    a = store.add("margin 15", "bipv", "project", project="P", setting={"key": "margin_mm", "value": 15, "roof": "R1"})
    b = store.add("margin 20", "bipv", "project", project="P", setting={"key": "margin_mm", "value": 20, "roof": "R1"})
    store.add("other roof", "bipv", "project", project="P", setting={"key": "margin_mm", "value": 5, "roof": "R2"})
    c = store.add("same as a", "bipv", "all", setting={"key": "margin_mm", "value": 15, "roof": "R1"})
    pairs = store.conflicts(store.match("bipv", "P"))
    assert {frozenset((x.id, y.id)) for x, y in pairs} == {frozenset((a.id, b.id)), frozenset((b.id, c.id))}


def test_setting_lesson_writes_corrections_row(tmp_path, store):
    store.add("margin 15 here", "bipv", "project", project="P", setting={"key": "margin_mm", "value": 15, "roof": "R1"})
    rows = corr.read_rows(tmp_path / "c.xlsx")
    assert len(rows) == 1
    assert rows[0].correct == 15 and rows[0].scope == "this project" and rows[0].roof == "R1"


def test_non_setting_key_does_not_touch_corrections(tmp_path, store):
    store.add("x", "bipv", "all", setting={"key": "fin_color", "value": "red", "roof": ""})
    assert not (tmp_path / "c.xlsx").exists()


def test_ensure_seeded_is_idempotent(tmp_path, store):
    seed = tmp_path / "seed.json"
    seed.write_text(json.dumps([{"seed_id": "s1", "rule": "never invent geometry", "step": "*"}]), encoding="utf-8")
    store.ensure_seeded(seed)
    store.ensure_seeded(seed)
    assert [x.rule for x in store.all()] == ["never invent geometry"]


def test_update_and_retire(store):
    x = store.add("old", "bipv", "all")
    store.update(x.id, rule="new", scope="project", project="P")
    y = store.get(x.id)
    assert (y.rule, y.scope, y.project) == ("new", "project", "P")
    with pytest.raises(KeyError):
        store.update("nope", rule="z")


def test_seed_lessons_valid_and_contain_no_em_dash(tmp_path):
    raw = Path(SEED_PATH).read_text(encoding="utf-8")
    assert "—" not in raw
    s = LessonStore(tmp_path / "l.json")
    s.ensure_seeded(SEED_PATH)
    rules = [x.rule.lower() for x in s.all()]
    assert len(rules) >= 12
    assert any("never invent" in r for r in rules)
    assert any("absolute" in r for r in rules)

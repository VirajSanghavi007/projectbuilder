import subprocess

import pytest

from projectbuilder.code_edit import CodeEdit, TestRun


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path):
    for d in ("tools", "tests", "data"):
        (tmp_path / d).mkdir()
    (tmp_path / "tools" / "a.py").write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "tests" / "test_a.py").write_text("def test_x(): pass\n", encoding="utf-8")
    (tmp_path / "data" / "d.json").write_text("{}", encoding="utf-8")
    git(tmp_path, "init", "-q")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(tmp_path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    return tmp_path


def tools_of(ce):
    return {t.name: t.fn for t in ce.tools()}


def make(repo, passed=True):
    ce = CodeEdit(repo, run_tests=lambda root: TestRun(passed, "1 passed" if passed else "1 failed: boom"),
                  git_identity=("t", "t@t"))
    ce.start()
    return ce, tools_of(ce)


@pytest.mark.parametrize("path", ["data/x.json", "../x.py", "x.py", "tools/../data/y.py", "C:/evil.py"])
def test_write_outside_editable_refused(repo, path):
    ce, t = make(repo)
    with pytest.raises(PermissionError):
        t["write_file"]({"path": path, "content": "x"})
    assert not ce.changed()


def test_overwrite_existing_test_refused_new_test_allowed(repo):
    ce, t = make(repo)
    with pytest.raises(PermissionError):
        t["write_file"]({"path": "tests/test_a.py", "content": "def test_x(): assert 0\n"})
    with pytest.raises(PermissionError):
        t["replace_in_file"]({"path": "tests/test_a.py", "old": "pass", "new": "assert 0"})
    t["write_file"]({"path": "tests/test_new_fix.py", "content": "def test_y(): pass\n"})
    assert (repo / "tests" / "test_new_fix.py").exists()


def test_passing_suite_commits_and_reports_diff(repo):
    ce, t = make(repo, passed=True)
    t["replace_in_file"]({"path": "tools/a.py", "old": "X = 1", "new": "X = 2"})
    assert ce.changed()
    out = ce.finish("fix(model): X is 2")
    assert out.kept and out.commit and "+X = 2" in out.diff
    assert "fix(model): X is 2" in git(repo, "log", "-1", "--format=%s")
    assert not ce.changed()


def test_failing_suite_restores_files_and_removes_new_files(repo):
    ce, t = make(repo, passed=False)
    t["write_file"]({"path": "tools/a.py", "content": "X = 3\n"})
    t["write_file"]({"path": "tools/new_mod.py", "content": "Y = 1\n"})
    out = ce.finish("fix: try")
    assert not out.kept and out.commit is None and "boom" in out.test_output and "X = 3" in out.diff
    assert (repo / "tools" / "a.py").read_text(encoding="utf-8") == "X = 1\n"
    assert not (repo / "tools" / "new_mod.py").exists()
    assert (repo / "data" / "d.json").exists()
    assert git(repo, "log", "--format=%s") == "base\n"


def test_finish_without_changes_is_kept_noop(repo):
    ce, _ = make(repo)
    out = ce.finish("nothing")
    assert out.kept and out.commit is None and out.diff == ""


def test_start_refuses_dirty_tree(repo):
    (repo / "tools" / "a.py").write_text("X = 9\n", encoding="utf-8")
    ce = CodeEdit(repo, run_tests=lambda r: TestRun(True, ""))
    with pytest.raises(RuntimeError):
        ce.start()


def test_replace_in_file_requires_unique_old_text(repo):
    (repo / "tools" / "b.py").write_text("a = 1\na = 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "b")
    _, t = make(repo)
    with pytest.raises(ValueError):
        t["replace_in_file"]({"path": "tools/b.py", "old": "a = 1", "new": "a = 2"})
    with pytest.raises(ValueError):
        t["replace_in_file"]({"path": "tools/b.py", "old": "zzz", "new": "a = 2"})


def test_read_and_list_files(repo):
    _, t = make(repo)
    assert t["read_file"]({"path": "tools/a.py"}) == "X = 1\n"
    assert "a.py" in t["list_files"]({"folder": "tools"})
    with pytest.raises(PermissionError):
        t["read_file"]({"path": "../secret.txt"})


def test_run_tests_tool_uses_selector(repo):
    seen = []
    ce = CodeEdit(repo, run_tests=lambda r: TestRun(True, ""), git_identity=("t", "t@t"),
                  run_selected=lambda root, sel: seen.append(sel) or TestRun(True, "ok"))
    ce.start()
    out = tools_of(ce)["run_tests"]({"selector": "tests/test_a.py"})
    assert seen == ["tests/test_a.py"] and "passed: True" in out

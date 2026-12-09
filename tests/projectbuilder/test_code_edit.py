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


# Final review #1: NTFS ignores case and strips trailing dots and spaces, so a write that only looks new reaches
# the committed test; a new conftest.py or helper module could switch off the whole suite.
@pytest.mark.parametrize("path", ["tests/TEST_A.py", "tests/Test_a.PY", "tests/test_a.py.", "tests/test_a.py ",
                                  "tests/test_a.py. ", "tests/conftest.py", "tests/sub/conftest.py",
                                  "tests/helpers.py", "tests/__init__.py", "tests/test_x.txt"])
def test_write_that_reaches_an_existing_test_or_is_not_a_new_test_file_is_refused(repo, path):
    ce, t = make(repo)
    before = (repo / "tests" / "test_a.py").read_bytes()
    with pytest.raises(PermissionError):
        t["write_file"]({"path": path, "content": "def test_x(): pass\n"})
    assert (repo / "tests" / "test_a.py").read_bytes() == before
    assert not ce.changed()


@pytest.mark.parametrize("path", ["tests/TEST_A.py", "tests/test_a.py."])
def test_replace_that_reaches_an_existing_test_is_refused(repo, path):
    ce, t = make(repo)
    with pytest.raises(PermissionError):
        t["replace_in_file"]({"path": path, "old": "pass", "new": "assert 0"})
    assert not ce.changed()


def test_an_untracked_test_already_on_disk_is_not_overwritten(repo):
    (repo / "tests" / "test_local.py").write_text("def test_l(): pass\n", encoding="utf-8")
    ce = CodeEdit(repo, run_tests=lambda root: TestRun(True, ""), git_identity=("t", "t@t"))
    t = tools_of(ce)
    with pytest.raises(PermissionError):
        t["write_file"]({"path": "tests/TEST_LOCAL.py", "content": "x"})


def test_the_agent_may_rewrite_its_own_new_test_file_in_any_case(repo):
    ce, t = make(repo)
    t["write_file"]({"path": "tests/sub/test_new_fix.py", "content": "def test_y(): pass\n"})
    t["write_file"]({"path": "tests/sub/test_new_fix.py", "content": "def test_y(): assert 1\n"})
    t["replace_in_file"]({"path": "tests/sub/TEST_NEW_FIX.py", "old": "assert 1", "new": "assert 2"})
    assert (repo / "tests" / "sub" / "test_new_fix.py").read_text() == "def test_y(): assert 2\n"


@pytest.mark.parametrize("path", ["tools/a.py.", "tools/a.py ", "tools/b /c.py"])
def test_names_ending_in_a_dot_or_space_are_refused_everywhere(repo, path):
    ce, t = make(repo)
    with pytest.raises(PermissionError):
        t["write_file"]({"path": path, "content": "X = 3\n"})
    assert (repo / "tools" / "a.py").read_text() == "X = 1\n"


def test_a_new_test_is_read_only_once_committed(repo):
    ce, t = make(repo, passed=True)
    t["write_file"]({"path": "tests/test_new_fix.py", "content": "def test_y(): pass\n"})
    assert ce.finish("fix: add test").kept
    with pytest.raises(PermissionError):
        t["write_file"]({"path": "tests/test_new_fix.py", "content": "def test_y(): assert 0\n"})


# Final review #6: fixes edit the live tree, so one fix at a time across projects, and a crashed fix is undone.
def test_only_one_fix_holds_the_scripts_at_a_time(repo):
    a = CodeEdit(repo, run_tests=lambda root: TestRun(True, ""), git_identity=("t", "t@t"))
    a.start("p1/model")
    b = CodeEdit(repo, run_tests=lambda root: TestRun(True, ""), git_identity=("t", "t@t"))
    with pytest.raises(RuntimeError, match="p1/model"):
        b.start("p2/drawing")                       # tree is clean, but p1's fix owns the scripts
    b.start("p1/model")                              # the same fix (an answer after a restart) may go on
    a.release()
    b.start("p2/drawing")
    assert CodeEdit.claim_owner(repo) == "p2/drawing"
    assert not (repo / "tools" / ".projectbuilder-fix").exists() and git(repo, "status", "--porcelain") == ""


def test_abort_reverts_only_the_owners_edits(repo):
    ce, t = make(repo)                               # make() starts without an owner: no claim
    assert CodeEdit.claim_owner(repo) is None
    ce.start("p1/model")
    t["replace_in_file"]({"path": "tools/a.py", "old": "X = 1", "new": "X = 9"})
    CodeEdit(repo).abort("p2/model")                 # not the owner: nothing happens
    assert (repo / "tools" / "a.py").read_text() == "X = 9\n" and CodeEdit.claim_owner(repo) == "p1/model"
    CodeEdit(repo).abort("p1/model")
    assert (repo / "tools" / "a.py").read_text() == "X = 1\n" and CodeEdit.claim_owner(repo) is None


def test_recover_undoes_an_interrupted_fix_unless_it_waits_for_an_answer(repo):
    ce, t = make(repo)
    ce.start("p1/model")
    t["write_file"]({"path": "tools/new.py", "content": "Y = 1\n"})
    assert CodeEdit.recover(repo, keep=lambda owner: True) is None          # waiting for the human: kept
    assert (repo / "tools" / "new.py").exists() and CodeEdit.claim_owner(repo) == "p1/model"
    assert CodeEdit.recover(repo, keep=lambda owner: False) == "p1/model"
    assert not (repo / "tools" / "new.py").exists() and CodeEdit.claim_owner(repo) is None
    assert CodeEdit.recover(repo, keep=lambda owner: False) is None


def test_a_committed_test_missing_from_disk_is_still_read_only_in_any_case(repo):
    (repo / "tests" / "test_Big.py").write_text("def test_b(): pass\n", encoding="utf-8")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "big")
    (repo / "tests" / "test_Big.py").unlink()                   # gone from disk, still in HEAD
    ce = CodeEdit(repo, run_tests=lambda root: TestRun(True, ""), git_identity=("t", "t@t"))
    t = tools_of(ce)
    for path in ("tests/test_Big.py", "tests/test_big.py"):
        with pytest.raises(PermissionError):
            t["write_file"]({"path": path, "content": "def test_b(): assert 1\n"})


def test_the_fix_that_holds_the_scripts_may_start_again_over_its_own_edits(repo):
    a = CodeEdit(repo, run_tests=lambda root: TestRun(True, ""), git_identity=("t", "t@t"))
    a.start("p1/model")
    tools_of(a)["replace_in_file"]({"path": "tools/a.py", "old": "X = 1", "new": "X = 5"})
    CodeEdit(repo).start("p1/model")                             # its own edits do not block it
    with pytest.raises(RuntimeError, match="p1/model"):
        CodeEdit(repo).start("p2/model")

import os
import shutil
import subprocess
import uuid

import pytest

from gavel.target.roots import RootRefused, check_root, check_roots, git_warning, safe_git_argv
from gavel.target.sandbox import _PKG, gavel_reads


@pytest.fixture
def env(tmp_path):
    home, court = tmp_path / "home", tmp_path / "court"
    for d in (home / ".ssh", home / "Library", court, home / "work"):
        d.mkdir(parents=True)
    return {"home": str(home.resolve()), "court_home": str(court.resolve()), "gavel_paths": gavel_reads()}


def _refused(path, rule, env):
    with pytest.raises(RootRefused) as e:
        check_root(str(path), **env)
    assert e.value.rule == rule
    assert str(e.value) == f"{rule}: {e.value.path}"


def _cases(env, tmp_path):
    home = env["home"]
    (tmp_path / 'we"ird').mkdir()
    (tmp_path / "afile").write_text("x")
    gavel_repo = os.path.dirname(_PKG)
    return [
        (env["court_home"], "court_home"), (home + "/Library", "in_library"), (str(tmp_path), "is_home_or_ancestor"),
        (home + "/.ssh", "secret"), ("/", "is_filesystem_root"), (home, "is_home_or_ancestor"),
        (_PKG, "contains_gavel"), (gavel_repo, "contains_gavel"),
        (os.path.dirname(gavel_repo), "contains_gavel"),
        (str(tmp_path / 'we"ird'), "root_unsafe_chars"), (str(tmp_path / "afile"), "not_a_directory"),
        (str(tmp_path / "missing"), "not_a_directory"), (home + "/Library/x", "not_a_directory"),
        ("/private/tmp/gavel-test-" + uuid.uuid4().hex, "not_a_directory"),
    ]


def test_each_rule_refused_for_root_and_extra(env, tmp_path):
    for path, rule in _cases(env, tmp_path):
        _refused(path, rule, env)
        with pytest.raises(RootRefused) as e:
            check_roots(str(tmp_path / "home/work"), (path,), **env)
        assert e.value.rule == rule


def test_symlink_refused_by_target_rule(env, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(env["home"] + "/.ssh")
    _refused(link, "secret", env)


def test_inside_writable_area(env):
    d = "/private/tmp/gavel-test-" + uuid.uuid4().hex
    os.mkdir(d)
    try:
        _refused(d, "inside_writable_area", env)
        _refused("/tmp/" + os.path.basename(d), "inside_writable_area", env)
    finally:
        shutil.rmtree(d)


def test_fine_folder_accepted_physical(env, tmp_path):
    (tmp_path / "proj").mkdir()
    link = tmp_path / "plink"
    link.symlink_to(tmp_path / "proj")
    assert check_root(str(link), **env) == os.path.realpath(tmp_path / "proj")


def test_check_roots_overlap(env, tmp_path):
    a, b = tmp_path / "a", tmp_path / "a" / "b"
    b.mkdir(parents=True)
    ok, extras = check_roots(str(a), (str(tmp_path / "home/work"),), **env)
    assert ok == str(a.resolve()) and extras == (str((tmp_path / "home/work").resolve()),)
    for root, extra in ((a, a), (a, b), (b, a)):
        with pytest.raises(RootRefused) as e:
            check_roots(str(root), (str(extra),), **env)
        assert e.value.rule == "overlapping_roots"


def _clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _git(cwd, *args):
    subprocess.run(["git", "-C", str(cwd), "-c", "user.email=a@b", "-c", "user.name=n", *args],
                   check=True, capture_output=True, env=_clean_env())


def test_git_warning(tmp_path):
    plain, repo = tmp_path / "plain", tmp_path / "repo"
    plain.mkdir()
    repo.mkdir()
    assert git_warning(str(plain)) == "not a git repository"
    _git(repo, "init")
    (repo / "f").write_text("x")
    assert git_warning(str(repo)) == "uncommitted changes"
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "m")
    assert git_warning(str(repo)) is None


def test_safe_git_argv_pinned(tmp_path):
    argv = safe_git_argv("/r", "status")
    assert argv[0] == "git" and argv[-3:] == ["-C", "/r", "status"]
    for flag in ("core.fsmonitor=false", "core.hooksPath=/dev/null", "safe.bareRepository=explicit",
                 "diff.ignoreSubmodules=all", "submodule.recurse=false", "protocol.allow=never"):
        assert flag in argv


def test_git_warning_never_runs_fsmonitor(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))  # caller GIT_* must not leak in
    marker, inner_marker = tmp_path / "marker", tmp_path / "inner-marker"
    repo = tmp_path / "repo"
    inner = repo / "inner"
    inner.mkdir(parents=True)
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    for d in (repo, inner):
        subprocess.run(["git", "-C", str(d), "init"], check=True, capture_output=True, env=clean)
    (inner / "f").write_text("x")
    subprocess.run(["git", "-C", str(inner), "-c", "user.email=a@b", "-c", "user.name=n", "add", "f"],
                   check=True, capture_output=True, env=clean)
    subprocess.run(["git", "-C", str(inner), "-c", "user.email=a@b", "-c", "user.name=n", "commit", "-m", "m"],
                   check=True, capture_output=True, env=clean)
    subprocess.run(["git", "-C", str(repo), "add", "inner"], check=True, capture_output=True, env=clean)
    for d, m in ((repo, marker), (inner, inner_marker)):
        subprocess.run(["git", "-C", str(d), "config", "core.fsmonitor", f"touch {m}; false"],
                       check=True, capture_output=True, env=clean)
    assert git_warning(str(repo)) in (None, "uncommitted changes")
    assert not marker.exists() and not inner_marker.exists()


def test_git_warning_never_runs_clean_filter(tmp_path):
    repo, marker = tmp_path / "repo", tmp_path / "filter-marker"
    repo.mkdir()
    _git(repo, "init")
    (repo / "f").write_text("x")
    (repo / ".gitattributes").write_text("* filter=x\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "m")
    _git(repo, "config", "filter.x.clean", f"touch {marker}; cat")
    (repo / "f").write_text("changed")
    assert git_warning(str(repo)) == "git filters configured; not checked"
    assert not marker.exists()


@pytest.mark.parametrize("kind", ["library", "secret", "court_home", "gavel", "tmp"])
def test_case_insensitive_volume_spellings_refused(env, kind):
    home = env["home"]
    d = None
    if kind == "library":
        path, rule = home + "/LIBRARY", "in_library"
    elif kind == "secret":
        path, rule = home + "/.SSH", "secret"
    elif kind == "court_home":
        path, rule = env["court_home"][:-5] + "COURT", "court_home"
    elif kind == "gavel":
        path, rule = os.path.dirname(_PKG).upper(), "contains_gavel"
    else:
        d = "/private/tmp/gavel-test-" + uuid.uuid4().hex
        os.mkdir(d)
        path, rule = d.upper(), "inside_writable_area"
    try:
        if not os.path.isdir(path):
            pytest.skip("case-sensitive volume")
        _refused(path, rule, env)
    finally:
        if d:
            shutil.rmtree(d)


def test_info_attributes_filter_not_run(tmp_path):
    repo, marker = tmp_path / "repo", tmp_path / "info-marker"
    repo.mkdir()
    _git(repo, "init")
    (repo / "f").write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "m")
    (repo / ".git/info/attributes").write_text("* filter=x\n")
    _git(repo, "config", "filter.x.clean", f"touch {marker}; cat")
    (repo / "f").write_text("changed")
    assert git_warning(str(repo)) == "git filters configured; not checked"
    assert not marker.exists()


def test_safe_git_run_is_the_only_host_git(tmp_path):
    import pathlib

    import gavel.target as t
    for f in pathlib.Path(t.__file__).parent.glob("*.py"):
        src = f.read_text()
        if f.name == "roots.py":
            assert src.count("subprocess.run(") == 1
            for other in ("Popen", "check_output", "check_call", "os.system", "os.exec", "os.spawn"):
                assert other not in src, other
        else:
            assert '"git"' not in src and "'git'" not in src, f.name


def test_git_warning_timeout(monkeypatch, tmp_path):
    from gavel.target import roots

    def slow(*a, **k):
        raise subprocess.TimeoutExpired("git", 30)

    monkeypatch.setattr(roots, "safe_git_run", slow)
    assert git_warning(str(tmp_path)) == "git timed out; not checked"


@pytest.mark.parametrize("key", ["diff.external", "diff.x.external", "diff.x.textconv", "filter.x.process"])
def test_git_warning_external_diff(tmp_path, key):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", key, "touch PWNED")
    assert git_warning(str(repo)) == "git filters configured; not checked"


def _committed(repo):
    repo.mkdir()
    _git(repo, "init")
    (repo / "f").write_text("x")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "m")


def test_git_warning_never_refreshes_the_index(tmp_path):  # GIT_OPTIONAL_LOCKS=0
    repo = tmp_path / "repo"
    _committed(repo)
    os.utime(repo / "f", (2_000_000_000, 2_000_000_000))  # stat-dirty: plain `git status` would rewrite the index
    before = os.stat(repo / ".git" / "index").st_mtime_ns
    assert git_warning(str(repo)) is None
    assert os.stat(repo / ".git" / "index").st_mtime_ns == before


def test_git_status_failure_is_not_called_not_a_repo(tmp_path):
    repo = tmp_path / "repo"
    _committed(repo)
    (repo / ".git" / "index").write_bytes(b"garbage, not an index")
    assert git_warning(str(repo)) == "git status failed; not checked"

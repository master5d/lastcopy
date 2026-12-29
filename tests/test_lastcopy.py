"""One command, one answer. Every loss is built in a real repository; origin is a local bare repository."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lastcopy_names import cli, example

git, lonely_commit = example.git, example.lonely_commit


@pytest.fixture
def repo(tmp_path):
    return example.pushed_repo(tmp_path / "disk" / "work", tmp_path / "server.git")


def answer(folder, **options):
    return cli.check([folder], **{"trust_local_origin": True, **options})


def found(folder, kind="losses", **options):
    return [text for r in answer(folder, **options)["repos"] for text in r[kind]]


def test_everything_pushed_is_safe(repo):
    result = answer(repo)
    assert result["exit_code"] == cli.SAFE and result["repos"][0]["losses"] == [], result
    assert "SAFE TO WIPE" in cli.render(result) and "Never checked" in cli.render(result)


@pytest.mark.parametrize("name", example.LOSSES)
def test_each_loss_stops_the_wipe(repo, name):
    spoil, words = example.LOSSES[name]
    spoil(repo)
    result = answer(repo)
    assert result["exit_code"] == cli.LOSS and any(words in x for x in result["repos"][0]["losses"]), result


def test_example_folder_shows_every_loss_and_nothing_else(tmp_path):
    disk = example.make(tmp_path / "demo")
    result = answer(disk)
    assert {Path(r["path"]).name for r in result["repos"] if r["losses"]} == set(example.LOSSES), result
    assert len(result["repos"]) == len(example.LOSSES) + 1 and not any(r["unknown"] for r in result["repos"]), result
    assert example.main([str(tmp_path / "demo")]) == 2  # a folder with content is never touched


def test_saved_ignored_files_no_longer_stop_the_wipe(repo):
    example.LOSSES["ignored-file"][0](repo)
    assert answer(repo, accept_ignored=True)["exit_code"] == cli.SAFE


def test_origin_on_the_same_computer_is_not_a_copy(repo):
    assert any("on this computer" in x for x in found(repo, trust_local_origin=False))


def test_silent_server_is_not_checked_and_never_safe(repo, tmp_path):
    git(repo, "remote", "set-url", "origin", str(tmp_path / "gone.git"))
    result = answer(repo)
    assert result["exit_code"] == cli.UNKNOWN and "the server did not answer" in " ".join(found(repo, "unknown")), result


def test_nothing_found_and_missing_folder_are_not_safe(tmp_path):
    (tmp_path / "empty").mkdir()
    assert answer(tmp_path / "empty")["exit_code"] == cli.UNKNOWN
    assert answer(tmp_path / "no such folder")["exit_code"] == cli.UNKNOWN


def test_nested_and_deep_repositories_are_found(repo):
    inner = repo / "vendor" / "deep" / "tool"
    git(repo.parent, "init", "-q", "-b", "main", str(inner))
    git(inner, "commit", "-q", "--allow-empty", "-m", "only here")
    (repo / ".git/info/exclude").write_text("vendor/\n", encoding="utf-8")
    paths = [Path(r["path"]).name for r in answer(repo)["repos"] if r["losses"]]
    assert paths == ["tool"], paths


def test_linked_worktree_is_not_a_second_repository(repo):
    example.LOSSES["worktree"][0](repo)
    result = cli.check([repo.parent / "work-agent", repo], trust_local_origin=True)
    assert [Path(r["path"]).name for r in result["repos"]] == ["work"], result


def test_worktree_whose_main_checkout_is_elsewhere_is_still_scanned(repo):
    example.LOSSES["worktree"][0](repo)
    assert answer(repo.parent / "work-agent")["exit_code"] == cli.LOSS


def test_bare_repository_is_not_checked(tmp_path, repo):
    result = answer(tmp_path / "server.git")
    assert result["exit_code"] == cli.UNKNOWN and "bare" in result["repos"][0]["unknown"][0], result


def test_lfs_content_is_unknown_until_the_person_answers_for_it(repo):
    blob = repo / ".git/lfs/objects/ab/cd/abcd"
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"content")
    assert answer(repo)["exit_code"] == cli.UNKNOWN
    accepted = answer(repo, accept_lfs=True)
    assert accepted["exit_code"] == cli.SAFE and "accepted without a check" in accepted["repos"][0]["notes"][0], accepted


def test_notes_do_not_change_the_answer(repo):
    (repo / ".git/info/exclude").write_text("build/\n.env.example\n", encoding="utf-8")
    (repo / "build").mkdir()
    (repo / "build/x").write_text("x", encoding="utf-8")
    (repo / ".env.example").write_text("x", encoding="utf-8")
    git(repo, "commit", "-q", "--allow-empty", "-m", "dropped")
    git(repo, "reset", "-q", "--hard", "HEAD~1")
    (repo / ".git/hooks").mkdir(exist_ok=True)
    (repo / ".git/hooks/pre-commit").write_text("x", encoding="utf-8")
    (repo / ".git/MERGE_HEAD").write_text(git(repo, "rev-parse", "HEAD"), encoding="utf-8")
    result = answer(repo)
    notes = " | ".join(result["repos"][0]["notes"])
    assert result["exit_code"] == cli.SAFE, result
    for words in ("2 other ignored", "pre-commit", "1 dropped", "merge"):
        assert words in notes, notes
    assert "hidden, see them with --notes" in cli.render(result)


def test_commit_left_only_by_a_deleted_server_branch_is_a_note(repo, tmp_path):
    git(repo, "push", "-q", "origin", f"{lonely_commit(repo)}:refs/heads/old")
    git(repo, "fetch", "-q", "origin")
    git(tmp_path / "server.git", "branch", "-D", "old")
    assert any("1 fetched commit" in x for x in found(repo, "notes"))


def test_command_line_json_and_exit_code(repo):
    example.LOSSES["branch"][0](repo)
    r = subprocess.run([sys.executable, "-m", cli.__name__, str(repo), "--json", "--trust-local-origin"],
                       cwd=Path(cli.__file__).parents[cli.__name__.count(".")], env=example.ENV | {"PYTHONIOENCODING": "utf-8"}, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 1 and json.loads(r.stdout)["verdict"] == "DO NOT WIPE", r.stdout + r.stderr


def test_skipped_folder_is_named_in_the_answer(repo):
    example.pushed_repo(repo.parent / "junk", repo.parent.parent / "junk.git")
    example.LOSSES["branch"][0](repo.parent / "junk")
    result = answer(repo.parent, skip=[repo.parent / "junk"])
    assert result["exit_code"] == cli.SAFE and "Not searched, as you asked" in cli.render(result), result
    assert answer(repo, skip=[repo.parent / "typo"])["exit_code"] == cli.UNKNOWN


def test_server_ahead_of_this_copy_is_unknown_until_fetch(repo):
    other = repo.parent.parent / "other"
    git(repo.parent, "clone", "-q", str(repo.parent.parent / "server.git"), str(other))
    example.commit(other)
    git(other, "push", "-q", "origin", "main")
    git(repo, "commit", "-q", "--allow-empty", "-m", "mine")  # another message: equal commits would share one id
    assert any("try --fetch" in x for x in found(repo, "unknown"))
    assert any("branch main: 1 commit" in x for x in found(repo, fetch=True)) and not found(repo, "unknown", fetch=True)


def test_history_cut_off_from_the_server_is_never_advised_to_push(repo):
    """A private repository went public with a fresh history; the old branches are still here."""
    git(repo, "checkout", "-q", "--orphan", "private-past")
    git(repo, "commit", "-qm", "old secret work")
    git(repo, "tag", "old-tag")
    git(repo, "checkout", "-q", "main")
    git(repo, "branch", "idea", lonely_commit(repo))
    by_name = {x.split(":")[0]: x for x in found(repo)}
    for name in ("branch private-past", "tag old-tag"):
        assert "do NOT push" in by_name[name] and "git push" not in by_name[name], by_name
    assert "`git push origin idea`" in by_name["branch idea"]


def test_scan_leaves_the_git_folder_as_it_was(repo):
    moment = 1_700_000_000
    os.utime(repo / "a.txt", (moment, moment))  # the index is out of date now: a plain `git status` would rewrite it

    def picture():
        return {p.relative_to(repo).as_posix(): (p.stat().st_mtime_ns, p.read_bytes())
                for p in (repo / ".git").rglob("*") if p.is_file()}
    before = picture()
    assert answer(repo)["exit_code"] == cli.SAFE and picture() == before


def test_git_dir_in_the_environment_does_not_redirect_the_scan(repo, tmp_path, monkeypatch):
    other = example.pushed_repo(tmp_path / "other", tmp_path / "other.git")
    example.commit(repo)
    monkeypatch.setenv("GIT_DIR", str(other / ".git"))
    result = answer(repo)
    assert result["exit_code"] == cli.LOSS and Path(result["repos"][0]["path"]).name == "work", result


def test_git_replace_does_not_hide_a_commit(repo):
    pushed = git(repo, "rev-parse", "HEAD")
    example.commit(repo)
    git(repo, "replace", git(repo, "rev-parse", "HEAD"), pushed)
    assert any("branch main: 1 commit" in x for x in found(repo))


def test_password_in_the_server_address_is_not_printed(repo):
    url = "http://someone:hunter2@127.0.0.1/work.git"
    git(repo, "remote", "set-url", "origin", url)

    def runner(cmd, **options):  # a server that refuses, and an old git that repeats the address in full
        if "ls-remote" in cmd:
            return subprocess.CompletedProcess(cmd, 128, b"", f"fatal: unable to access '{url}': refused".encode())
        return subprocess.run(cmd, **options)
    result = answer(repo, runner=runner)
    text = cli.render(result, show_notes=True) + json.dumps(result)
    assert "the server did not answer" in text and "hunter2" not in text, text


def test_time_limit_stops_git_and_the_programs_it_started(repo, tmp_path, monkeypatch):
    """A silent server: git waits for its helper, and the helper holds the output open."""
    mark = tmp_path / "helper-lived"
    monkeypatch.setenv("MARK", mark.as_posix())
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        cli.run(["git", "-C", str(repo), "-c", "alias.slow=!sleep 8; echo x > \"$MARK\"", "slow"], timeout=1)
    time.sleep(max(0, started + 10 - time.monotonic()))
    assert not mark.exists()


@pytest.mark.parametrize("settings", [
    {"fetch.prune": "true", "fetch.pruneTags": "true"},
    {"remote.origin.prune": "true", "remote.origin.pruneTags": "true"},
    {"remote.origin.fetch": "+refs/heads/*:refs/heads/*"},  # a mirror: a plain fetch overwrites local branches
], ids=["prune", "prune-origin", "mirror"])
def test_fetch_never_deletes_a_tag_or_a_branch(repo, settings):
    git(repo, "push", "-q", "origin", "main:shared")
    git(repo, "branch", "shared", lonely_commit(repo))
    git(repo, "tag", "keep", lonely_commit(repo))
    git(repo, "update-ref", "refs/remotes/origin/gone", lonely_commit(repo))
    for name, value in settings.items():
        git(repo, "config", name, value)
    git(repo, "checkout", "-q", "--detach")  # git refuses to overwrite the branch that is checked out
    before = git(repo, "for-each-ref")
    result = answer(repo, fetch=True)
    lost = " | ".join(result["repos"][0]["losses"])
    assert "branch shared: 1 commit" in lost and "tag keep: 1 commit" in lost and not result["repos"][0]["unknown"], result
    assert git(repo, "for-each-ref") == before


def test_stash_advice_asks_for_a_commit(repo):
    example.LOSSES["stash"][0](repo)
    assert any("commit it there, then push" in x for x in found(repo))


def test_ignored_file_inside_an_ignored_folder_is_a_loss(repo):
    (repo / ".git/info/exclude").write_text("private/\nnode_modules/\n", encoding="utf-8")
    for folder in ("private/deep", "node_modules/tool"):
        (repo / folder).mkdir(parents=True)
        example.write(repo / folder / ".env")
    lost = found(repo)
    assert len(lost) == 1 and "private/deep/.env" in lost[0] and "node_modules" not in lost[0], lost


def test_submodule_files_that_no_push_carries_are_named(repo):
    example.add_library(repo)
    assert answer(repo)["exit_code"] == cli.SAFE
    home = repo / ".git/modules/lib"
    (home / "info/exclude").write_text(".env\n", encoding="utf-8")
    example.write(repo / "lib/.env")
    (home / "lfs/objects/ab").mkdir(parents=True)
    (home / "lfs/objects/ab/abcd").write_bytes(b"content")
    assert any(x.startswith("submodule lib: ignored by git") and ".env" in x for x in found(repo))
    waiting = found(repo, "unknown")
    assert any(x.startswith("submodule lib: 1 Git LFS object") and f'-C "{repo / "lib"}" lfs push' in x for x in waiting), waiting


@pytest.mark.parametrize("name", [n for n in example.LOSSES if n != "submodule"])
def test_each_loss_inside_a_submodule_stops_the_wipe(repo, name):
    lib = example.add_library(repo)
    assert answer(repo.parent)["exit_code"] == cli.SAFE
    example.LOSSES[name][0](lib)
    result = answer(repo.parent)
    said = [x for r in result["repos"] for kind in ("losses", "unknown") for x in r[kind]]
    assert result["exit_code"] != cli.SAFE and any("submodule lib: " in x for x in said), result


@pytest.mark.parametrize("name", ["edit", "stash", "branch", "detached-head", "tag", "other-ref", "hidden-edit", "ignored-file"])
@pytest.mark.parametrize("inside", [False, True], ids=["repository", "submodule"])
def test_each_loss_inside_a_linked_worktree_stops_the_wipe(repo, name, inside):
    owner = example.add_library(repo) if inside else repo
    side = repo.parent / "side"
    git(owner, "worktree", "add", "-q", "--detach", str(side))
    assert answer(repo.parent)["exit_code"] == cli.SAFE
    example.LOSSES[name][0](side)
    assert answer(repo.parent)["exit_code"] == cli.LOSS


def test_linked_worktree_with_its_own_submodule_checkout_is_covered(repo):
    lib = example.add_library(repo)
    side = repo.parent / "side"
    git(repo, "worktree", "add", "-q", "--detach", str(side))
    git(side, "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init")
    whole = answer(repo.parent)
    assert whole["exit_code"] == cli.SAFE and len(whole["repos"]) == 1, whole
    for place in (side, side / "lib"):
        example.LOSSES["ignored-file"][0](place)
        assert answer(repo)["exit_code"] == answer(repo.parent)["exit_code"] == cli.LOSS, place
        (place / ".env").unlink()
    git(side / "lib", "config", "lfs.storage", str(lib / "elsewhere"))
    assert any("side: submodule lib: Git LFS" in x for x in found(repo, "unknown"))


def test_lfs_store_is_found_for_a_submodule_with_any_name_or_a_folder_of_its_own(repo, tmp_path):
    lib = example.add_library(repo, "objects")
    assert answer(repo)["exit_code"] == cli.SAFE
    store = Path(git(lib, "rev-parse", "--absolute-git-dir")) / "lfs/objects/ab"
    store.mkdir(parents=True)
    (store / "abcd").write_bytes(b"content")
    assert any("submodule objects: 1 Git LFS object" in x for x in found(repo, "unknown"))
    (store / "abcd").unlink()
    git(lib, "config", "lfs.storage", str(tmp_path / "elsewhere"))
    assert any("submodule objects: " in x and "lfs.storage" in x for x in found(repo, "unknown"))
    assert answer(repo, accept_lfs=True)["exit_code"] == cli.SAFE


def test_letter_case_of_the_git_folder_name_hides_nothing(repo):
    side = repo.parent / "side"
    git(repo, "worktree", "add", "-q", "--detach", str(side))
    (side / ".git").rename(side / "tmp-name")
    (side / "tmp-name").rename(side / ".GIT")
    if not (side / ".git").exists():
        pytest.skip("this file system sees two different names")
    example.write(side / "a.txt")
    assert side in cli.find_repos([repo.parent])[0]
    assert cli.check([side], trust_local_origin=True)["exit_code"] == cli.LOSS


def test_checkout_that_no_scan_covers_is_not_checked(repo, monkeypatch):
    lib = example.add_library(repo)
    read = cli.examine
    monkeypatch.setattr(cli, "examine", lambda *a, **k: {**(r := read(*a, **k)), "read": r["read"][:1]})
    result = answer(repo)
    assert result["exit_code"] == cli.UNKNOWN and result["problems"] == [f"{lib}: found, but no scan covered it: scan this folder on its own"]

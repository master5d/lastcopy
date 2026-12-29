"""Builds a folder of small repositories, one for each kind of work a wiped disk would take with it."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ENV = {**{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
       "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_EDITOR": "true",
       "GIT_AUTHOR_NAME": "Example", "GIT_AUTHOR_EMAIL": "none",
       "GIT_COMMITTER_NAME": "Example", "GIT_COMMITTER_EMAIL": "none"}


def git(path: Path, *args: str, ok: bool = True) -> str:
    r = subprocess.run(["git", "-C", str(path), *args], env=ENV, capture_output=True, text=True, encoding="utf-8",
                       stdin=subprocess.DEVNULL, timeout=60)
    if ok and r.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout.strip()


def pushed_repo(work: Path, server: Path) -> Path:
    """A repository with nothing to lose: one commit, already on its server."""
    for folder in (work, server):
        folder.parent.mkdir(parents=True, exist_ok=True)
    git(work.parent, "init", "-q", "-b", "main", "--bare", str(server))
    git(work.parent, "init", "-q", "-b", "main", str(work))
    for name in ("a.txt", "b.txt"):
        write(work / name, "one\n")
    git(work, "add", "a.txt", "b.txt")
    git(work, "commit", "-qm", "one")
    git(work, "remote", "add", "origin", str(server))
    git(work, "push", "-q", "-u", "origin", "main")
    return work


def write(path: Path, text: str = "two\n") -> None:
    path.write_text(text, encoding="utf-8", newline="\n")


def commit(repo: Path) -> None:
    git(repo, "commit", "-q", "--allow-empty", "-m", "only here")


def lonely_commit(repo: Path) -> str:
    """A commit that no branch holds."""
    return git(repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "only here")


def _stash(repo: Path) -> None:
    write(repo / "a.txt")
    git(repo, "stash")


def _branch(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "idea")
    commit(repo)


def _detached(repo: Path) -> None:
    git(repo, "checkout", "-q", "--detach")
    commit(repo)


def _worktree(repo: Path) -> None:
    side = repo.with_name(repo.name + "-agent")
    git(repo, "worktree", "add", "-q", "--detach", str(side))
    commit(side)


def _hidden(repo: Path) -> None:
    git(repo, "update-index", "--assume-unchanged", "a.txt")
    write(repo / "a.txt")


def _ignored(repo: Path) -> None:
    write(repo / git(repo, "rev-parse", "--git-path", "info/exclude"), ".env\n")
    write(repo / ".env", "KEY=example\n")


def _autostash(repo: Path) -> None:
    git(repo, "checkout", "-q", "-b", "other")
    for branch, text in (("other", "two\n"), ("main", "three\n")):
        git(repo, "checkout", "-q", branch)
        write(repo / "a.txt", text)
        git(repo, "commit", "-qam", branch)
        git(repo, "push", "-q", "origin", branch)
    write(repo / "b.txt")
    git(repo, "rebase", "--autostash", "other", ok=False)  # stops on a conflict and keeps the edit of b.txt aside


def add_library(repo: Path, name: str = "lib") -> Path:
    """A submodule with nothing to lose."""
    library = pushed_repo(repo.parent.parent / "servers" / f"{repo.name}-lib-source",
                          repo.parent.parent / "servers" / f"{repo.name}-lib.git")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", git(library, "remote", "get-url", "origin"), name)
    git(repo, "commit", "-qm", "library")
    git(repo, "push", "-q", "origin", "main")
    return repo / name


def _submodule(repo: Path) -> None:
    write(add_library(repo) / "a.txt")


# name: (how to build the loss, words the report must say)
LOSSES = {
    "edit": (lambda repo: write(repo / "a.txt"), "1 uncommitted"),
    "stash": (_stash, "1 stash"),
    "branch": (_branch, "branch idea: 1 commit"),
    "detached-head": (_detached, "detached HEAD: 1 commit"),
    "worktree": (_worktree, "-agent: detached HEAD holds 1"),
    "tag": (lambda repo: git(repo, "tag", "old", lonely_commit(repo)), "tag old: 1 commit"),
    "other-ref": (lambda repo: git(repo, "update-ref", "refs/keep/x", lonely_commit(repo)), "under refs/keep"),
    "hidden-edit": (_hidden, "`git status` hides"),
    "autostash": (_autostash, "holds stashed edits"),
    "ignored-file": (_ignored, ".env"),
    "submodule": (_submodule, "submodule lib: uncommitted"),
    "no-server": (lambda repo: git(repo, "remote", "remove", "origin"), "whole history exists only here"),
}


def make(folder: Path) -> Path:
    """-> the folder to scan; the servers stand next to it."""
    folder = Path(os.path.abspath(folder))
    if folder.exists() and any(folder.iterdir()):
        raise FileExistsError(f"{folder} is not empty")
    disk = folder / "disk"
    pushed_repo(disk / "all-pushed", folder / "servers" / "all-pushed.git")
    for name, (spoil, _) in LOSSES.items():
        spoil(pushed_repo(disk / name, folder / "servers" / f"{name}.git"))
    return disk


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build small repositories, each with one kind of loss, to try the scan on.")
    parser.add_argument("folder", type=Path, help="a new or empty folder; the example is built there")
    args = parser.parse_args(argv)
    try:
        disk = make(args.folder)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        print(f"example not built: {e}", file=sys.stderr)
        return 2
    print(f"Built {len(LOSSES)} repositories with one loss each and one with none.")
    print(f"Now scan this folder with --trust-local-origin: {disk}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

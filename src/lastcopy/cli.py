"""lastcopy: what exists only on this disk?

Walks folders, scans every git repository it finds and answers one question before a wipe: can this disk go?
Exit code 0 - safe, 1 - something would be lost, 2 - could not check. It reads; it never writes to a repository.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from . import repo_scan
from .git_read import GitError, _git, _git_in, _git_opt, run

SAFE, LOSS, UNKNOWN = 0, 1, 2
VERDICTS = {SAFE: "SAFE TO WIPE", LOSS: "DO NOT WIPE", UNKNOWN: "NOT CHECKED"}
# Ignored by git, yet usually written by hand and stored nowhere else. Other ignored files are listed as a note.
PRECIOUS = (".env", ".env.*", "*.env", "*.local", "*.local.*", "*.key", "*.pem", "*.p12", "*.pfx", "*.kdbx", "*.sqlite",
            "*.sqlite3", "*.db", "credentials*", "secrets*", "id_rsa*", "id_ed25519*")
PRECIOUS_NOT = ("*.example", "*.sample", "*.template")
# Folders that a package manager fills. They hold thousands of files with such names, and none of them is yours.
INSTALLED = ("node_modules", ".venv", "venv", "site-packages", "__pycache__", ".tox", ".nox")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]")
IN_PROGRESS = {"MERGE_HEAD": "merge", "CHERRY_PICK_HEAD": "cherry-pick", "REVERT_HEAD": "revert", "BISECT_LOG": "bisect",
               "rebase-merge": "rebase", "rebase-apply": "rebase"}
ACCEPTED_LFS = "accepted without a check (--accept-lfs)"
LIMITS = ("files outside git repositories, the text of a local annotated tag, repository settings in .git/config, "
          "edits whose size and modification time were both kept")


def find_repos(roots: list[Path], skip: list[Path] = ()) -> tuple[list[Path], list[str]]:
    """Every checkout and bare repository under the roots, nested ones included. Links are not followed.
    -> (paths, folders that could not be read)."""
    found: list[Path] = []
    problems: list[str] = []
    skipped = {os.path.normcase(os.path.abspath(p)) for p in skip}
    for root in roots:
        root = Path(os.path.abspath(root))
        if not root.is_dir():
            problems.append(f"{root}: no such folder")
            continue
        for here, dirs, files in os.walk(root, onerror=lambda e: problems.append(f"{e.filename}: {e.strerror}")):
            # Windows and macOS keep the letter case of a name but ignore it, and so does git there: .GIT is a .git too.
            if any(name.lower() == ".git" for name in (*dirs, *files)) and os.path.lexists(os.path.join(here, ".git")):
                found.append(Path(here))
                dirs[:] = [d for d in dirs if d.lower() != ".git"]
            elif "HEAD" in files and {"objects", "refs"} <= set(dirs):
                found.append(Path(here))
                dirs[:] = []
            dirs[:] = [d for d in dirs if not _is_link(Path(here) / d)
                       and os.path.normcase(os.path.join(here, d)) not in skipped]
    return list(dict.fromkeys(found)), problems


def _is_link(path: Path) -> bool:
    return path.is_symlink() or os.path.isjunction(path)


def pick(paths: list[Path], runner: Callable) -> tuple[list[tuple[Path, Path]], list[str]]:
    """One checkout per repository: linked worktrees and submodules are scanned from their parent.
    -> ([(checkout, git folder)], problems)."""
    homes: dict[Path, Path] = {}
    problems: list[str] = []
    for path in paths:
        try:
            home = Path(_git(path, runner, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
        except GitError as e:
            problems.append(f"{path}: {e}")
            continue
        if home not in homes or home.parent == path.resolve():
            homes[home] = path
    top = [(path, home) for home, path in homes.items()
           if not any(other in home.parents for other in homes)]  # in modules/, or in worktrees/<name>/modules/
    return sorted(top), problems


def examine(path: Path, home: Path, runner: Callable = run, *, fetch: bool = False,
            trust_local_origin: bool = False, accept_lfs: bool = False, accept_ignored: bool = False) -> dict[str, Any]:
    """{path, host, losses, unknown, notes, read} of one repository; read - the checkouts that this answer covers."""
    out: dict[str, Any] = {"path": str(path), "host": None, "losses": [], "unknown": [], "notes": [], "read": [str(path.resolve())]}
    losses, unknown, notes = out["losses"], out["unknown"], out["notes"]
    try:
        if _git(path, runner, "rev-parse", "--is-bare-repository") == "true":
            unknown.append("bare repository: compare it with its server by hand")
            return out
        rec = repo_scan.scan(path, runner, fetch=fetch)
    except (GitError, OSError) as e:
        unknown.append(f"scan failed: {e}")
        return out
    unknown.extend(rec["errors"])
    if rec.get("fetch") == "failed":
        unknown.append(rec["fetch_error"])
    _working_files(rec, losses, unknown)
    _commits(path, runner, rec, losses, unknown)
    _origin(rec, trust_local_origin, losses, unknown)
    _submodules(rec, trust_local_origin, losses, unknown)
    out["read"] = sorted({*out["read"], *map(str, _beside_git(path, home, runner, rec, accept_lfs, accept_ignored, losses, unknown, notes))})
    out["host"] = rec["origin_host"] if rec["has_origin"] else None
    return out


def _working_files(rec: dict, losses: list, unknown: list) -> None:
    if rec["dirty"]:
        losses.append(f"{rec['dirty']} uncommitted file(s): commit and push them")
    for where, count in rec["worktree_dirty"].items():
        if count:
            losses.append(f"worktree {where}: {count} uncommitted file(s): commit and push them")
    if rec["stashes"]:
        losses.append(f"{rec['stashes']} stash(es): push does not carry them; `git stash branch <name>` puts one on a new branch; commit it there, then push")
    for w in rec["worktrees"]:  # the walk in _beside_git scans the submodules of a linked worktree; other reasons stay
        why = [x for x in (w.get("error") or "").split("; ") if x and x != repo_scan.SIDE_SUBMODULES_REASON]
        if why and not any(str(Path(w["path"])) in e or w["path"] in e for e in rec["errors"]):
            unknown.append(f"worktree {w['path']}: {'; '.join(why)}")
    for item in rec["hidden"]:
        if item["edits"]:
            losses.append(f"{item['path']}: {item['edits']} edited file(s) that `git status` hides: "
                          "`git update-index --no-assume-unchanged --no-skip-worktree <file>`, then commit")
        if item["autostash"]:
            losses.append(f"{item['path']}: an unfinished rebase or merge holds stashed edits: finish it or abort it")
    if not rec["hidden_checked"]:
        unknown.append("edits hidden from `git status` were not checked")


def _how_to_save(path: Path, runner: Callable, rec: dict, ref: str, push: str) -> str:
    """Advice for one ref. A history that shares nothing with the server was often cut off on purpose, for example
    before a private repository went public: pushing it would publish what was removed."""
    tips = sorted(set(rec["origin_heads"].values()))[:200]  # the argument list has a limit on Windows
    try:
        related = not tips or bool(_git_opt(path, runner, "merge-base", ref, *tips))
    except GitError:
        return "check what is in it, then push"
    if related:
        return f"`{push}`"
    return (f"it shares no history with the server, so do NOT push it before you know why; "
            f"`git bundle create <file> {ref}` keeps a copy")


def _commits(path: Path, runner: Callable, rec: dict, losses: list, unknown: list) -> None:
    side = [w for w in rec["worktrees"] if not w.get("main")]
    for w in side:
        if w.get("ahead") is None and w.get("head"):
            unknown.append(f"worktree {w['path']}: its commit was not compared with the server")
    if not rec["ahead_checked"] or rec["head_ahead"] is None:
        unknown.append("local commits were not fully compared with the server: this copy lacks a part of its history; "
                       "try --fetch, and `git fetch --unshallow` for a shallow clone")
    if not rec["tags_checked"]:
        unknown.append("tags were not checked")
    if not rec["other_refs_checked"]:
        unknown.append("refs outside branches and tags were not checked")
    if not rec["has_origin"]:
        return  # the whole repository is the finding, see _origin
    if rec["remote_checked"] == "stale":
        unknown.append(f"the server did not answer: {rec['remote_error']}")
        return  # counts against old data prove nothing
    for branch, count in sorted(rec["ahead"].items()):
        losses.append(f"branch {branch}: {count} commit(s) not on the server: "
                      + _how_to_save(path, runner, rec, f"refs/heads/{branch}", f"git push origin {branch}"))
    if rec["head_detached"] and rec["head_ahead"]:
        losses.append(f"detached HEAD: {rec['head_ahead']} commit(s) not on the server: `git switch -c <name>`, then push")
    for w in side:
        if w.get("ahead") and w.get("detached"):
            losses.append(f"worktree {w['path']}: detached HEAD holds {w['ahead']} commit(s) not on the server")
    for tag, count in sorted(rec["tags_ahead"].items()):
        losses.append(f"tag {tag}: {count} commit(s) not on the server: "
                      + _how_to_save(path, runner, rec, f"refs/tags/{tag}", f"git push origin refs/tags/{tag}"))
    spaces = Counter("/".join(r.split("/")[:2]) for r in rec["other_refs"])
    for space, count in sorted(spaces.items()):
        losses.append(f"{count} ref(s) under {space} hold commits that are not on the server")


def _origin(rec: dict, trust_local: bool, losses: list, unknown: list) -> None:
    if not rec["has_origin"]:
        if rec["tips"] and not any(e.startswith("remote") for e in rec["errors"]):
            losses.append("no remote named origin: the whole history exists only here")
        return
    if rec["origin_helper"]:
        unknown.append("origin uses a remote helper: not checked")
        return
    _where(rec["origin_host"], rec["origin_transport"], trust_local, "", losses, unknown)


def _where(host: str | None, transport: str | None, trust_local: bool, label: str, losses: list, unknown: list) -> None:
    if transport == "file" or host in LOCAL_HOSTS:
        if not trust_local:
            losses.append(f"{label}origin is on this computer: push somewhere else, or pass --trust-local-origin "
                          "if that path is a network drive")
    elif host is None or transport is None:
        unknown.append(f"{label}the origin address was not understood")


def _submodules(rec: dict, trust_local: bool, losses: list, unknown: list) -> None:
    for sub in rec["submodules"] or []:
        name = f"submodule {sub['path']}: "
        unknown.extend(name + why for why in sub["unknown"])
        if sub["dirty"]:
            losses.append(name + "uncommitted files")
        if sub["pointer_pushed"] is False or sub["local_ahead"]:
            losses.append(name + "commits not on its server")
        if sub["initialized"] and not sub["unknown"]:
            if None in (sub["dirty"], sub["pointer_pushed"], sub["local_ahead"]):
                unknown.append(name + "not fully checked")
            _where(sub["origin"], sub["origin_transport"], trust_local, name, losses, unknown)


def _beside_git(path: Path, home: Path, runner: Callable, rec: dict, accept_lfs: bool, accept_ignored: bool,
                losses: list, unknown: list, notes: list) -> set[Path]:
    """What never travels with a push: ignored files, LFS content, hooks, dropped commits, half-done operations.
    -> every checkout it has read: the repository, its linked worktrees, its submodules and their linked worktrees."""
    trees = [(path, "", rec["worktrees"])]
    seen: set[Path] = set()
    stores: dict[Path, tuple[Path, str]] = {}  # git folder -> one of its checkouts
    for tree, label, side in trees:  # grows: the linked worktrees and the submodules of a tree follow it
        if tree.resolve() in seen:
            continue
        seen.add(tree.resolve())
        try:
            trees += [(tree / rel, f"{label}submodule {rel}: ", None) for rel in repo_scan._index_gitlinks(tree, runner)
                      if os.path.lexists(tree / rel / ".git")]
            store = Path(_git(tree, runner, "rev-parse", "--path-format=absolute", "--git-common-dir")).resolve()
            if store not in stores:
                stores[store] = (tree, label)
                side = repo_scan._listed_worktrees(tree, runner) if side is None else side
                trees += [(Path(w["path"]), f"{label}worktree {w['path']}: ", []) for w in side
                          if not w.get("bare") and os.path.lexists(Path(w["path"]) / ".git")]
            if _git_opt(tree, runner, "config", "--get", "lfs.storage"):
                text = f"{label}Git LFS keeps its files in a folder of its own (lfs.storage): "
                (notes if accept_lfs else unknown).append(text + (ACCEPTED_LFS if accept_lfs else _push_lfs(tree)))
            ignored = repo_scan._scan_ignored(tree, runner, [])
            precious = _precious_files(tree, runner) if ignored else []
        except GitError as e:
            unknown.append(f"{label}files beside git were not listed: {e}")
            continue
        if precious:
            if accept_ignored:
                notes.append(f"{label}accepted without a check (--accept-ignored): {_some(precious)}")
            else:
                losses.append(f"{label}ignored by git, so no push carries it: {_some(precious)}: "
                              "copy it elsewhere, then pass --accept-ignored")
        rest = [name for name in ignored if name not in precious]
        if rest:
            notes.append(f"{label}{len(rest)} other ignored item(s): {_some(rest, 3)}")
    try:
        lfs = _lfs_objects(home)
        hooks = [p.name for p in (home / "hooks").iterdir() if p.suffix != ".sample"] if (home / "hooks").is_dir() else []
        started = sorted({word for name, word in IN_PROGRESS.items() if os.path.lexists(home / name)})
    except OSError as e:
        unknown.append(f"the git folder was not read: {e.strerror}")
        return seen
    for store, count in lfs.items():
        tree, label = stores.get(store, (store, f"{store}: "))
        text = f"{label}{count} Git LFS object(s): "
        (notes if accept_lfs else unknown).append(text + (
            ACCEPTED_LFS if accept_lfs else f"a push can leave their content behind; {_push_lfs(tree)}"))
    if hooks:
        notes.append(f"own git hooks: {_some(sorted(hooks))}")
    if started:
        notes.append(f"started and not finished: {', '.join(started)}")
    try:
        dropped = int(_git(path, runner, "rev-list", "--count", "--reflog", "--not", "--all", "HEAD") or 0) if rec["tips"] else 0
        fetched = _only_fetched(path, runner, rec)
    except (GitError, ValueError) as e:
        notes.append(f"dropped commits were not counted: {e}")
        return seen
    if dropped:
        notes.append(f"{dropped} dropped commit(s) are left only in the reflog")
    if fetched:
        notes.append(f"{fetched} fetched commit(s) are on no branch of the server any more")
    return seen


def _push_lfs(tree: Path) -> str:
    return f'run `git -C "{tree}" lfs push --all origin`, then pass --accept-lfs'


def _only_fetched(path: Path, runner: Callable, rec: dict) -> int:
    """Commits held only by refs/remotes/*: their branch is gone from the server, or came from another place."""
    if rec["remote_checked"] != "live":
        return 0
    known = "".join(f"^{sha}\n" for sha in sorted(set(rec["origin_heads"].values())))
    return int(_git_in(path, runner, known, "rev-list", "--count", "--stdin", "--remotes", "--not", "--branches", "--tags"))


def _raise(error: OSError) -> None:
    if not isinstance(error, FileNotFoundError):
        raise error


def _precious_files(tree: Path, runner: Callable) -> list[str]:
    """`git status` names an ignored folder in one line; this looks inside it."""
    args = ("ls-files", "--others", "--ignored", "--exclude-standard", "-z")
    names = repo_scan._git_text(repo_scan._git_stdout(tree, runner, args, timeout=120), args).split("\0")
    return sorted(name for name in names if _is_precious(name))


def _lfs_objects(home: Path) -> dict[Path, int]:
    """{git folder: number of Git LFS files} of the repository and of its submodules, whose git folders are in modules/.
    A submodule can have any name, also "objects" or "lfs", so a git folder is known by its content."""
    counts: dict[Path, int] = {}
    for here, dirs, files in os.walk(home, onerror=_raise):
        if "HEAD" in files and "objects" in dirs:
            count = sum(len(names) for _, _, names in os.walk(Path(here) / "lfs" / "objects", onerror=_raise))
            if count:
                counts[Path(here).resolve()] = count
            dirs[:] = [d for d in dirs if d not in ("objects", "lfs")]
    return counts


def _is_precious(name: str) -> bool:
    *folders, last = name.lower().split("/")
    return (bool(last) and not any(f in INSTALLED for f in folders) and any(fnmatch.fnmatchcase(last, p) for p in PRECIOUS)
            and not any(fnmatch.fnmatchcase(last, p) for p in PRECIOUS_NOT))


def _some(names: list[str], limit: int = 5) -> str:
    return ", ".join(names[:limit]) + (f" and {len(names) - limit} more" if len(names) > limit else "")


def check(roots: list[Path], runner: Callable = run, *, skip: list[Path] = (), **options) -> dict[str, Any]:
    """The whole answer: {verdict, repos, problems, skipped}. Nothing found is "not checked", never "safe"."""
    paths, problems = find_repos(roots, skip)
    problems += [f"--skip {p}: no such folder" for p in skip if not Path(p).is_dir()]
    chosen, more = pick(paths, runner)
    problems += more
    with ThreadPoolExecutor(max_workers=8) as pool:
        repos = list(pool.map(lambda item: examine(*item, runner, **options), chosen))
    read = {os.path.normcase(tree) for r in repos for tree in r["read"]}
    problems += [f"{p}: found, but no scan covered it: scan this folder on its own" for p in paths
                 if os.path.normcase(p.resolve()) not in read and not any(x.startswith(f"{p}: ") for x in problems)]
    if not repos and not problems:
        problems.append("no git repositories found")
    verdict = (LOSS if any(r["losses"] for r in repos)
               else UNKNOWN if problems or any(r["unknown"] for r in repos) else SAFE)
    return {"verdict": VERDICTS[verdict], "exit_code": verdict, "repos": repos, "problems": problems,
            "skipped": [str(p) for p in skip]}


def render(result: dict[str, Any], show_notes: bool = False) -> str:
    lines: list[str] = []
    for repo in result["repos"]:
        if not (repo["losses"] or repo["unknown"] or show_notes and repo["notes"]):
            continue
        lines.append(repo["path"])
        lines += [f"  LOST     {x}" for x in repo["losses"]] + [f"  UNKNOWN  {x}" for x in repo["unknown"]]
        lines += [f"  note     {x}" for x in repo["notes"]] if show_notes else []
        lines.append("")
    lines += [f"UNKNOWN  {x}" for x in result["problems"]]
    repos = result["repos"]
    hosts = Counter(r["host"] for r in repos if r["host"])
    lines.append(f"{result['verdict']}: {len(repos)} repositories, {sum(bool(r['losses']) for r in repos)} with losses, "
                 f"{sum(bool(r['unknown']) for r in repos)} not fully checked")
    if hosts:
        lines.append("Relies on: " + ", ".join(f"{h} ({n})" for h, n in sorted(hosts.items())))
    if result["skipped"]:
        lines.append("Not searched, as you asked: " + ", ".join(result["skipped"]))
    notes = sum(len(r["notes"]) for r in repos)
    if notes and not show_notes:
        lines.append(f"{notes} note(s) hidden, see them with --notes")
    lines.append(f"Never checked: {LIMITS}.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="lastcopy", description="Find the work that exists only on this disk before you wipe it.",
        epilog="Exit code: 0 safe to wipe, 1 something would be lost, 2 could not check.")
    parser.add_argument("folders", nargs="+", type=Path, help="folders to search for git repositories")
    parser.add_argument("--skip", action="append", default=[], type=Path, metavar="FOLDER",
                        help="do not search this folder; the answer says so")
    parser.add_argument("--fetch", action="store_true", help="run `git fetch` first; updates remote-tracking branches, deletes nothing")
    parser.add_argument("--trust-local-origin", action="store_true", help="an origin given as a path is a network drive")
    parser.add_argument("--accept-lfs", action="store_true", help="you pushed Git LFS content yourself; do not ask")
    parser.add_argument("--accept-ignored", action="store_true", help="you saved .env files, keys and local databases yourself")
    parser.add_argument("--notes", action="store_true", help="show things worth a look that do not change the answer")
    parser.add_argument("--json", action="store_true", help="print the result as JSON")
    args = parser.parse_args(argv)
    result = check(args.folders, skip=args.skip, fetch=args.fetch, trust_local_origin=args.trust_local_origin, accept_lfs=args.accept_lfs,
                   accept_ignored=args.accept_ignored)
    text = json.dumps(result, ensure_ascii=False, indent=2) if args.json else render(result, args.notes)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)
    return result["exit_code"]


if __name__ == "__main__":
    sys.exit(main())

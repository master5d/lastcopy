"""What a git repository holds only on this disk. Writes nothing; what it could not check is in errors and *_checked.
The rules of one computer or one person stay outside of it."""
from __future__ import annotations

import contextvars
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote

from .git_read import (GitError, GitFail, REMOTE_TIMEOUT, _git, _git_in, _git_opt, _git_stdout, _git_text, _lines,
                       _mask_git_secrets, parse_remote, run, run_git)


def _scan_ignored(path: Path, runner: Callable, roots: list[str]) -> list[str]:
    """What git ignores in this repository: a git bundle does not carry it. Paths from the top of the repository
    (`/`, a folder ends with `/`) from `status --porcelain -z --ignored=matching`; dropped: paths equal to a root in roots,
    below it or holding it (those trees are stored separately). Names only."""
    # -uall is explicit: status.showUntrackedFiles=no in the repository settings must not hide untracked files
    args = ("status", "--porcelain", "-z", "--ignored=matching", "--untracked-files=all")
    status = _git_text(_git_stdout(path, runner, args, timeout=120), args)
    sep = os.sep
    norm_roots = [os.path.normcase(os.path.abspath(r)).rstrip("\\/") for r in roots]
    toks = status.split("\0")
    out: list[str] = []
    i = 0
    while i < len(toks):
        tok = toks[i]
        i += 1
        if len(tok) >= 3 and tok[0] in "RC":  # rename/copy: the next -z field is the old path
            i += 1
            continue
        if not tok.startswith("!! "):
            continue
        rel = tok[3:]
        full = os.path.normcase(os.path.abspath(os.path.join(str(path), rel))).rstrip("\\/")
        if any(full == r or full.startswith(r + sep) or r.startswith(full + sep) for r in norm_roots):
            continue
        out.append(rel)
    return sorted(out)


def _mask_origin_stderr(stderr: str, origin_url: str) -> str:
    """Hides credentials first, then origin and its parts."""
    fragments = {origin_url}
    remote = parse_remote(origin_url)
    host, path = remote if remote is not None else ("", origin_url)
    fragments.add(host)
    for spelling in {path, unquote(path)}:
        components = re.split(r"[/\\]+", spelling.rstrip("/\\"))
        name = components[-1]
        stem = name[:-4] if name.lower().endswith(".git") else name
        fragments.update((spelling, *components, stem, stem + ".git"))

    scheme, sep, rest = origin_url.partition("://")
    if sep and re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", scheme):
        if scheme.lower() == "file":
            fragments.update((rest, unquote(rest)))
        else:
            userinfo, at, _ = rest.partition("/")[0].rpartition("@")
            if at:
                user, _, password = userinfo.partition(":")
                fragments.update((user, password, unquote(user), unquote(password)))
    elif host:
        user, at, _ = origin_url.partition(":")[0].rpartition("@")
        if at:
            fragments.add(user)
    alternatives = "|".join(re.escape(value) for value in sorted(fragments - {""}, key=len, reverse=True))
    # After a quoted name git prints a fixed reason. The word "git" in it can equal the SSH user.
    reason = r"(?P<reason>(?<=') does not appear to be a git repository)(?=\.?\r?$)"
    return re.sub(rf"{reason}|(?<!\w)(?:{alternatives})(?!\w)", lambda m: m["reason"] or "<origin>",
                  _mask_git_secrets(stderr), flags=re.IGNORECASE | re.MULTILINE)


def _live_origin_heads(path: Path, runner: Callable, origin_url: str) -> tuple[dict[str, str] | None, str]:
    """`git ls-remote --heads origin`: the live state of the server, the same call as the live check of a push (run_git:
    time limit, no credential prompts). -> ({refs/heads/x: sha}, "") or (None, reason)."""
    def run_redacted(cmd, **kwargs):
        # The original stdout bytes are needed: replacement while decoding could change a branch name.
        kwargs.update(text=False, encoding=None, errors=None)
        result = runner(cmd, **kwargs)
        if result.returncode != 0 and result.stderr:
            stderr = result.stderr
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            return subprocess.CompletedProcess(result.args, result.returncode, result.stdout,
                                               _mask_origin_stderr(stderr, origin_url))
        return result

    try:
        _, out = run_git(str(path), run_redacted, ["ls-remote", "--heads", "origin"],
                                  timeout=REMOTE_TIMEOUT, show_stderr=True)
        out = _git_text(out, ("ls-remote", "--heads", "origin"))
    except GitError as e:
        return None, str(e)
    except GitFail as e:
        return None, f"ls-remote origin: {e}"
    heads: dict[str, str] = {}
    for line in _lines(out):
        sha, _, ref = line.strip().partition("\t")
        if not ref.startswith("refs/heads/") or not sha:
            return None, f"ls-remote origin: unexpected line {line[:60]!r}"
        heads[ref] = sha
    return heads, ""


FETCH_TIMEOUT = 120  # seconds for one fetch of one repository or submodule
FETCH_ARGS = ["fetch", "--no-prune", "--no-prune-tags", "--no-tags", "--refmap=", "--no-auto-maintenance", "--quiet",
              "--no-write-fetch-head", "--recurse-submodules=no", "origin", "+refs/heads/*:refs/remotes/origin/*"]
# Nothing is deleted, whatever the settings of the repository say: fetch.pruneTags drops a local tag that alone holds
# a commit, a mirror refspec overwrites local branches, and the cleanup after a fetch drops old unreachable commits.
# fetch runs only when the caller asks: other sessions push to origin too, and without a fetch the local copy of the
# origin history is incomplete, so the answer is "not checked". Only refs/remotes/origin/* and objects change;
# branches, HEAD, the index and the worktree do not. --no-write-fetch-head: an empty fetch leaves .git untouched
# (otherwise FETCH_HEAD would change the fingerprint of the repository on every snapshot).
_FETCH: contextvars.ContextVar[bool] = contextvars.ContextVar("repo_scan_fetch", default=False)


def _fetch_origin(path: Path, runner: Callable, origin_url: str) -> str:
    """`git fetch origin` with a time limit and no prompts. -> "" (ok) or the reason (masked)."""
    def run_redacted(cmd, **kwargs):
        result = runner(cmd, **kwargs)
        if result.returncode != 0 and result.stderr:
            stderr = result.stderr
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", errors="replace")
            return subprocess.CompletedProcess(result.args, result.returncode, result.stdout,
                                               _mask_origin_stderr(stderr, origin_url))
        return result

    try:
        run_git(str(path), run_redacted, FETCH_ARGS, timeout=FETCH_TIMEOUT, show_stderr=True)
    except GitFail as e:
        return _mask_origin_stderr(f"fetch origin: {e}", origin_url)
    return ""


def _known_commits(path: Path, runner: Callable, shas: list[str]) -> list[str]:
    """Which commits of the live origin are here and can be excluded in rev-list."""
    if not shas:
        return []
    out = _git_in(path, runner, "".join(f"{s}\n" for s in shas), "cat-file", "--batch-check=%(objectname) %(objecttype)")
    known = {ln.split()[0] for ln in _lines(out) if ln.endswith(" commit")}
    return [s for s in shas if s in known]


def _origin_history(path: Path, runner: Callable, tips: list[str]) -> tuple[list[str], bool]:
    known = _known_commits(path, runner, tips)
    complete = len(known) == len(tips) and _git(path, runner, "rev-parse", "--is-shallow-repository") == "false"
    return known, complete


def _shallow_boundary(path: Path, runner: Callable) -> list[str] | None:
    """Boundaries of a shallow clone (file `shallow`): commits whose parents were not fetched. None: not read."""
    if _git(path, runner, "rev-parse", "--is-shallow-repository") != "true":
        return None
    shallow = Path(_git(path, runner, "rev-parse", "--git-path", "shallow"))
    try:
        lines = (shallow if shallow.is_absolute() else path / shallow).read_text(encoding="ascii").split()
    except (OSError, UnicodeDecodeError):
        return None
    if not lines or not all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", s) for s in lines):
        return None
    return lines


def _beyond_shallow(path: Path, runner: Callable, boundary: list[str] | None, rev: str) -> bool:
    """Every boundary of the clone is an ancestor of rev (a visible chain rev -> ... -> boundary). Then rev cannot be a hidden
    ancestor of an origin tip: it would be an ancestor of its own ancestor. With "rev is outside the known tips" this is proof."""
    if not boundary:
        return False
    data = "".join(f"{s}\n" for s in boundary) + f"^{rev}\n"
    return _git_in(path, runner, data, "rev-list", "--count", "--stdin") == "0"


def _parse_worktrees(out: str) -> list[dict[str, Any]]:
    """`git worktree list --porcelain -z` -> [{path, head, branch, detached}] in git order (the main worktree is first).
    head None: an unborn HEAD, or it is absent in the output (bare or broken worktree); the caller treats that as not checked."""
    wts: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    for line in out.split("\0"):
        if line.startswith("worktree "):
            cur = {"path": line[len("worktree "):], "head": None, "branch": None, "detached": False}
            wts.append(cur)
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            sha = line[len("HEAD "):].strip()
            cur["head"] = sha if sha.strip("0") else None  # zeros: HEAD is not born yet
        elif line.startswith("branch "):
            cur["branch"] = line[len("branch "):].strip()
        elif line.strip() == "detached":
            cur["detached"] = True
        elif line.strip() == "bare":
            cur["bare"] = True
        elif line.startswith("prunable"):
            cur["prunable"] = True
    return wts


def _origin_transport(url: str, host: str | None) -> str:
    """Tells the form of origin by its URL; the common remote parser already took the host."""
    if host == "":
        return "file"
    prefix, sep, rest = url.partition(":")
    if not sep or "/" in prefix:
        return "file"
    if rest.startswith("//") and re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*", prefix):
        scheme = prefix.lower()
        return scheme if host is not None and scheme in ("https", "ssh") else "unknown"
    if host is not None and not rest.startswith(":"):  # helper::address is an external git transport
        return "scp"
    return "unknown"


REMOTE_HELPER_REASON = "transport not checked (remote helper)"


def _origin_fields(path: Path, runner: Callable, url: str) -> tuple[str | None, str, str]:
    """A snapshot needs only the host and the transport; the URL itself can hold a secret."""
    parsed = parse_remote(url)
    host = parsed[0] if parsed is not None else None
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*::", url):
        return host, "unknown", REMOTE_HELPER_REASON
    try:
        _git(path, runner, "config", "--get", "remote.origin.vcs")
    except GitError as e:
        if e.rc == 1 and not e.stderr.strip():  # the key is absent
            return host, _origin_transport(url, host), ""
    # Even an empty value means the key is set. The helper name does not go into the snapshot.
    return host, "unknown", REMOTE_HELPER_REASON


def _submodule_commits(path: Path, runner: Callable, sub: dict) -> None:
    """Compares the gitlink and the local tips with the branches of the live origin (no fetch here)."""
    url = _git(path, runner, "remote", "get-url", "origin")
    sub["origin"], sub["origin_transport"], reason = _origin_fields(path, runner, url)
    if reason:
        sub["unknown"].append(reason)
        return
    if sub["origin"] is None:
        sub["unknown"].append("the origin host was not understood")
    if _FETCH.get():
        why = _fetch_origin(path, runner, url)
        sub["fetch"] = "failed" if why else "ok"
        if why:
            sub["unknown"].append(why)
    heads, why = _live_origin_heads(path, runner, url)
    if heads is None:
        sub["unknown"].append(why)
        return
    tips = sorted(set(heads.values()))
    known, complete = _origin_history(path, runner, tips)
    exclusions = "".join(f"^{s}\n" for s in known)
    # Every tip is known and the clone is only shallow: a commit outside them is proven when the boundaries are its ancestors.
    boundary = _shallow_boundary(path, runner) if not complete and len(known) == len(tips) else None

    def proven(found: str) -> bool:
        return complete or _beyond_shallow(path, runner, boundary, found)

    # That a known branch reaches the commit can be proven even with incomplete history.
    # The opposite needs the history of every origin branch.
    sha = sub["sha"]
    if sha in tips:
        sub["pointer_pushed"] = True
    else:
        try:
            uncovered = _git_in(path, runner, sha + "\n" + exclusions, "rev-list", "-1", "--stdin")
            if not uncovered or proven(uncovered):
                sub["pointer_pushed"] = not uncovered
        except GitError as e:
            sub["unknown"].append(f"gitlink: {e}")
    local = _git_in(path, runner, exclusions, "rev-list", "-1", "--exclude=refs/remotes/*", "--all", "--stdin")
    if not local or proven(local):
        sub["local_ahead"] = bool(local)
        if local:
            sub["ahead_sha"] = local
    if not complete and (sub["pointer_pushed"] is None or sub["local_ahead"] is None):
        sub["unknown"].append("this copy lacks a part of the origin history")


def _submodule_initialized(path: Path) -> bool:
    """After deinit the folder is empty or absent. Files without .git need a person."""
    try:
        (path / ".git").stat()
    except FileNotFoundError:
        try:
            if next(path.iterdir(), None) is not None:
                raise ValueError("the submodule folder holds files but no .git")
        except FileNotFoundError:
            pass
        return False
    return True


def _submodule_store_path(parent: Path, rel: str, runner: Callable) -> Path:
    """An empty checkout may have left its git folder. The store name comes from .gitmodules in the index."""
    if _git_opt(parent, runner, "config", "--bool", "--get", "extensions.submodulePathConfig") == "true":
        raise ValueError("unusual submodule store: its local commits were not checked")
    entries = _git(parent, runner, "config", "--blob", ":.gitmodules", "-z", "--get-regexp",
                   r"^submodule\..*\.path$")
    keys = []
    for entry in entries.split("\0"):
        key, _, value = entry.partition("\n")
        if value == rel:
            keys.append(key)
    if len(keys) != 1:
        raise ValueError(".gitmodules does not name the submodule store")
    name = keys[0][len("submodule."):-len(".path")]
    if not name or Path(name).anchor or ".." in Path(name).parts:
        raise ValueError("bad submodule store name")
    return parent / _git(parent, runner, "rev-parse", "--git-path", f"modules/{name}")


def _unmapped_stores(root: Path, accounted: set[Path]) -> list[str]:
    """Section names can hold '/'. Enters only common prefixes and never walks git objects."""
    try:
        pending = list(root.iterdir())
    except FileNotFoundError:
        return []
    prefixes = {p for store in accounted for p in store.parents if p.is_relative_to(root)}
    unknown = []
    while pending:
        entry = pending.pop()
        if entry in accounted:
            continue
        if entry in prefixes:
            pending.extend(entry.iterdir())
        elif not entry.is_dir() or entry.is_symlink() or next(entry.iterdir(), None) is not None:
            unknown.append(entry.relative_to(root).as_posix())
    return sorted(unknown)


UNMAPPED_STORE_REASON = "belongs to no submodule: its local commits were not checked"


def _listed_worktrees(repo: Path, runner: Callable) -> list[dict]:
    """Compares the gitdir of a checkout with the registration in the common folder of its repository."""
    args = ("worktree", "list", "--porcelain", "-z")
    trees = _parse_worktrees(_git(repo, runner, *args))
    if not trees:
        raise GitError(args, -1, "empty worktree list")
    if len(trees) == 1:
        return trees

    try:
        registry = Path(os.path.abspath(repo / _git(repo, runner, "rev-parse", "--git-path", "worktrees")))
        bindings: dict[Path, list[Path]] = {}
        for admin in registry.iterdir():
            # The entry name can differ from the worktree name. gitdir keeps the link back to .git.
            target = (admin / "gitdir").read_bytes().removesuffix(b"\n").decode("utf-8")
            dotgit = Path(os.path.abspath(admin / target))
            bindings.setdefault(dotgit, []).append(admin)
    except (GitError, OSError, ValueError) as e:
        for tree in trees[1:]:
            tree["error"] = f"worktree registration not checked: {e}"
        return trees

    for i, tree in enumerate(trees):
        path = Path(tree["path"])
        # In a submodule the first path can point at .git/modules/<name> itself.
        if i == 0 and (tree.get("bare") or path in (repo, registry.parent)):
            continue
        try:
            dotgit = path / ".git"
            dotgit.stat()
            actual = Path(_git(path, runner, "rev-parse", "--absolute-git-dir"))
            expected = [registry.parent] if i == 0 else bindings.get(dotgit)
            if expected != [actual]:
                raise ValueError("gitdir does not match the worktree registration")
        except (GitError, OSError, ValueError) as e:
            tree["error"] = str(e)
    return trees


SIDE_SUBMODULES_REASON = "submodules of a linked worktree are not scanned"
INACTIVE_CHECKOUT_REASON = "the submodule is checked out but not active: not scanned"
SideGitlink = tuple[Path, str, str | None]  # the worktree with the index, the path in the index, the commit


def _submodule_inactive(parent: Path, rel: str, runner: Callable) -> bool:
    # The path already came from the index with -z. Only the prefix of the text output is needed.
    args = ("--literal-pathspecs", "submodule", "status", "--", rel)
    prefix = _git_text(_git_stdout(parent, runner, args), args)[:1]
    if prefix == "-":
        return True
    if prefix not in (" ", "+", "U"):
        raise GitError(args, -1, "unexpected submodule status")
    return False


def _checkout_may_exist(child: Path) -> bool:
    try:
        (child / ".git").lstat()
    except FileNotFoundError:
        return False
    except OSError:
        pass  # The absence of a checkout is not proven.
    return True


def _side_submodule_reasons(path: Path, runner: Callable,
                            inactive_links: list[SideGitlink] | None = None) -> list[str]:
    reasons = []
    try:
        # The index first: `git submodule` is a shell wrapper of a dozen processes, useless without a gitlink.
        # A path can hold a line break, so names for stat come from the index too, nested ones included.
        links = _index_gitlinks(path, runner)
        if not links:
            return []
        status = _git(path, runner, "submodule", "status", "--recursive")
        if not any(line.startswith("-") for line in status.split("\n")):
            return [SIDE_SUBMODULES_REASON]
    except (GitError, OSError, ValueError):
        return [SIDE_SUBMODULES_REASON]
    for rel, sha in links.items():
        child = path / rel
        try:
            if _submodule_inactive(path, rel, runner):
                if _checkout_may_exist(child):
                    reasons.append(f"{child}: {INACTIVE_CHECKOUT_REASON}")
                    if inactive_links is not None:
                        inactive_links.append((path, rel, sha))
            else:
                reasons.append(SIDE_SUBMODULES_REASON)
                if child.resolve() == path.resolve() / rel:
                    reasons.extend(_side_submodule_reasons(child, runner, inactive_links))
        except GitError as e:
            reasons.append(f"{child}: {SIDE_SUBMODULES_REASON} (git rc={e.rc})")
        except (OSError, ValueError) as e:
            reasons.append(f"{child}: {SIDE_SUBMODULES_REASON} ({e})")
    return list(dict.fromkeys(reasons))


def _surely_absent(path: Path, rel: bytes) -> bool:
    try:
        return not os.path.lexists(path / rel.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False


def _hidden_edits(path: Path, runner: Callable) -> int:
    """How many edited files `git status` will not show: assume-unchanged and skip-worktree flags.
    In a COPY of the index the entries of flagged files are made again, without flags and without file times. Then git compares
    the content by its own rules (CRLF, filters, links), and the index of the repository stays as it was.
    A flagged file that is not on disk is a sparse checkout: nothing to lose."""
    def names_of(*args, **options) -> list[bytes]:  # names stay bytes: they are not always UTF-8
        out = _git_stdout(path, runner, args, **options)
        return (out if isinstance(out, bytes) else os.fsencode(out)).split(b"\0")

    # "<flag> <mode> <sha> <stage>\t<name>"; without the first two characters this is input for update-index --index-info
    rows = [e[2:] for e in names_of("ls-files", "-v", "--stage", "-z") if e[:1] == b"S" or e[:1].islower()]
    flagged = {row.partition(b"\t")[2]: row for row in rows}
    # A name this OS cannot read stays in the list: git will answer.
    flagged = {rel: row for rel, row in flagged.items() if not _surely_absent(path, rel)}
    if not flagged:
        return 0
    index = path / _git(path, runner, "rev-parse", "--git-path", "index")
    with tempfile.TemporaryDirectory(prefix="repo-scan-") as tmp:
        try:
            shutil.copyfile(index, Path(tmp) / "index")
        except OSError as e:
            raise GitError(("ls-files", "-v"), -1, f"the index was not copied: {type(e).__name__}") from e
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git_stdout(path, runner, ("update-index", "-z", "--index-info"),
                    input=b"".join(row + b"\0" for row in flagged.values()), env=env)
        rows = names_of("status", "--porcelain", "-z", "--untracked-files=no", "--no-renames",
                        "--ignore-submodules=all", env=env)
    return sum(e[3:] in flagged and e[1:2] not in (b" ", b"D") for e in rows if len(e) > 3)


# git puts uncommitted work here for the time of rebase/merge --autostash. `git stash list` does not show it.
_AUTOSTASH = ("rebase-merge/autostash", "rebase-apply/autostash", "MERGE_AUTOSTASH")


def _hidden_work(path: Path, runner: Callable) -> dict[str, Any] | None:
    """{path, edits, autostash} of a worktree, or None when nothing is hidden. Not read: GitError."""
    edits = _hidden_edits(path, runner)
    git_dir = Path(_git(path, runner, "rev-parse", "--absolute-git-dir"))
    kept = []
    for name in _AUTOSTASH:
        try:
            (git_dir / name).lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as e:
            raise GitError((name,), -1, type(e).__name__) from e
        kept.append(name)
    return {"path": str(path), "edits": edits, "autostash": kept} if edits or kept else None


def _submodule_dirty(child: Path, git_dir: Path, runner: Callable, unknown: list[str],
                     inactive_links: list[SideGitlink]) -> bool | None:
    """Dirt in at least one worktree is proven even when another one failed to scan."""
    paths = {child}
    complete = True
    try:
        trees = _listed_worktrees(child, runner)
        for i, tree in enumerate(trees):
            path = Path(tree["path"])
            if tree.get("error"):
                unknown.append(f"worktree {path}: {tree['error']}")
                paths.discard(path)
                complete = False
                continue
            # For a submodule git can name the main worktree by the path .git/modules/<name>.
            if tree.get("bare") or (i == 0 and path == git_dir):
                continue
            paths.add(path)
            if i:
                reasons = _side_submodule_reasons(path, runner, inactive_links)
                unknown.extend(f"worktree {path}: {why}" for why in reasons)
    except (GitError, ValueError) as e:
        unknown.append(f"worktree list: {e}")
        complete = False

    dirty = False
    for path in sorted(paths):
        try:
            # Without .git the status command can climb to a foreign parent repository.
            (path / ".git").stat()
            if (_git(path, runner, "status", "--porcelain", "--untracked-files=all")
                    or _hidden_work(path, runner)):
                dirty = True
        except (GitError, OSError) as e:
            unknown.append(f"worktree {path}: {e}")
            complete = False
    return dirty if complete or dirty else None


def _index_gitlinks(path: Path, runner: Callable) -> dict[str, str | None]:
    args = ("ls-files", "--stage", "-z")
    index = _git_stdout(path, runner, args)
    if isinstance(index, str):
        try:
            index = index.encode("utf-8")
        except UnicodeEncodeError as e:
            raise GitError(args, -1, "git output is not valid text") from e
    links = {}
    for entry in index.split(b"\0"):
        if entry.startswith(b"160000 "):
            header, rel = _git_text(entry, args).split("\t", 1)
            _, sha, stage = header.split()
            links[rel] = sha if stage == "0" else None
    return links


def _scan_submodule_index(path: Path, runner: Callable, errors: list[str],
                          inactive_links: list[SideGitlink], prefix: str = "",
                          side_link: tuple[str, str | None] | None = None) -> list[dict]:
    """The gitlink in the index sets the commit whatever HEAD the worktree has. Paths start at the top repository."""
    records = []
    accounted: set[Path] = set()
    unchecked = []
    links = [side_link] if side_link is not None else _index_gitlinks(path, runner).items()
    for rel, sha in links:
        child = path / rel
        sub = {"path": prefix + rel, "sha": sha, "initialized": None, "dirty": None, "origin": None,
               "origin_transport": None, "pointer_pushed": None, "local_ahead": None, "unknown": []}
        records.append(sub)
        if sha is None:
            sub["unknown"].append("gitlink conflict in the index")
            unchecked.append(sub)
            continue
        try:
            inactive_checkout = side_link is not None or (
                # without a checkout activity decides nothing; _submodule_store_path refuses a gitlink without .gitmodules
                _checkout_may_exist(child) and _submodule_inactive(path, rel, runner)
            )
            if inactive_checkout:
                sub["unknown"].append(INACTIVE_CHECKOUT_REASON)
            if child.resolve() != path.resolve() / rel:
                raise ValueError("the submodule path is redirected")
            if not _submodule_initialized(child):
                sub["initialized"] = False
                store = _submodule_store_path(path, rel, runner)
                try:
                    store.lstat()
                except FileNotFoundError:
                    pass
                else:
                    accounted.add(store)
                    if not inactive_checkout:
                        sub["unknown"].append("a store was left after deinit: its local commits were not checked")
                unchecked.append(sub)
                continue
            if _git(child, runner, "rev-parse", "--show-prefix"):
                raise ValueError("the submodule folder is not the top of a worktree")
            sub["initialized"] = True
            git_dir = Path(_git(child, runner, "rev-parse", "--absolute-git-dir"))
            accounted.add(git_dir)
        except (GitError, OSError, ValueError) as e:
            sub["unknown"].append(str(e))
            unchecked.append(sub)
            continue
        sub["dirty"] = _submodule_dirty(child, git_dir, runner, sub["unknown"], inactive_links)
        try:
            _submodule_commits(child, runner, sub)
        except GitError as e:
            sub["unknown"].append(f"{e.cmd[0]}: rc={e.rc}")
        try:
            records.extend(_scan_submodule_index(child, runner, errors, inactive_links, sub["path"] + "/"))
        except GitError as e:
            sub["unknown"].append(f"nested submodules: {e}")
    if side_link is not None:
        return records  # The other gitlinks of this linked worktree are not listed.
    try:
        root = path / _git(path, runner, "rev-parse", "--git-path", "modules")
        reasons = [f"store modules/{name} {UNMAPPED_STORE_REASON}"
                   for name in _unmapped_stores(root, accounted)]
    except (OSError, GitError) as e:
        reasons = [f"submodule stores not checked: {e}"]
    if unchecked:
        for sub in unchecked:
            sub["unknown"].extend(reasons)
    else:
        errors.extend(f"{path}: {why}" for why in reasons)
    return records


def _scan_submodules(path: Path, runner: Callable, errors: list[str]) -> list[dict]:
    inactive_links: list[SideGitlink] = []
    records = _scan_submodule_index(path, runner, errors, inactive_links)
    seen: set[tuple[Path, str]] = set()
    while inactive_links:
        parent, rel, sha = inactive_links.pop()
        if (parent, rel) in seen:
            continue
        seen.add((parent, rel))
        nested = _scan_submodule_index(parent, runner, errors, inactive_links, side_link=(rel, sha))
        for sub in nested:
            sub["worktree"] = str(parent)
        records.extend(nested)
    return records


_SCAN_REF_FORMAT = "--format=%(refname) %(objectname) %(refname:short)"
_SCAN_BRANCH_REFS = ("refs/heads/", "refs/stash")


def _scan_ref_rows(path: Path, runner: Callable, attempt: Callable) -> tuple[list[str] | None, list[str] | None]:
    # A shared enumeration is a fast path. Preserve independent verdicts and diagnostics
    # if either refs namespace cannot be read with that query.
    try:
        rows = _lines(_git(path, runner, "for-each-ref", _SCAN_REF_FORMAT, *_SCAN_BRANCH_REFS, "refs/tags/"))
    except GitError:
        rows = None
    if rows is not None:
        branches, tags = [], []
        for line in rows:
            fields = line.split(" ", 2)
            if len(fields) != 3 or not all(fields):
                break
            ref = fields[0]
            if ref.startswith("refs/tags/"):
                tags.append(ref)
            elif ref.startswith("refs/heads/") or ref == "refs/stash":
                branches.append(line)
            else:
                break
        else:
            return branches, tags
    out = attempt(None, lambda: _git(path, runner, "for-each-ref", _SCAN_REF_FORMAT, *_SCAN_BRANCH_REFS))
    return (_lines(out) if out is not None else None), None


def _scan_other_refs(path: Path, runner: Callable, covered: list[str], origin_args: tuple[str, ...],
                     complete: bool, errors: list[str]) -> tuple[list[str], bool]:
    """Refs outside branches, tags, stash and refs/remotes (refs/notes, refs/original, own archives) with commits neither on
    origin nor in branches. A push does not carry them. -> (names, checked). One history query for all: there can be hundreds."""
    try:
        refs = [r for r in _lines(_git(path, runner, "for-each-ref", "--format=%(refname)"))
                if r and r != "refs/stash" and not r.startswith(("refs/heads/", "refs/tags/", "refs/remotes/"))]
        if not refs:
            return [], True
        lines = _lines(_git_in(path, runner, "".join(f"{r}^{{}}\n" for r in refs),
                               "cat-file", "--batch-check=%(objectname) %(objecttype)"))
        if len(lines) != len(refs):
            raise GitError(("cat-file",), -1, f"{len(lines)} lines for {len(refs)} refs")
        checked = True
        tips = {}
        for ref, line in zip(refs, lines):
            sha, _, kind = line.partition(" ")
            if kind == "commit":
                tips[ref] = sha
            else:
                errors.append(f"ref {ref}: does not point to a commit: not checked")
                checked = False
        data = "".join(f"{s}\n" for s in sorted(set(tips.values()))) + "".join(f"^{s}\n" for s in covered)
        outside = set(_git_in(path, runner, data, "rev-list", "--stdin", *origin_args).split()) if tips else set()
    except GitError as e:
        errors.append(f"other refs: {e}")
        return [], False
    found = sorted(r for r, sha in tips.items() if sha in outside)
    if found and not complete:  # the origin history is incomplete: the rest is not proven
        return [], False
    return found, checked


def _scan_tags(path: Path, runner: Callable, count_ahead: Callable[[str], int | None],
               errors: list[str], refs: list[str] | None) -> tuple[dict[str, int], bool]:
    """{tag: commits outside origin} for tags whose commit no origin branch covers; -> (findings, checked).
    A git failure is a line in errors and checked=False. A tag that is not on a commit (tree/blob) is not checked either."""
    if refs is None:
        args = ("for-each-ref", "--format=%(refname)", "refs/tags/")
        try:
            refs = [r for r in _lines(_git(path, runner, *args)) if r]
        except GitError as e:
            errors.append(str(e))
            return {}, False
    if not refs:
        return {}, True
    try:
        out = _git_in(path, runner, "".join(f"{r}^{{}}\n" for r in refs),
                      "cat-file", "--batch-check=%(objectname) %(objecttype)")
    except GitError as e:
        errors.append(f"tags not resolved: {e}")
        return {}, False
    lines = _lines(out)
    if len(lines) != len(refs):
        errors.append(f"tags not resolved: {len(lines)} lines for {len(refs)} tags")
        return {}, False
    checked = True
    counts: dict[str, int | None] = {}
    found: dict[str, int] = {}
    for ref, line in zip(refs, lines):
        name = ref.removeprefix("refs/tags/")
        sha, _, kind = line.partition(" ")
        if kind != "commit":
            errors.append(f"tag {name}: does not point to a commit ({line[:60]!r}): not checked")
            checked = False
            continue
        if sha not in counts:
            counts[sha] = count_ahead(sha)
        n = counts[sha]
        if n is None:
            checked = False
        elif n:
            found[name] = n
    return found, checked


def scan(path, runner: Callable[..., subprocess.CompletedProcess] = run, *, fetch: bool = False,
         on_origin: Callable[[str, list[str]], None] | None = None) -> dict[str, Any]:
    """The record of one repository: what it holds only on this disk.
    fetch=True runs `git fetch origin` for the repository and its initialized submodules (also those of linked
    worktrees) before the count; result in `fetch` (ok/failed/skipped), reason in `fetch_error`. Without it nothing is written.
    on_origin(url, errors) gets the full origin address: it stays out of the record because it can hold a password."""
    token = _FETCH.set(True) if fetch else None
    try:
        return _scan(path, runner, fetch, on_origin)
    finally:
        if token is not None:
            _FETCH.reset(token)


def _scan(path, runner, fetch, on_origin) -> dict[str, Any]:
    # Logical path: abspath does not follow symlinks and junctions (resolve does)
    path = Path(os.path.abspath(path))
    name = path.name
    errors: list[str] = []

    def attempt(default, fn):
        """A git error never becomes "0": a safe value and a line in errors."""
        try:
            return fn()
        except GitError as e:
            errors.append(str(e))
            return default

    # 1. has_origin (no remote named origin is not an error)
    def _origin():
        remotes = _lines(_git(path, runner, "remote"))
        if "origin" not in [r.strip() for r in remotes]:
            return ""
        return _git(path, runner, "remote", "get-url", "origin")

    origin_url = attempt("", _origin)
    has_origin = bool(origin_url)
    # host of origin without credentials: "" is a local path or file:// (wiped with the disk), None is a URL not understood
    origin_host: str | None = ""
    origin_transport = "unknown"
    origin_reason = ""
    if has_origin:
        origin_host, origin_transport, origin_reason = _origin_fields(path, runner, origin_url)

    # 1b. fetch: origin ahead of this copy is normal, and its whole history must be here for the count
    fetch_state: str | None = None
    fetch_error = ""
    if fetch:
        if not has_origin or origin_reason:
            fetch_state = "skipped"  # no origin or a remote helper: an external transport is never started (the reason is above)
        else:
            fetch_error = _fetch_origin(path, runner, origin_url)
            fetch_state = "failed" if fetch_error else "ok"

    # 2. the origin address goes to the caller
    if has_origin and on_origin is not None:
        on_origin(origin_url, errors)

    # 3. dirty
    # --untracked-files=all is explicit: a local status.showUntrackedFiles=no must not make a dirty tree "clean"
    status = attempt("", lambda: _git(path, runner, "status", "--porcelain", "--untracked-files=all"))
    dirty = len(_lines(status)) if status else 0

    # 4. stashes
    stashes_out = attempt("", lambda: _git(path, runner, "stash", "list"))
    stashes = len(_lines(stashes_out)) if stashes_out else 0

    # 4b. live state of origin: without a fetch local origin/* get old (force push, deleted branch).
    #     live: ahead is counted against commits from the server; stale: ls-remote did not answer, ahead uses local origin/*
    #     and the caller must not call such a record clean.
    remote_checked = "none"
    origin_heads: dict[str, str] = {}
    remote_error = ""
    live_not: list[str] | None = None
    shallow: list[str] | None = None  # boundaries of the clone when only shallowness makes the origin history incomplete
    if origin_reason:
        remote_checked, remote_error = "stale", origin_reason
    elif has_origin:
        heads, why = _live_origin_heads(path, runner, origin_url)
        if heads is None:
            remote_checked, remote_error = "stale", why
        else:
            remote_checked, origin_heads = "live", heads
            try:
                origin_tips = sorted(set(heads.values()))
                live_not, complete = _origin_history(path, runner, origin_tips)
                if not complete:
                    remote_checked = "partial"
                    if len(live_not) == len(origin_tips):
                        shallow = _shallow_boundary(path, runner)
            except GitError as e:
                errors.append(str(e))
                remote_checked, remote_error = "stale", "origin commits were not looked up here"

    ahead_counts: dict[str, int] = {}

    def count_ahead(rev: str, label: str | None = None) -> int | None:
        if rev in ahead_counts:
            return ahead_counts[rev]
        if origin_reason:
            return None
        if live_not is not None:
            data = f"{rev}\n" + "".join(f"^{s}\n" for s in live_not)
            out = attempt(None, lambda: _git_in(path, runner, data, "rev-list", "--count", "--stdin"))
        elif has_origin:
            out = attempt(None, lambda: _git(path, runner, "rev-list", "--count", rev, "--not", "--remotes=origin"))
        else:
            out = attempt(None, lambda: _git(path, runner, "rev-list", "--count", rev))
        if out is None:
            return None  # attempt already stored the git error
        try:
            count = int(out)
        except ValueError:
            reason = "empty output" if not out else "expected a commit count"
            errors.append(f"rev-list --count {label or rev}: {reason}")
            return None
        # Zero proves that known branches cover the commit. With partial history a positive result
        # is allowed when every shallow boundary is a known ancestor of rev.
        if count and remote_checked == "partial":
            if not shallow or not attempt(False, lambda: _beyond_shallow(path, runner, shallow, rev)):
                return None
        ahead_counts[rev] = count
        return count

    # One list of refs gives branch names for ahead and the same tips for the bundle check.
    tips: dict[str, str] = {}
    branches: dict[str, str] = {}
    ref_rows, tag_refs = _scan_ref_rows(path, runner, attempt)
    ahead_checked = not origin_reason and ref_rows is not None
    for line in ref_rows or ():
        parts = line.split(" ", 2)
        if len(parts) != 3 or not all(parts):
            errors.append("for-each-ref: expected full name, commit and short name")
            ahead_checked = False
            continue
        ref, sha, short = parts
        tips[ref] = sha
        if ref.startswith("refs/heads/"):
            branches[short] = sha

    ahead: dict[str, int] = {}
    for branch, sha in branches.items():
        count = count_ahead(sha, branch)
        if count is None:
            ahead_checked = False
        elif count:
            ahead[branch] = count

    # HEAD, also in a repository without branches (detached): an unborn HEAD (empty repository) is rc 1 without stderr, no error
    head = attempt("", lambda: _git_opt(path, runner, "rev-parse", "-q", "--verify", "HEAD"))
    head_detached = False
    head_ahead: int | None = 0
    if head:
        tips["HEAD"] = head
        sym = attempt(None, lambda: _git_opt(path, runner, "symbolic-ref", "-q", "HEAD"))
        head_detached = sym == ""  # rc 1: HEAD is detached; None: could not tell (the error is already in errors)
        head_ahead = count_ahead(head)

    # 5c. tags: a push of branches does not carry a commit that only a local tag reaches, so a wipe would lose it
    #     silently. A tag is resolved to its commit (`^{}`); coverage uses the same count_ahead (live/stale).
    #     Could not list, resolve or count: tags_checked=False ("not checked", never "clean").
    tags_ahead, tags_checked = _scan_tags(path, runner, count_ahead, errors, tag_refs)

    # 5d. other refs: tips that are neither on origin nor in branches
    other_refs, other_refs_checked = [], False
    if not origin_reason:
        other_refs, other_refs_checked = _scan_other_refs(
            path, runner, [*(live_not or []), *sorted(set(branches.values()))],
            ("--not", "--remotes=origin") if has_origin and live_not is None else (),
            remote_checked != "partial", errors)

    # 6. worktrees: HEAD of each one (a detached HEAD of a linked worktree with commits outside origin is lost in a wipe
    #    just like the one of the main worktree) and uncommitted files in the linked ones
    worktrees = attempt([], lambda: _listed_worktrees(path, runner))
    worktree_dirty: dict[str, int] = {}
    branch_tips = set(branches.values())
    submodules: list[dict] | None = None
    hidden: list[dict] = []
    hidden_checked = bool(worktrees)
    for i, wt in enumerate(worktrees):
        wt["main"] = i == 0  # the first is the main worktree (its HEAD is head_ahead above)
        wt_path = Path(wt["path"])
        if wt.get("error"):
            errors.append(f"worktree {wt_path}: {wt['error']}")
            wt["ahead"] = wt["outside_branches"] = None
            hidden_checked = False
            continue
        if not wt.get("bare"):
            try:
                work = _hidden_work(wt_path, runner)
            except GitError as e:
                errors.append(f"worktree {wt_path}: hidden edits not checked: {e}")
                hidden_checked = False
            else:
                if work:
                    hidden.append(work)
            if i:
                reasons = _side_submodule_reasons(wt_path, runner)
                if reasons:
                    wt["error"] = "; ".join(reasons)
            try:
                records = _scan_submodules(wt_path, runner, errors)
            except GitError as e:
                errors.append(f"worktree {wt['path']}: submodules not checked: {e}")
            else:
                if wt_path != path:
                    for sub in records:
                        sub.setdefault("worktree", wt["path"])
                if submodules is None:
                    submodules = []
                submodules.extend(records)
        if wt["head"]:
            wt["ahead"] = count_ahead(wt["head"])
            if wt["head"] in branch_tips:
                wt["outside_branches"] = 0  # A recorded branch tip is reachable from that branch.
            else:
                out = attempt("", lambda: _git(path, runner, "rev-list", "--count",
                                              wt["head"], "--not", "--branches"))
                wt["outside_branches"] = int(out) if out.isdigit() else None
        else:
            wt["ahead"] = wt["outside_branches"] = None
        if i == 0:
            continue
        try:
            wt_status = _git(Path(wt["path"]), runner, "status", "--porcelain", "--untracked-files=all")
        except GitError as e:
            errors.append(f"worktree {wt['path']}: {e}")
            wt["error"] = f"status: rc={e.rc}"
            continue
        worktree_dirty[wt["path"]] = len(_lines(wt_status)) if wt_status else 0

    rec = {
        "path": str(path),
        "name": name,
        "has_origin": has_origin,
        "origin_host": origin_host,
        "origin_transport": origin_transport,
        "origin_helper": origin_reason == REMOTE_HELPER_REASON,
        "dirty": dirty,
        "ahead": ahead,
        "ahead_checked": ahead_checked,
        "stashes": stashes,
        "worktrees": worktrees,
        "worktree_dirty": worktree_dirty,
        "submodules": submodules,
        "tips": tips,
        "head_detached": head_detached,
        "head_ahead": head_ahead,
        "tags_ahead": tags_ahead,
        "tags_checked": tags_checked,
        "other_refs": other_refs,
        "other_refs_checked": other_refs_checked,
        "hidden": hidden,
        "hidden_checked": hidden_checked,
        "remote_checked": remote_checked,
        "origin_heads": origin_heads,
        "remote_error": remote_error,
        "errors": errors,
    }
    if fetch_state is not None:
        rec["fetch"] = fetch_state
        if fetch_error:
            rec["fetch_error"] = fetch_error
    return rec

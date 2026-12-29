"""Reads git: one call with a time limit, no prompts, no writes; secrets and paths are hidden in errors.
Standard library only: this file ships in the open release together with repo_scan.py."""
from __future__ import annotations

import os
import re
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import Callable

LOCAL_TIMEOUT = 60
REMOTE_TIMEOUT = 60


_PATHLIKE = re.compile(r"\S*[\\/]\S*")


def _sanitize(text: str, limit: int = 200) -> str:
    """For error messages: words with a path separator (file names, private data) -> <path>, length <= limit."""
    t = _PATHLIKE.sub("<path>", text or "")
    return " ".join(t.split())[:limit]


# Variables that lead git away from `-C <repo>` (to another repository, index or object store): removed from every call
_GIT_ENV_DROP = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE")
# Masks for secrets in git output (push/ls-remote): GitHub/GitLab tokens, key=value, Bearer, userinfo such as x@y
_SECRET_MASKS = (
    # A quoted value can hold the same quotes (an apostrophe in a password), so it runs to the LAST matching quote
    # of the line that a boundary follows; with no pair, to the end of the text. Hiding too much is cheaper than a password tail.
    # Without quotes the value ends at the first space that is not escaped.
    (re.compile(r"(?i)\b(token|password|passwd|secret)\s*[=:]\s*"
                r"""(?:(['"])(?:[^\n]*\2(?=\s|[,.;:)\]]|$)|[\s\S]*)"""
                # Old snapshot: the old mask (\S+) already replaced the first word and its opening quote with <masked>.
                # Where the password ended is unknown, so a later quote in the line hides the whole rest of it.
                r"""|<masked>(?:(?=[^\n]*['"])[^\n]*)?"""
                r"|(?:\\\s|\S)+)"), r"\1=<masked>"),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_\w+"), "<token>"),
    (re.compile(r"\bgithub_pat_\w+"), "<token>"),
    (re.compile(r"\bglpat-\S+"), "<token>"),
    (re.compile(r"(?i)\b(authorization)\s*[=:].*"), r"\1=<masked>"),  # scheme and credentials: to the end of the line
    (re.compile(r"(?i)\bBearer\s+\S+"), "Bearer <masked>"),
    (re.compile(r"\S+@\S+"), "<userinfo>"),
)


class GitFail(Exception):
    """git did not run: rc != 0, a timeout or no binary. `stderr` is only for push (sanitized)."""

    def __init__(self, what: str, rc: int, stderr: str = ""):
        self.what, self.rc, self.stderr = what, rc, stderr
        super().__init__(f"git {what}: rc={rc}" + (f": {stderr}" if stderr else ""))


def _mask_git_secrets(text: str) -> str:
    for rx, repl in _SECRET_MASKS:
        text = rx.sub(repl, text)
    return text


def _mask_git_output(text: str) -> str:
    """For detail: the first non-empty line of git output, secrets masked, paths -> <path>."""
    line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    return _sanitize(_mask_git_secrets(line))


def _git_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items() if k.upper() not in _GIT_ENV_DROP}
    # GIT_OPTIONAL_LOCKS=0: `git status` does not rewrite the index of the scanned repository
    env.update({"GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never", "GIT_LITERAL_PATHSPECS": "1"})
    if extra:
        env.update(extra)
    return env


def run(cmd: list[str], *, input: str | bytes | None = None, timeout: float | None = None, capture_output: bool = True,
        text: bool = False, encoding: str | None = None, errors: str | None = None, **options) -> subprocess.CompletedProcess:
    """subprocess.run with captured output and a time limit that holds. git starts helpers (git-remote-https, ssh).
    subprocess.run kills git alone; on Windows it then waits for as long as a helper keeps the output pipe open.
    Here the output goes to files, and the whole process tree is killed. TimeoutExpired does not carry the output."""
    text = text or bool(encoding or errors)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, tempfile.TemporaryFile() as given:
        if input is not None:
            given.write(input.encode(encoding or "utf-8") if isinstance(input, str) else input)
            given.seek(0)
        proc = subprocess.Popen(cmd, stdin=given, stdout=out, stderr=err, start_new_session=os.name != "nt", **options)
        try:
            proc.wait(timeout)
        except BaseException:  # the time limit, or Ctrl+C: a new session does not get it from the terminal
            _kill_tree(proc)
            raise
        results = []
        for stream in (out, err):
            stream.seek(0)
            data = stream.read()
            results.append(data.decode(encoding or "utf-8", errors or "strict").replace("\r\n", "\n").replace("\r", "\n")
                           if text else data)
    return subprocess.CompletedProcess(cmd, proc.returncode, *results)


def _kill_tree(proc: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.TimeoutExpired):
        pass  # already gone, or no taskkill: git itself is killed below
    proc.kill()
    proc.wait()


def run_git(path: str, runner: Callable, args: list[str], *, timeout: int = LOCAL_TIMEOUT, env: dict | None = None,
            ok_rc: tuple[int, ...] = (0,), show_stderr: bool = False, config: tuple[str, ...] = ()):
    """One git call with a time limit and no prompts. Failure is GitFail. Returns (rc, stdout without strip)."""
    cmd = ["git", "--no-optional-locks", "-c", "credential.interactive=never"]
    for item in config:
        cmd += ["-c", item]
    cmd += ["-C", str(path)] + list(args)
    try:
        res = runner(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8",
                     errors="replace", env=_git_env(env))
    except subprocess.TimeoutExpired:
        raise GitFail(args[0], -1, f"timeout {timeout}s")
    except OSError as e:
        raise GitFail(args[0], -1, type(e).__name__)
    if res.returncode not in ok_rc:
        raise GitFail(args[0], res.returncode, _mask_git_output(res.stderr) if show_stderr else "")
    return res.returncode, res.stdout or ""


def parse_remote(url: str) -> tuple[str, str] | None:
    """(host, path) of a remote URL without credentials, lowercase; a local path or file:// -> ("", normalized path)."""
    u = (url or "").strip()
    if not u:
        return None
    if u.lower().startswith("file://"):
        u = u[7:]
        if re.match(r"^/[A-Za-z]:", u):
            u = u[1:]
        return "", os.path.normcase(os.path.normpath(u))
    if re.match(r"^[A-Za-z]:[\\/]", u) or u.startswith(("/", "\\", ".")):
        return "", os.path.normcase(os.path.normpath(u))
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)(?::\d*)?(/.*)?$", u)
    if m:
        host, rest = m.group(1), m.group(2) or ""
    else:
        m = re.match(r"^(?:[^@/:]+@)?([^/:]+):(.*)$", u)  # scp form [user@]host:path
        if not m:
            return None
        host, rest = m.group(1), m.group(2)
    rest = rest.replace("\\", "/").strip("/")
    if rest.lower().endswith(".git"):
        rest = rest[:-4]
    parts = [p for p in rest.split("/") if p]
    if not parts:
        return None
    return host.lower(), "/".join(parts).lower()


def _read_env(extra: dict | None = None) -> dict:
    """Environment for reading: history as it lies on disk (no git replace), no object download into a partial clone."""
    return _git_env({**(extra or {}), "GIT_NO_REPLACE_OBJECTS": "1", "GIT_NO_LAZY_FETCH": "1"})


def _lines(out: str) -> list[str]:
    """Lines of the git protocol. splitlines() also cuts at U+2028, which is legal in a branch name."""
    return out.removesuffix("\n").split("\n") if out else []


class GitError(Exception):
    """git could not answer: non-zero rc, a timeout or no binary. That is never "clean"."""

    def __init__(self, cmd, rc, stderr):
        self.cmd = list(cmd)
        self.rc = rc
        self.stderr = _mask_git_output(stderr)
        super().__init__(f"{' '.join(str(c) for c in self.cmd)}: rc={rc}: {self.stderr}")


def _git_stdout(path: Path, runner: Callable, args: tuple, *, timeout: int = 60, **options) -> bytes | str:
    cmd = ["git", "-C", str(path)] + list(args)
    options["env"] = _read_env(options.get("env"))
    try:
        res = runner(cmd, capture_output=True, timeout=timeout, **options)
        if res.returncode != 0:
            stderr = res.stderr.decode("utf-8", errors="replace") if isinstance(res.stderr, bytes) else res.stderr
            raise GitError(args, res.returncode, stderr)
        return res.stdout
    except subprocess.TimeoutExpired as e:
        raise GitError(args, -1, f"timeout after {e.timeout}s") from e
    except OSError as e:
        raise GitError(args, -1, str(e)) from e
    except UnicodeDecodeError as e:
        raise GitError(args, -1, f"decode: {e}") from e


def _git_text(output: bytes | str, args: tuple) -> str:
    try:
        if isinstance(output, bytes):
            return output.decode("utf-8")
        output.encode("utf-8")  # A string from the runner can hold a surrogate too.
        return output
    except UnicodeError as e:
        raise GitError(args, -1, "git output is not valid text") from e


def _git(path: Path, runner: Callable, *args) -> str:
    # CR and LF in paths are data. Text mode of subprocess would turn CRLF into LF.
    path_output = "-z" in args or "--git-path" in args or "--absolute-git-dir" in args
    options = {} if path_output else {"text": True, "encoding": "utf-8", "errors": "replace"}
    out = _git_text(_git_stdout(path, runner, args, **options), args)
    if path_output:
        return out if "-z" in args else out.removesuffix("\n")
    return out.strip()


def _git_opt(path: Path, runner: Callable, *args) -> str:
    """Like _git, but rc 1 without stderr is the answer "no" (empty string), not an error (`rev-parse -q`, `symbolic-ref -q`)."""
    try:
        return _git(path, runner, *args)
    except GitError as e:
        if e.rc == 1 and not e.stderr.strip():
            return ""
        raise


def _git_in(path: Path, runner: Callable, data: str, *args) -> str:
    """_git with stdin (`rev-list --stdin`, `cat-file --batch-check`): a long list of ids does not hit the argv limit."""
    cmd = ["git", "-C", str(path)] + list(args)
    try:
        res = runner(cmd, input=data, capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace",
                     env=_read_env())
    except subprocess.TimeoutExpired as e:
        raise GitError(args, -1, f"timeout after {e.timeout}s") from e
    except OSError as e:
        raise GitError(args, -1, str(e)) from e
    if res.returncode != 0:
        raise GitError(args, res.returncode, res.stderr)
    return res.stdout.strip()

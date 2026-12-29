# lastcopy

**You are about to wipe a laptop. What exists only on its disk?**
lastcopy finds every Git repository in a folder, compares each one with its server, and gives
one answer: `SAFE TO WIPE`, `DO NOT WIPE` or `NOT CHECKED`. It lists what you would lose and says
how to save it.

```sh
pipx install lastcopy
lastcopy path/to/your/code
```

`git status` and the "ahead" counter do not show all of it. A stash, a commit in a forgotten
worktree, a commit that only a tag holds, an edit hidden by `assume-unchanged`, a `.env` file:
each of these is gone after the wipe, and a push of your branches does not save it.

## Try it on an example

```sh
lastcopy-example lastcopy-demo
lastcopy lastcopy-demo/disk --trust-local-origin
```

The first command builds 13 small repositories. Twelve of them hold one kind of loss each, and
one has everything on its server. A part of the answer:

<!-- demo: 1 -->
```text
lastcopy-demo/disk/branch
  LOST     branch idea: 1 commit(s) not on the server: `git push origin idea`
```

<!-- demo: 2 -->
```text
lastcopy-demo/disk/stash
  LOST     1 stash(es): push does not carry them; `git stash branch <name>` puts one on a new branch; commit it there, then push
```

<!-- demo: 3 -->
```text
lastcopy-demo/disk/worktree
  LOST     worktree lastcopy-demo/disk/worktree-agent: detached HEAD holds 1 commit(s) not on the server
```

<!-- demo: 4 -->
```text
DO NOT WIPE: 13 repositories, 12 with losses, 0 not fully checked
```

The program prints full paths. They are shortened here. The servers of the example are folders
on the same disk, so the scan needs `--trust-local-origin`. Do not use this option for your own
repositories, unless the path of the server is a network drive.

## What it finds

- uncommitted and untracked files, in the main folder, in linked worktrees and in submodules;
- stashes, and edits that an unfinished `rebase --autostash` put aside;
- edits that `git status` hides (`assume-unchanged`, `skip-worktree`);
- commits that are not on the server: on a branch, a tag, a detached HEAD or any other ref;
- a repository without a remote named `origin`, or with an `origin` on this same computer;
- ignored files that people write by hand: `.env`, keys, local databases, also inside ignored folders
  and submodules. It prints the names only;
- repositories inside other repositories, at any depth.

It asks the server which branches it has now. Your local copy of that list can be old: a branch
that someone deleted on the server still looks pushed on your disk.

## The answer

| Exit code | Answer | Meaning |
| --- | --- | --- |
| 0 | `SAFE TO WIPE` | It found no loss, and every check was finished. |
| 1 | `DO NOT WIPE` | At least one loss was found. |
| 2 | `NOT CHECKED` | It found no loss, but a check was not finished. For example, the server did not answer. |

`SAFE TO WIPE` covers Git repositories in the folders that you named, and nothing else. See the
next section before you wipe.

## What it does not see

- **Files outside Git repositories.** Documents, photos and settings need a backup.
- **Names that it does not know.** An ignored file with an unusual name is only a note. Read the
  notes with `--notes`.
- **Folders of installed packages.** It does not look for `.env` files and keys inside `node_modules`,
  `.venv` and similar folders. SPEC.md names them.
- **Other remotes.** It compares with `origin` only. A commit that is only on another remote is
  shown as a loss.
- **Git LFS content.** It tells you that LFS files exist, but it cannot see if the server has them.
- **Bare repositories.** It answers `NOT CHECKED`.
- The text of a local annotated tag, the settings in `.git/config`, and an edit that kept both the
  size and the time of the file.
- **If you can still sign in to the server.** The last lines name the servers that the answer relies on.

lastcopy is not a backup tool. It copies nothing and pushes nothing.

## Options

| Option | What it does |
| --- | --- |
| `--skip FOLDER` | Does not search this folder. The answer names it. |
| `--fetch` | Runs `git fetch` first. It deletes no branch and no tag. Use it if the answer says that this copy lacks a part of the history. |
| `--accept-ignored` | You saved the ignored files yourself. |
| `--accept-lfs` | You pushed the LFS content of every repository and submodule that the answer names. |
| `--trust-local-origin` | An `origin` given as a path is a network drive. |
| `--notes` | Shows things that do not change the answer: own hooks, dropped commits, other ignored files. |
| `--json` | Prints the result as JSON. |

## Is it safe to run?

It does not change your files, commits, branches or stashes. Only `--fetch` updates the
remote-tracking branches. It opens no network connection of its own: Git asks the servers of your
repositories. There is no telemetry.

Git runs programs that the settings of a repository name. Do not scan a repository folder that you
got from someone you do not trust. [SECURITY.md](https://github.com/master5d/lastcopy/blob/main/SECURITY.md) says more.

lastcopy does not wait for a password or for the passphrase of an SSH key. Sign in to your servers first,
for example with `ssh-add`. A server that refuses makes the answer `NOT CHECKED`.

You need Python 3.12 or newer, Git and, for the command above, [pipx](https://pipx.pypa.io). lastcopy installs no other packages.
[SPEC.md](https://github.com/master5d/lastcopy/blob/main/SPEC.md) lists each promise with the test that proves it.

## License

MIT

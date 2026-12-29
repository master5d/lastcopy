# Security

lastcopy reads your own repositories and tells you what a wipe would destroy. This page says what
it touches and where it can be wrong.

## What it does

- It starts `git` with a time limit and without prompts for a password.
- It does not change your files, index, commits, branches or stashes. With `--fetch` it runs
  `git fetch`, which updates the remote-tracking branches. It switches off the cleanup that the
  settings of a repository can ask for, so no branch, tag or old commit is deleted.
- If a repository uses a split index, Git renews the time of its `sharedindex` file, like any
  `git status` does. The content stays the same.
- Git asks the server of each repository for its branches and uses the sign-in that you already
  have. lastcopy opens no other connection and sends no data about you.
- It prints paths, branch names and names of ignored files. It does not print the content of files.
  Read the answer before you post it in public.

## What it does not protect from

**A repository can run programs.** Git runs commands that `.git/config` names, for example
`core.sshCommand`. A scan starts Git, so it starts them too. A normal `git clone` does not bring such
settings, but a repository folder that someone sent you can hold them. Scan a folder like that only
in a container or a virtual machine. `test_repository_settings_can_run_programs` in
`tests/test_known_limits.py` shows this behavior.

**The masks are patterns.** Known token formats and passwords in server addresses are hidden in error
messages. An unknown format can pass.

**`SAFE TO WIPE` is not a backup.** It says that the server listed the commits at that moment. It does
not read them back from the server, and it does not know if you keep your account. The README lists
what is never checked.

## Report a problem

If lastcopy says `SAFE TO WIPE` and a wipe would lose work in a Git repository, open an issue. Give the
commands that build such a repository. Remove private names and paths first.

If the problem lets someone run code or read secrets, report it in private: on GitHub open the
**Security** tab of the repository and select **Report a vulnerability**.

One person maintains this project, so there is no promised response time. Only the latest version gets
fixes.

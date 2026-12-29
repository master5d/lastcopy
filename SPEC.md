# Specification

lastcopy answers one question: can the Git repositories in these folders be wiped without a loss?

## Terms

- **Loss**: work in a repository that is not on its server, or that no push carries.
- **Server**: the remote named `origin`.
- **Note**: something worth a look that does not change the answer.

## Rules of the answer

1. One loss in one repository is enough for `DO NOT WIPE`, code 1.
2. If there is no loss but one check was not finished, the answer is `NOT CHECKED`, code 2.
3. Only finished checks without a loss give `SAFE TO WIPE`, code 0.
4. A failure of Git, of the server or of the disk is never read as "nothing found".

## Promises

Each promise has a test in `tests/test_lastcopy.py`. The tests build real repositories.

| Promise | Test |
| --- | --- |
| A repository with everything on its server is safe to wipe. | `test_everything_pushed_is_safe` |
| Each of the 12 kinds of loss in the example gives `DO NOT WIPE`. | `test_each_loss_stops_the_wipe` |
| The example shows each loss once, reports nothing for the clean repository, and is never built in a folder with content. | `test_example_folder_shows_every_loss_and_nothing_else` |
| If the server does not answer, the answer is `NOT CHECKED`. | `test_silent_server_is_not_checked_and_never_safe` |
| A missing folder, or a folder without repositories, is `NOT CHECKED`. | `test_nothing_found_and_missing_folder_are_not_safe` |
| A server on the same computer is not a copy. | `test_origin_on_the_same_computer_is_not_a_copy` |
| If the server has commits that this copy lacks, the answer is `NOT CHECKED` until `--fetch`. | `test_server_ahead_of_this_copy_is_unknown_until_fetch` |
| `--fetch` deletes no tag and no branch, whatever the settings of the repository say. | `test_fetch_never_deletes_a_tag_or_a_branch` |
| The advice for a stash asks for a commit before the push. | `test_stash_advice_asks_for_a_commit` |
| A bare repository is `NOT CHECKED`. | `test_bare_repository_is_not_checked` |
| Git LFS content is `NOT CHECKED` until you answer for it. | `test_lfs_content_is_unknown_until_the_person_answers_for_it` |
| An ignored `.env` file is found inside an ignored folder, and not inside installed packages. | `test_ignored_file_inside_an_ignored_folder_is_a_loss` |
| An ignored `.env` file and Git LFS content are found inside a submodule. | `test_submodule_files_that_no_push_carries_are_named` |
| The kinds of loss that the example shows also stop the wipe inside a submodule. | `test_each_loss_inside_a_submodule_stops_the_wipe` |
| They stop it in a linked worktree too, of the repository or of a submodule. | `test_each_loss_inside_a_linked_worktree_stops_the_wipe` |
| A linked worktree with its own checkout of a submodule is covered with that checkout. | `test_linked_worktree_with_its_own_submodule_checkout_is_covered` |
| Git LFS content is found whatever the name of the submodule is. A store in a folder of its own is `NOT CHECKED`. | `test_lfs_store_is_found_for_a_submodule_with_any_name_or_a_folder_of_its_own` |
| Where the file system ignores letter case, `.GIT` is a repository too. | `test_letter_case_of_the_git_folder_name_hides_nothing` |
| A repository folder that was found and that no scan covered makes the answer `NOT CHECKED`. | `test_checkout_that_no_scan_covers_is_not_checked` |
| Ignored files stop the wipe until you say that you saved them. | `test_saved_ignored_files_no_longer_stop_the_wipe` |
| A repository inside another one is found, also in an ignored folder. | `test_nested_and_deep_repositories_are_found` |
| A linked worktree is counted with its repository. | `test_linked_worktree_is_not_a_second_repository` |
| A worktree is scanned if its main folder is somewhere else. | `test_worktree_whose_main_checkout_is_elsewhere_is_still_scanned` |
| Own hooks, dropped commits, an unfinished merge and other ignored files are notes. | `test_notes_do_not_change_the_answer` |
| A commit that was fetched from a branch the server deleted is a note. | `test_commit_left_only_by_a_deleted_server_branch_is_a_note` |
| A skipped folder is named in the answer. A skipped folder that does not exist is `NOT CHECKED`. | `test_skipped_folder_is_named_in_the_answer` |
| A branch or tag that shares no history with the server gets the advice not to push it. | `test_history_cut_off_from_the_server_is_never_advised_to_push` |
| `--json` prints the result as JSON with the same exit code. | `test_command_line_json_and_exit_code` |
| A scan without `--fetch` leaves the files in `.git` as they were. | `test_scan_leaves_the_git_folder_as_it_was` |
| `GIT_DIR` in the environment does not lead the scan to another repository. | `test_git_dir_in_the_environment_does_not_redirect_the_scan` |
| `git replace` does not hide a commit. | `test_git_replace_does_not_hide_a_commit` |
| A time limit stops Git and the programs that Git started. | `test_time_limit_stops_git_and_the_programs_it_started` |
| A password in the address of the server is not printed. | `test_password_in_the_server_address_is_not_printed` |

## Ignored files that count as a loss

`.env`, `.env.*`, `*.env`, `*.local`, `*.local.*`, `*.key`, `*.pem`, `*.p12`, `*.pfx`, `*.kdbx`,
`*.sqlite`, `*.sqlite3`, `*.db`, `credentials*`, `secrets*`, `id_rsa*`, `id_ed25519*`.
Names that end in `.example`, `.sample` or `.template` do not count.

These folders hold installed packages and are not searched for such names:
`node_modules`, `.venv`, `venv`, `site-packages`, `__pycache__`, `.tox`, `.nox`.

## JSON

The top level has `verdict`, `exit_code`, `repos`, `problems` and `skipped`. Each item of `repos`
has `path`, `host`, `losses`, `unknown`, `notes` and `read`. `losses`, `unknown` and `notes` are lists
of sentences for a person. Their wording can change in any version, so a script should read
`exit_code` and count the items. `read` lists the folders that the answer covers: the repository, its
linked worktrees and its submodules.

## Out of scope

Backup, automatic push, files outside Git, a status panel for daily work, telemetry.

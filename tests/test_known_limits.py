"""What SECURITY.md admits. A test that fails here means the limit is gone and the page is out of date."""
from lastcopy_names import cli, example


def test_repository_settings_can_run_programs(tmp_path):
    repo = example.pushed_repo(tmp_path / "disk" / "work", tmp_path / "server.git")
    mark = tmp_path / "ran"
    example.git(repo, "remote", "set-url", "origin", "ssh://example.invalid/work.git")
    example.git(repo, "config", "core.sshCommand", f'echo x > "{mark.as_posix()}" #')
    assert cli.check([repo])["exit_code"] == cli.UNKNOWN
    assert mark.exists()

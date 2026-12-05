import pytest

from app.modules.terminal.terminal import shell_command, tmux_command


def test_commands():
    assert shell_command().endswith("bash -l")
    c = tmux_command("r-7f0c498a", "/srv/demo", "HOME=/home/u /x/agy --conversation abc")
    assert "tmux -u new-session -A -s r-7f0c498a -c /srv/demo 'HOME=/home/u /x/agy --conversation abc'" in c
    assert c.startswith("export LANG=C.UTF-8")
    with pytest.raises(ValueError):
        tmux_command("x; rm -rf /", "/srv", "ls")

"""I punti che cambiano su Windows, provati da qui fingendo il sistema."""

import pytest

from app.sandbox import runner
from app.tools import process


def test_cmd_file_rejects_what_cmd_would_interpret(monkeypatch):
    monkeypatch.setattr(process.shutil, "which", lambda *a, **k: r"C:\node\npm.CMD")
    assert process.resolve_windows(["npm", "test"], None) == [r"C:\node\npm.CMD", "test"]
    with pytest.raises(ValueError, match="non ammessi"):
        process.resolve_windows(["npm", "test", "a&calc"], None)


def test_exe_keeps_any_argument(monkeypatch):
    monkeypatch.setattr(process.shutil, "which", lambda *a, **k: r"C:\py\python.exe")
    assert process.resolve_windows(["python", "-c", "a&b"], None)[1:] == ["-c", "a&b"]


def test_windows_kills_the_whole_tree(monkeypatch):
    calls = []
    monkeypatch.setattr(process, "WINDOWS", True)
    monkeypatch.setattr(process.subprocess, "run", lambda argv, **_: calls.append(argv))
    process.kill_tree(42)
    assert calls == [["taskkill", "/T", "/F", "/PID", "42"]]


def test_no_docker_user_flag_on_windows(monkeypatch):
    assert runner.user_args()[0] == "--user"
    monkeypatch.setattr(runner.os, "name", "nt")
    args = runner.user_args()
    monkeypatch.undo()  # pytest usa os.name per i percorsi
    assert args == []

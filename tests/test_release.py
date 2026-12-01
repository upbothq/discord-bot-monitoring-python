from pathlib import Path

from upbot_discord.release import detect_release, git_commit, source_hash

SHA = "0123456789abcdef0123456789abcdef01234567"


def test_env_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("UPBOT_RELEASE", "v2")

    assert detect_release(str(tmp_path)) == {"id": "v2", "source": "env"}


def test_git_commit_from_loose_and_packed_refs(tmp_path: Path):
    git = tmp_path / ".git"
    (git / "refs" / "heads").mkdir(parents=True)
    (git / "HEAD").write_text("ref: refs/heads/main\n")
    (git / "refs" / "heads" / "main").write_text(SHA + "\n")
    nested = tmp_path / "bot" / "cogs"
    nested.mkdir(parents=True)

    assert git_commit(nested) == SHA

    (git / "refs" / "heads" / "main").unlink()
    (git / "packed-refs").write_text(f"# pack-refs\n{SHA} refs/heads/main\n")

    assert git_commit(tmp_path) == SHA


def test_source_hash_ignores_virtualenvs_and_caches(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("UPBOT_RELEASE", raising=False)
    (tmp_path / "bot.py").write_text("print('hi')\n")
    before = source_hash(tmp_path)

    venv = tmp_path / "myenv"
    venv.mkdir()
    (venv / "pyvenv.cfg").write_text("home = /usr\n")
    (venv / "lib.py").write_text("x = 1\n")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "bot.py").write_text("cached\n")

    assert source_hash(tmp_path) == before
    assert detect_release(str(tmp_path)) == {"id": before, "source": "files"}

    (tmp_path / "bot.py").write_text("print('changed')\n")

    assert source_hash(tmp_path) != before


def test_the_bot_directory_is_the_one_of_its_script(monkeypatch, tmp_path: Path):
    import sys
    from types import SimpleNamespace

    from upbot_discord.release import bot_directory

    (tmp_path / "bot.py").write_text("print('hi')\n")
    monkeypatch.setitem(sys.modules, "__main__", SimpleNamespace(__file__=str(tmp_path / "bot.py")))
    monkeypatch.chdir("/")

    assert bot_directory() == tmp_path.resolve()

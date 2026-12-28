"""Tests for scripts/download_chinook.py with the download faked -- no network needed."""

import importlib.util
import shutil

from conftest import DB_PATH, ROOT

spec = importlib.util.spec_from_file_location("download_chinook", ROOT / "scripts" / "download_chinook.py")
download = importlib.util.module_from_spec(spec)
spec.loader.exec_module(download)


def fake_download(monkeypatch, tmp_path, save):
    """Point the script at tmp_path and replace the download with save(url, target)."""
    dest = tmp_path / "data" / "chinook.db"
    monkeypatch.setattr(download, "DEST", dest)
    monkeypatch.setattr(download.urllib.request, "urlretrieve", save)
    monkeypatch.setattr(download.sys, "argv", ["download_chinook.py"])
    return dest


def test_a_download_that_is_not_a_database_is_rejected(tmp_path, monkeypatch, capsys):
    def save_html(url, target):
        target.write_text("<html>404 Not Found</html>" * 100)

    dest = fake_download(monkeypatch, tmp_path, save_html)
    assert download.main() == 1
    assert "does not look like Chinook" in capsys.readouterr().err
    # neither the bad file nor a half-finished one is left behind
    assert list(dest.parent.iterdir()) == []


def test_a_good_download_is_saved(db, tmp_path, monkeypatch, capsys):
    def save_copy(url, target):
        shutil.copy(DB_PATH, target)

    dest = fake_download(monkeypatch, tmp_path, save_copy)
    assert download.main() == 0
    assert dest.exists() and download.count_tables(dest) == 11
    assert "11 tables" in capsys.readouterr().out


def test_an_existing_database_is_not_downloaded_again(tmp_path, monkeypatch, capsys):
    def must_not_run(url, target):
        raise AssertionError("tried to download")

    dest = fake_download(monkeypatch, tmp_path, must_not_run)
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"already here")
    assert download.main() == 0
    assert "Already present" in capsys.readouterr().out

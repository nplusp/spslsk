"""Tests for the host-side folder-opening helper.

The helper shells out to `open`/`xdg-open` on behalf of any local caller, so
its path resolution is the security-relevant part and gets the most coverage.
"""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from host_helper import (
    choose_folder_command,
    detect_open_command,
    open_absolute_command,
    parse_choose_result,
    resolve_absolute,
    resolve_target,
)


@pytest.fixture
def downloads(tmp_path):
    root = tmp_path / "downloads"
    (root / "My Playlist").mkdir(parents=True)
    (root / "Nested" / "Deeper").mkdir(parents=True)
    return root


class TestResolveTarget:
    def test_empty_subfolder_resolves_to_the_root(self, downloads):
        assert resolve_target(str(downloads), "") == os.path.realpath(downloads)

    def test_existing_subfolder_resolves_inside_the_root(self, downloads):
        result = resolve_target(str(downloads), "My Playlist")

        assert result == os.path.realpath(downloads / "My Playlist")

    def test_nested_subfolder_is_allowed(self, downloads):
        result = resolve_target(str(downloads), "Nested/Deeper")

        assert result == os.path.realpath(downloads / "Nested" / "Deeper")

    @pytest.mark.parametrize("attack", [
        "../..",
        "../../etc",
        "My Playlist/../../..",
        "/etc",
    ])
    def test_traversal_falls_back_to_the_root(self, downloads, attack):
        # Falling back (rather than erroring) is deliberate: the user still
        # gets a window showing their downloads instead of a dead click.
        assert resolve_target(str(downloads), attack) == os.path.realpath(downloads)

    def test_symlink_out_of_the_tree_falls_back_to_the_root(self, downloads, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (downloads / "escape").symlink_to(outside)

        assert resolve_target(str(downloads), "escape") == os.path.realpath(downloads)

    def test_missing_subfolder_falls_back_to_the_root(self, downloads):
        # Stale history entries point at folders that were renamed or deleted.
        assert resolve_target(str(downloads), "Gone") == os.path.realpath(downloads)


class TestDetectOpenCommand:
    def test_returns_open_on_macos(self, monkeypatch):
        monkeypatch.setattr("platform.system", lambda: "Darwin")

        assert detect_open_command() == "open"

    def test_returns_explorer_on_windows(self, monkeypatch):
        monkeypatch.setattr("platform.system", lambda: "Windows")

        assert detect_open_command() == "explorer"

    def test_returns_xdg_open_on_linux_when_present(self, monkeypatch):
        monkeypatch.setattr("platform.system", lambda: "Linux")
        monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/xdg-open")

        assert detect_open_command() == "xdg-open"

    def test_returns_empty_when_linux_lacks_xdg_open(self, monkeypatch):
        # Headless boxes have no opener; the UI must degrade to copy-path
        # rather than the helper shelling out to a nonexistent binary.
        monkeypatch.setattr("platform.system", lambda: "Linux")
        monkeypatch.setattr("shutil.which", lambda name: None)

        assert detect_open_command() == ""


@pytest.fixture
def home(tmp_path):
    root = tmp_path / "home"
    (root / "Music" / "Techno").mkdir(parents=True)
    return root


class TestResolveAbsolute:
    def test_existing_folder_inside_an_allowed_root(self, home):
        target = home / "Music" / "Techno"
        assert resolve_absolute(str(target), [str(home)]) == os.path.realpath(target)

    def test_missing_folder_falls_back_to_nearest_existing_parent(self, home):
        # The list folder is only created when the first track lands; a
        # session stopped before that should still open somewhere useful.
        target = home / "Music" / "Techno" / "Not yet"
        assert resolve_absolute(str(target), [str(home)]) == os.path.realpath(
            home / "Music" / "Techno"
        )

    def test_any_of_several_roots_is_accepted(self, home, tmp_path):
        other = tmp_path / "downloads"
        other.mkdir()
        assert resolve_absolute(str(other), [str(home), str(other)]) == os.path.realpath(other)

    @pytest.mark.parametrize("attack", ["/etc", "/", "relative/path"])
    def test_outside_every_root_is_refused(self, home, attack):
        assert resolve_absolute(attack, [str(home)]) is None

    def test_dotdot_out_of_the_root_is_refused(self, home):
        assert resolve_absolute(str(home / "Music" / ".." / ".."), [str(home)]) is None

    def test_symlink_out_of_the_root_is_refused(self, home, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (home / "escape").symlink_to(outside)
        assert resolve_absolute(str(home / "escape"), [str(home)]) is None

    def test_sibling_with_shared_prefix_is_refused(self, home, tmp_path):
        sibling = tmp_path / "home2"
        sibling.mkdir()
        assert resolve_absolute(str(sibling), [str(home)]) is None

    def test_empty_roots_refuse_everything(self, home):
        assert resolve_absolute(str(home), []) is None


class TestOpenAbsoluteCommand:
    def test_macos_reveals_instead_of_opening(self):
        # The home folder holds .app bundles, which are directories that
        # `open` would launch. Any web page can POST to this helper, so
        # absolute paths are only ever revealed in Finder.
        assert open_absolute_command("open", "/Users/me/Evil.app") == [
            "open", "-R", "/Users/me/Evil.app",
        ]

    def test_other_platforms_open_the_folder(self):
        assert open_absolute_command("xdg-open", "/home/me/Music") == [
            "xdg-open", "/home/me/Music",
        ]


class TestChooseFolder:
    def test_start_folder_is_passed_as_an_argument_not_spliced_into_script(self):
        nasty = '/Users/me/a"; do shell script "rm -rf ~'
        cmd = choose_folder_command(nasty)

        assert cmd[0] == "osascript"
        assert cmd[-1] == nasty
        assert all(nasty not in part for part in cmd[:-1])

    def test_picked_folder_loses_its_trailing_slash(self):
        assert parse_choose_result(0, "/Users/me/Music/Techno/\n", "") == {
            "ok": True, "path": "/Users/me/Music/Techno",
        }

    def test_picking_the_filesystem_root_keeps_the_slash(self):
        assert parse_choose_result(0, "/\n", "")["path"] == "/"

    def test_cancel_is_not_an_error(self):
        result = parse_choose_result(
            1, "", "execution error: User canceled. (-128)\n"
        )
        assert result == {"ok": False, "cancelled": True}

    def test_other_failures_carry_the_message(self):
        result = parse_choose_result(1, "", "execution error: boom (-1700)\n")
        assert result["ok"] is False
        assert "cancelled" not in result
        assert "boom" in result["error"]

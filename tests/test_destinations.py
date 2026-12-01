"""Tests for mapping user-chosen host folders onto container paths.

The backend runs in Docker and can only write where a host folder is
mounted. ``to_container`` is the single gate between a path typed or picked
in the browser and a real filesystem write, so escapes get the most cases.
"""
import os
from pathlib import Path

import pytest

from app.destinations import (
    DestinationError,
    Root,
    configured_roots,
    to_container,
    to_host,
)


@pytest.fixture
def mounts(tmp_path):
    """Two mounts shaped like start.sh's: ~ and ~/lib/spslsk/downloads."""
    library = tmp_path / "library"
    downloads = tmp_path / "downloads"
    (library / "Music" / "Techno").mkdir(parents=True)
    downloads.mkdir()
    roots = [
        Root(host="/Users/me/lib/spslsk/downloads", container=downloads),
        Root(host="/Users/me", container=library),
    ]
    return roots, library, downloads


class TestToContainer:
    def test_folder_under_library_maps_into_library_mount(self, mounts):
        roots, library, _ = mounts
        assert to_container("/Users/me/Music/Techno", roots) == library / "Music" / "Techno"

    def test_folder_that_does_not_exist_yet_is_allowed(self, mounts):
        roots, library, _ = mounts
        assert to_container("/Users/me/Music/New", roots) == library / "Music" / "New"

    def test_root_itself_is_allowed(self, mounts):
        roots, library, _ = mounts
        assert to_container("/Users/me", roots) == library

    def test_more_specific_mount_wins(self, mounts):
        # downloads lives inside ~, but must map to its own mount, not to
        # library/lib/spslsk/downloads — slskd only sees the downloads mount.
        roots, _, downloads = mounts
        assert to_container("/Users/me/lib/spslsk/downloads/x", roots) == downloads / "x"

    def test_trailing_slash_is_ignored(self, mounts):
        roots, library, _ = mounts
        assert to_container("/Users/me/Music/", roots) == library / "Music"

    def test_surrounding_whitespace_is_ignored(self, mounts):
        roots, library, _ = mounts
        assert to_container("  /Users/me/Music\n", roots) == library / "Music"

    def test_sibling_with_shared_prefix_is_not_inside(self, mounts):
        roots, _, _ = mounts
        with pytest.raises(DestinationError, match="outside"):
            to_container("/Users/me2/Music", roots)

    def test_path_outside_every_mount_is_rejected(self, mounts):
        roots, _, _ = mounts
        with pytest.raises(DestinationError, match="outside"):
            to_container("/Volumes/USB/Music", roots)

    @pytest.mark.parametrize("attack", [
        "/Users/me/../other",
        "/Users/me/Music/../../../etc",
    ])
    def test_dotdot_cannot_escape(self, mounts, attack):
        roots, _, _ = mounts
        with pytest.raises(DestinationError):
            to_container(attack, roots)

    def test_symlink_escaping_the_mount_is_rejected(self, mounts, tmp_path):
        roots, library, _ = mounts
        outside = tmp_path / "outside"
        outside.mkdir()
        os.symlink(outside, library / "link")
        with pytest.raises(DestinationError, match="outside"):
            to_container("/Users/me/link", roots)

    @pytest.mark.parametrize("relative", ["Music", "~/Music", "./Music"])
    def test_relative_paths_are_rejected(self, mounts, relative):
        roots, _, _ = mounts
        with pytest.raises(DestinationError, match="absolute"):
            to_container(relative, roots)

    def test_empty_path_is_rejected(self, mounts):
        roots, _, _ = mounts
        with pytest.raises(DestinationError):
            to_container("   ", roots)

    def test_error_names_the_allowed_roots(self, mounts):
        roots, _, _ = mounts
        with pytest.raises(DestinationError) as exc:
            to_container("/opt/music", roots)
        assert "/Users/me" in str(exc.value)


class TestToHost:
    def test_round_trips_a_library_path(self, mounts):
        roots, library, _ = mounts
        assert to_host(library / "Music" / "My List", roots) == "/Users/me/Music/My List"

    def test_round_trips_a_downloads_path(self, mounts):
        roots, _, downloads = mounts
        assert to_host(downloads / "List", roots) == "/Users/me/lib/spslsk/downloads/List"

    def test_mount_root_maps_to_host_root(self, mounts):
        roots, library, _ = mounts
        assert to_host(library, roots) == "/Users/me"

    def test_unknown_container_path_returns_none(self, mounts):
        roots, _, _ = mounts
        assert to_host(Path("/somewhere/else"), roots) is None


class TestConfiguredRoots:
    def test_both_mounts_when_host_paths_are_known(self, monkeypatch, tmp_path):
        monkeypatch.setattr("app.destinations.HOST_DOWNLOADS_DIR", "/Users/me/dl/")
        monkeypatch.setattr("app.destinations.HOST_LIBRARY_DIR", "/Users/me")
        monkeypatch.setattr("app.destinations.LIBRARY_DIR", tmp_path / "lib")
        monkeypatch.setattr("app.downloader.DOWNLOADS_DIR", tmp_path / "dl")

        roots = configured_roots()

        assert [r.host for r in roots] == ["/Users/me/dl", "/Users/me"]
        assert roots[0].container == tmp_path / "dl"

    def test_unknown_host_paths_contribute_no_roots(self, monkeypatch):
        # Without the host side of a mount we cannot translate a path the
        # user picked, so that mount must not accept anything.
        monkeypatch.setattr("app.destinations.HOST_DOWNLOADS_DIR", "")
        monkeypatch.setattr("app.destinations.HOST_LIBRARY_DIR", "")

        assert configured_roots() == []

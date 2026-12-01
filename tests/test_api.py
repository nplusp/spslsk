"""Tests for the FastAPI endpoints affected by the unified-input feature.

Uses FastAPI's TestClient so tests exercise the real request/response
pipeline including pydantic validation. The parser and process_playlist
are patched at the module where ``app.main`` imported them, not at their
definition sites, to respect Python's import semantics.
"""
from unittest.mock import patch, AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.main import app


client = TestClient(app)


# ---------------------------------------------------------------------------
# POST /api/parse-input
# ---------------------------------------------------------------------------


class TestParseInputEndpoint:
    @patch("app.main.parse_input")
    def test_valid_text_returns_parsed_input(self, mock_parse):
        mock_parse.return_value = {
            "tracks": [
                {
                    "id": "manual:abc",
                    "artist": "Radiohead",
                    "title": "Creep",
                    "album": "",
                    "duration_ms": 0,
                    "source": "text",
                    "state": "ready",
                    "error": None,
                    "raw_line": "Radiohead - Creep",
                }
            ],
            "suggested_name": "Mixed list 2026-04-06 17:30",
            "suggested_image": None,
            "raw_text": "Radiohead - Creep",
        }

        resp = client.post("/api/parse-input", json={"text": "Radiohead - Creep"})

        assert resp.status_code == 200
        data = resp.json()
        assert "tracks" in data
        assert "suggested_name" in data
        assert "suggested_image" in data
        assert "raw_text" in data
        assert len(data["tracks"]) == 1
        assert data["tracks"][0]["artist"] == "Radiohead"
        mock_parse.assert_called_once_with("Radiohead - Creep", name_hint="")

    @patch("app.main.parse_input")
    def test_empty_text_is_not_an_error(self, mock_parse):
        mock_parse.return_value = {
            "tracks": [],
            "suggested_name": "Mixed list 2026-04-06 17:30",
            "suggested_image": None,
            "raw_text": "",
        }
        resp = client.post("/api/parse-input", json={"text": ""})
        assert resp.status_code == 200
        assert resp.json()["tracks"] == []

    @patch("app.main.parse_input")
    def test_name_hint_forwarded_to_parser(self, mock_parse):
        mock_parse.return_value = {
            "tracks": [],
            "suggested_name": "my file",
            "suggested_image": None,
            "raw_text": "",
        }
        resp = client.post(
            "/api/parse-input", json={"text": "A - B", "name_hint": "my file"}
        )
        assert resp.status_code == 200
        mock_parse.assert_called_once_with("A - B", name_hint="my file")

    def test_missing_text_field_is_rejected(self):
        resp = client.post("/api/parse-input", json={})
        assert resp.status_code == 422

    @patch("app.main.parse_input")
    def test_unexpected_parser_exception_returns_500(self, mock_parse):
        mock_parse.side_effect = RuntimeError("internal explosion")
        resp = client.post("/api/parse-input", json={"text": "whatever"})
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# POST /api/download (new contract)
# ---------------------------------------------------------------------------


class TestDownloadEndpoint:
    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_starts_download_with_ready_tracks(self, mock_process, mock_create_task):
        # Mock process_playlist as a regular callable since we also mock
        # create_task — no real coroutine runs.
        tracks = [
            {
                "id": "manual:abc",
                "artist": "Radiohead",
                "title": "Creep",
                "album": "",
                "duration_ms": 0,
                "source": "text",
                "state": "ready",
                "error": None,
                "raw_line": "Radiohead - Creep",
            }
        ]
        resp = client.post(
            "/api/download",
            json={
                "tracks": tracks,
                "name": "My Mix",
                "raw_text": "Radiohead - Creep",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        # create_task was called, meaning the endpoint scheduled the work
        assert mock_create_task.called

    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_filters_out_non_ready_rows(self, mock_process, mock_create_task):
        tracks = [
            {
                "id": "manual:ok",
                "artist": "A",
                "title": "T1",
                "album": "",
                "duration_ms": 0,
                "source": "text",
                "state": "ready",
                "error": None,
                "raw_line": "A - T1",
            },
            {
                "id": "",
                "artist": "",
                "title": "",
                "album": "",
                "duration_ms": 0,
                "source": "text",
                "state": "needs_review",
                "error": "No separator",
                "raw_line": "bad",
            },
            {
                "id": "manual:done",
                "artist": "B",
                "title": "T2",
                "album": "",
                "duration_ms": 0,
                "source": "text",
                "state": "already_downloaded",
                "error": None,
                "raw_line": "B - T2",
            },
        ]
        resp = client.post(
            "/api/download",
            json={"tracks": tracks, "name": "Mix", "raw_text": "raw"},
        )
        assert resp.status_code == 200
        # Only the single 'ready' track is forwarded for download.
        data = resp.json()
        assert data["total"] == 1

    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_empty_ready_list_returns_zero_total(self, mock_process, mock_create_task):
        resp = client.post(
            "/api/download",
            json={"tracks": [], "name": "Empty", "raw_text": ""},
        )
        assert resp.status_code == 200
        assert resp.json()["total"] == 0

    def test_missing_name_is_rejected(self):
        resp = client.post(
            "/api/download",
            json={"tracks": [], "raw_text": ""},
        )
        assert resp.status_code == 422


# ---------------------------------------------------------------------------
# POST /api/playlist removal
# ---------------------------------------------------------------------------


class TestRemovedPlaylistEndpoint:
    def test_old_playlist_endpoint_is_gone(self):
        resp = client.post(
            "/api/playlist",
            json={"url": "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"},
        )
        # 404 (route removed) or 405 (method not allowed because path is gone).
        assert resp.status_code in (404, 405)


# ---------------------------------------------------------------------------
# POST /api/download — destination
# ---------------------------------------------------------------------------


@pytest.fixture
def library_mount(tmp_path, monkeypatch):
    library = tmp_path / "library"
    library.mkdir()
    monkeypatch.setattr("app.destinations.HOST_LIBRARY_DIR", "/Users/me")
    monkeypatch.setattr("app.destinations.LIBRARY_DIR", library)
    monkeypatch.setattr("app.destinations.HOST_DOWNLOADS_DIR", "")
    return library


_READY = [{"id": "manual:a", "artist": "A", "title": "T", "state": "ready"}]


class TestDownloadDestination:
    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_custom_destination_is_created_and_forwarded(
        self, mock_process, mock_create_task, library_mount
    ):
        resp = client.post("/api/download", json={
            "tracks": _READY, "name": "Mix", "destination": "/Users/me/Music/New",
        })

        assert resp.status_code == 200
        assert (library_mount / "Music" / "New").is_dir()
        mock_process.assert_called_once_with(
            _READY, "Mix", destination=library_mount / "Music" / "New"
        )

    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_no_destination_means_downloads(
        self, mock_process, mock_create_task, library_mount
    ):
        resp = client.post("/api/download", json={"tracks": _READY, "name": "Mix"})

        assert resp.status_code == 200
        mock_process.assert_called_once_with(_READY, "Mix", destination=None)

    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_destination_outside_mounts_is_400_and_nothing_starts(
        self, mock_process, mock_create_task, library_mount
    ):
        resp = client.post("/api/download", json={
            "tracks": _READY, "name": "Mix", "destination": "/etc",
        })

        assert resp.status_code == 400
        assert "outside" in resp.json()["detail"]
        assert not mock_create_task.called

    @patch("app.main.asyncio.create_task")
    @patch("app.main.process_playlist")
    def test_unwritable_destination_is_400(
        self, mock_process, mock_create_task, library_mount
    ):
        (library_mount / "file").write_text("not a folder")

        resp = client.post("/api/download", json={
            "tracks": _READY, "name": "Mix", "destination": "/Users/me/file/sub",
        })

        assert resp.status_code == 400
        assert "Cannot create" in resp.json()["detail"]
        assert not mock_create_task.called


class TestPathsLibrary:
    def test_reports_library_root(self, library_mount):
        data = client.get("/api/paths").json()
        assert data["host_library"] == "/Users/me"

    def test_library_empty_when_not_mounted(self, monkeypatch):
        monkeypatch.setattr("app.destinations.HOST_LIBRARY_DIR", "")
        assert client.get("/api/paths").json()["host_library"] == ""

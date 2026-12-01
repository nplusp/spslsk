"""Translate user-chosen host folders into paths the backend can write to.

The backend runs in Docker, so a folder the user picks in Finder (say
``/Users/me/Music/Techno``) only exists for it if some host folder above it
is mounted into the container. start.sh mounts two:

  downloads   HOST_DOWNLOADS_DIR -> DOWNLOADS_DIR (/app/downloads)
  library     HOST_LIBRARY_DIR   -> LIBRARY_DIR   (/library, defaults to ~)

``to_container`` is the only way a browser-supplied path turns into a write
location, and it refuses anything that does not land inside one of them —
after resolving ``..`` and symlinks, so neither can climb out of a mount.
"""
from __future__ import annotations

import posixpath
from dataclasses import dataclass
from pathlib import Path

from app.config import HOST_DOWNLOADS_DIR, HOST_LIBRARY_DIR, LIBRARY_DIR


class DestinationError(ValueError):
    """The requested folder cannot be written from inside the container."""


@dataclass(frozen=True)
class Root:
    host: str
    container: Path


def configured_roots() -> list[Root]:
    """Mounts usable as destinations, most specific first.

    Downloads comes first because it normally sits inside the library (~):
    a path under it must map to the downloads mount, which slskd shares.
    A mount whose host path is unknown contributes nothing, since there is
    no way to tell which host paths it covers.
    """
    # Late import: tests monkeypatch app.downloader.DOWNLOADS_DIR.
    from app import downloader

    roots = []
    if HOST_DOWNLOADS_DIR:
        roots.append(Root(HOST_DOWNLOADS_DIR.rstrip("/") or "/", downloader.DOWNLOADS_DIR))
    if HOST_LIBRARY_DIR:
        roots.append(Root(HOST_LIBRARY_DIR.rstrip("/") or "/", LIBRARY_DIR))
    return roots


def _relative_to(host_path: str, host_root: str) -> str | None:
    if host_path == host_root:
        return ""
    prefix = host_root if host_root.endswith("/") else host_root + "/"
    if host_path.startswith(prefix):
        return host_path[len(prefix):]
    return None


def _allowed(roots: list[Root]) -> str:
    return ", ".join(r.host for r in roots) or "none (see README: HOST_LIBRARY_DIR)"


def to_container(host_path: str, roots: list[Root]) -> Path:
    """Map an absolute host folder to the container path that writes to it.

    Raises DestinationError for relative paths and for anything outside every
    mount. The returned path may not exist yet; creating it is the caller's
    job, because only the caller knows whether it is about to write.
    """
    raw = host_path.strip()
    if not raw.startswith("/"):
        raise DestinationError(
            f"Destination must be an absolute folder path, got {raw!r}"
        )
    normalized = posixpath.normpath(raw)

    for root in roots:
        rel = _relative_to(normalized, root.host)
        if rel is None:
            continue
        candidate = root.container / rel if rel else root.container
        resolved_root = root.container.resolve()
        resolved = candidate.resolve()
        if resolved != resolved_root and resolved_root not in resolved.parents:
            raise DestinationError(
                f"{normalized} points outside {root.host} (symlink?). "
                f"Allowed: {_allowed(roots)}"
            )
        return candidate

    raise DestinationError(
        f"{normalized} is outside the folders spslsk can write to. "
        f"Allowed: {_allowed(roots)}"
    )


def to_host(container_path: Path, roots: list[Root]) -> str | None:
    """Inverse of to_container, for showing a container path to the user."""
    for root in roots:
        try:
            rel = container_path.relative_to(root.container)
        except ValueError:
            continue
        rel_str = rel.as_posix()
        if rel_str == ".":
            return root.host
        return posixpath.join(root.host, rel_str)
    return None

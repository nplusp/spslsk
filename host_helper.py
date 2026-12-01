#!/usr/bin/env python3
"""Host-side helper that opens folders in the native file manager.

The backend runs inside Docker and physically cannot spawn Finder or
Nautilus, so this tiny stdlib-only server runs on the host and the browser
talks to it directly on 127.0.0.1:8001.

Endpoints:
  GET  /health        -> {"ok": true, "downloads": "...", "open_cmd": "open",
                          "can_open": bool, "can_choose": bool}
  POST /open-folder   -> {"subfolder": "..."} opens downloads/<subfolder>
                         {"path": "/abs"} reveals a folder under downloads
                         or the library root
  POST /choose-folder -> {"start": "/abs"} shows the native folder picker
                         (macOS only) and returns {"ok": true, "path": ...}

``/health`` exists so the UI can tell "helper isn't running" apart from
"helper failed", and degrade to copy-path instead of failing silently.

Bound to 127.0.0.1 only: this process runs shell commands on behalf of any
caller, so it must never be reachable off-box.

Started by start.sh; also runnable standalone:

    python3 host_helper.py [--downloads ./downloads] [--library ~] [--port 8001]
"""
from __future__ import annotations

import argparse
import http.server
import json
import os
import platform
import subprocess
import sys


def detect_open_command() -> str:
    """Return the platform's "open this path in the file manager" command.

    Empty string means no known opener — the caller degrades to copy-path
    rather than shelling out to something that does not exist.
    """
    system = platform.system()
    if system == "Darwin":
        return "open"
    if system == "Windows":
        return "explorer"
    # Linux/BSD: xdg-open is the freedesktop standard, but it is not
    # guaranteed to be installed (headless boxes, minimal containers).
    from shutil import which
    return "xdg-open" if which("xdg-open") else ""


def resolve_target(downloads_root: str, subfolder: str) -> str:
    """Resolve downloads_root/subfolder, refusing anything outside the root.

    Both paths are realpath'd before comparison so ``..`` segments and
    symlinks cannot escape. Returns the downloads root itself when the
    subfolder is empty, missing, or out of bounds — opening the parent
    folder is a sane, non-destructive fallback that still shows the user
    their files.
    """
    root = os.path.realpath(downloads_root)
    if not subfolder:
        return root

    candidate = os.path.realpath(os.path.join(root, subfolder))
    # commonpath raises ValueError across drives on Windows; treat that as
    # "not contained" rather than crashing the request handler.
    try:
        contained = os.path.commonpath([root, candidate]) == root
    except ValueError:
        contained = False

    if not contained or not os.path.isdir(candidate):
        return root
    return candidate


def _inside(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def resolve_absolute(path: str, roots: list[str]) -> str | None:
    """Resolve an absolute folder for /open-folder, or None if not allowed.

    Unlike resolve_target there is no root to fall back to, so a path
    outside every root is refused outright. A folder that does not exist
    yet resolves to its nearest existing parent inside the same root.
    """
    if not os.path.isabs(path):
        return None
    candidate = os.path.realpath(path)
    for root in (os.path.realpath(r) for r in roots):
        if not _inside(candidate, root):
            continue
        while not os.path.isdir(candidate) and candidate != root:
            candidate = os.path.dirname(candidate)
        return candidate if os.path.isdir(candidate) else None
    return None


def open_absolute_command(open_cmd: str, target: str) -> list[str]:
    """Command that shows ``target`` in the file manager.

    On macOS this is ``open -R`` (reveal): absolute paths can be anywhere in
    the library root, which holds .app bundles that a plain ``open`` would
    launch, and any web page can POST to this helper.
    """
    if open_cmd == "open":
        return ["open", "-R", target]
    return [open_cmd, target]


# The start folder goes in as argv, never spliced into the script text, so a
# crafted path cannot inject AppleScript. `activate` brings the dialog in
# front of the browser; without it, it opens behind the window that asked.
_CHOOSE_SCRIPT = [
    "on run argv",
    "activate",
    'set picked to choose folder with prompt "Save music to:" '
    "default location (POSIX file (item 1 of argv))",
    "return POSIX path of picked",
    "end run",
]


def choose_folder_command(start: str) -> list[str]:
    cmd = ["osascript"]
    for line in _CHOOSE_SCRIPT:
        cmd += ["-e", line]
    return cmd + [start]


def parse_choose_result(returncode: int, stdout: str, stderr: str) -> dict:
    if returncode == 0:
        path = stdout.strip()
        return {"ok": True, "path": path.rstrip("/") or "/"}
    # -128 is AppleScript's "User canceled".
    if "(-128)" in stderr:
        return {"ok": False, "cancelled": True}
    return {"ok": False, "error": stderr.strip() or f"osascript exited {returncode}"}


class Handler(http.server.BaseHTTPRequestHandler):
    # Injected by main(); class attributes keep the stdlib handler signature
    # intact (BaseHTTPRequestHandler is instantiated per request by the
    # server, so there is no constructor hook to pass config through).
    downloads_root = os.path.join(os.getcwd(), "downloads")
    library_root = ""
    open_cmd = ""
    can_choose = False

    @property
    def allowed_roots(self) -> list[str]:
        return [r for r in (self.downloads_root, self.library_root) if r]

    def _respond(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length)) or {}
        except (ValueError, json.JSONDecodeError):
            return {}

    def do_GET(self):
        if self.path.startswith("/health"):
            self._respond(200, {
                "ok": True,
                "downloads": self.downloads_root,
                "open_cmd": self.open_cmd,
                "can_open": bool(self.open_cmd),
                "can_choose": self.can_choose,
            })
        else:
            self._respond(404, {"error": "not found"})

    def do_POST(self):
        if self.path.startswith("/choose-folder"):
            self._choose_folder()
            return
        if not self.path.startswith("/open-folder"):
            self._respond(404, {"error": "not found"})
            return

        if not self.open_cmd:
            self._respond(501, {
                "ok": False,
                "error": "No file-manager opener available on this host",
                "path": self.downloads_root,
            })
            return

        body = self._read_json_body()
        if body.get("path"):
            self._open_absolute(str(body["path"]))
            return
        target = resolve_target(self.downloads_root, str(body.get("subfolder", "")))

        # Create only the root — never conjure a subfolder that a stale
        # history entry points at, or the user gets an empty window and
        # thinks the download vanished.
        os.makedirs(self.downloads_root, exist_ok=True)

        try:
            subprocess.Popen([self.open_cmd, target])
        except OSError as e:
            self._respond(500, {"ok": False, "error": str(e), "path": target})
            return

        self._respond(200, {"ok": True, "path": target})

    def _open_absolute(self, path: str) -> None:
        target = resolve_absolute(path, self.allowed_roots)
        if target is None:
            self._respond(403, {
                "ok": False,
                "error": f"{path} is outside {', '.join(self.allowed_roots)}",
                "path": path,
            })
            return
        try:
            subprocess.Popen(open_absolute_command(self.open_cmd, target))
        except OSError as e:
            self._respond(500, {"ok": False, "error": str(e), "path": target})
            return
        self._respond(200, {"ok": True, "path": target})

    def _choose_folder(self) -> None:
        if not self.can_choose:
            self._respond(501, {
                "ok": False,
                "error": "The folder picker is only available on macOS",
            })
            return
        body = self._read_json_body()
        start = str(body.get("start", ""))
        if not os.path.isdir(start):
            start = self.library_root or self.downloads_root
        # Blocks until the user picks or cancels; ThreadingHTTPServer keeps
        # /health answering meanwhile.
        proc = subprocess.run(
            choose_folder_command(start), capture_output=True, text=True
        )
        result = parse_choose_result(proc.returncode, proc.stdout, proc.stderr)
        self._respond(200 if result["ok"] or result.get("cancelled") else 500, result)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def log_message(self, *args):
        pass  # Suppress per-request noise; start.sh tails compose logs.


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--downloads",
        default=os.path.join(os.getcwd(), "downloads"),
        help="Path to the downloads directory on the host",
    )
    parser.add_argument(
        "--library",
        default="",
        help="Host folder mounted into the backend as the library root "
             "(same as HOST_LIBRARY_DIR); folders under it can be opened",
    )
    parser.add_argument("--port", type=int, default=8001)
    args = parser.parse_args()

    Handler.downloads_root = os.path.realpath(args.downloads)
    Handler.library_root = os.path.realpath(args.library) if args.library else ""
    Handler.open_cmd = detect_open_command()
    Handler.can_choose = platform.system() == "Darwin"

    if not Handler.open_cmd:
        print(
            "host_helper: no file-manager opener found (xdg-open missing?); "
            "serving /health so the UI can fall back to copy-path.",
            file=sys.stderr,
        )

    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

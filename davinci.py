import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


MAX_REQUEST_BYTES = 5_000_000
DEFAULT_STALE_AFTER_SECONDS = 7.0


class ResolveBridge:
    """Local HTTP receiver for timeline snapshots sent by DaVinci Resolve."""

    def __init__(self, host="127.0.0.1", port=8765, stale_after=DEFAULT_STALE_AFTER_SECONDS):
        self.host = host
        self.port = int(port)
        self.stale_after = float(stale_after)
        self.snapshot = None
        self.last_received_at = None
        self.last_received_iso = None
        self.last_logged_snapshot = None
        self.pending_commands = []
        self.command_results = {}
        self.lock = threading.Lock()
        self.server = None
        self.server_thread = None

    @staticmethod
    def _json_response(handler, status_code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        handler.send_response(status_code)
        handler.send_header("Content-Type", "application/json; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)

    def _make_handler(self):
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                if self.path not in ("/snapshot", "/command-result"):
                    bridge._json_response(self, 404, {"ok": False, "error": "Not found"})
                    return

                try:
                    raw_length = self.headers.get("Content-Length", "")
                    length = int(raw_length)

                    if length <= 0 or length > MAX_REQUEST_BYTES:
                        bridge._json_response(
                            self, 400,
                            {"ok": False, "error": "Invalid request size"}
                        )
                        return

                    raw_body = self.rfile.read(length)

                    if len(raw_body) != length:
                        bridge._json_response(
                            self, 400,
                            {"ok": False, "error": "Incomplete request body"}
                        )
                        return

                    data = json.loads(raw_body.decode("utf-8"))

                    if not isinstance(data, dict):
                        bridge._json_response(
                            self, 400,
                            {"ok": False, "error": "Expected a JSON object"}
                        )
                        return

                    # Receive the result of an editing command.
                    if self.path == "/command-result":
                        command_id = str(data.get("id", "")).strip()

                        if not command_id:
                            bridge._json_response(
                                self, 400,
                                {"ok": False, "error": "Missing command id"}
                            )
                            return

                        bridge.save_command_result(command_id, data)
                        bridge._json_response(self, 200, {"ok": True})
                        return

                    # Receive the timeline snapshot.
                    for key in ("video_clips", "audio_clips"):
                        if key in data and not isinstance(data[key], list):
                            bridge._json_response(
                                self, 400,
                                {"ok": False, "error": f"{key} must be a list"}
                            )
                            return

                    data.setdefault("video_clips", [])
                    data.setdefault("audio_clips", [])

                    now = time.time()
                    received_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

                    with bridge.lock:
                        bridge.snapshot = data
                        bridge.last_received_at = now
                        bridge.last_received_iso = received_iso

                        snapshot_changed = data != bridge.last_logged_snapshot

                        if snapshot_changed:
                            bridge.last_logged_snapshot = data.copy()

                    if snapshot_changed:
                        print(
                            "\nResolve timeline received: "
                            f"{data.get('project') or 'No project'} / "
                            f"{data.get('timeline') or 'No timeline'} | "
                            f"Video: {len(data['video_clips'])}, "
                            f"Audio: {len(data['audio_clips'])}"
                        )

                    bridge._json_response(
                        self, 200,
                        {"ok": True, "received_at": received_iso}
                    )

                except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
                    bridge._json_response(
                        self, 400,
                        {"ok": False, "error": str(error)}
                    )

                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_GET(self):
                if self.path == "/next-command":
                    command = bridge.get_next_command()
                    bridge._json_response(
                        self,
                        200,
                        {"ok": True, "command": command}
                    )
                    return
                if self.path == "/status":
                    status = bridge.get_status(include_snapshot=False)
                    bridge._json_response(self, 200, status)
                    return

                if self.path == "/snapshot":
                    snapshot = bridge.get_snapshot()
                    bridge._json_response(self, 200, snapshot or {})
                    return

                bridge._json_response(self, 404, {"ok": False, "error": "Not found"})

            def log_message(self, *_args):
                pass

        return Handler

    def start(self):
        """Start the receiver once. Raises OSError if the port cannot be bound."""
        if self.server is not None:
            return

        server = ThreadingHTTPServer((self.host, self.port), self._make_handler())
        server.daemon_threads = True
        server.block_on_close = False
        self.server = server

        self.server_thread = threading.Thread(
            target=server.serve_forever,
            name="ResolveSnapshotHTTPServer",
            daemon=True,
        )
        self.server_thread.start()
        print(f"Resolve timeline receiver listening at http://{self.host}:{self.port}")

    def queue_command(self, command):
        """Queue a command for DaVinci Resolve to execute."""
        if not isinstance(command, dict):
            raise ValueError("Command must be a dictionary")

        command_id = str(command.get("id", "")).strip()
        command_type = str(command.get("type", "")).strip()

        if not command_id or not command_type:
            raise ValueError("Command requires an id and type")

        with self.lock:
            self.pending_commands.append(command.copy())

        return command_id

    def get_next_command(self):
        """Return the next pending command, if one exists."""
        with self.lock:
            if not self.pending_commands:
                return None

            return self.pending_commands.pop(0)

    def save_command_result(self, command_id, result):
        """Store the result returned by DaVinci Resolve."""
        with self.lock:
            self.command_results[str(command_id)] = result

    def get_command_result(self, command_id):
        """Retrieve and remove a completed command result."""
        with self.lock:
            return self.command_results.pop(str(command_id), None)
    def get_snapshot(self):
        with self.lock:
            return self.snapshot.copy() if self.snapshot is not None else None

    def get_status(self, include_snapshot=True):
        with self.lock:
            last_received_at = self.last_received_at
            last_received_iso = self.last_received_iso
            snapshot = self.snapshot.copy() if self.snapshot is not None else None

        age = None if last_received_at is None else max(0.0, time.time() - last_received_at)
        connected = age is not None and age <= self.stale_after
        result = {
            "server_running": self.server is not None,
            "connected": connected,
            "has_snapshot": snapshot is not None,
            "last_received_at": last_received_iso,
            "age_seconds": age,
            "stale_after_seconds": self.stale_after,
        }
        if include_snapshot:
            result["snapshot"] = snapshot
        return result

    def stop(self):
        """Stop the HTTP server safely; safe to call more than once."""
        server = self.server
        if server is None:
            return

        self.server = None
        server.shutdown()
        server.server_close()

        thread = self.server_thread
        self.server_thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)


if __name__ == "__main__":
    bridge = ResolveBridge()
    try:
        bridge.start()
        input("Receiver running. Press Enter to stop.\n")
    finally:
        bridge.stop()

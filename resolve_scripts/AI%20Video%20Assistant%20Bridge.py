"""DaVinci Resolve menu bridge for the local AI Video Assistant.

Run from Workspace > Scripts > Utility > AI Video Assistant Bridge.
The script sends a timeline snapshot every two seconds until interrupted,
or until the local assistant receiver has been unavailable for five checks.
"""

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


ASSISTANT_URL = "http://127.0.0.1:8765/snapshot"
POLL_INTERVAL_SECONDS = 2.0
HTTP_TIMEOUT_SECONDS = 2.0
MAX_CONSECUTIVE_SEND_FAILURES = 5
BRIDGE_VERSION = "1.0"


def _get_resolve():
    """Use Resolve's injected object, or connect through its scripting module."""
    injected = globals().get("resolve")
    if injected is not None:
        return injected

    bmd_object = globals().get("bmd")
    if bmd_object is not None:
        try:
            return bmd_object.scriptapp("Resolve")
        except Exception:
            pass

    try:
        import DaVinciResolveScript as dvr_script
        return dvr_script.scriptapp("Resolve")
    except Exception:
        return None


def _call(obj, method_name, default=None):
    try:
        method = getattr(obj, method_name)
        value = method()
        return default if value is None else value
    except Exception:
        return default


def _collect_track_clips(timeline, track_type):
    clips_data = []
    try:
        track_count = int(timeline.GetTrackCount(track_type) or 0)
    except Exception:
        return clips_data

    for track_number in range(1, track_count + 1):
        try:
            clips = timeline.GetItemListInTrack(track_type, track_number) or []
        except Exception as error:
            print("Could not read", track_type, "track", track_number, ":", error)
            continue

        for clip in clips:
            clips_data.append({
                "name": _call(clip, "GetName", "Unknown clip"),
                "track": track_number,
                "start": _call(clip, "GetStart"),
                "end": _call(clip, "GetEnd"),
                "duration": _call(clip, "GetDuration"),
            })

    return clips_data


def build_snapshot(resolve_object):
    project_manager = resolve_object.GetProjectManager()
    project = project_manager.GetCurrentProject() if project_manager else None

    data = {
        "bridge_version": BRIDGE_VERSION,
        "sent_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "project": None,
        "timeline": None,
        "state": "no_project",
        "video_clips": [],
        "audio_clips": [],
    }

    if not project:
        return data

    data["project"] = _call(project, "GetName", "Unknown project")
    timeline = project.GetCurrentTimeline()
    if not timeline:
        data["state"] = "no_timeline"
        return data

    data["timeline"] = _call(timeline, "GetName", "Unknown timeline")
    data["state"] = "ready"
    data["video_clips"] = _collect_track_clips(timeline, "video")
    data["audio_clips"] = _collect_track_clips(timeline, "audio")
    return data


def send_snapshot(data):
    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        ASSISTANT_URL,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
        return response.status


def main():
    resolve_object = _get_resolve()
    if resolve_object is None:
        print(
            "AI Video Assistant Bridge: Could not access the Resolve scripting API. "
            "Check that scripting is enabled and restart Resolve."
        )
        return

    print("AI Video Assistant Bridge started. Sending timeline updates every 2 seconds.")
    print("To stop: interrupt/close this script process, or close DaVinci Resolve.")

    consecutive_failures = 0
    last_connection_message = None

    try:
        while True:
            try:
                # Resolve API calls are kept sequentially on this script's thread;
                # no extra worker thread calls into Resolve.
                resolve_object = _get_resolve() or resolve_object
                snapshot = build_snapshot(resolve_object)
                response_code = send_snapshot(snapshot)
                consecutive_failures = 0

                if last_connection_message != "connected":
                    print("AI Video Assistant receiver connected (HTTP", response_code, ").")
                    last_connection_message = "connected"

            except (urllib.error.URLError, TimeoutError, OSError) as error:
                consecutive_failures += 1
                if last_connection_message != "disconnected":
                    print("Cannot reach AI Video Assistant receiver:", error)
                    last_connection_message = "disconnected"

                if consecutive_failures >= MAX_CONSECUTIVE_SEND_FAILURES:
                    print(
                        "AI Video Assistant receiver has been unavailable for five checks. "
                        "Bridge script is stopping."
                    )
                    break

            except Exception as error:
                # A temporary Resolve API failure should not kill the bridge.
                print("Resolve timeline read failed:", error)

            time.sleep(POLL_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        print("AI Video Assistant Bridge stopped by user.")


if __name__ == "__main__":
    main()

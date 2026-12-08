import json
import time
import urllib.request


ASSISTANT_URL = "http://127.0.0.1:8765"


def send_data(endpoint, data):
    payload = json.dumps(data).encode("utf-8")

    request = urllib.request.Request(
        ASSISTANT_URL + endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST"
    )

    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def get_data(endpoint):
    request = urllib.request.Request(ASSISTANT_URL + endpoint)

    with urllib.request.urlopen(request, timeout=3) as response:
        return json.loads(response.read().decode("utf-8"))


def send_timeline_to_assistant(resolve):
    project = resolve.GetProjectManager().GetCurrentProject()

    if not project:
        print("No project is open.")
        return

    timeline = project.GetCurrentTimeline()

    if not timeline:
        print("No timeline is selected.")
        return

    data = {
        "project": project.GetName(),
        "timeline": timeline.GetName(),
        "video_clips": [],
        "audio_clips": []
    }

    for track_type, destination in [
        ("video", "video_clips"),
        ("audio", "audio_clips")
    ]:
        track_count = timeline.GetTrackCount(track_type)

        for track_number in range(1, track_count + 1):
            clips = timeline.GetItemListInTrack(
                track_type, track_number
            ) or []

            for clip in clips:
                data[destination].append({
                    "name": clip.GetName(),
                    "track": track_number,
                    "start": clip.GetStart(),
                    "end": clip.GetEnd(),
                    "duration": clip.GetDuration()
                })

    try:
        send_data("/snapshot", data)
    except Exception as error:
        print("Could not send timeline:", error)


def process_pending_commands(resolve):
    try:
        response = get_data("/next-command")
        command = response.get("command")

        if not command:
            return

        command_id = command.get("id")

        result = {
            "id": command_id,
            "success": False,
            "message": "Unsupported command"
        }

        try:
            project = resolve.GetProjectManager().GetCurrentProject()
            timeline = project.GetCurrentTimeline() if project else None

            if not timeline:
                result["message"] = "No active timeline."

            elif command.get("type") == "add_marker":
                seconds = float(command["seconds"])
                fps = float(timeline.GetSetting("timelineFrameRate"))

                frame_id = round(seconds * fps)

                success = timeline.AddMarker(
                    frame_id,
                    command.get("color", "Blue"),
                    command.get("name", "Marker"),
                    command.get("note", ""),
                    1
                )

                result["success"] = bool(success)
                result["message"] = (
                    "Marker added successfully."
                    if success
                    else "Resolve could not add the marker."
                )

        except Exception as error:
            result["message"] = str(error)

        send_data("/command-result", result)
        print("Editing command result:", result["message"])

    except Exception:
        # The assistant may not be running yet.
        pass


def run_bridge(resolve):
    print("AI Video Assistant Bridge started.")

    while True:
        send_timeline_to_assistant(resolve)
        process_pending_commands(resolve)
        time.sleep(2)


run_bridge(resolve)
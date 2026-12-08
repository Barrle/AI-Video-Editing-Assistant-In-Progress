"""DaVinci Resolve menu bridge for the local AI Video Assistant.

Run from Workspace > Scripts > Utility > AI Video Assistant Bridge.
The script sends timeline snapshots and checks for queued editing
commands every two seconds.
"""

import json
import time
import ctypes
import ctypes.wintypes
import urllib.error
import urllib.request
from datetime import datetime, timezone


ASSISTANT_BASE_URL = "http://127.0.0.1:8765"
POLL_INTERVAL_SECONDS = 2.0
HTTP_TIMEOUT_SECONDS = 2.0
MAX_CONSECUTIVE_SEND_FAILURES = 5
BRIDGE_VERSION = "2.2.0"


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


def _request_json(path, data=None):
    url = ASSISTANT_BASE_URL + path

    if data is None:
        request = urllib.request.Request(url, method="GET")
    else:
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )

    with urllib.request.urlopen(
        request, timeout=HTTP_TIMEOUT_SECONDS
    ) as response:
        raw = response.read().decode("utf-8")
        return json.loads(raw) if raw else {}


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
            # Resolve's newer API expects the subframe_precision argument.
            # Calling these methods with no argument can return None via _call.
            try:
                clip_start = clip.GetStart(False)
            except Exception:
                clip_start = None
            try:
                clip_end = clip.GetEnd(False)
            except Exception:
                clip_end = None
            try:
                clip_duration = clip.GetDuration(False)
            except Exception:
                clip_duration = None

            record = {
                "name": _call(clip, "GetName", "Unknown clip"),
                "track": track_number,
                "start": clip_start,
                "end": clip_end,
                "duration": clip_duration,
            }
            if track_type == "video":
                try:
                    _tool, title_text = _get_text_plus_tool(clip)
                    if _tool is not None:
                        record["is_text"] = True
                        record["text"] = str(title_text or "")
                except Exception:
                    pass
            clips_data.append(record)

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
        "timeline_fps": None,
        "timeline_duration_seconds": None,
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

    try:
        fps = float(timeline.GetSetting("timelineFrameRate"))
        start_frame = int(timeline.GetStartFrame())
        end_frame = int(timeline.GetEndFrame())
        if fps > 0:
            data["timeline_fps"] = fps
            data["timeline_duration_seconds"] = max(
                0.0, (end_frame - start_frame) / fps
            )
    except Exception as error:
        print("Could not read timeline frame rate/duration:", error)

    data["video_clips"] = _collect_track_clips(timeline, "video")
    data["audio_clips"] = _collect_track_clips(timeline, "audio")
    data["text_titles"] = [
        {"text": clip.get("text", ""), "name": clip.get("name", ""),
         "track": clip.get("track"), "start": clip.get("start"),
         "end": clip.get("end")}
        for clip in data["video_clips"] if clip.get("is_text")
    ]
    return data


def send_snapshot(data):
    return _request_json("/snapshot", data)



def _timeline_timecode_for_seconds(timeline, seconds, fps):
    """Convert elapsed timeline seconds to absolute timeline timecode."""
    start_tc = str(timeline.GetStartTimecode() or "00:00:00:00")
    drop_frame = ";" in start_tc
    parts = start_tc.replace(";", ":").split(":")
    if len(parts) != 4:
        raise RuntimeError("Resolve returned an unsupported timeline start timecode.")
    hours, minutes, secs, frames = [int(value) for value in parts]
    nominal_fps = max(1, int(round(float(fps))))
    base_frames = (((hours * 60 + minutes) * 60 + secs) * nominal_fps) + frames
    if drop_frame and nominal_fps in (30, 60):
        dropped = (2 if nominal_fps == 30 else 4) * ((hours * 60 + minutes) - (hours * 60 + minutes) // 10)
        base_frames -= dropped
    target_frames = base_frames + int(round(float(seconds) * float(fps)))
    if target_frames < 0:
        raise ValueError("The requested cut is before the timeline start.")
    if drop_frame and nominal_fps in (30, 60):
        drop = 2 if nominal_fps == 30 else 4
        frames_per_10_minutes = nominal_fps * 60 * 10 - drop * 9
        frames_per_minute = nominal_fps * 60 - drop
        ten_minute_blocks, remainder = divmod(target_frames, frames_per_10_minutes)
        added_drop_frames = drop * 9 * ten_minute_blocks
        if remainder >= drop:
            added_drop_frames += drop * ((remainder - drop) // frames_per_minute)
        label_frames = target_frames + added_drop_frames
    else:
        label_frames = target_frames
    ff = label_frames % nominal_fps
    total_seconds = label_frames // nominal_fps
    ss = total_seconds % 60
    mm = (total_seconds // 60) % 60
    hh = total_seconds // 3600
    separator = ";" if drop_frame else ":"
    return f"{hh:02d}:{mm:02d}:{ss:02d}{separator}{ff:02d}"


def _send_resolve_add_edit_shortcut():
    """Send Resolve's default Add Edit shortcut (Ctrl+B) to its window."""
    if __import__("os").name != "nt":
        raise RuntimeError("Native Add Edit automation is currently supported on Windows only.")
    user32 = ctypes.windll.user32
    found = {"hwnd": None}
    enum_callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def enum_callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if "DaVinci Resolve" in buffer.value:
            found["hwnd"] = hwnd
            return False
        return True

    user32.EnumWindows(enum_callback_type(enum_callback), 0)
    hwnd = found["hwnd"]
    if not hwnd:
        raise RuntimeError("Could not find the DaVinci Resolve window to perform the cut.")
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    # Ctrl+B is Resolve's default Add Edit shortcut.
    VK_CONTROL, VK_B, KEYUP = 0x11, 0x42, 0x0002
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_B, 0, 0, 0)
    user32.keybd_event(VK_B, 0, KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)


def _send_resolve_join_shortcut():
    """Invoke Resolve's Windows Join Clips shortcut (Alt+Backslash)."""
    if __import__("os").name != "nt":
        raise RuntimeError("Join Clips keyboard automation is supported on Windows only.")
    user32 = ctypes.windll.user32
    found = {"hwnd": None}
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if "DaVinci Resolve" in title.value:
            found["hwnd"] = hwnd
            return False
        return True
    user32.EnumWindows(callback_type(callback), 0)
    hwnd = found["hwnd"]
    if not hwnd:
        raise RuntimeError("Could not find the DaVinci Resolve window to join clips.")
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    VK_MENU, VK_OEM_5, KEYUP = 0x12, 0xDC, 0x0002
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.keybd_event(VK_OEM_5, 0, 0, 0)
    user32.keybd_event(VK_OEM_5, 0, KEYUP, 0)
    user32.keybd_event(VK_MENU, 0, KEYUP, 0)


def _focus_timeline_and_select_all(resolve_object, timeline, expected_selection):
    """Focus the Edit timeline canvas, then select all timeline items.

    Bringing Resolve to the foreground alone is insufficient: keyboard focus can
    remain in the Media Pool or another panel. Click likely timeline-canvas
    locations and verify selection through Resolve's API before joining.
    """
    if __import__("os").name != "nt":
        raise RuntimeError("Timeline selection automation is supported on Windows only.")
    user32 = ctypes.windll.user32
    found = {"hwnd": None}
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if "DaVinci Resolve" in title.value:
            found["hwnd"] = hwnd
            return False
        return True
    user32.EnumWindows(callback_type(callback), 0)
    hwnd = found["hwnd"]
    if not hwnd:
        raise RuntimeError("Could not find the DaVinci Resolve window to select timeline clips.")
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.35)
    rect = ctypes.wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError("Could not locate the Resolve window to focus its timeline.")
    width = max(1, rect.right - rect.left)
    height = max(1, rect.bottom - rect.top)
    # The Edit timeline canvas is normally in the lower portion of the window.
    # Try a few safe canvas positions; the API selection count decides whether
    # focus was actually acquired. No join shortcut is sent unless verified.
    click_points = [(0.55, 0.78), (0.35, 0.78), (0.70, 0.82), (0.50, 0.72)]
    VK_CONTROL, VK_A, KEYUP = 0x11, 0x41, 0x0002
    for x_ratio, y_ratio in click_points:
        x = int(rect.left + width * x_ratio)
        y = int(rect.top + height * y_ratio)
        user32.SetCursorPos(x, y)
        user32.mouse_event(0x0002, 0, 0, 0, 0)  # left button down
        user32.mouse_event(0x0004, 0, 0, 0, 0)  # left button up
        time.sleep(0.12)
        user32.keybd_event(VK_CONTROL, 0, 0, 0)
        user32.keybd_event(VK_A, 0, 0, 0)
        user32.keybd_event(VK_A, 0, KEYUP, 0)
        user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)
        time.sleep(0.25)
        try:
            selected = timeline.GetSelectedClips() or []
        except Exception:
            selected = []
        if len(selected) >= expected_selection:
            return len(selected)
    try:
        selected = timeline.GetSelectedClips() or []
    except Exception:
        selected = []
    return len(selected)


def _send_resolve_join_shortcut():
    """Send Resolve's native Join Clips shortcut after selection is verified."""
    user32 = ctypes.windll.user32
    VK_MENU, VK_OEM_5, KEYUP = 0x12, 0xDC, 0x0002
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.keybd_event(VK_OEM_5, 0, 0, 0)
    user32.keybd_event(VK_OEM_5, 0, KEYUP, 0)
    user32.keybd_event(VK_MENU, 0, KEYUP, 0)


def _source_identity(item):
    """Return a stable source identity and source start frame for a timeline item."""
    media = item.GetMediaPoolItem()
    if not media:
        return None
    try:
        identity = str(media.GetUniqueId())
    except Exception:
        identity = ""
    try:
        source_start = int(item.GetSourceStartFrame())
        duration = int(item.GetDuration(False))
    except Exception:
        return None
    if not identity:
        return None
    return identity, source_start, duration


def _join_through_edits(resolve_object, timeline, scope):
    """Join eligible through-edits in selected timeline scope.

    Resolve 21.0.4 exposes GetSelectedClips but no documented API to select an
    arbitrary TimelineItem. We therefore use the native Select All + Join Clips
    workflow after focusing Resolve, then verify that actual clip counts changed.
    """
    if scope not in {"all", "video", "audio"}:
        raise ValueError("Join scope must be all, video, or audio.")
    try:
        resolve_object.OpenPage("edit")
    except Exception:
        pass
    track_types = ["video", "audio"] if scope == "all" else [scope]
    before = {}
    for track_type in track_types:
        count = int(timeline.GetTrackCount(track_type) or 0)
        before[track_type] = sum(
            len(timeline.GetItemListInTrack(track_type, index) or [])
            for index in range(1, count + 1)
        )
    if not any(before.values()):
        raise RuntimeError("There are no timeline clips in the requested track scope.")
    # Focus the actual Edit timeline canvas before Ctrl+A. Merely foregrounding
    # Resolve does not move keyboard focus out of the Media Pool or Inspector.
    expected_selection = sum(before.values())
    try:
        selected_count = _focus_timeline_and_select_all(
            resolve_object, timeline, expected_selection
        )
    except Exception as error:
        raise RuntimeError("Could not focus and select the Resolve timeline. No clips were changed. " + str(error))
    if selected_count < expected_selection:
        raise RuntimeError(
            f"Resolve selected {selected_count} timeline item(s), but {expected_selection} were expected. "
            "I tried focusing the Edit timeline directly and stopped without running Join Clips. "
            "No clips were changed."
        )
    _send_resolve_join_shortcut()
    time.sleep(0.5)
    after = {}
    for track_type in track_types:
        count = int(timeline.GetTrackCount(track_type) or 0)
        after[track_type] = sum(
            len(timeline.GetItemListInTrack(track_type, index) or [])
            for index in range(1, count + 1)
        )
    removed = sum(before.values()) - sum(after.values())
    if removed <= 0:
        raise RuntimeError(
            "Resolve did not merge any clips. The timeline may not have had focus, "
            "or there are no joinable through-edits. Join Clips only restores cuts "
            "between continuous pieces of the same source; it cannot combine "
            "unrelated files or recreate deleted frames."
        )
    return f"Resolve reduced the selected timeline clip count by {removed}. I verified the timeline changed."


def _send_resolve_history_shortcut(redo=False):
    """Send Resolve's native Undo/Redo shortcut to the Resolve application."""
    if __import__("os").name != "nt":
        raise RuntimeError("Undo/redo keyboard automation is supported on Windows only.")
    user32 = ctypes.windll.user32
    found = {"hwnd": None}
    callback_type = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if "DaVinci Resolve" in title.value:
            found["hwnd"] = hwnd
            return False
        return True
    user32.EnumWindows(callback_type(callback), 0)
    hwnd = found["hwnd"]
    if not hwnd:
        raise RuntimeError("Could not find the DaVinci Resolve window for Undo/Redo.")
    user32.ShowWindow(hwnd, 9)
    user32.SetForegroundWindow(hwnd)
    time.sleep(0.15)
    VK_CONTROL, VK_SHIFT, VK_Z, VK_Y, KEYUP = 0x11, 0x10, 0x5A, 0x59, 0x0002
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    if redo:
        user32.keybd_event(VK_SHIFT, 0, 0, 0)
    key = VK_Z if redo else VK_Z
    user32.keybd_event(key, 0, 0, 0)
    user32.keybd_event(key, 0, KEYUP, 0)
    if redo:
        user32.keybd_event(VK_SHIFT, 0, KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)
    return "Redo" if redo else "Undo"


def _find_timeline_clip(timeline, track_type, track_number, clip_name, start_frame):
    clips = timeline.GetItemListInTrack(track_type, int(track_number)) or []
    matches = []
    for clip in clips:
        try:
            if (str(clip.GetName()) == str(clip_name)
                    and int(clip.GetStart(False)) == int(start_frame)):
                matches.append(clip)
        except Exception:
            continue
    if len(matches) != 1:
        raise RuntimeError("I couldn't identify exactly one matching timeline clip. Refresh the timeline and clarify which clip you mean.")
    return matches[0]


def _set_text_plus_input(tool, key, value):
    try:
        result = tool.SetInput(key, value)
    except Exception as error:
        raise RuntimeError(f"Could not set Text+ property '{key}': {error}")
    if result is False:
        raise RuntimeError(f"Resolve rejected Text+ property '{key}'.")


def _style_fusion_title(item, settings):
    """Style the actual Text+ node, including when it lives in a nested title timeline."""
    tool, _existing_text = _get_text_plus_tool(item)
    if tool is None:
        raise RuntimeError(
            "The selected timeline item does not contain an editable Text+ node. "
            "No replacement title was inserted."
        )
    if settings.get("text") is not None:
        _set_text_plus_input(tool, "StyledText", str(settings["text"]))
    if settings.get("font"):
        _set_text_plus_input(tool, "Font", str(settings["font"]))
    if settings.get("style"):
        _set_text_plus_input(tool, "Style", str(settings["style"]))
    if settings.get("size") is not None:
        _set_text_plus_input(tool, "Size", float(settings["size"]))
    if settings.get("color"):
        value = str(settings["color"]).lstrip("#")
        if len(value) != 6:
            raise ValueError("Text colour must be a six-digit hex colour such as #FF0000.")
        rgb = [int(value[i:i+2], 16) / 255.0 for i in (0, 2, 4)]
        for key, component in zip(("Red1", "Green1", "Blue1"), rgb):
            _set_text_plus_input(tool, key, component)
        _set_text_plus_input(tool, "Alpha1", 1.0)
        readback = [tool.GetInput(key) for key in ("Red1", "Green1", "Blue1")]
        if any(value is None or abs(float(value) - expected) > 0.02 for value, expected in zip(readback, rgb)):
            raise RuntimeError("Resolve did not confirm the requested Text+ fill colour.")
    if settings.get("x") is not None or settings.get("y") is not None:
        x = float(settings.get("x", 0.5))
        y = float(settings.get("y", 0.5))
        _set_text_plus_input(tool, "Center", {"X": x, "Y": y})


def _get_text_plus_tool(item, _visited=None):
    """Find the Text+ Template node directly or inside an assistant title timeline."""
    if _visited is None:
        _visited = set()
    try:
        item_key = str(item.GetUniqueId())
    except Exception:
        item_key = str(id(item))
    if item_key in _visited:
        return None, None
    _visited.add(item_key)

    try:
        comp_count = int(item.GetFusionCompCount() or 0)
    except Exception:
        comp_count = 0
    for index in range(1, comp_count + 1):
        try:
            comp = item.GetFusionCompByIndex(index)
            if not comp:
                continue
            # Resolve's built-in Text+ node is commonly named "Template".
            finder = getattr(comp, "FindTool", None)
            if callable(finder):
                candidate = finder("Template")
                if candidate:
                    try:
                        value = candidate.GetInput("StyledText")
                    except Exception:
                        value = None
                    if value is not None:
                        return candidate, str(value)
            tools = comp.GetToolList(False) or {}
            for tool in tools.values():
                try:
                    value = tool.GetInput("StyledText")
                except Exception:
                    value = None
                if value is not None:
                    return tool, str(value)
        except Exception:
            continue

    # A title placed via the supported nested-timeline route is a timeline
    # item whose MediaPoolItem points back to the source title timeline.
    try:
        media_item = item.GetMediaPoolItem()
        source_timeline = media_item.GetTimeline() if media_item else None
    except Exception:
        source_timeline = None
    if source_timeline:
        try:
            source_name = str(source_timeline.GetName() or "")
        except Exception:
            source_name = ""
        if source_name.startswith("AI_Title_Source_"):
            try:
                track_count = int(source_timeline.GetTrackCount("video") or 0)
            except Exception:
                track_count = 0
            for track_no in range(1, track_count + 1):
                for child in source_timeline.GetItemListInTrack("video", track_no) or []:
                    tool, value = _get_text_plus_tool(child, _visited)
                    if tool is not None:
                        return tool, value
    return None, None


def _all_text_titles(timeline):
    found = []
    try:
        track_count = int(timeline.GetTrackCount("video") or 0)
    except (TypeError, ValueError):
        track_count = 0
    for track_no in range(1, track_count + 1):
        for item in timeline.GetItemListInTrack("video", track_no) or []:
            tool, content = _get_text_plus_tool(item)
            if tool is not None:
                found.append((track_no, item, tool, content or ""))
    return found


def execute_command(resolve_object, command):
    """Execute one supported edit on Resolve's script thread."""
    command_type = command.get("type")

    project_manager = resolve_object.GetProjectManager()
    project = (
        project_manager.GetCurrentProject()
        if project_manager else None
    )
    if not project:
        raise RuntimeError("There is no open Resolve project.")

    timeline = project.GetCurrentTimeline()
    if not timeline:
        raise RuntimeError("There is no active timeline.")

    if command_type in {"undo", "redo"}:
        label = _send_resolve_history_shortcut(redo=(command_type == "redo"))
        return f"Sent {label} shortcut to DaVinci Resolve. Resolve controls its own undo history; check the timeline to confirm the change."

    if command_type == "join_clips":
        scope = str(command.get("scope", "all")).lower()
        return _join_through_edits(resolve_object, timeline, scope)

    if command_type == "rename_clip":
        old_name = str(command.get("old_name", "")).strip()
        new_name = str(command.get("new_name", "")).strip()
        track_type = str(command.get("track_type", "")).strip().lower()
        track_number = int(command.get("track", 0))
        start_frame = int(command.get("start_frame", -1))

        if not old_name or not new_name:
            raise ValueError("Both the current and new clip names are required.")
        if track_type not in ("video", "audio"):
            raise ValueError("Only video and audio timeline clips can be renamed.")
        if track_number < 1 or start_frame < 0:
            raise ValueError("The target clip location is invalid.")

        clips = timeline.GetItemListInTrack(track_type, track_number) or []
        matches = []
        for clip in clips:
            try:
                clip_name = str(clip.GetName())
                clip_start = int(clip.GetStart(False))
            except Exception:
                continue
            if clip_name == old_name and clip_start == start_frame:
                matches.append(clip)

        if len(matches) != 1:
            raise RuntimeError(
                "Could not identify exactly one matching clip. "
                "The timeline may have changed; refresh it and try again."
            )

        target_clip = matches[0]
        rename_target = str(command.get("target", "timeline")).strip().lower()
        if rename_target not in ("timeline", "media_pool"):
            raise ValueError("The rename target must be timeline or media_pool.")

        if rename_target == "media_pool":
            media_pool_item = target_clip.GetMediaPoolItem()
            if not media_pool_item:
                raise RuntimeError(
                    "Resolve did not return the Media Pool source for this timeline clip."
                )
            success = media_pool_item.SetName(new_name)
            if not success:
                raise RuntimeError(
                    "Resolve refused to rename the Media Pool source. "
                    "The source may be locked or this clip type may not support renaming."
                )
            actual_name = str(media_pool_item.GetName())
            if actual_name != new_name:
                raise RuntimeError(
                    "Resolve did not confirm the Media Pool name change. "
                    f"The source is now named '{actual_name}'."
                )
            return (
                f"Renamed Media Pool source '{old_name}' to '{new_name}'. "
                "This source name may be shared by every timeline instance of that file."
            )

        success = target_clip.SetName(new_name)
        if not success:
            raise RuntimeError(
                "Resolve returned False from TimelineItem.SetName. "
                "The timeline clip name was not changed. Try asking to rename the file "
                "rather than only the timeline instance."
            )

        actual_name = str(target_clip.GetName())
        if actual_name != new_name:
            raise RuntimeError(
                "Resolve did not confirm the requested timeline clip name. "
                f"The clip is now named '{actual_name}'."
            )

        return f"Renamed timeline clip '{old_name}' to '{new_name}'."

    if command_type == "cut_timeline":
        seconds = float(command.get("seconds", -1))
        scope = str(command.get("scope", "all")).lower()
        if seconds < 0:
            raise ValueError("Cut time cannot be negative.")
        if scope not in {"all", "video", "audio", "clip"}:
            raise ValueError("Cut scope must be all, video, audio, or clip.")
        fps = float(timeline.GetSetting("timelineFrameRate"))
        if fps <= 0:
            raise RuntimeError("Could not read the timeline frame rate.")
        timecode = _timeline_timecode_for_seconds(timeline, seconds, fps)
        target_track_type = str(command.get("track_type", "")).lower()
        target_track = int(command.get("track", 0) or 0)
        target_name = str(command.get("clip_name", ""))
        target_start = int(command.get("start_frame", -1))
        if scope == "clip":
            if target_track_type not in {"video", "audio"} or target_track < 1 or target_start < 0 or not target_name:
                raise ValueError("The named clip's exact timeline location is missing.")
            _find_timeline_clip(timeline, target_track_type, target_track, target_name, target_start)
        # Confirm at least one target clip crosses the requested frame.
        offset_frame = int(round(seconds * fps))
        timeline_start = int(timeline.GetStartFrame())
        absolute_frame = timeline_start + offset_frame
        selected_types = [target_track_type] if scope == "clip" else (["video", "audio"] if scope == "all" else [scope])
        track_states = []
        crossings = []
        try:
            for track_type in ("video", "audio"):
                count = int(timeline.GetTrackCount(track_type) or 0)
                for track_no in range(1, count + 1):
                    try:
                        was_locked = bool(timeline.GetIsTrackLocked(track_type, track_no))
                    except Exception:
                        was_locked = False
                    track_states.append((track_type, track_no, was_locked))
                    should_include = track_type in selected_types and (scope != "clip" or (track_type == target_track_type and track_no == target_track))
                    if not should_include:
                        if not was_locked and timeline.SetTrackLock(track_type, track_no, True) is False:
                            raise RuntimeError(f"Could not temporarily lock {track_type} track {track_no} to protect it from the cut.")
                    else:
                        if was_locked:
                            raise RuntimeError(f"{track_type.title()} Track {track_no} is locked. Unlock it before cutting.")
                        for clip in timeline.GetItemListInTrack(track_type, track_no) or []:
                            try:
                                start = int(clip.GetStart(False))
                                end = int(clip.GetEnd(False))
                                if start < absolute_frame < end:
                                    if scope != "clip" or (str(clip.GetName()) == target_name and start == target_start):
                                        crossings.append((track_type, track_no, start, end))
                            except Exception:
                                continue
            if not crossings:
                raise RuntimeError("There is no targeted clip crossing that timestamp. Nothing was cut.")
            try:
                resolve_object.OpenPage("edit")
            except Exception:
                pass
            if timeline.SetCurrentTimecode(timecode) is False:
                raise RuntimeError("Resolve could not move the playhead to the requested timestamp.")
            _send_resolve_add_edit_shortcut()
            time.sleep(0.35)
            verified = False
            for track_type, track_no, _start, _end in crossings:
                items = timeline.GetItemListInTrack(track_type, track_no) or []
                starts, ends = set(), set()
                for item in items:
                    try:
                        starts.add(int(item.GetStart(False)))
                        ends.add(int(item.GetEnd(False)))
                    except Exception:
                        pass
                if absolute_frame in starts and absolute_frame in ends:
                    verified = True
                    break
            if not verified:
                raise RuntimeError("Resolve did not show a new clip boundary at the requested frame. Check that Ctrl+B is assigned to Add Edit and that the Edit timeline has focus.")
        finally:
            for track_type, track_no, was_locked in track_states:
                try:
                    timeline.SetTrackLock(track_type, track_no, was_locked)
                except Exception:
                    pass
        return f"Cut completed at {seconds:.3f} seconds ({scope} scope)."

    if command_type == "delete_range":
        start_seconds = float(command.get("start_seconds", -1))
        end_seconds = float(command.get("end_seconds", -1))
        scope = str(command.get("scope", "all")).lower()
        if start_seconds < 0 or end_seconds <= start_seconds:
            raise ValueError("The requested deletion range is invalid.")
        if scope not in {"all", "video", "audio"}:
            raise ValueError("Deletion scope must be all, video, or audio.")

        fps = float(timeline.GetSetting("timelineFrameRate"))
        if fps <= 0:
            raise RuntimeError("Could not read the timeline frame rate.")
        timeline_start = int(timeline.GetStartFrame())
        start_frame = timeline_start + int(round(start_seconds * fps))
        end_frame = timeline_start + int(round(end_seconds * fps))
        timeline_end = int(timeline.GetEndFrame())
        if end_frame > timeline_end or end_frame <= start_frame:
            raise ValueError("The requested deletion range is outside the timeline.")

        target_types = ["video", "audio"] if scope == "all" else [scope]
        track_states = []
        try:
            # Protect tracks outside the requested scope from both boundary cuts.
            for track_type in ("video", "audio"):
                count = int(timeline.GetTrackCount(track_type) or 0)
                for track_no in range(1, count + 1):
                    try:
                        was_locked = bool(timeline.GetIsTrackLocked(track_type, track_no))
                    except Exception:
                        was_locked = False
                    track_states.append((track_type, track_no, was_locked))
                    if track_type not in target_types and not was_locked:
                        if timeline.SetTrackLock(track_type, track_no, True) is False:
                            raise RuntimeError(f"Could not protect {track_type} Track {track_no}.")
                    elif track_type in target_types and was_locked:
                        raise RuntimeError(f"{track_type.title()} Track {track_no} is locked. Unlock it before deleting this range.")

            # Split at both boundaries using Resolve's native Add Edit shortcut.
            for boundary_seconds in (start_seconds, end_seconds):
                boundary_frame = timeline_start + int(round(boundary_seconds * fps))
                crossing = []
                for track_type in target_types:
                    count = int(timeline.GetTrackCount(track_type) or 0)
                    for track_no in range(1, count + 1):
                        for item in timeline.GetItemListInTrack(track_type, track_no) or []:
                            try:
                                if int(item.GetStart(False)) < boundary_frame < int(item.GetEnd(False)):
                                    crossing.append((track_type, track_no))
                            except Exception:
                                continue
                if not crossing:
                    # A boundary may already be a clip edge or lie in a gap.
                    continue
                tc = _timeline_timecode_for_seconds(timeline, boundary_seconds, fps)
                if timeline.SetCurrentTimecode(tc) is False:
                    raise RuntimeError(f"Resolve could not move to {boundary_seconds:.3f} seconds.")
                _send_resolve_add_edit_shortcut()
                time.sleep(0.35)
                missing_tracks = []
                for track_type, track_no in sorted(set(crossing)):
                    track_has_boundary = False
                    for item in timeline.GetItemListInTrack(track_type, track_no) or []:
                        try:
                            if int(item.GetStart(False)) == boundary_frame:
                                track_has_boundary = True
                                break
                        except Exception:
                            pass
                    if not track_has_boundary:
                        missing_tracks.append(f"{track_type.title()} Track {track_no}")
                if missing_tracks:
                    raise RuntimeError(
                        f"Resolve did not confirm the cut at {boundary_seconds:.3f} seconds "
                        f"on: {', '.join(missing_tracks)}. No range deletion was attempted."
                    )

            # After the two cuts, only delete timeline items wholly contained
            # in the requested interval. DeleteClips(..., False) is non-ripple.
            targets = []
            for track_type in target_types:
                count = int(timeline.GetTrackCount(track_type) or 0)
                for track_no in range(1, count + 1):
                    for item in timeline.GetItemListInTrack(track_type, track_no) or []:
                        try:
                            item_start = int(item.GetStart(False))
                            item_end = int(item.GetEnd(False))
                            if item_start >= start_frame and item_end <= end_frame and item_end > item_start:
                                targets.append((track_type, track_no, item, item_start, item_end))
                        except Exception:
                            continue
            if not targets:
                raise RuntimeError("No clips were found inside that time range. The boundary cuts, if any, may already have been made; nothing was deleted.")

            # Remove in one non-ripple operation and verify each targeted segment.
            target_items = [entry[2] for entry in targets]
            success = timeline.DeleteClips(target_items, False)
            if not success:
                raise RuntimeError("Resolve refused to delete the selected range. The cuts may remain, but no ripple delete was used.")
            leftovers = []
            for track_type, track_no, _item, item_start, item_end in targets:
                for item in timeline.GetItemListInTrack(track_type, track_no) or []:
                    try:
                        if int(item.GetStart(False)) == item_start and int(item.GetEnd(False)) == item_end:
                            leftovers.append((track_type, track_no))
                    except Exception:
                        pass
            if leftovers:
                raise RuntimeError("Resolve did not confirm deletion of every segment in the requested range.")
            remaining_overlaps = []
            for track_type in target_types:
                count = int(timeline.GetTrackCount(track_type) or 0)
                for track_no in range(1, count + 1):
                    for item in timeline.GetItemListInTrack(track_type, track_no) or []:
                        try:
                            if int(item.GetStart(False)) < end_frame and int(item.GetEnd(False)) > start_frame:
                                remaining_overlaps.append(f"{track_type.title()} Track {track_no}")
                        except Exception:
                            pass
            if remaining_overlaps:
                raise RuntimeError(
                    "Some clips still overlap the requested time range on: "
                    + ", ".join(sorted(set(remaining_overlaps)))
                )
        finally:
            for track_type, track_no, was_locked in track_states:
                try:
                    timeline.SetTrackLock(track_type, track_no, was_locked)
                except Exception:
                    pass

        return (f"Deleted the section from {start_seconds:.2f} to {end_seconds:.2f} seconds "
                f"on {scope} tracks. The deletion was non-ripple; later clips were not shifted.")

    if command_type == "delete_clip":
        track_type = str(command.get("track_type", "video")).lower()
        track_number = int(command.get("track", 0))
        clip_name = str(command.get("clip_name", "")).strip()
        start_frame = int(command.get("start_frame", -1))
        if track_type not in {"video", "audio"} or track_number < 1 or start_frame < 0 or not clip_name:
            raise ValueError("The exact timeline clip location is incomplete.")
        target = _find_timeline_clip(timeline, track_type, track_number, clip_name, start_frame)
        success = timeline.DeleteClips([target], False)
        if not success:
            raise RuntimeError("Resolve refused to delete the timeline clip.")
        remaining = timeline.GetItemListInTrack(track_type, track_number) or []
        if any(str(item.GetName()) == clip_name and int(item.GetStart(False)) == start_frame for item in remaining):
            raise RuntimeError("Resolve did not confirm that the requested clip was deleted.")
        return f"Deleted timeline clip '{clip_name}' from {track_type.title()} Track {track_number}. No ripple delete was used."

    if command_type == "add_text":
        text_value = str(command.get("text", "")).strip()
        seconds = float(command.get("seconds", 0))
        requested_duration = float(command.get("duration_seconds", 5.0))
        if not text_value:
            raise ValueError("The title text cannot be empty.")
        if seconds < 0 or requested_duration <= 0:
            raise ValueError("The title start and duration must be positive.")
        fps = float(timeline.GetSetting("timelineFrameRate"))
        if fps <= 0:
            raise RuntimeError("Could not read the timeline frame rate.")
        expected_frames = max(1, int(round(requested_duration * fps)))
        timeline_start = int(timeline.GetStartFrame())
        record_frame = timeline_start + int(round(seconds * fps))
        timeline_end = int(timeline.GetEndFrame())
        if record_frame >= timeline_end and timeline_end > timeline_start:
            raise RuntimeError("The requested title starts beyond the current timeline end.")

        # Find the highest video track occupied during this interval, then
        # place the editable nested Text+ title immediately above it. Only an
        # already-existing track is eligible; never create a video track.
        video_tracks = int(timeline.GetTrackCount("video") or 0)
        if video_tracks < 1:
            raise RuntimeError(
                "The timeline has no existing video track for the title. "
                "I did not create a new track."
            )
        title_end_frame = record_frame + expected_frames
        highest_overlapping_track = 0
        for track_no in range(1, video_tracks + 1):
            for existing in timeline.GetItemListInTrack("video", track_no) or []:
                try:
                    existing_start = int(existing.GetStart(False))
                    existing_end = int(existing.GetEnd(False))
                except (TypeError, ValueError):
                    continue
                if existing_start < title_end_frame and existing_end > record_frame:
                    highest_overlapping_track = max(highest_overlapping_track, track_no)
        # The title must sit ABOVE every clip that overlaps its time range.
        # Use the next existing lane only; never add one automatically.
        target_track = highest_overlapping_track + 1 if highest_overlapping_track else video_tracks
        if target_track > video_tracks:
            raise RuntimeError(
                f"No existing video track is available above the footage from {seconds:.2f} to "
                f"{seconds + requested_duration:.2f} seconds. I did not create a track "
                "or cover existing footage."
            )
        project_manager = resolve_object.GetProjectManager()
        project = project_manager.GetCurrentProject()
        media_pool = project.GetMediaPool()
        source_name = "AI_Title_Source_" + str(int(time.time() * 1000))
        source_timeline = media_pool.CreateEmptyTimeline(source_name)
        if not source_timeline:
            raise RuntimeError("Resolve could not create the temporary title-source timeline.")
        try:
            if project.SetCurrentTimeline(source_timeline) is False:
                raise RuntimeError("Resolve could not activate the title-source timeline.")
            source_title = source_timeline.InsertFusionTitleIntoTimeline("Text+")
            if not source_title:
                raise RuntimeError("Resolve could not create a Text+ title in the title-source timeline.")
            _style_fusion_title(source_title, command)
            try:
                source_duration = int(source_title.GetDuration(False) or 0)
            except (TypeError, ValueError):
                source_duration = 0
            if source_duration <= 0:
                raise RuntimeError("Resolve did not report a usable duration for the Text+ source title.")
            # Text+ generators have a fixed default duration in the scripting API.
            # Reuse the same nested title source in contiguous segments for longer
            # requests. Visually this remains continuous, while every segment is
            # still discoverable/deletable as a title object.
            source_media_item = source_timeline.GetMediaPoolItem()
            if not source_media_item:
                raise RuntimeError("Resolve did not expose the title-source timeline as a Media Pool item.")
            if project.SetCurrentTimeline(timeline) is False:
                raise RuntimeError("Resolve could not return to the original timeline.")
            active_timeline = project.GetCurrentTimeline()
            if not active_timeline or str(active_timeline.GetName()) != str(timeline.GetName()):
                raise RuntimeError(
                    "Resolve did not activate the original edit timeline after preparing the title source. "
                    "No overlay track was created and no title was appended."
                )
            try:
                resolve_object.OpenPage("edit")
            except Exception:
                pass
            time.sleep(0.2)
            # No AddTrack call: append the title object to the detected existing lane.
            clip_infos = []
            remaining_frames = expected_frames
            offset_frames = 0
            while remaining_frames > 0:
                segment_frames = min(source_duration, remaining_frames)
                clip_infos.append({
                    "mediaPoolItem": source_media_item,
                    "startFrame": 0,
                    "endFrame": segment_frames,
                    "trackIndex": target_track,
                    "recordFrame": record_frame + offset_frames,
                    "mediaType": 1,
                })
                remaining_frames -= segment_frames
                offset_frames += segment_frames
            before_target_items = list(timeline.GetItemListInTrack("video", target_track) or [])
            appended = media_pool.AppendToTimeline(clip_infos) or []
            # Some Resolve builds return an empty result even when the timeline
            # item was created. Verify the requested track and record positions
            # before treating that as failure.
            if len(appended) != len(clip_infos):
                after_target_items = list(timeline.GetItemListInTrack("video", target_track) or [])
                new_items = [item for item in after_target_items if item not in before_target_items]
                if len(new_items) == len(clip_infos):
                    appended = new_items
            if len(appended) != len(clip_infos):
                if appended:
                    try:
                        timeline.DeleteClips(appended, False)
                    except Exception:
                        pass
                raise RuntimeError(
                    "Resolve created the title source in the Media Pool but did not place it on the timeline. "
                    "The title was not reported as added. The source timeline was left in the Media Pool for diagnosis."
                )
            for segment_index, placed in enumerate(appended):
                segment_start = record_frame + sum(info["endFrame"] for info in clip_infos[:segment_index])
                segment_length = clip_infos[segment_index]["endFrame"]
                try:
                    actual_start = int(placed.GetStart(False))
                    actual_end = int(placed.GetEnd(False))
                except (TypeError, ValueError):
                    actual_start, actual_end = -1, -1
                if actual_start != segment_start or actual_end - actual_start != segment_length:
                    try:
                        timeline.DeleteClips(appended, False)
                    except Exception:
                        pass
                    raise RuntimeError("Resolve did not confirm every title segment's exact track position and duration.")
            title_group_name = "AI Text - " + text_value[:40] + " - " + source_name.rsplit("_", 1)[-1]
            for placed in appended:
                if placed.SetName(title_group_name) is False:
                    try:
                        timeline.DeleteClips(appended, False)
                    except Exception:
                        pass
                    raise RuntimeError("Resolve inserted the title but refused its timeline name.")
            return (f"Added the editable Text+ title '{text_value}' on existing Video Track {target_track} "
                    f"from {seconds:.2f} to {seconds + requested_duration:.2f} seconds. "
                    f"Verified {len(appended)} contiguous title segment(s); no video track was created.")
        except Exception:
            # Restore the user's original timeline even when title construction fails.
            try:
                project.SetCurrentTimeline(timeline)
            except Exception:
                pass
            raise

    if command_type == "style_text":
        wanted_name = str(command.get("clip_name", "")).strip()
        wanted_text = str(command.get("match_text", "")).strip().casefold()
        matches = []
        for track_no, item, tool, content in _all_text_titles(timeline):
            if (wanted_name and str(item.GetName()).casefold() == wanted_name.casefold()) or (wanted_text and content.casefold() == wanted_text):
                matches.append((track_no, item, tool, content))
        if not wanted_name and not wanted_text:
            matches = _all_text_titles(timeline)
        # Repeated segments from one long logical title share the same nested
        # timeline source. Treat those as one title when styling.
        unique_matches = {}
        for entry in matches:
            try:
                media_item = entry[1].GetMediaPoolItem()
                source_key = str(media_item.GetUniqueId()) if media_item else str(entry[1].GetUniqueId())
            except Exception:
                source_key = str(entry[1].GetName()) + ":" + str(entry[1].GetStart(False))
            unique_matches.setdefault(source_key, entry)
        matches = list(unique_matches.values())
        if len(matches) != 1:
            raise RuntimeError("I couldn't identify exactly one existing Text+ title to change. No new title was added.")
        _track_no, item, _tool, old_text = matches[0]
        _style_fusion_title(item, command)
        _tool_after, new_text = _get_text_plus_tool(item)
        if command.get("text") is not None and new_text != str(command["text"]):
            raise RuntimeError("Resolve did not confirm the updated title text.")
        if command.get("color"):
            # _style_fusion_title performs channel readback validation.
            pass
        return f"Updated the existing title '{old_text}' in place."

    if command_type == "delete_text":
        titles = _all_text_titles(timeline)
        wanted_name = str(command.get("clip_name", "")).strip().casefold()
        wanted_text = str(command.get("text", "")).strip().casefold()
        start_seconds = command.get("start_seconds")
        end_seconds = command.get("end_seconds")
        if wanted_name:
            targets = [entry for entry in titles if str(entry[1].GetName()).strip().casefold() == wanted_name]
        elif wanted_text:
            targets = [entry for entry in titles if entry[3].strip().casefold() == wanted_text]
        elif start_seconds is not None and end_seconds is not None:
            fps = float(timeline.GetSetting("timelineFrameRate"))
            timeline_start = int(timeline.GetStartFrame())
            start_frame = timeline_start + int(round(float(start_seconds) * fps))
            end_frame = timeline_start + int(round(float(end_seconds) * fps))
            targets = []
            for entry in titles:
                try:
                    item_start = int(entry[1].GetStart(False))
                    item_end = int(entry[1].GetEnd(False))
                    if item_start < end_frame and item_end > start_frame:
                        targets.append(entry)
                except Exception:
                    continue
        elif command.get("all"):
            targets = titles
        else:
            raise ValueError("Specify all text titles, a title's exact text, or a time range.")
        if not targets:
            raise RuntimeError("No matching Text+ title objects were found. No video or audio clips were touched.")
        items = [entry[1] for entry in targets]
        if timeline.DeleteClips(items, False) is False:
            raise RuntimeError("Resolve refused to delete the selected text titles.")
        remaining = _all_text_titles(timeline)
        def title_signature(entry):
            try:
                start_value = entry[1].GetStart(False)
                if start_value is None:
                    return None
                return (str(entry[1].GetName()), int(start_value))
            except (TypeError, ValueError):
                return None
        removed_signatures = {value for value in (title_signature(entry) for entry in targets) if value is not None}
        still_present = {value for value in (title_signature(entry) for entry in remaining) if value is not None}
        if removed_signatures & still_present:
            raise RuntimeError("Resolve did not confirm deletion of every requested title.")
        return f"Deleted {len(targets)} text title(s) only. Video and audio clips were not targeted."

    if command_type == "remove_markers":
        if not command.get("all"):
            raise ValueError("Only an explicit remove-all-markers request is supported.")
        try:
            before_markers = timeline.GetMarkers() or {}
        except Exception as error:
            raise RuntimeError("Resolve could not read the timeline markers: " + str(error))
        if not before_markers:
            return "There are no timeline markers to remove."

        # Resolve 21 exposes DeleteMarkersByColor("All") specifically for
        # clearing every timeline marker. DeleteMarker() is not the documented
        # frame-specific API and can silently leave markers behind.
        try:
            timeline.DeleteMarkersByColor("All")
        except Exception:
            pass
        remaining = timeline.GetMarkers() or {}

        # Compatibility fallback for builds where the bulk method returns
        # without clearing all markers. The documented method accepts frameNum.
        if remaining:
            for frame_id in list(remaining.keys()):
                try:
                    timeline.DeleteMarkerAtFrame(float(frame_id))
                except Exception:
                    try:
                        timeline.DeleteMarkerAtFrame(int(float(frame_id)))
                    except Exception:
                        pass
            remaining = timeline.GetMarkers() or {}

        removed = len(before_markers) - len(remaining)
        if remaining:
            raise RuntimeError(
                f"Resolve removed {removed} marker(s), but {len(remaining)} remain. "
                "The remaining markers were not reported as removed."
            )
        return f"Removed all {removed} timeline marker(s) from the current timeline."

    if command_type == "add_marker":
        seconds = float(command.get("seconds", 0))
        if seconds < 0:
            raise ValueError("Marker position cannot be negative.")

        fps = float(timeline.GetSetting("timelineFrameRate"))
        if fps <= 0:
            raise RuntimeError("Could not read the timeline frame rate.")

        timeline_start = int(timeline.GetStartFrame())
        timeline_end = int(timeline.GetEndFrame())
        timeline_duration_frames = timeline_end - timeline_start

        # Resolve's AddMarker frameId is an offset from the timeline start.
        marker_frame = round(seconds * fps)
        if marker_frame > timeline_duration_frames:
            raise ValueError(
                "The requested marker position is beyond the timeline."
            )

        marker_name = str(
            command.get("name", "AI Assistant Marker")
        )
        marker_color = str(command.get("color", "Blue"))
        marker_note = str(command.get("note", ""))

        success = timeline.AddMarker(
            marker_frame,
            marker_color,
            marker_name,
            marker_note,
            1,
            str(command.get("id", "")),
        )

        if not success:
            raise RuntimeError("Resolve could not add the marker.")

        return (
            "Added marker "
            f"'{marker_name}' at {seconds:.2f} seconds."
        )

    raise ValueError("Unsupported editing command: " + str(command_type))


def process_pending_command(resolve_object):
    """Fetch and execute at most one command, then report its result."""
    response = _request_json("/next-command")
    command = response.get("command")

    if not command:
        return

    command_id = str(command.get("id", ""))
    result = {
        "id": command_id,
        "success": False,
        "message": "The editing command could not be completed.",
    }

    try:
        result["message"] = execute_command(resolve_object, command)
        result["success"] = True
    except Exception as error:
        result["message"] = str(error)

    _request_json("/command-result", result)
    print("Editing command result:", result["message"])


def main():
    resolve_object = _get_resolve()
    if resolve_object is None:
        print(
            "AI Video Assistant Bridge: Could not access the Resolve scripting API. "
            "Check that scripting is enabled and restart Resolve."
        )
        return

    print(
        f"AI Video Assistant Bridge v{BRIDGE_VERSION} started. Sending timeline updates and "
        "checking editing commands every 2 seconds."
    )
    print("Stop the currently running bridge before launching another copy.")

    consecutive_failures = 0
    last_connection_message = None

    try:
        while True:
            try:
                resolve_object = _get_resolve() or resolve_object

                snapshot = build_snapshot(resolve_object)
                response = send_snapshot(snapshot)
                consecutive_failures = 0

                if last_connection_message != "connected":
                    print("AI Video Assistant receiver connected.")
                    last_connection_message = "connected"

                # Resolve API calls remain sequential on this script thread.
                process_pending_command(resolve_object)

            except (urllib.error.URLError, TimeoutError, OSError) as error:
                consecutive_failures += 1
                if last_connection_message != "disconnected":
                    print("Cannot reach AI Video Assistant receiver:", error)
                    last_connection_message = "disconnected"

                if consecutive_failures >= MAX_CONSECUTIVE_SEND_FAILURES:
                    print(
                        "AI Video Assistant receiver has been unavailable for "
                        "five checks. Bridge script is stopping."
                    )
                    break

            except Exception as error:
                print("Resolve bridge cycle failed:", error)

            time.sleep(POLL_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        print("AI Video Assistant Bridge stopped by user.")


if __name__ == "__main__":
    main()

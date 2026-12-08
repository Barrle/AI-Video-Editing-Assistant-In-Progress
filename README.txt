AI VIDEO ASSISTANT — BRIDGE 2.2.0

This build includes a revised Resolve bridge and deterministic marker-removal handling.

INSTALL
1. Close the AI Video Assistant.
2. Close DaVinci Resolve completely.
3. Keep a backup of your current project folder.
4. Extract this ZIP over the existing AI Video Assistant project folder. Keep your saved chats folder.
5. Start the assistant with main.py.
6. Open Resolve and run Workspace > Scripts > Utility > AI Video Assistant Bridge.
7. Hover over the Resolve status in the assistant. It should report Bridge version 2.2.0.

CHANGES
- Add text: the helper source timeline is prepared first; the main timeline is restored and focused before an overlay track is created and the title is appended. The bridge checks the actual target track, not just the Media Pool source. If placement fails, it reports that honestly and does not claim the title was added.
- Join clips: the bridge now clicks likely Edit timeline canvas locations before Ctrl+A, then checks Resolve's selected-item count. It never invokes Join Clips unless the expected timeline selection is verified.
- Remove markers: “remove all the markers” removes every timeline marker from the currently open timeline. “Remove all of them from here” is treated as marker removal only if an earlier user message in this chat mentioned markers.
- Explicitly requested commands still execute without approval prompts.

LIMITATIONS / TEST STATUS
- This package has been syntax-checked and parser-checked, but has NOT been integration-tested inside your DaVinci Resolve installation.
- Join Clips can only restore through-edits where adjacent pieces come from the same source and source frames are continuous. It cannot combine unrelated clips or restore deleted footage. If timeline selection still cannot be verified, the bridge stops safely.
- The timeline-focus click uses common Edit-page layout positions. If your Resolve layout is heavily customized, selection may still fail; the safety check remains in place.
- Text uses Resolve's nested-title-timeline method and AppendToTimeline API. If Resolve still refuses placement, the assistant will report that the source stayed in the Media Pool rather than claiming success.
- Long text titles may be represented internally by adjoining segments. Helper title-source timelines remain in the Media Pool/project.
- Marker removal targets timeline markers returned by Timeline.GetMarkers(); it does not delete clip markers attached to individual source clips.


BRIDGE 2.2.0 FIXES
- Text titles are placed only on an already-existing video track above the footage at the requested time. The assistant never creates a new video track. If no existing track is available above the footage, it stops and explains why.
- Text+ styling now searches inside the assistant-created nested title timeline, so follow-up requests such as “make it blue” modify the existing Text+ node instead of failing because the outer timeline item has no Fusion composition.
- Marker removal uses Resolve's bulk DeleteMarkersByColor("All") API, with DeleteMarkerAtFrame fallback and a fresh readback check.
- Natural phrasing such as “add a Hi from 10 to 11 sec of blue colour at the bottom of the screen” is parsed as a title request.

IMPORTANT LIMITS
- The editable Text+ generator lives in a small assistant-created source timeline and is placed as a nested timeline clip on an existing video track. This is Resolve's supported API route for targeting a specific track while keeping the Text+ node editable.
- The assistant does not create a video track. If no existing video track is available above the footage during the requested title interval, it will stop rather than cover footage or add a track.
- Join Clips remains guarded: Resolve's scripting API does not expose reliable arbitrary clip selection. The assistant will not invoke Join Clips when its selection readback is zero or incomplete. This issue is not claimed fixed in 2.2.0.
- Python compilation/parser/ZIP checks are not a live Resolve integration test. Please test in your Resolve 21.0.4 installation.

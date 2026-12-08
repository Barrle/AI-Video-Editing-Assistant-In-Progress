# AI Video Editing Assistant (In Progress)

> **Status: Under Construction / In Progress**  
> This project is actively being built and currently supports **DaVinci Resolve (Windows)** only.

A local AI video editing assistant powered by **Ollama**, meaning it runs completely on your machine with **no AI token usage limits** and no cloud API fees.

---

## Key Highlights

- **Local AI via Ollama:** Uses Ollama locally so there is **no AI token usage limit**.
- **DaVinci Resolve Only (For Now):** Currently built specifically for **DaVinci Resolve** on Windows.
- **Under Construction:** Features are still limited and under active development.

---

## Required Ollama Model

This assistant uses the **`qwen2.5:3b`** model (configured in `settings.py`).

1. Make sure [Ollama](https://ollama.com/) is installed.
2. Download the required model:
   ```bash
   ollama pull qwen2.5:3b
   ```
3. Start the Ollama server in a terminal before using the assistant so the AI model is running and able to edit your video:
   ```bash
   ollama serve
   ```

*(This model requirement is also listed in [`requirements.txt`](./requirements.txt).)*

---

## Installation & Setup

### 1. Install Python Dependencies
```bash
pip install -r requirements.txt
```

### 2. Run the Assistant
Start the desktop application:
```bash
python main.py
```

### 3. DaVinci Resolve Bridge Setup
When `main.py` runs, it automatically attempts to create/copy `AI Video Assistant Bridge.py` into DaVinci Resolve's Utility scripts folder:
```text
C:\Users\%USERNAME%\AppData\Roaming\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility
```

After running `main.py` the first time:
1. Open **DaVinci Resolve** (or restart DaVinci Resolve and re-run `main.py` if it was already open so Resolve detects the script).
2. In DaVinci Resolve, go to **Workspace > Scripts > Utility > AI Video Assistant Bridge** and click on the bridge script to start it.
3. Re-run everything if needed after the bridge is created so the connection works properly.

**Manual Fallback (if automatic creation doesn't work):**  
If the bridge file does not appear automatically in DaVinci Resolve, manually copy `AI Video Assistant Bridge.py` (from the project root or `resolve_scripts/`) and paste it into:
```text
C:\Users\<YourUsername>\AppData\Roaming\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility
```
Then restart DaVinci Resolve and run it from **Workspace > Scripts > Utility > AI Video Assistant Bridge**.

---

## Current Features (Limited)

Since the project is still in progress, it currently supports a limited set of actions:

- **Add Text:** Insert Fusion Text+ titles on the timeline *(for now, text can only be added at the center of the screen)*.
- **Colored Text:** Add colored text and apply basic styling to titles.
- **Cut Video:** Add cuts/splits on the timeline at requested timestamps.
- **Delete Clips / Content:** Delete video clips, time ranges, text titles, or delete everything if asked.
- **Timeline Markers:** Add markers of any name and supported color (`Blue`, `Cyan`, `Green`, `Yellow`, `Red`), or remove markers.
- **Join Clips:** Join/merge split clips (through-edits where adjacent pieces share continuous source frames).
- **Basic Q&A:** Answer normal, minimal questions about video editing and your timeline.

> **Tip:** Because the local model is still small and this tool is under construction, **you may sometimes need to be a little specific about what you want** (such as exact timestamps, clip names, or clear instructions).

---

## Project Structure

- `main.py` — Launches the PySide6 desktop UI, installs the Resolve bridge script, and starts the local bridge receiver.
- `UI.py` — Desktop chat interface and action/timeline integration.
- `AI.py` — Ollama chat integration (`LocalAI`).
- `settings.py` — Model configuration (`MODEL = "qwen2.5:3b"`), system prompt, and UI themes.
- `davinci.py` — Local HTTP bridge server (`127.0.0.1:8765`) communicating with DaVinci Resolve.
- `workers.py` — Background Qt worker thread for streaming AI responses.
- `AI Video Assistant Bridge.py` / `resolve_scripts/` — DaVinci Resolve Fusion Utility bridge script.
- `vision.py` — Experimental YOLO-based (`yolo11n.pt`) video object analysis module.
- `requirements.txt` — Python dependencies and required Ollama model info.

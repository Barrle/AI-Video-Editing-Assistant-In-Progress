import os
import shutil
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from UI import AIAssistant
from davinci import ResolveBridge


BRIDGE_SCRIPT_NAME = "AI Video Assistant Bridge.py"


def install_resolve_menu_script():
    """Install the Resolve menu script for the current Windows user."""
    project_dir = Path(__file__).resolve().parent
    source_script = project_dir / "resolve_scripts" / BRIDGE_SCRIPT_NAME

    if not source_script.is_file():
        raise FileNotFoundError(
            f"Resolve menu script was not found: {source_script}"
        )

    appdata = os.environ.get("APPDATA")
    if appdata:
        roaming_dir = Path(appdata)
    else:
        roaming_dir = Path.home() / "AppData" / "Roaming"

    utility_dir = (
        roaming_dir
        / "Blackmagic Design"
        / "DaVinci Resolve"
        / "Support"
        / "Fusion"
        / "Scripts"
        / "Utility"
    )
    utility_dir.mkdir(parents=True, exist_ok=True)

    destination = utility_dir / BRIDGE_SCRIPT_NAME
    if (
        not destination.exists()
        or source_script.read_bytes() != destination.read_bytes()
    ):
        shutil.copy2(source_script, destination)

    return destination


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("AI Video Assistant")

    try:
        installed_script = install_resolve_menu_script()
        print(f"DaVinci Resolve menu script installed: {installed_script}")
    except (OSError, shutil.Error) as error:
        print(f"Could not install the Resolve menu script: {error}")

    resolve_bridge = ResolveBridge()
    try:
        resolve_bridge.start()
    except OSError as error:
        print(f"Could not start Resolve timeline receiver: {error}")
        resolve_bridge = None

    window = AIAssistant(resolve_bridge=resolve_bridge)
    window.resize(1050, 700)
    window.show()

    if resolve_bridge is not None:
        app.aboutToQuit.connect(resolve_bridge.stop)

    exit_code = app.exec()

    if resolve_bridge is not None:
        resolve_bridge.stop()

    sys.exit(exit_code)


if __name__ == "__main__":
    main()

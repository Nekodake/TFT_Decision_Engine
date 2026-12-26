from pathlib import Path
import argparse
import sys

from tft_assistant.data import ASSETS, DATA, DataStore
from tft_assistant.diagnostics import configure


def _run_smoke_test() -> int:
    """Fast self-check for frozen portable builds (catalog + OCR model + PySide6 boot)."""
    from PySide6.QtWidgets import QApplication
    from tft_assistant.board_scanner import _local_recognizer
    from tft_assistant.s19_mechanics import load_s19_mechanics
    from tft_assistant.team_planner import load_hex_map
    from tft_assistant.qt_ui.app import QtApp
    from tft_assistant.qt_ui.theme import APP_QSS, LOGO_ICO_PATH, LOGO_PNG_PATH

    assert LOGO_PNG_PATH.is_file() and LOGO_ICO_PATH.is_file(), f"Missing logo assets in {ASSETS}"
    catalog = DataStore().load()
    assert catalog and catalog.season == 19, "Failed to load active S19 catalog"
    mech = load_s19_mechanics()
    assert len(mech.get("collab_groups") or []) == 40, "Failed to load S19 mechanics data"
    hex_map = load_hex_map(19, catalog)
    assert len(hex_map) >= 80, "Failed to load S19 team planner hex map"
    rec = _local_recognizer()
    assert rec is not None, "Failed to initialize RapidOCR local recognizer"

    qapp = QApplication.instance() or QApplication(sys.argv)
    qapp.setStyleSheet(APP_QSS)
    win = QtApp(start_hotkeys=False)
    qapp.processEvents()
    win.force_quit() if hasattr(win, "force_quit") else win.close()
    qapp.processEvents()
    print(f"TDE_SMOKE_OK season=S{catalog.season} patch={catalog.patch} data={DATA}")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--resume", type=Path)
    parser.add_argument("--auto-capture", action="store_true")
    parser.add_argument("--minimized", action="store_true", help="Start silently minimized to system tray")
    parser.add_argument("--smoke-test", action="store_true")
    args = parser.parse_args()
    configure(DATA / "logs")
    if args.smoke_test:
        raise SystemExit(_run_smoke_test())
    from tft_assistant.ui import main
    main(resume=args.resume, auto_capture=args.auto_capture, start_minimized=args.minimized)

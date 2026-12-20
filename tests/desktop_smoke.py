"""PySide6 desktop smoke test verifying TDE launch, lookup, advice overlay, and S19 tools."""
import sys
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from tft_assistant.qt_ui.app import QtApp
from tft_assistant.qt_ui.s19_tools import QtS19ToolsDialog
from tft_assistant.qt_ui.theme import APP_QSS, app_icon


def run():
    qapp = QApplication.instance() or QApplication(sys.argv)
    qapp.setWindowIcon(app_icon())
    qapp.setStyleSheet(APP_QSS)
    assert not app_icon().isNull(), "TDE logo icon missing"

    with patch.object(QtApp, "save_strategy", lambda self: None):
        win = QtApp(start_hotkeys=False)
        try:
            win.show()
            qapp.processEvents()
            assert win.catalog is not None, "Catalog failed to load"
            assert win.quick_lookup.visible_entries, "Quick lookup list empty"

            # Toggle advice overlay via F7 binding
            win.toggle_advice_overlay()
            qapp.processEvents()
            assert win.overlay.visible and win.overlay.isVisible(), "Advice overlay did not appear"
            win.toggle_advice_overlay()
            qapp.processEvents()
            assert not win.overlay.isVisible(), "Advice overlay did not hide"

            # Open S19 tools dialog cleanly
            dlg = QtS19ToolsDialog(win.catalog)
            qapp.processEvents()
            dlg.close()
            dlg.deleteLater()
        finally:
            win.close()
            qapp.processEvents()
    print("PySide6 TDE desktop smoke PASS")


if __name__ == "__main__":
    run()

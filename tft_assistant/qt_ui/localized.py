"""Thin localized PySide6 widget wrappers supporting instant live Simplified <-> Traditional switching.

Never modifies user text input, OCR results, or internal model IDs — only presentation strings.
"""
from __future__ import annotations

from PySide6 import QtWidgets as _Qt

from ..i18n import ui_text


class _LocalizedMixin:
    def _init_i18n(self):
        self._i18n_raw_text: str | None = None
        self._i18n_raw_tip: str | None = None
        self._i18n_verbatim: bool = False

    def setText(self, text):
        if isinstance(text, str):
            self._i18n_raw_text = text
            text = text if getattr(self, "_i18n_verbatim", False) else ui_text(text)
        super().setText(text)

    def setToolTip(self, text):
        if isinstance(text, str):
            self._i18n_raw_tip = text
            text = text if getattr(self, "_i18n_verbatim", False) else ui_text(text)
        super().setToolTip(text)

    def refresh_i18n(self):
        if getattr(self, "_i18n_verbatim", False):
            return
        raw_t = getattr(self, "_i18n_raw_text", None)
        if raw_t is not None:
            super().setText(ui_text(raw_t))
        raw_tip = getattr(self, "_i18n_raw_tip", None)
        if raw_tip is not None:
            super().setToolTip(ui_text(raw_tip))


class QLabel(_LocalizedMixin, _Qt.QLabel):
    def __init__(self, *args, **kwargs):
        self._init_i18n()
        if args and isinstance(args[0], str):
            self._i18n_raw_text = args[0]
            args = (ui_text(args[0]), *args[1:])
        super().__init__(*args, **kwargs)

    @classmethod
    def verbatim(cls, text: str = ""):
        lbl = cls()
        lbl._i18n_verbatim = True
        _Qt.QLabel.setText(lbl, text)
        return lbl


class QPushButton(_LocalizedMixin, _Qt.QPushButton):
    def __init__(self, *args, **kwargs):
        self._init_i18n()
        if args and isinstance(args[0], str):
            self._i18n_raw_text = args[0]
            args = (ui_text(args[0]), *args[1:])
        super().__init__(*args, **kwargs)


class QCheckBox(_LocalizedMixin, _Qt.QCheckBox):
    def __init__(self, *args, **kwargs):
        self._init_i18n()
        if args and isinstance(args[0], str):
            self._i18n_raw_text = args[0]
            args = (ui_text(args[0]), *args[1:])
        super().__init__(*args, **kwargs)


class QLineEdit(_Qt.QLineEdit):
    def __init__(self, *args, **kwargs):
        self._i18n_raw_placeholder: str | None = None
        self._i18n_raw_tip: str | None = None
        super().__init__(*args, **kwargs)

    def setPlaceholderText(self, text):
        if isinstance(text, str):
            self._i18n_raw_placeholder = text
            text = ui_text(text)
        super().setPlaceholderText(text)

    def setToolTip(self, text):
        if isinstance(text, str):
            self._i18n_raw_tip = text
            text = ui_text(text)
        super().setToolTip(text)

    def refresh_i18n(self):
        if self._i18n_raw_placeholder is not None:
            super().setPlaceholderText(ui_text(self._i18n_raw_placeholder))
        if self._i18n_raw_tip is not None:
            super().setToolTip(ui_text(self._i18n_raw_tip))


class QComboBox(_Qt.QComboBox):
    def __init__(self, *args, **kwargs):
        self._i18n_raw_items: list[str] = []
        self._i18n_raw_tip: str | None = None
        self._i18n_verbatim: bool = False
        super().__init__(*args, **kwargs)

    def clear(self):
        self._i18n_raw_items.clear()
        super().clear()

    def addItem(self, *args):
        if args and isinstance(args[0], str):
            raw = args[0]
            self._i18n_raw_items.append(raw)
            if not getattr(self, "_i18n_verbatim", False):
                args = (ui_text(raw), *args[1:])
        elif len(args) >= 2 and isinstance(args[1], str):
            raw = args[1]
            self._i18n_raw_items.append(raw)
            if not getattr(self, "_i18n_verbatim", False):
                args = (args[0], ui_text(raw), *args[2:])
        super().addItem(*args)

    def setItemText(self, index: int, text: str):
        if 0 <= index < len(self._i18n_raw_items):
            self._i18n_raw_items[index] = text
        shown = text if getattr(self, "_i18n_verbatim", False) else ui_text(text)
        super().setItemText(index, shown)

    def setToolTip(self, text):
        if isinstance(text, str):
            self._i18n_raw_tip = text
            text = ui_text(text)
        super().setToolTip(text)

    def refresh_i18n(self):
        if not getattr(self, "_i18n_verbatim", False):
            for idx, raw in enumerate(self._i18n_raw_items):
                if idx < self.count():
                    super().setItemText(idx, ui_text(raw))
        if self._i18n_raw_tip is not None:
            super().setToolTip(ui_text(self._i18n_raw_tip))


class QDialog(_Qt.QDialog):
    def __init__(self, *args, **kwargs):
        self._i18n_raw_title: str | None = None
        super().__init__(*args, **kwargs)

    def setWindowTitle(self, title):
        if isinstance(title, str):
            self._i18n_raw_title = title
            title = ui_text(title)
        super().setWindowTitle(title)

    def refresh_i18n(self):
        if self._i18n_raw_title is not None:
            super().setWindowTitle(ui_text(self._i18n_raw_title))


class QMainWindow(_Qt.QMainWindow):
    def __init__(self, *args, **kwargs):
        self._i18n_raw_title: str | None = None
        super().__init__(*args, **kwargs)

    def setWindowTitle(self, title):
        if isinstance(title, str):
            self._i18n_raw_title = title
            title = ui_text(title)
        super().setWindowTitle(title)

    def refresh_i18n(self):
        if self._i18n_raw_title is not None:
            super().setWindowTitle(ui_text(self._i18n_raw_title))


def refresh_all_qt_i18n() -> None:
    """Re-translate all live localized Qt widgets immediately after switching language."""
    app = _Qt.QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        fn = getattr(w, "refresh_i18n", None)
        if callable(fn):
            try:
                fn()
            except RuntimeError:
                pass

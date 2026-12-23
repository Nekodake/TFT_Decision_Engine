"""Localize view text without modifying input fields, OCR or model values."""
from PySide6 import QtWidgets as Qt
from ..tw_text import ui_text


class _Text:
    def __init__(self, *args, **kwargs):
        if args and isinstance(args[0], str):
            args = (ui_text(args[0]), *args[1:])
        super().__init__(*args, **kwargs)

    def setText(self, text):
        super().setText(ui_text(text))

    def setToolTip(self, text):
        super().setToolTip(ui_text(text))


class QLabel(_Text, Qt.QLabel):
    @classmethod
    def verbatim(cls, text):
        label = cls()
        Qt.QLabel.setText(label, text)
        return label


class QPushButton(_Text, Qt.QPushButton):
    pass


class QCheckBox(_Text, Qt.QCheckBox):
    pass


class QDialog(Qt.QDialog):
    def setWindowTitle(self, text):
        super().setWindowTitle(ui_text(text))


class QLineEdit(Qt.QLineEdit):
    def setPlaceholderText(self, text):
        super().setPlaceholderText(ui_text(text))

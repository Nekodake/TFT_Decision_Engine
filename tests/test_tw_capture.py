from unittest.mock import Mock, patch

import pytest

from tft_assistant import capture
from tft_assistant.qt_ui.app import QtApp


@pytest.mark.parametrize('trigger', ['auto', 'hotkey', 'overlay'])
def test_no_hide_for_standalone_scan(trigger):
    win = Mock(closed=False, session=None, board_scan_busy=False, recording_mode=False, capture_inflight=False)
    win.overlay.excluded_from_capture = False
    target = capture.Window(10, 'TFT', 2560, 1440, True)
    catalog = object()
    with patch.object(capture, 'is_foreground', return_value=True):
        QtApp._capture_board_visible(win, target, catalog, trigger)
    win.overlay.hide_overlay.assert_not_called()
    win._start_board_scan.assert_called_once_with(None, catalog, restore=False, trigger=trigger, target=target)
    assert not win.capture_inflight


def test_drop_frame_when_losing_focus():
    stream = capture.GameFrames()
    target = capture.Window(10, 'TFT', 2560, 1440, True)
    with patch.object(capture, 'is_foreground', side_effect=[True, False]), \
            patch.object(stream, 'grab', return_value=Mock(size=(2560, 1440))), \
            patch.object(stream, 'close') as close:
        with pytest.raises(ValueError, match='切出'):
            stream.foreground_frame(target)
        close.assert_called_once()

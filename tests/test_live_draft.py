import queue
from unittest.mock import MagicMock

import numpy as np

import main as app_main
from PyQt6.QtWidgets import QApplication
from subtitle_overlay import _DraftLabel


_QAPP = None


def _ensure_qapp():
    global _QAPP
    app = QApplication.instance()
    if app is None:
        _QAPP = QApplication([])
        app = _QAPP
    return app


def test_draft_label_normalizes_and_elides_left():
    _app = _ensure_qapp()
    label = _DraftLabel()
    label.resize(120, 18)

    label.set_draft_text("  これは\nとても長い  テストの日本語文章です  ")
    assert label._full_text == "これは とても長い テストの日本語文章です"
    assert label.text().startswith("…") or label.text().startswith("⋯")
    assert "文章です" in label.text()

    label.set_draft_text("")
    assert label.text() == ""


def test_draft_enqueue_and_priority_yield():
    app = app_main.LiveTranslateApp.__new__(app_main.LiveTranslateApp)
    app._asr_queue = queue.Queue(maxsize=16)

    # Draft is skipped if queue already has higher-priority work
    app._enqueue_asr("vad_flush", np.zeros(1600, dtype=np.float32))
    app._enqueue_asr("draft", None)
    assert app._asr_queue.qsize() == 1

    # Priority drain discards drafts and keeps vad_flush items in order
    app._asr_queue.put(("draft", None))
    app._asr_queue.put(("vad_flush", "seg2"))
    app._asr_queue.put(("draft", None))
    assert app._drain_draft_yields_to_higher_priority() is True
    items = []
    while not app._asr_queue.empty():
        items.append(app._asr_queue.get_nowait())
    assert [x[0] for x in items] == ["vad_flush", "vad_flush"]


def test_do_draft_asr_updates_overlay_only_and_skips_stale():
    import threading

    app = app_main.LiveTranslateApp.__new__(app_main.LiveTranslateApp)
    app._live_draft_enabled = True
    app._paused = False
    app._running = True
    app._vad_lock = threading.Lock()
    app._asr_queue = queue.Queue(maxsize=16)
    app._interim_pending = ""
    app._interim_committed_tail = ""
    app._panel = None
    app._overlay = MagicMock()
    app._transcript = MagicMock()
    app._tl_executor = MagicMock()

    app._vad = MagicMock()
    app._vad._is_speaking = True
    app._vad.peek_buffer.return_value = (np.zeros(16000, dtype=np.float32), 1.0)
    app._run_asr = MagicMock(return_value=({"text": "りめちゃん元気？", "language": "ja"}, 180.0))

    res = app._do_draft_asr()
    assert res == "りめちゃん元気？"
    app._overlay.update_draft.assert_called_once_with("りめちゃん元気？")
    app._transcript.write_original.assert_not_called()
    app._tl_executor.submit.assert_not_called()

    # If speech ended while ASR was running, discard stale draft
    app._overlay.reset_mock()
    def _finish_speaking(*args, **kwargs):
        app._vad._is_speaking = False
        return ({"text": "古い草稿", "language": "ja"}, 180.0)

    app._vad._is_speaking = True
    app._run_asr = MagicMock(side_effect=_finish_speaking)
    assert app._do_draft_asr() == ""
    app._overlay.update_draft.assert_not_called()

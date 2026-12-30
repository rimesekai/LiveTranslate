import sys
from pathlib import Path
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from PyQt6.QtWidgets import QApplication

import sync_glossary
from translator import (
    LIVE_PRESET_META,
    PROMPT_PRESETS,
    PROMPT_PRESET_ORDER,
    Translator,
    format_prompt_with_topic,
)

_QAPP = None


def _ensure_qapp():
    global _QAPP
    app = QApplication.instance()
    if app is None:
        _QAPP = QApplication([])
        app = _QAPP
    return app


def test_live_presets_loaded_and_compact():
    expected = {
        "kamitsubaki_all",
        "kamitsubaki_kaf",
        "kamitsubaki_rime",
        "kamitsubaki_guirime",
        "kamitsubaki_isekai",
        "kamitsubaki_haru",
        "kamitsubaki_koko",
    }
    assert expected.issubset(set(PROMPT_PRESETS.keys()))
    assert expected.issubset(set(PROMPT_PRESET_ORDER))
    assert len(LIVE_PRESET_META) == 7

    for key in (
        "kamitsubaki_kaf",
        "kamitsubaki_rime",
        "kamitsubaki_isekai",
        "kamitsubaki_haru",
        "kamitsubaki_koko",
    ):
        assert 500 <= len(PROMPT_PRESETS[key]) <= 1000, f"{key} too long: {len(PROMPT_PRESETS[key])}"
    assert 700 <= len(PROMPT_PRESETS["kamitsubaki_guirime"]) <= 1200


def test_format_prompt_with_topic_safe_with_braces():
    base = "Translate {source_lang} into {target_lang}."
    assert format_prompt_with_topic(base, "") == base
    assert format_prompt_with_topic(base, "   \n  ") == base

    out = format_prompt_with_topic(base, "理芽×Guiano {vol.23} 新年回")
    assert "本场直播背景" in out
    assert "理芽×Guiano {vol.23} 新年回" in out


def test_translator_topic_preserves_history_and_clones():
    tl = Translator(
        api_base="http://127.0.0.1:11434/v1",
        api_key="dummy",
        model="dummy-model",
        system_prompt="Translate {source_lang} to {target_lang}.",
        stream_topic="花谱二郎料理回 {测试}",
    )
    tl.set_context_turns(3)
    tl._append_history("花譜ちゃん", "花谱酱")

    p1 = tl._build_system_prompt("ja")
    assert "Japanese" in p1
    assert "花谱二郎料理回 {测试}" in p1

    tl.set_stream_topic("理芽×Guiano电台")
    assert len(tl._history) == 1
    p2 = tl._build_system_prompt("ja")
    assert "理芽×Guiano电台" in p2
    assert "花谱二郎料理回" not in p2

    cloned = tl.with_target_language("en")
    assert cloned.stream_topic == "理芽×Guiano电台"
    assert "理芽×Guiano电台" in cloned._build_system_prompt("ja")


def test_sync_glossary_table_parser():
    md = """
## 1. 高频 ASR 误听还原表
| 常见 ASR 误听 / 乱码 | 正确日文原词 | 中文固定译名 | 触发场景与说明 |
| --- | --- | --- | --- |
| `花粉` | `花譜` | 花谱 | 测试 |
| `みにじょうさん` | `ミニ情緒さん` | 迷你情绪 | 娃娃 |

---
## 2. 其他
"""
    rows = sync_glossary.parse_asr_table(md)
    assert len(rows) == 2
    missing = sync_glossary.verify_source_coverage(
        {"asr_table_checks": {"kaf": ["花譜", "不存在词"], "isekai": ["ミニ情緒さん"]}},
        rows,
    )
    assert missing == ["kaf:不存在词"]


def test_control_panel_presets_and_topic_persistence():
    _ensure_qapp()
    from control_panel import ControlPanel

    config = {
        "asr": {"engine": "whisper", "model_size": "base", "language": "ja", "device": "cuda"},
        "vad": {"mode": "silero", "threshold": 0.5, "min_speech_duration": 1.0, "max_speech_duration": 10.0, "silence_mode": "fixed", "silence_duration": 0.9},
        "translation": {
            "api_base": "http://127.0.0.1:11434/v1",
            "api_key": "ollama",
            "model": "dummy",
            "target_language": "zh",
            "max_tokens": 256,
            "temperature": 0.3,
            "streaming": True,
            "context_window": 5,
            "system_prompt": PROMPT_PRESETS["kamitsubaki_all"],
        },
        "audio": {"device": None},
        "overlay": {},
    }
    saved = {
        "ui_lang": "zh",
        "system_prompt": PROMPT_PRESETS["kamitsubaki_all"],
        "prompt_preset": "kamitsubaki_all",
        "stream_topic": "旧主题：测试直播",
        "models": [
            {
                "name": "Dummy",
                "api_base": "http://127.0.0.1:11434/v1",
                "api_key": "ollama",
                "model": "dummy",
                "proxy": "none",
                "thinking_style": "openai",
                "context_turns": 5,
            }
        ],
        "active_model": 0,
    }
    with patch("control_panel._save_settings"):
        panel = ControlPanel(config, saved_settings=dict(saved))
        assert panel._prompt_preset.count() == 12  # 4 built-in + 7 kamitsubaki + 1 custom
        assert panel._prompt_preset.currentData() == "kamitsubaki_all"
        assert panel._topic_edit.toPlainText() == "旧主题：测试直播"

        emitted_models = []
        emitted_topics = []
        panel.model_changed.connect(emitted_models.append)
        panel.topic_changed.connect(emitted_topics.append)

        # Switch preset -> must keep stream_topic and emit model_changed once
        idx_gui = panel._prompt_preset.findData("kamitsubaki_guirime")
        assert idx_gui >= 0
        panel._prompt_preset.setCurrentIndex(idx_gui)
        assert panel._current_settings["prompt_preset"] == "kamitsubaki_guirime"
        assert panel._topic_edit.toPlainText() == "旧主题：测试直播"
        assert panel._current_settings["stream_topic"] == "旧主题：测试直播"
        assert len(emitted_models) == 1

        # Clear topic button -> clears topic and emits topic_changed("")
        panel._clear_topic_btn.click()
        assert panel._topic_edit.toPlainText() == ""
        assert panel._current_settings["stream_topic"] == ""
        assert emitted_topics == [""]
        panel.close()


if __name__ == "__main__":
    test_live_presets_loaded_and_compact()
    test_format_prompt_with_topic_safe_with_braces()
    test_translator_topic_preserves_history_and_clones()
    test_sync_glossary_table_parser()
    test_control_panel_presets_and_topic_persistence()
    print("ALL 5 TESTS PASSED")

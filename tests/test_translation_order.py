from concurrent.futures import ThreadPoolExecutor
import time
from unittest.mock import MagicMock

import main as app_main
from translator import Translator


def test_translator_with_target_language_initializes_lock():
    tl = Translator(
        api_base="http://127.0.0.1:11434/v1",
        api_key="dummy",
        model="dummy-model",
    )
    cloned = tl.with_target_language("en")
    assert hasattr(cloned, "_state_lock")
    cloned.set_context_turns(3)
    cloned._append_history("こんにちは", "Hello")
    assert "Hello" in cloned._format_context()


def test_primary_translation_executor_preserves_order():
    app = app_main.LiveTranslateApp.__new__(app_main.LiveTranslateApp)
    app._primary_tl_executor = ThreadPoolExecutor(max_workers=1)
    app._tl_executor = ThreadPoolExecutor(max_workers=4)
    app._overlay = None
    app._subwin = None
    app._transcript = MagicMock()
    app._translate_count = 0
    app._asr_count = 0
    app._total_prompt_tokens = 0
    app._total_completion_tokens = 0
    app._input_price = 0.0
    app._output_price = 0.0

    call_order = []

    class FakeTranslator:
        last_usage = (10, 5)

        def translate_iter(self, text, source_lang):
            if text == "first":
                time.sleep(0.05)
            call_order.append(text)
            yield f"zh:{text}"

    app._translator = FakeTranslator()

    f1 = app._primary_tl_executor.submit(app._translate_async, 1, "first", "ja")
    f2 = app._primary_tl_executor.submit(app._translate_async, 2, "second", "ja")
    f1.result(timeout=5)
    f2.result(timeout=5)

    app._primary_tl_executor.shutdown(wait=True)
    app._tl_executor.shutdown(wait=True)

    assert call_order == ["first", "second"]
    assert app._translate_count == 2

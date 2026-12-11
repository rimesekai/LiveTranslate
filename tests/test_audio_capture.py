import sys
import time
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

import audio_capture as ac


class _FakeStream:
    def __init__(self, active=True, stopped=False, avail=0, read_bytes=b""):
        self.active = active
        self.stopped = stopped
        self.avail = avail
        self.read_bytes = read_bytes
        self.closed = False
        self.events = []

    def is_active(self):
        return self.active

    def is_stopped(self):
        return self.stopped

    def get_read_available(self):
        return self.avail

    def read(self, n, exception_on_overflow=False):
        return self.read_bytes

    def stop_stream(self):
        self.stopped = True
        self.active = False
        self.events.append("stop")

    def close(self):
        self.closed = True
        self.events.append("close")


class _FakePyAudio:
    instances = []
    lifecycle_log = []

    def __init__(self, devices=None, default_out=0, default_in=-1, fail_open=False):
        self._devices = devices or [
            {
                "index": 0,
                "hostApi": 0,
                "name": "扬声器 (FiiO KA13)",
                "maxOutputChannels": 2,
                "maxInputChannels": 0,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": False,
            },
            {
                "index": 1,
                "hostApi": 0,
                "name": "扬声器 (FiiO KA13) [Loopback]",
                "maxOutputChannels": 0,
                "maxInputChannels": 2,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
        ]
        self._default_out = default_out
        self._default_in = default_in
        self._fail_open = fail_open
        self.terminated = False
        self.opened_streams = []
        _FakePyAudio.instances.append(self)

    def get_host_api_count(self):
        return 1

    def get_host_api_info_by_index(self, i):
        return {
            "index": 0,
            "name": "Windows WASAPI",
            "defaultOutputDevice": self._default_out,
            "defaultInputDevice": self._default_in,
        }

    def get_device_count(self):
        return len(self._devices)

    def get_device_info_by_index(self, idx):
        return self._devices[idx]

    def open(self, **kwargs):
        if self._fail_open:
            raise OSError("Device busy during hotplug")
        stream = _FakeStream()
        self.opened_streams.append((kwargs["input_device_index"], stream))
        return stream

    def terminate(self):
        self.terminated = True
        _FakePyAudio.lifecycle_log.append("terminate")


class TestAudioCaptureHotplug(unittest.TestCase):
    def setUp(self):
        _FakePyAudio.instances.clear()
        _FakePyAudio.lifecycle_log.clear()

    def test_list_devices_uses_core_audio_without_touching_portaudio(self):
        with (
            patch.object(
                ac,
                "list_active_endpoints",
                side_effect=lambda flow: (
                    [("id1", "扬声器 (FiiO KA13)"), ("id2", "扬声器 (Realtek(R) Audio)")]
                    if flow == ac._E_RENDER
                    else [("mic1", "麦克风 (USB)")]
                ),
            ),
            patch.object(ac.pyaudio, "PyAudio", side_effect=AssertionError("Should not invoke PyAudio")),
        ):
            self.assertEqual(
                ac.list_output_devices(),
                ["扬声器 (FiiO KA13)", "扬声器 (Realtek(R) Audio)"],
            )
            self.assertEqual(ac.list_input_devices(), ["麦克风 (USB)"])

    def test_restart_stream_closes_both_streams_before_terminate(self):
        events = []

        class _TrackedStream(_FakeStream):
            def __init__(self, tag):
                super().__init__()
                self._tag = tag

            def close(self):
                super().close()
                events.append(f"close_{self._tag}")

        class _TrackedPA(_FakePyAudio):
            def terminate(self):
                super().terminate()
                events.append("terminate_pa")

        cap = ac.AudioCapture(sample_rate=16000, chunk_duration=0.032)
        cap._pa = _TrackedPA()
        cap._stream = _TrackedStream("loopback")
        cap._mic_stream = _TrackedStream("mic")
        cap._mic_device_name = "__default__"
        cap.audio_queue.put((np.zeros(512, dtype=np.float32), None))
        cap._mic_buf = np.ones(128, dtype=np.float32)

        devices = [
            {
                "index": 0,
                "hostApi": 0,
                "name": "扬声器 (FiiO KA13)",
                "maxOutputChannels": 2,
                "maxInputChannels": 0,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": False,
            },
            {
                "index": 1,
                "hostApi": 0,
                "name": "扬声器 (FiiO KA13) [Loopback]",
                "maxOutputChannels": 0,
                "maxInputChannels": 2,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
            {
                "index": 2,
                "hostApi": 0,
                "name": "麦克风 (USB)",
                "maxOutputChannels": 0,
                "maxInputChannels": 1,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": False,
            },
        ]

        with (
            patch.object(
                ac.pyaudio,
                "PyAudio",
                side_effect=lambda: _TrackedPA(devices=devices, default_out=0, default_in=2),
            ),
            patch.object(
                ac,
                "query_default_endpoint",
                side_effect=lambda flow: (
                    ("{render-1}", "扬声器 (FiiO KA13)")
                    if flow == ac._E_RENDER
                    else ("{capture-1}", "麦克风 (USB)")
                ),
            ),
        ):
            cap._restart_stream("unit test")

        self.assertLess(events.index("close_loopback"), events.index("terminate_pa"))
        self.assertLess(events.index("close_mic"), events.index("terminate_pa"))
        self.assertTrue(cap.audio_queue.empty())
        self.assertEqual(len(cap._mic_buf), 0)
        self.assertEqual(cap._current_endpoint_id, "{render-1}")
        self.assertEqual(cap._mic_endpoint_id, "{capture-1}")
        self.assertIsNotNone(cap._stream)
        self.assertIsNotNone(cap._mic_stream)

    def test_hotplug_callbacks_handle_default_switch_and_same_port_replug(self):
        cap = ac.AudioCapture(device=None, sample_rate=16000, chunk_duration=0.032)
        cap._current_endpoint_id = "{render-ka13}"
        cap._stream = _FakeStream()

        # Communications role change must be ignored
        cap._on_core_audio_default_changed(ac._E_RENDER, 2, "{render-comm}")
        self.assertIsNone(cap._hotplug_loopback_due)

        # Console default change schedules loopback restart
        cap._on_core_audio_default_changed(ac._E_RENDER, ac._E_CONSOLE, "{render-realtek}")
        self.assertIsNotNone(cap._hotplug_loopback_due)

        # Clear and verify same-port unplug/replug (same endpoint ID) triggers restart
        cap._hotplug_loopback_due = None
        cap._on_core_audio_device_state_changed("{render-ka13}", ac._DEVICE_STATE_ACTIVE)
        self.assertIsNotNone(cap._hotplug_loopback_due)

        # Unrelated endpoint change while healthy must NOT restart loopback
        cap._hotplug_loopback_due = None
        cap._on_core_audio_device_state_changed("{render-unrelated}", ac._DEVICE_STATE_ACTIVE)
        self.assertIsNone(cap._hotplug_loopback_due)

    def test_fallback_check_detects_default_endpoint_change_by_id_and_name(self):
        cap = ac.AudioCapture(device=None, sample_rate=16000, chunk_duration=0.032)
        cap._current_output_name = "扬声器 (2- FiiO KA13)"
        cap._current_endpoint_id = "{render-old}"

        with patch.object(
            ac, "query_default_endpoint", return_value=("{render-new}", "扬声器 (FiiO KA13)")
        ):
            reason = cap._check_devices_fallback()
        self.assertEqual(reason, "default output changed")

        # Same endpoint ID -> no restart
        with patch.object(
            ac, "query_default_endpoint", return_value=("{render-old}", "扬声器 (2- FiiO KA13)")
        ):
            self.assertIsNone(cap._check_devices_fallback())

    def test_read_loop_recovers_from_dead_stream_and_transient_open_failure(self):
        cap = ac.AudioCapture(device=None, sample_rate=16000, chunk_duration=0.032)
        # First stream reports inactive (simulating invalidated WASAPI loopback)
        cap._stream = _FakeStream(active=False, stopped=True)
        cap._pa = _FakePyAudio()
        cap._running = True

        # First restart attempt fails transiently (USB DAC still initializing);
        # second restart attempt succeeds.
        attempts = [0]

        def _make_pa():
            attempts[0] += 1
            return _FakePyAudio(fail_open=(attempts[0] == 1))

        class _NoopMonitor:
            def __init__(self, **kwargs):
                pass

            def start(self):
                return True

            def stop(self):
                pass

        with (
            patch.object(ac, "_AudioDeviceNotificationMonitor", _NoopMonitor),
            patch.object(ac, "HOTPLUG_DEBOUNCE_SEC", 0.02),
            patch.object(ac, "STREAM_RETRY_MIN_SEC", 0.05),
            patch.object(ac, "STREAM_RETRY_MAX_SEC", 0.1),
            patch.object(ac.pyaudio, "PyAudio", side_effect=_make_pa),
            patch.object(
                ac,
                "query_default_endpoint",
                return_value=("{render-ka13}", "扬声器 (FiiO KA13)"),
            ),
        ):
            t = ac.threading.Thread(target=cap._read_loop, daemon=True)
            t.start()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if attempts[0] >= 2 and cap._stream is not None and cap._stream.is_active():
                    break
                time.sleep(0.02)
            cap._running = False
            t.join(timeout=2.0)

        self.assertGreaterEqual(attempts[0], 2)
        self.assertIsNotNone(cap._stream)
        self.assertTrue(cap._stream.is_active())
        self.assertEqual(cap._current_output_name, "扬声器 (FiiO KA13)")

    def test_requested_specific_device_reattaches_when_reconnected(self):
        cap = ac.AudioCapture(
            device="扬声器 (FiiO KA13)", sample_rate=16000, chunk_duration=0.032
        )
        # Currently only Realtek is present -> falls back and marks _matched_requested_device = False
        realtek_only = [
            {
                "index": 0,
                "hostApi": 0,
                "name": "扬声器 (Realtek(R) Audio)",
                "maxOutputChannels": 2,
                "maxInputChannels": 0,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": False,
            },
            {
                "index": 1,
                "hostApi": 0,
                "name": "扬声器 (Realtek(R) Audio) [Loopback]",
                "maxOutputChannels": 0,
                "maxInputChannels": 2,
                "defaultSampleRate": 48000.0,
                "isLoopbackDevice": True,
            },
        ]
        cap._pa = _FakePyAudio(devices=realtek_only, default_out=0)
        with patch.object(
            ac,
            "list_active_endpoints",
            return_value=[("{realtek}", "扬声器 (Realtek(R) Audio)")],
        ):
            cap._open_stream()
        self.assertFalse(cap._matched_requested_device)

        # Now FiiO KA13 comes back active -> callback & fallback check both trigger re-attach
        cap._on_core_audio_device_state_changed("{ka13}", ac._DEVICE_STATE_ACTIVE)
        self.assertIsNotNone(cap._hotplug_loopback_due)

        with patch.object(
            ac,
            "list_active_endpoints",
            return_value=[
                ("{realtek}", "扬声器 (Realtek(R) Audio)"),
                ("{ka13}", "扬声器 (FiiO KA13)"),
            ],
        ):
            self.assertEqual(
                cap._check_devices_fallback(), "requested output reconnected"
            )

    def test_control_panel_refresh_preserves_selection_without_autosave(self):
        from PyQt6.QtWidgets import QApplication, QComboBox
        from control_panel import ControlPanel

        app = QApplication.instance() or QApplication([])
        _ = app
        panel = ControlPanel.__new__(ControlPanel)
        panel._audio_device = QComboBox()
        panel._audio_device.addItems(["Disabled", "System Default", "Old Unplugged DAC"])
        panel._audio_device.setCurrentIndex(2)
        panel._mic_device = QComboBox()
        panel._mic_device.addItems(["Disabled", "System Default"])
        panel._mic_device.setCurrentIndex(1)

        changed_calls = []
        panel._audio_device.currentIndexChanged.connect(
            lambda idx: changed_calls.append(("audio", idx))
        )
        panel._mic_device.currentIndexChanged.connect(
            lambda idx: changed_calls.append(("mic", idx))
        )

        with (
            patch.object(ac, "list_output_devices", return_value=["扬声器 (FiiO KA13)", "扬声器 (Realtek(R) Audio)"]),
            patch.object(ac, "list_input_devices", return_value=["麦克风 (USB)"]),
        ):
            panel._refresh_audio_devices()

        self.assertEqual(changed_calls, [])
        self.assertEqual(panel._audio_device.currentText(), "Old Unplugged DAC")
        self.assertIn("扬声器 (FiiO KA13)", [panel._audio_device.itemText(i) for i in range(panel._audio_device.count())])
        self.assertEqual(panel._mic_device.currentIndex(), 1)
        self.assertIn("麦克风 (USB)", [panel._mic_device.itemText(i) for i in range(panel._mic_device.count())])

    @unittest.skipUnless(sys.platform == "win32", "Windows-only live Core Audio smoke test")
    def test_live_windows_core_audio_and_capture_smoke(self):
        ep_id, ep_name = ac.query_default_endpoint(ac._E_RENDER)
        outputs = ac.list_output_devices()
        self.assertTrue(outputs, "Expected at least one active output device on Windows")
        self.assertIsNotNone(ep_id)
        self.assertIsNotNone(ep_name)
        self.assertIn(ep_name, outputs)

        cap = ac.AudioCapture(device=None, sample_rate=16000, chunk_duration=0.032)
        cap.start()
        try:
            self.assertIsNotNone(cap._stream)
            self.assertTrue(cap._stream.is_active())
            self.assertEqual(cap._current_endpoint_id, ep_id)
            self.assertEqual(cap._current_output_name, ep_name)
            # Trigger a real runtime restart and confirm recovery
            cap._restart_stream("live smoke test")
            self.assertIsNotNone(cap._stream)
            self.assertTrue(cap._stream.is_active())
            self.assertEqual(cap._current_endpoint_id, ep_id)
            time.sleep(0.1)
        finally:
            cap.stop()
        self.assertIsNone(cap._stream)
        self.assertIsNone(cap._pa)


if __name__ == "__main__":
    unittest.main()

"""自定义失败重试次数：配置校验、引擎高上限重试及多页面双向同步回归。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

from fishing_assistant.config import (
    AppConfig,
    RECOVERY_ATTEMPT_LIMIT_MAX,
    RECOVERY_ATTEMPT_LIMIT_MIN,
    RUNTIME_ERROR_RETRY_MAX,
    RUNTIME_ERROR_RETRY_MIN,
    load_config,
    normalize_recovery_attempt_limit,
    normalize_runtime_error_retry_count,
    save_config,
)
from fishing_assistant.desktop.main_window import MainWindow
from fishing_assistant.desktop.widgets import ScrollSafeSpinBox
from fishing_assistant.engine import (
    EventKind,
    FishingEngine,
    IconColorSignals,
    IconState,
)
from fishing_assistant.features.fishing_history.store import FishingHistorySummary


class RetryLimitsConfigTests(unittest.TestCase):
    def test_custom_limits_above_twenty_survive_save_and_reload(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fishing_config.json"
            with patch("fishing_assistant.config.CONFIG_PATH", path):
                for runtime_retry, recovery_limit in (
                    (0, 1),
                    (25, 30),
                    (500, 1200),
                    (RUNTIME_ERROR_RETRY_MAX, RECOVERY_ATTEMPT_LIMIT_MAX),
                ):
                    with self.subTest(
                        runtime_retry=runtime_retry,
                        recovery_limit=recovery_limit,
                    ):
                        save_config(
                            AppConfig(
                                runtime_error_retry_count=runtime_retry,
                                recovery_attempt_limit=recovery_limit,
                                recognition_backend="pixel",
                            )
                        )
                        loaded = load_config()
                        self.assertEqual(
                            loaded.runtime_error_retry_count, runtime_retry
                        )
                        self.assertEqual(
                            loaded.recovery_attempt_limit, recovery_limit
                        )
                        self.assertEqual(loaded.recognition_backend, "pixel")

    def test_out_of_range_values_are_clamped_and_invalid_values_fall_back(
        self,
    ) -> None:
        self.assertEqual(normalize_runtime_error_retry_count(-10), 0)
        self.assertEqual(
            normalize_runtime_error_retry_count(50000), RUNTIME_ERROR_RETRY_MAX
        )
        self.assertEqual(normalize_recovery_attempt_limit(0), 1)
        self.assertEqual(normalize_recovery_attempt_limit(-3), 1)
        self.assertEqual(
            normalize_recovery_attempt_limit(50000), RECOVERY_ATTEMPT_LIMIT_MAX
        )

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fishing_config.json"
            with patch("fishing_assistant.config.CONFIG_PATH", path):
                for invalid in (None, "", "abc", [], {}, True, False):
                    path.write_text(
                        json.dumps(
                            {
                                "schema_version": 22,
                                "runtime_error_retry_count": invalid,
                                "recovery_attempt_limit": invalid,
                                "voice_alerts_enabled": False,
                            }
                        ),
                        encoding="utf-8",
                    )
                    loaded = load_config()
                    self.assertEqual(loaded.runtime_error_retry_count, 5)
                    self.assertEqual(loaded.recovery_attempt_limit, 5)
                    self.assertFalse(loaded.voice_alerts_enabled)

                path.write_text(
                    '{"schema_version": 22, "runtime_error_retry_count": 1e309, '
                    '"recovery_attempt_limit": 1e309, "voice_alerts_enabled": false}',
                    encoding="utf-8",
                )
                loaded = load_config()
                self.assertEqual(loaded.runtime_error_retry_count, 5)
                self.assertEqual(loaded.recovery_attempt_limit, 5)
                self.assertFalse(loaded.voice_alerts_enabled)


class RetryLimitsEngineTests(unittest.TestCase):
    def test_update_config_normalizes_and_saves_custom_retry_limits(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fishing_config.json"
            with patch("fishing_assistant.config.CONFIG_PATH", path), patch(
                "fishing_assistant.engine.load_config", return_value=AppConfig()
            ):
                engine = FishingEngine()
                updated = engine.update_config(
                    runtime_error_retry_count=250,
                    recovery_attempt_limit=180,
                )
                self.assertEqual(updated.runtime_error_retry_count, 250)
                self.assertEqual(updated.recovery_attempt_limit, 180)
                clamped = engine.update_config(
                    runtime_error_retry_count=99999,
                    recovery_attempt_limit=0,
                )
                self.assertEqual(
                    clamped.runtime_error_retry_count, RUNTIME_ERROR_RETRY_MAX
                )
                self.assertEqual(
                    clamped.recovery_attempt_limit, RECOVERY_ATTEMPT_LIMIT_MIN
                )

    def test_monitor_loop_honors_custom_retry_limit_above_twenty(self) -> None:
        events = []
        engine = FishingEngine()
        engine._config = AppConfig(  # type: ignore[attr-defined]
            capture_mode="window",
            window_backend="ok",
            target_button_offset=(1600, 860),
            runtime_error_retry_count=25,
            poll_interval_ms=0,
        )
        engine._enabled.set()  # type: ignore[attr-defined]

        def collect(event) -> None:
            events.append(event)
            if event.kind == EventKind.ERROR:
                engine._shutdown.set()  # type: ignore[attr-defined]

        engine.set_event_callback(collect)
        with patch.object(
            engine, "_capture_frame", side_effect=RuntimeError("temporary")
        ) as capture, patch.object(
            engine, "_close_ok_window_backend"
        ) as close_backend, patch(
            "fishing_assistant.engine.time.sleep"
        ), patch(
            "fishing_assistant.engine.record_error"
        ):
            engine._monitor_loop()  # type: ignore[attr-defined]

        self.assertEqual(capture.call_count, 26)
        self.assertEqual(close_backend.call_count, 25)
        self.assertEqual(
            sum(event.kind == EventKind.WARNING for event in events), 25
        )
        self.assertFalse(engine.is_monitoring())
        self.assertTrue(
            any("已用完 25 次自动重试" in event.message for event in events)
        )

    def test_monitor_loop_handles_large_retry_count_without_backoff_overflow(
        self,
    ) -> None:
        events = []
        engine = FishingEngine()
        engine._config = AppConfig(  # type: ignore[attr-defined]
            capture_mode="window",
            window_backend="ok",
            target_button_offset=(1600, 860),
            runtime_error_retry_count=1050,
            poll_interval_ms=0,
        )
        engine._enabled.set()  # type: ignore[attr-defined]
        frame = np.zeros((186, 160, 3), dtype=np.uint8)
        signals = IconColorSignals(0, 0.0, 0.0, 0.0, 0.0, 0.0)
        attempts = 0

        def fail_then_recover(*_args, **_kwargs):
            nonlocal attempts
            attempts += 1
            if attempts <= 1030:
                raise RuntimeError("temporary")
            return frame

        def stop_on_recover(event) -> None:
            events.append(event)
            if event.kind == EventKind.SUCCESS and "已恢复" in event.message:
                engine._shutdown.set()  # type: ignore[attr-defined]

        engine.set_event_callback(stop_on_recover)
        with patch.object(
            engine, "_capture_frame", side_effect=fail_then_recover
        ), patch.object(engine, "_close_ok_window_backend"), patch.object(
            FishingEngine,
            "classify_frame_state",
            return_value=(IconState.NORMAL, signals),
        ), patch.object(
            engine, "_process_frame"
        ), patch(
            "fishing_assistant.engine.time.sleep"
        ) as sleep_mock:
            engine._monitor_loop()  # type: ignore[attr-defined]

        self.assertEqual(attempts, 1031)
        self.assertTrue(engine.is_monitoring())
        self.assertTrue(any("已恢复" in event.message for event in events))
        self.assertFalse(any(event.kind == EventKind.ERROR for event in events))
        retry_delays = [
            call.args[0]
            for call in sleep_mock.call_args_list
            if call.args and call.args[0] > 0
        ]
        self.assertEqual(
            max(retry_delays), FishingEngine.MONITOR_RETRY_MAX_DELAY_SECONDS
        )

    def test_recovery_attempt_limit_allows_values_above_twenty(self) -> None:
        config = AppConfig(
            recovery_attempt_limit=35,
            recovery_consecutive_frames=1,
            recovery_cooldown_ms=0,
            recovery_pause_ms=0,
        )
        events = []
        engine = FishingEngine(events.append)
        engine._enabled.set()  # type: ignore[attr-defined]
        engine._recovery_attempts_without_success = 20  # type: ignore[attr-defined]
        engine._last_recovery_at = 90.0  # type: ignore[attr-defined]

        with patch("fishing_assistant.engine.time.monotonic", return_value=100.0), patch.object(
            engine, "_recover_idle_state"
        ) as recover:
            engine._process_frame(365, config, IconState.IDLE_RECOVERY)

        recover.assert_called_once()
        self.assertTrue(engine.is_monitoring())

        engine._recovery_attempts_without_success = 35  # type: ignore[attr-defined]
        with patch("fishing_assistant.engine.time.monotonic", return_value=110.0), patch.object(
            engine, "_recover_idle_state"
        ) as recover_again, patch("fishing_assistant.engine.record_error"):
            engine._process_frame(365, config, IconState.IDLE_RECOVERY)

        recover_again.assert_not_called()
        self.assertFalse(engine.is_monitoring())
        errors = [event for event in events if event.kind == EventKind.ERROR]
        self.assertEqual(len(errors), 1)
        self.assertIn("连续移动恢复 35 次（上限 35 次）", errors[0].message)


class RetryLimitsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_retry_spinboxes_sync_across_pages_ignore_wheel_and_respect_themes(
        self,
    ) -> None:
        engine = MagicMock()
        engine.fishing_history_summary.return_value = FishingHistorySummary(
            0, 0, 0, 0, 0.0
        )
        engine.fishing_history_sessions.return_value = []
        config = [
            AppConfig(
                runtime_error_retry_count=50,
                recovery_attempt_limit=30,
                voice_alerts_enabled=False,
            )
        ]
        engine.config.side_effect = lambda: config[0].copy()

        def update(**changes):
            config[0] = config[0].copy(**changes)
            return config[0].copy()

        engine.update_config.side_effect = update
        for method in ("is_monitoring", "is_crafting", "is_paused"):
            getattr(engine, method).return_value = False

        with patch(
            "fishing_assistant.window_target.list_target_windows",
            return_value=[],
        ):
            window = MainWindow(engine)
        try:
            self.assertEqual(window.runtime_retry_spin.minimum(), RUNTIME_ERROR_RETRY_MIN)
            self.assertEqual(window.runtime_retry_spin.maximum(), RUNTIME_ERROR_RETRY_MAX)
            self.assertEqual(
                window.settings_runtime_retry_spin.minimum(), RUNTIME_ERROR_RETRY_MIN
            )
            self.assertEqual(
                window.settings_runtime_retry_spin.maximum(), RUNTIME_ERROR_RETRY_MAX
            )
            self.assertEqual(
                window.recovery_attempt_limit_spin.minimum(),
                RECOVERY_ATTEMPT_LIMIT_MIN,
            )
            self.assertEqual(
                window.recovery_attempt_limit_spin.maximum(),
                RECOVERY_ATTEMPT_LIMIT_MAX,
            )
            self.assertEqual(
                window.settings_recovery_limit_spin.minimum(),
                RECOVERY_ATTEMPT_LIMIT_MIN,
            )
            self.assertEqual(
                window.settings_recovery_limit_spin.maximum(),
                RECOVERY_ATTEMPT_LIMIT_MAX,
            )

            self.assertEqual(window.runtime_retry_spin.value(), 50)
            self.assertEqual(window.settings_runtime_retry_spin.value(), 50)
            self.assertEqual(window.recovery_attempt_limit_spin.value(), 30)
            self.assertEqual(window.settings_recovery_limit_spin.value(), 30)
            engine.update_config.assert_not_called()

            for spin in (
                window.runtime_retry_spin,
                window.settings_runtime_retry_spin,
                window.recovery_attempt_limit_spin,
                window.settings_recovery_limit_spin,
            ):
                self.assertIsInstance(spin, ScrollSafeSpinBox)

            # 设置 -> 常规 修改，同步到原页面并保存。
            window.settings_runtime_retry_spin.setValue(120)
            self.assertEqual(config[0].runtime_error_retry_count, 120)
            self.assertEqual(window.runtime_retry_spin.value(), 120)

            window.settings_recovery_limit_spin.setValue(88)
            self.assertEqual(config[0].recovery_attempt_limit, 88)
            self.assertEqual(window.recovery_attempt_limit_spin.value(), 88)

            # 原页面修改，同步回 设置 -> 常规 并保存。
            window.runtime_retry_spin.setValue(0)
            self.assertEqual(config[0].runtime_error_retry_count, 0)
            self.assertEqual(window.settings_runtime_retry_spin.value(), 0)

            window.recovery_attempt_limit_spin.setValue(250)
            self.assertEqual(config[0].recovery_attempt_limit, 250)
            self.assertEqual(window.settings_recovery_limit_spin.value(), 250)

            # 滚轮经过不误改数值，也不触发保存。
            window.resize(window.minimumWidth(), 680)
            window.show()
            window._select_page(4)
            window.stack.widget(4).select_section("general")
            for theme in ("day", "night"):
                window._apply_theme(theme)
                self.app.processEvents()
                self.assertTrue(window.settings_runtime_retry_spin.isVisibleTo(window))
                self.assertTrue(window.settings_recovery_limit_spin.isVisibleTo(window))
                self.assertEqual(
                    window.stack.widget(4)
                    .current_scroll()
                    .horizontalScrollBar()
                    .maximum(),
                    0,
                )
                for spin, expected in (
                    (window.settings_runtime_retry_spin, 0),
                    (window.settings_recovery_limit_spin, 250),
                ):
                    engine.update_config.reset_mock()
                    event = QWheelEvent(
                        QPointF(10, 10),
                        QPointF(10, 10),
                        QPoint(),
                        QPoint(0, 120),
                        Qt.MouseButton.NoButton,
                        Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase,
                        False,
                    )
                    QApplication.sendEvent(spin, event)
                    self.assertEqual(spin.value(), expected)
                    engine.update_config.assert_not_called()

            # 恢复推荐参数会把全部四个输入框重置为 5。
            window._restore_recommended_settings()
            self.assertEqual(config[0].runtime_error_retry_count, 5)
            self.assertEqual(config[0].recovery_attempt_limit, 5)
            self.assertEqual(window.runtime_retry_spin.value(), 5)
            self.assertEqual(window.settings_runtime_retry_spin.value(), 5)
            self.assertEqual(window.recovery_attempt_limit_spin.value(), 5)
            self.assertEqual(window.settings_recovery_limit_spin.value(), 5)

            for method in (
                "start",
                "start_crafting",
                "set_monitoring",
                "request_inventory_cleanup_test",
            ):
                getattr(engine, method).assert_not_called()
        finally:
            window.crafting_page.timer.stop()
            window.close()
            window.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()

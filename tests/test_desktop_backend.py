import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import openrouter_models
import windows_autopilot as engine
from desktop_backend import DesktopBridge
from desktop_voice import VoiceCancelled, VoiceError
from openrouter_models import normalize_catalog


class DesktopBridgeTests(unittest.TestCase):
    def test_overlay_receives_its_own_copy_of_events(self):
        bridge = DesktopBridge()

        bridge._emit({"type": "status", "status": "acting"})

        self.assertEqual(bridge.poll_events(), [{"type": "status", "status": "acting"}])
        self.assertEqual(
            bridge.poll_overlay_events(),
            [{"type": "status", "status": "acting"}],
        )
        self.assertEqual(bridge.poll_overlay_events(), [])

    def test_approval_decision_is_emitted_for_the_main_window(self):
        bridge = DesktopBridge()
        approval_event = threading.Event()
        bridge._pending_approval = {
            "id": "approval-id",
            "command": "Get-Process",
            "approved": False,
            "event": approval_event,
        }

        self.assertEqual(
            bridge.respond_to_approval("approval-id", True),
            {"ok": True},
        )

        self.assertEqual(
            bridge.poll_events(),
            [{"type": "approval_decided", "id": "approval-id", "approved": True}],
        )
        self.assertTrue(approval_event.is_set())

    def test_approval_levels_are_validated_and_reported(self):
        bridge = DesktopBridge()

        self.assertEqual(
            bridge.get_status()["approval_levels"],
            ["CAUTION", "DANGEROUS", "SAFE"],
        )
        self.assertFalse(bridge.set_approval_levels(["UNKNOWN"])["ok"])
        self.assertFalse(bridge.set_approval_levels([[]])["ok"])
        self.assertEqual(
            bridge.set_approval_levels(["DANGEROUS"]),
            {"ok": True},
        )
        self.assertEqual(bridge.get_status()["approval_levels"], ["DANGEROUS"])

    def test_model_is_validated_saved_and_cannot_change_while_busy(self):
        bridge = DesktopBridge()
        with patch("desktop_backend.save_model", return_value=True) as save_model:
            self.assertFalse(bridge.set_model("  ")["ok"])
            self.assertFalse(bridge.set_model("x" * 201)["ok"])
            self.assertEqual(bridge.set_model("  openrouter/free  "), {"ok": True})
            save_model.assert_called_once_with("openrouter/free")
            self.assertEqual(bridge.get_status()["model"], "openrouter/free")

            bridge._busy = True
            self.assertFalse(bridge.set_model("openrouter/auto")["ok"])
            self.assertEqual(bridge.get_status()["model"], "openrouter/free")
            save_model.assert_called_once_with("openrouter/free")

    def test_models_catalog_is_fetched_cached_and_filtered(self):
        sample = normalize_catalog({
            "data": [
                {
                    "id": "anthropic/claude-x",
                    "name": "Anthropic: Claude X",
                    "pricing": {"prompt": "0.000003", "completion": "0.000015"},
                    "context_length": 200000,
                    "architecture": {"input_modalities": ["text", "image"]},
                    "supported_parameters": ["tools", "reasoning"],
                },
                {
                    "id": "openai/gpt-free",
                    "name": "OpenAI: GPT Free",
                    "pricing": {"prompt": "0", "completion": "0"},
                    "context_length": 128000,
                    "architecture": {"input_modalities": ["text"]},
                    "supported_parameters": ["tools"],
                },
            ]
        })
        with tempfile.TemporaryDirectory() as directory:
            cache_file = Path(directory) / "models_cache.json"
            with patch("desktop_backend.MODEL_CATALOG_FILE", cache_file), patch(
                "openrouter_models.fetch_openrouter_catalog", return_value=sample
            ) as fetch:
                bridge = DesktopBridge()
                result = bridge.get_models(
                    query="claude",
                    capabilities=["tools", "vision"],
                    sort="input_price",
                    order="asc",
                )
                self.assertTrue(result["ok"])
                self.assertEqual(result["source"], "openrouter")
                self.assertEqual(result["count"], 1)
                self.assertEqual(result["total"], 2)
                self.assertEqual([model["id"] for model in result["models"]], ["anthropic/claude-x"])
                fetch.assert_called_once()

                cached = bridge.get_models(sort="input_price", order="asc")
                self.assertEqual(cached["source"], "cache")
                self.assertEqual(cached["count"], 2)
                self.assertEqual(cached["models"][0]["id"], "openai/gpt-free")
                fetch.assert_called_once()

                refreshed = bridge.get_models(refresh=True, free_only=True)
                self.assertEqual(refreshed["source"], "openrouter")
                self.assertEqual([model["id"] for model in refreshed["models"]], ["openai/gpt-free"])
                self.assertEqual(fetch.call_count, 2)

                invalid = bridge.get_models(sort="bogus")
                self.assertFalse(invalid["ok"])
                self.assertIn("Ordinamento", invalid["error"])

    def test_models_catalog_reports_network_failure_without_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_file = Path(directory) / "models_cache.json"
            with patch("desktop_backend.MODEL_CATALOG_FILE", cache_file), patch(
                "openrouter_models.fetch_openrouter_catalog",
                side_effect=openrouter_models.ModelCatalogError("rete assente"),
            ):
                bridge = DesktopBridge()
                result = bridge.get_models()
        self.assertFalse(result["ok"])
        self.assertEqual(result["models"], [])
        self.assertIn("rete assente", result["error"])

    def test_saved_model_is_loaded_on_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with patch("desktop_backend.MODEL_SETTINGS_FILE", settings_path):
                bridge = DesktopBridge()
                self.assertEqual(bridge.set_model("openrouter/auto"), {"ok": True})
                reloaded_bridge = DesktopBridge()
        self.assertEqual(reloaded_bridge.get_status()["model"], "openrouter/auto")

    def test_cancel_task_signals_worker_and_rejects_pending_approval(self):
        bridge = DesktopBridge()
        approval_event = threading.Event()
        bridge._busy = True
        bridge._cancel_event = threading.Event()
        bridge._pending_approval = {
            "id": "approval-id",
            "command": "Remove-Item test.txt",
            "approved": True,
            "event": approval_event,
        }

        self.assertEqual(bridge.cancel_task(), {"ok": True})
        self.assertTrue(bridge._cancel_event.is_set())
        self.assertTrue(approval_event.is_set())
        self.assertFalse(bridge._pending_approval["approved"])

        bridge._busy = False
        bridge._cancel_event = None
        self.assertFalse(bridge.cancel_task()["ok"])

    def test_rejecting_approval_keeps_shell_unexecuted(self):
        responses = [
            json.dumps({
                "message": "I can clear that.",
                "action": {
                    "type": "shell",
                    "command": "Clear-RecycleBin -Force",
                    "reason": "Empty the recycle bin",
                },
            }),
            json.dumps({"message": "Nothing was changed.", "action": None}),
        ]
        bridge = DesktopBridge()

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(engine, "call_openrouter", side_effect=responses):
                with patch.object(
                    engine,
                    "assess_command",
                    return_value=engine.RiskAssessment("CAUTION", ["Deletes files"]),
                ):
                    with patch.object(engine, "execute_shell_command") as execute:
                        with patch.object(engine, "add_to_history"):
                            result = bridge.start_task("Empty the recycle bin")
                        self.assertTrue(result["ok"])

                        events = self._wait_for_event(bridge, "approval")
                        approval = next(event for event in events if event["type"] == "approval")
                        self.assertEqual(approval["command"], "Clear-RecycleBin -Force")
                        self.assertEqual(bridge.respond_to_approval(approval["id"], False), {"ok": True})
                        self.assertFalse(bridge.respond_to_approval(approval["id"], True)["ok"])

                        events.extend(self._wait_for_event(bridge, "task_finished"))

                        execute.assert_not_called()
                        rejection = next(
                            event for event in events
                            if event["type"] == "command_result"
                        )
                        self.assertEqual(rejection["code"], 125)
                        self.assertFalse(bridge.get_status()["busy"])

    def test_screen_capture_waits_for_the_overlay_to_hide(self):
        bridge = DesktopBridge()
        bridge._overlay_seen_at = time.monotonic()
        threading.Timer(0.05, bridge.acknowledge_overlay_hidden).start()

        with patch("desktop_backend.OVERLAY_SETTLE_SECONDS", 0):
            bridge.begin_screen_capture()

        self.assertTrue(bridge._overlay_hidden.is_set())
        self.assertEqual(bridge.poll_events(), [{"type": "capture_starting"}])

    def test_screen_capture_does_not_wait_without_an_overlay(self):
        bridge = DesktopBridge()

        started = time.monotonic()
        bridge.begin_screen_capture()

        self.assertLess(time.monotonic() - started, 0.5)

    @staticmethod
    def _wait_for_event(bridge, event_type):
        deadline = time.monotonic() + 5
        collected = []
        while time.monotonic() < deadline:
            collected.extend(bridge.poll_events())
            if any(event["type"] == event_type for event in collected):
                return collected
            time.sleep(0.01)
        raise AssertionError(f"Timed out waiting for {event_type!r}: {collected!r}")


class ContinueFlowTests(unittest.TestCase):
    def test_continue_request_is_exposed_and_duplicate_clicks_are_rejected(self):
        bridge = DesktopBridge()
        continue_event = threading.Event()
        bridge._pending_continue = {
            "id": "continue-id",
            "event": continue_event,
            "accepted": False,
            "text": "Adesso apro Word.",
            "step": 2,
        }

        snapshot = bridge.get_conversation_snapshot()
        self.assertEqual(snapshot["continue"], {
            "id": "continue-id",
            "text": "Adesso apro Word.",
            "step": 2,
        })
        self.assertFalse(bridge.respond_to_continue("stale-id")["ok"])
        self.assertEqual(bridge.respond_to_continue("continue-id"), {"ok": True})
        self.assertTrue(continue_event.is_set())
        duplicate = bridge.respond_to_continue("continue-id")
        self.assertFalse(duplicate["ok"])
        self.assertIn("già", duplicate["error"])
        self.assertIn({
            "type": "continue_decided",
            "id": "continue-id",
            "accepted": True,
        }, bridge.poll_overlay_events())

    def test_cancel_task_unblocks_pending_continue(self):
        bridge = DesktopBridge()
        continue_event = threading.Event()
        bridge._busy = True
        bridge._cancel_event = threading.Event()
        bridge._pending_continue = {
            "id": "continue-id",
            "event": continue_event,
            "accepted": False,
            "text": "Adesso apro Word.",
            "step": 2,
        }

        self.assertEqual(bridge.cancel_task(), {"ok": True})
        self.assertTrue(continue_event.is_set())
        self.assertFalse(bridge._pending_continue["accepted"])
        events = bridge.poll_events()
        self.assertIn(
            {"type": "continue_decided", "id": "continue-id", "accepted": False},
            events,
        )

    def test_teacher_mode_waits_for_continue_and_then_runs_action(self):
        responses = [
            json.dumps({
                "message": "Adesso eseguo il controllo.",
                "wait_for_user": True,
                "action": {"type": "shell", "command": "Get-Date", "reason": "Read the date"},
            }),
            json.dumps({"message": "Fatto.", "action": None}),
        ]
        bridge = DesktopBridge()
        bridge._approval_levels = set()
        self.assertTrue(bridge.set_personality({"selected": "teacher", "custom": []})["ok"])

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(engine, "call_openrouter", side_effect=responses):
                with patch.object(
                    engine, "assess_command",
                    return_value=engine.RiskAssessment("SAFE", []),
                ):
                    with patch.object(
                        engine, "execute_shell_command", return_value=("ok", "", 0, 0.1),
                    ) as execute:
                        with patch.object(engine, "add_to_history"):
                            self.assertTrue(bridge.start_task("Spiegami")["ok"])
                        events = DesktopBridgeTests._wait_for_event(bridge, "continue_required")
                        pending = next(
                            event for event in events if event["type"] == "continue_required"
                        )
                        self.assertEqual(pending["text"], "Adesso eseguo il controllo.")
                        self.assertIn("continue", bridge.get_conversation_snapshot())
                        self.assertIsNotNone(bridge.get_conversation_snapshot()["continue"])
                        execute.assert_not_called()

                        self.assertEqual(bridge.respond_to_continue(pending["id"]), {"ok": True})
                        events.extend(DesktopBridgeTests._wait_for_event(bridge, "task_finished"))
                        execute.assert_called_once()
                        self.assertEqual(
                            [event["type"] for event in events if event["type"] == "error"],
                            [],
                        )


class MascotConversationTests(unittest.TestCase):
    def test_mascot_settings_defaults_validation_and_persistence(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with patch("desktop_backend.MODEL_SETTINGS_FILE", settings_path):
                bridge = DesktopBridge()
                self.assertEqual(
                    bridge.get_status()["mascot_settings"],
                    {
                        "interactive": True,
                        "autonomous": False,
                        "show_chat": True,
                        "always_on_top": True,
                    },
                )
                self.assertFalse(bridge.set_mascot_settings({"interactive": "yes"})["ok"])
                self.assertFalse(bridge.set_mascot_settings({"unknown": True})["ok"])
                self.assertFalse(bridge.set_mascot_settings([])["ok"])
                result = bridge.set_mascot_settings({
                    "autonomous": True,
                    "show_chat": False,
                    "always_on_top": False,
                })
                self.assertTrue(result["ok"])
                self.assertTrue(result["settings"]["interactive"])
                self.assertTrue(result["settings"]["autonomous"])
                self.assertFalse(result["settings"]["show_chat"])
                self.assertFalse(result["settings"]["always_on_top"])
                events = bridge.poll_overlay_events()
                self.assertIn(
                    {"type": "mascot_settings", "settings": result["settings"]},
                    events,
                )
                reloaded = DesktopBridge()
        self.assertTrue(reloaded.get_status()["mascot_settings"]["autonomous"])
        self.assertTrue(reloaded.get_status()["mascot_settings"]["interactive"])
        self.assertFalse(reloaded.get_status()["mascot_settings"]["show_chat"])

    def test_partial_settings_update_keeps_previous_values(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with patch("desktop_backend.MODEL_SETTINGS_FILE", settings_path):
                bridge = DesktopBridge()
                self.assertTrue(bridge.set_mascot_settings({"show_chat": False})["ok"])
                result = bridge.set_mascot_settings({"always_on_top": False})
                self.assertTrue(result["settings"]["interactive"])
                self.assertFalse(result["settings"]["show_chat"])
                self.assertFalse(result["settings"]["always_on_top"])

    def test_conversation_snapshot_tracks_user_assistant_and_results(self):
        responses = [
            json.dumps({
                "message": "Controllo il disco.",
                "action": {
                    "type": "shell",
                    "command": "Get-PSDrive C",
                    "reason": "Check disk",
                },
            }),
            json.dumps({"message": "Fatto.", "action": None}),
        ]
        bridge = DesktopBridge()
        bridge._approval_levels = set()
        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(engine, "call_openrouter", side_effect=responses):
                with patch.object(
                    engine,
                    "assess_command",
                    return_value=engine.RiskAssessment("SAFE", []),
                ):
                    with patch.object(
                        engine,
                        "execute_shell_command",
                        return_value=("output", "", 0, 0.1),
                    ):
                        with patch.object(engine, "add_to_history"):
                            result = bridge.start_task("Quanto spazio libero c'è?")
                        self.assertTrue(result["ok"])
                        self.assertEqual(result["message"]["kind"], "user")
                        events = DesktopBridgeTests._wait_for_event(bridge, "task_finished")
        kinds = [event["message"]["kind"] for event in events if event["type"] == "conversation_message"]
        self.assertEqual(kinds[0], "user")
        self.assertIn("assistant", kinds)
        self.assertIn("result", kinds)
        snapshot = bridge.get_conversation_snapshot()
        self.assertTrue(snapshot["ok"])
        self.assertFalse(snapshot["busy"])
        self.assertEqual(snapshot["messages"][0]["text"], "Quanto spazio libero c'è?")
        self.assertTrue(any(message["kind"] == "result" for message in snapshot["messages"]))
        self.assertEqual(snapshot["state"], "success")

    def test_new_conversation_clears_snapshot_and_emits_reset(self):
        bridge = DesktopBridge()
        bridge._append_conversation_message({"kind": "user", "text": "ciao"})
        bridge.poll_events()
        bridge.poll_overlay_events()
        self.assertEqual(bridge.new_conversation(), {"ok": True})
        self.assertEqual(bridge.get_conversation_snapshot()["messages"], [])
        self.assertEqual(bridge.poll_events(), [{"type": "conversation_reset"}])
        self.assertEqual(bridge.poll_overlay_events(), [{"type": "conversation_reset"}])

    def test_cancel_records_stopped_notice_and_snapshot_has_pending_approval(self):
        bridge = DesktopBridge()
        approval_event = threading.Event()
        bridge._busy = True
        bridge._cancel_event = threading.Event()
        bridge._pending_approval = {
            "id": "approval-id",
            "command": "Remove-Item test.txt",
            "approved": False,
            "event": approval_event,
            "reason": "Elimina un file",
            "risk": "DANGEROUS",
            "reasons": ["Irreversibile"],
            "kind": "shell",
        }
        snapshot = bridge.get_conversation_snapshot()
        self.assertEqual(snapshot["approval"]["id"], "approval-id")
        self.assertEqual(snapshot["approval"]["risk"], "DANGEROUS")
        self.assertEqual(bridge.cancel_task(), {"ok": True})
        events = bridge.poll_overlay_events()
        self.assertTrue(any(
            event["type"] == "conversation_message"
            and event["message"]["kind"] == "notice"
            and event["message"]["text"] == "Attività fermata."
            for event in events
        ))


class _FakeBridgeVoiceEngine:
    """Deterministic speech engine for bridge and agent-loop tests."""

    name = "fake"
    available = True

    def __init__(self):
        self.calls: list[str] = []
        self.started: list[str] = []
        self.fail_once: set[str] = set()
        self._condition = threading.Condition()
        self._releases: list[threading.Event] = []

    def speak(self, text, on_started, cancel_event) -> None:
        with self._condition:
            self.calls.append(text)
            release = threading.Event()
            self._releases.append(release)
            self._condition.notify_all()
        if text in self.fail_once:
            self.fail_once.remove(text)
            raise VoiceError("Motore voce di prova non disponibile.")
        if cancel_event.is_set():
            raise VoiceCancelled()
        on_started()
        with self._condition:
            self.started.append(text)
            self._condition.notify_all()
        while not release.is_set():
            if cancel_event.is_set():
                raise VoiceCancelled()
            release.wait(0.01)
        if cancel_event.is_set():
            raise VoiceCancelled()

    def release(self, text: str) -> None:
        with self._condition:
            for index in range(len(self.calls)):
                if self.calls[index] == text and not self._releases[index].is_set():
                    self._releases[index].set()
                    return
        raise AssertionError(f"Nessuna lettura attiva per {text!r}")

    def release_all(self) -> None:
        with self._condition:
            for event in self._releases:
                event.set()

    def wait_started(self, text: str, timeout: float = 3.0) -> None:
        with self._condition:
            if not self._condition.wait_for(
                lambda: text in self.started, timeout=timeout,
            ):
                raise AssertionError(
                    f"Atteso avvio di {text!r}, avviati {self.started!r}"
                )

    def wait_calls(self, count: int, timeout: float = 3.0) -> None:
        with self._condition:
            if not self._condition.wait_for(
                lambda: len(self.calls) >= count, timeout=timeout,
            ):
                raise AssertionError(f"Attese {count} chiamate, viste {self.calls!r}")


def _wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Condizione non raggiunta entro il tempo previsto.")


def _collect_events_until(bridge, event_type: str, timeout: float = 5.0):
    collected = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        collected.extend(bridge.poll_events())
        if any(event["type"] == event_type for event in collected):
            return collected
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {event_type!r}: {collected!r}")


class VoiceSettingTests(unittest.TestCase):
    def test_voice_setting_defaults_validates_persists_and_emits_events(self):
        with tempfile.TemporaryDirectory() as directory:
            settings_path = Path(directory) / "settings.json"
            with patch("desktop_backend.MODEL_SETTINGS_FILE", settings_path):
                bridge = DesktopBridge()
                payload = bridge.get_voice_settings()
                self.assertTrue(payload["ok"])
                self.assertFalse(payload["enabled"])
                self.assertFalse(bridge.get_status()["voice_enabled"])
                self.assertFalse(bridge.get_conversation_snapshot()["voice"]["enabled"])

                self.assertFalse(bridge.set_voice_enabled("yes")["ok"])
                self.assertFalse(bridge.set_voice_enabled(1)["ok"])
                self.assertFalse(bridge.set_voice_enabled(None)["ok"])
                self.assertFalse(bridge.get_voice_settings()["enabled"])

                self.assertTrue(bridge.set_model("openrouter/auto")["ok"])
                self.assertTrue(bridge.set_mascot_settings({"show_chat": False})["ok"])
                result = bridge.set_voice_enabled(True)
                self.assertTrue(result["ok"])
                self.assertTrue(result["enabled"])
                self.assertTrue(result["voice"]["enabled"])
                events = bridge.poll_events()
                self.assertTrue(any(
                    event["type"] == "voice_settings"
                    and event["voice"]["enabled"]
                    for event in events
                ))
                stored = json.loads(settings_path.read_text(encoding="utf-8"))
                self.assertIs(stored["voice_enabled"], True)
                self.assertEqual(stored["model"], "openrouter/auto")
                self.assertFalse(stored["mascot"]["show_chat"])

                reloaded = DesktopBridge()
                self.assertTrue(reloaded.get_voice_settings()["enabled"])
                self.assertFalse(reloaded.set_voice_enabled([])["ok"])
                self.assertTrue(reloaded.get_voice_settings()["enabled"])


class VoiceBridgeTests(unittest.TestCase):
    def _bridge(self, voice_engine: _FakeBridgeVoiceEngine):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings_path = Path(directory.name) / "settings.json"
        patcher = patch("desktop_backend.MODEL_SETTINGS_FILE", settings_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        bridge = DesktopBridge(voice_engine=voice_engine)
        self.addCleanup(bridge.shutdown)
        return bridge

    def test_voice_reads_only_assistant_notice_error_once_with_full_text(self):
        voice_engine = _FakeBridgeVoiceEngine()
        bridge = self._bridge(voice_engine)
        self.assertTrue(bridge.set_voice_enabled(True)["ok"])
        long_text = "Spiegazione completa. " + ("dettaglio " * 80)

        def fake_events(*_args, **_kwargs):
            yield {"type": "status", "status": "thinking", "step": 1, "max_steps": 5}
            yield {"type": "assistant", "message": long_text}
            yield {
                "type": "continue_required",
                "id": "continue-1",
                "text": long_text,
                "step": 1,
            }
            yield {"type": "notice", "text": "Nota utile."}
            yield {"type": "error", "message": "Errore comprensibile."}
            yield {
                "type": "command_result",
                "command": "echo segreto",
                "stdout": "output tecnico",
                "stderr": "stderr tecnico",
                "code": 0,
                "duration": 0.1,
            }
            yield {"type": "status", "status": "acting"}
            yield {"type": "complete"}

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"), patch.object(
            engine, "iter_task_events", side_effect=fake_events,
        ), patch.object(engine, "add_to_history"):
            self.assertTrue(bridge.start_task("Dimmi qualcosa")["ok"])
            events = _collect_events_until(bridge, "continue_required")
            pending = next(
                event for event in events if event["type"] == "continue_required"
            )
            voice_engine.wait_started(long_text)
            self.assertTrue(bridge.respond_to_continue(pending["id"])["ok"])
            events.extend(_collect_events_until(bridge, "task_finished"))
            self.assertEqual(voice_engine.calls, [long_text])

            voice_engine.release(long_text)
            voice_engine.wait_started("Nota utile.")
            voice_engine.release("Nota utile.")
            voice_engine.wait_started("Errore comprensibile.")
            voice_engine.release("Errore comprensibile.")
            _wait_for(lambda: bridge.get_voice_state()["voice"]["state"] == "idle")

        self.assertEqual(
            voice_engine.calls,
            [long_text, "Nota utile.", "Errore comprensibile."],
        )
        self.assertNotIn("output tecnico", voice_engine.calls)
        self.assertNotIn("stderr tecnico", voice_engine.calls)
        self.assertEqual(voice_engine.calls.count(long_text), 1)
        self.assertGreater(len(long_text), 320)
        history = bridge._voice.history()
        self.assertEqual(
            [entry["state"] for entry in history],
            ["finished", "finished", "finished"],
        )

    def test_enabling_voice_and_reading_history_does_not_replay_messages(self):
        voice_engine = _FakeBridgeVoiceEngine()
        bridge = self._bridge(voice_engine)
        bridge._record_message({"kind": "assistant", "text": "Vecchio fumetto."})
        self.assertTrue(bridge.set_voice_enabled(True)["ok"])
        time.sleep(0.05)
        self.assertEqual(voice_engine.calls, [])

        self.assertTrue(bridge.set_voice_enabled(False)["ok"])

        def fake_events(*_args, **_kwargs):
            yield {"type": "assistant", "message": "Non deve essere letto."}
            yield {"type": "complete"}

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"), patch.object(
            engine, "iter_task_events", side_effect=fake_events,
        ), patch.object(engine, "add_to_history"):
            self.assertTrue(bridge.start_task("Ciao")["ok"])
            _collect_events_until(bridge, "task_finished")
        time.sleep(0.05)
        self.assertEqual(voice_engine.calls, [])


class VoiceLoopCouplingTests(unittest.TestCase):
    def _bridge_with_engine(self):
        voice_engine = _FakeBridgeVoiceEngine()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings_path = Path(directory.name) / "settings.json"
        patcher = patch("desktop_backend.MODEL_SETTINGS_FILE", settings_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        bridge = DesktopBridge(voice_engine=voice_engine)
        self.addCleanup(bridge.shutdown)
        self.addCleanup(voice_engine.release_all)
        bridge._approval_levels = set()
        self.assertTrue(bridge.set_voice_enabled(True)["ok"])
        return bridge, voice_engine

    @staticmethod
    def _responses():
        return [
            json.dumps({
                "message": "Primo fumetto.",
                "action": {"type": "shell", "command": "echo 1", "reason": "step 1"},
            }),
            json.dumps({
                "message": "Secondo fumetto.",
                "action": {"type": "shell", "command": "echo 2", "reason": "step 2"},
            }),
            json.dumps({"message": "Terzo fumetto.", "action": None}),
        ]

    def test_agent_continues_while_first_speaks_and_waits_only_for_second_start(self):
        bridge, voice_engine = self._bridge_with_engine()
        responses = self._responses()
        model_calls: list[int] = []

        def fake_openrouter(*_args, **_kwargs):
            model_calls.append(len(model_calls) + 1)
            return responses[len(model_calls) - 1]

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"), patch.object(
            engine, "call_openrouter", side_effect=fake_openrouter,
        ), patch.object(
            engine, "assess_command",
            return_value=engine.RiskAssessment("SAFE", []),
        ), patch.object(
            engine, "execute_shell_command", return_value=("ok", "", 0, 0.01),
        ), patch.object(engine, "add_to_history"):
            self.assertTrue(bridge.start_task("Fai due passi")["ok"])
            voice_engine.wait_started("Primo fumetto.")
            _wait_for(lambda: len(model_calls) == 2)
            # While the first bubble is still playing, the second reasoning
            # step already completed and the second bubble is waiting its turn.
            time.sleep(0.15)
            self.assertEqual(len(model_calls), 2)
            snapshot = bridge.get_voice_state()["voice"]
            self.assertEqual(snapshot["current"]["text"], "Primo fumetto.")
            self.assertEqual(snapshot["queue"][0]["text"], "Secondo fumetto.")

            voice_engine.release("Primo fumetto.")
            voice_engine.wait_started("Secondo fumetto.")
            _wait_for(lambda: len(model_calls) == 3)
            events = _collect_events_until(bridge, "task_finished")
            self.assertTrue(any(event["type"] == "task_finished" for event in events))
            # The agent resumes as soon as the second bubble starts and does
            # not wait for its end.
            snapshot = bridge.get_voice_state()["voice"]
            self.assertEqual(snapshot["current"]["text"], "Secondo fumetto.")
            self.assertEqual(snapshot["current"]["state"], "speaking")
            self.assertEqual(voice_engine.calls, ["Primo fumetto.", "Secondo fumetto."])

            voice_engine.release("Secondo fumetto.")
            voice_engine.wait_started("Terzo fumetto.")
            voice_engine.release("Terzo fumetto.")
            _wait_for(lambda: bridge.get_voice_state()["voice"]["state"] == "idle")

    def test_skip_starts_next_and_unblocks_agent_waiting(self):
        bridge, voice_engine = self._bridge_with_engine()
        responses = self._responses()
        model_calls: list[int] = []

        def fake_openrouter(*_args, **_kwargs):
            model_calls.append(len(model_calls) + 1)
            return responses[len(model_calls) - 1]

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"), patch.object(
            engine, "call_openrouter", side_effect=fake_openrouter,
        ), patch.object(
            engine, "assess_command",
            return_value=engine.RiskAssessment("SAFE", []),
        ), patch.object(
            engine, "execute_shell_command", return_value=("ok", "", 0, 0.01),
        ), patch.object(engine, "add_to_history"):
            self.assertTrue(bridge.start_task("Fai due passi")["ok"])
            voice_engine.wait_started("Primo fumetto.")
            _wait_for(lambda: len(model_calls) == 2)
            _wait_for(lambda: bridge.get_voice_state()["voice"]["queue"])

            result = bridge.skip_voice()
            self.assertTrue(result["ok"])
            self.assertIsNotNone(result["skipped"])
            voice_engine.wait_started("Secondo fumetto.")
            _wait_for(lambda: len(model_calls) == 3)
            _collect_events_until(bridge, "task_finished")
            history = {entry["text"]: entry for entry in bridge._voice.history()}
            self.assertEqual(history["Primo fumetto."]["state"], "skipped")

            voice_engine.release("Secondo fumetto.")
            voice_engine.wait_started("Terzo fumetto.")
            voice_engine.release("Terzo fumetto.")
            _wait_for(lambda: bridge.get_voice_state()["voice"]["state"] == "idle")

    def test_disable_during_wait_stops_audio_clears_queue_and_unblocks_agent(self):
        bridge, voice_engine = self._bridge_with_engine()
        responses = self._responses()
        model_calls: list[int] = []

        def fake_openrouter(*_args, **_kwargs):
            model_calls.append(len(model_calls) + 1)
            return responses[len(model_calls) - 1]

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"), patch.object(
            engine, "call_openrouter", side_effect=fake_openrouter,
        ), patch.object(
            engine, "assess_command",
            return_value=engine.RiskAssessment("SAFE", []),
        ), patch.object(
            engine, "execute_shell_command", return_value=("ok", "", 0, 0.01),
        ), patch.object(engine, "add_to_history"):
            self.assertTrue(bridge.start_task("Fai due passi")["ok"])
            voice_engine.wait_started("Primo fumetto.")
            _wait_for(lambda: len(model_calls) == 2)
            _wait_for(lambda: bridge.get_voice_state()["voice"]["queue"])

            self.assertTrue(bridge.set_voice_enabled(False)["ok"])
            _collect_events_until(bridge, "task_finished")
            _wait_for(lambda: bridge.get_voice_state()["voice"]["current"] is None)
            snapshot = bridge.get_voice_state()["voice"]
            self.assertFalse(snapshot["enabled"])
            self.assertEqual(snapshot["queue"], [])
            self.assertEqual(snapshot["state"], "idle")
            self.assertEqual(len(model_calls), 3)
            self.assertEqual(voice_engine.calls, ["Primo fumetto."])
            history = {entry["text"]: entry for entry in bridge._voice.history()}
            self.assertEqual(history["Primo fumetto."]["state"], "skipped")
            self.assertEqual(history["Secondo fumetto."]["state"], "skipped")

    def test_engine_error_is_reported_without_blocking_and_next_bubble_retries(self):
        bridge, voice_engine = self._bridge_with_engine()
        voice_engine.fail_once.add("Primo fumetto.")
        responses = self._responses()
        model_calls: list[int] = []

        def fake_openrouter(*_args, **_kwargs):
            model_calls.append(len(model_calls) + 1)
            return responses[len(model_calls) - 1]

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"), patch.object(
            engine, "call_openrouter", side_effect=fake_openrouter,
        ), patch.object(
            engine, "assess_command",
            return_value=engine.RiskAssessment("SAFE", []),
        ), patch.object(
            engine, "execute_shell_command", return_value=("ok", "", 0, 0.01),
        ), patch.object(engine, "add_to_history"):
            self.assertTrue(bridge.start_task("Fai due passi")["ok"])
            events = _collect_events_until(bridge, "task_finished")
            self.assertEqual(len(model_calls), 3)
            voice_engine.wait_started("Secondo fumetto.")
            _wait_for(
                lambda: any(
                    entry["text"] == "Primo fumetto." and entry["state"] == "failed"
                    for entry in bridge._voice.history()
                )
            )
            failed = [
                entry for entry in bridge._voice.history()
                if entry["text"] == "Primo fumetto."
            ][0]
            self.assertIn("motore voce", failed["error"].lower())
            self.assertTrue(any(
                event["type"] == "voice_failed"
                and event["item"]["error"] == failed["error"]
                for event in events
            ))

            voice_engine.release("Secondo fumetto.")
            voice_engine.wait_started("Terzo fumetto.")
            voice_engine.release("Terzo fumetto.")
            _wait_for(lambda: bridge.get_voice_state()["voice"]["state"] == "idle")


if __name__ == "__main__":
    unittest.main()

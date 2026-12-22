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


if __name__ == "__main__":
    unittest.main()

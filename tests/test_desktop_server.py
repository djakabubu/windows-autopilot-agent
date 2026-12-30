import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import Mock, patch

from desktop_server import APP_NAME, DesktopHTTPServer


class DesktopHTTPServerTests(unittest.TestCase):
    def setUp(self):
        self.bridge = Mock()
        self.bridge.start_task.return_value = {"ok": True}
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.ui_directory = Path(self.temp_dir.name)
        (self.ui_directory / "index.html").write_text(
            '<script type="module" src="/assets/index-test.js"></script>',
            encoding="utf-8",
        )
        self.server = DesktopHTTPServer(
            ("127.0.0.1", 0),
            self.bridge,
            self.ui_directory,
            managed=False,
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_health_endpoint_identifies_this_app(self):
        with urlopen(f"{self.url}/api/health", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(response.status, 200)
        self.assertEqual(payload, {"ok": True, "app": APP_NAME})

    def test_root_serves_the_built_frontend(self):
        with urlopen(f"{self.url}/", timeout=2) as response:
            page = response.read().decode("utf-8")

        self.assertEqual(response.status, 200)
        self.assertIn("assets/index-test.js", page)

    def test_presence_endpoint_streams_server_sent_events(self):
        response = urlopen(f"{self.url}/api/presence", timeout=2)
        try:
            self.assertIn("text/event-stream", response.headers["Content-Type"])
            self.assertEqual(response.read(13), b": connected\n\n")
        finally:
            response.close()

    def test_non_local_host_is_rejected(self):
        request = Request(
            f"{self.url}/api/health",
            headers={"Host": "example.com"},
        )

        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=2)

        self.assertEqual(raised.exception.code, 400)

    def test_approval_settings_are_forwarded_to_the_bridge(self):
        self.bridge.set_approval_levels.return_value = {"ok": True}
        body = json.dumps({"levels": ["DANGEROUS"]}).encode("utf-8")
        request = Request(
            f"{self.url}/api/settings/approvals",
            data=body,
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )

        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(payload, {"ok": True})
        self.bridge.set_approval_levels.assert_called_once_with(["DANGEROUS"])

    def test_model_setting_is_forwarded_to_the_bridge(self):
        self.bridge.set_model.return_value = {"ok": True}
        body = json.dumps({"model": "openrouter/free"}).encode("utf-8")
        request = Request(
            f"{self.url}/api/settings/model",
            data=body,
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )

        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(payload, {"ok": True})
        self.bridge.set_model.assert_called_once_with("openrouter/free")

    def test_models_endpoint_forwards_query_and_returns_payload(self):
        payload = {
            "ok": True,
            "models": [],
            "count": 0,
            "total": 0,
            "fetched_at": None,
            "source": "cache",
            "stale": False,
            "error": None,
        }
        self.bridge.get_models.return_value = payload
        url = (
            f"{self.url}/api/models?q=claude&provider=anthropic"
            "&capability=tools,vision&capability=file"
            "&sort=input_price&order=desc&max_input_price=2.5"
            "&max_output_price=10&free=1&refresh=1"
        )
        with urlopen(url, timeout=2) as response:
            result = json.loads(response.read().decode("utf-8"))

        self.assertEqual(response.status, 200)
        self.assertEqual(result, payload)
        self.bridge.get_models.assert_called_once_with(
            refresh=True,
            query="claude",
            provider="anthropic",
            capabilities=["tools", "vision", "file"],
            sort="input_price",
            order="desc",
            max_input_price=2.5,
            max_output_price=10.0,
            free_only=True,
        )

    def test_models_endpoint_defaults_to_cached_catalog(self):
        self.bridge.get_models.return_value = {"ok": True, "models": [], "count": 0}
        with urlopen(f"{self.url}/api/models", timeout=2) as response:
            result = json.loads(response.read().decode("utf-8"))

        self.assertEqual(result, {"ok": True, "models": [], "count": 0})
        self.bridge.get_models.assert_called_once_with(
            refresh=False,
            query="",
            provider="",
            capabilities=[],
            sort="name",
            order="",
            max_input_price=None,
            max_output_price=None,
            free_only=False,
        )

    def test_models_endpoint_rejects_invalid_price(self):
        with self.assertRaises(HTTPError) as raised:
            urlopen(f"{self.url}/api/models?max_input_price=abc", timeout=2)

        self.assertEqual(raised.exception.code, 400)
        self.bridge.get_models.assert_not_called()

    def test_cancel_request_is_forwarded_to_the_bridge(self):
        self.bridge.cancel_task.return_value = {"ok": True}
        request = Request(
            f"{self.url}/api/task/cancel",
            data=b"{}",
            headers={
                "Content-Type": "application/json",
                "Origin": self.url,
            },
            method="POST",
        )

        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(payload, {"ok": True})
        self.bridge.cancel_task.assert_called_once_with()

    def test_task_request_is_forwarded_to_the_approval_gated_bridge(self):
        body = json.dumps({"prompt": "Check disk space"}).encode("utf-8")
        request = Request(
            f"{self.url}/api/task",
            data=body,
            headers={
                "Content-Type": "application/json",
                "Origin": self.url,
            },
            method="POST",
        )

        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(payload, {"ok": True})
        self.bridge.start_task.assert_called_once_with("Check disk space")

    def test_conversation_and_mascot_settings_endpoints_are_forwarded(self):
        snapshot = {
            "ok": True,
            "busy": False,
            "messages": [{"id": "m1", "kind": "user", "text": "ciao"}],
            "approval": None,
            "mascot_settings": {
                "interactive": True,
                "autonomous": False,
                "show_chat": True,
                "always_on_top": True,
            },
        }
        self.bridge.get_conversation_snapshot.return_value = snapshot
        with urlopen(f"{self.url}/api/conversation", timeout=2) as response:
            self.assertEqual(json.loads(response.read().decode("utf-8")), snapshot)

        settings = snapshot["mascot_settings"]
        self.bridge.get_mascot_settings.return_value = {"ok": True, "settings": settings}
        with urlopen(f"{self.url}/api/settings/mascot", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, {"ok": True, "settings": settings})

    def test_continue_endpoint_is_forwarded_to_the_bridge(self):
        self.bridge.respond_to_continue.return_value = {"ok": True}
        request = Request(
            f"{self.url}/api/continue",
            data=json.dumps({"continueId": "c1"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(response.status, 200)
        self.assertEqual(payload, {"ok": True})
        self.bridge.respond_to_continue.assert_called_once_with("c1")

    def test_personality_endpoints_are_forwarded(self):
        personality = {
            "ok": True,
            "selected": "child",
            "custom": [
                {
                    "id": "custom-1",
                    "name": "Pirata",
                    "instructions": "Parla come un pirata.",
                },
            ],
            "presets": [
                {
                    "id": "default",
                    "name": "Predefinita",
                    "description": "Il comportamento di oggi, diretta e concisa.",
                    "instructions": "",
                },
            ],
            "limits": {
                "name_max_length": 40,
                "instructions_max_length": 2000,
                "max_custom": 20,
            },
        }
        self.bridge.get_personality.return_value = personality
        with urlopen(f"{self.url}/api/settings/personality", timeout=2) as response:
            self.assertEqual(json.loads(response.read().decode("utf-8")), personality)

        update = {"selected": "child", "custom": personality["custom"]}
        saved = {key: value for key, value in personality.items() if key != "ok"}
        self.bridge.set_personality.return_value = {"ok": True, **saved}
        request = Request(
            f"{self.url}/api/settings/personality",
            data=json.dumps(update).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertTrue(payload["ok"])
        self.bridge.set_personality.assert_called_once_with(update)

    def test_personality_validation_error_is_returned_as_ok_false(self):
        error = "Il nome della personalità è obbligatorio."
        self.bridge.set_personality.return_value = {"ok": False, "error": error}
        request = Request(
            f"{self.url}/api/settings/personality",
            data=json.dumps({
                "selected": "default",
                "custom": [{"name": "", "instructions": "Parla piano."}],
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(response.status, 200)
        self.assertEqual(payload, {"ok": False, "error": error})

    def test_mascot_settings_update_is_forwarded_and_minimizes_new_autonomous_mode(self):
        previous = {
            "interactive": True,
            "autonomous": False,
            "show_chat": True,
            "always_on_top": True,
        }
        updated = {**previous, "autonomous": True, "always_on_top": False}
        self.bridge.get_mascot_settings.return_value = {"ok": True, "settings": previous}
        self.bridge.set_mascot_settings.return_value = {"ok": True, "settings": updated}
        body = json.dumps({"settings": {"autonomous": True, "always_on_top": False}}).encode("utf-8")
        request = Request(
            f"{self.url}/api/settings/mascot",
            data=body,
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with patch("winzi_window.minimize_main_window", return_value=True) as minimize:
            with urlopen(request, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, {"ok": True, "settings": updated})
        self.bridge.set_mascot_settings.assert_called_once_with(
            {"autonomous": True, "always_on_top": False}
        )
        minimize.assert_called_once_with()

    def test_mascot_settings_update_rejects_invalid_bridge_result(self):
        self.bridge.get_mascot_settings.return_value = {"ok": True, "settings": {}}
        self.bridge.set_mascot_settings.return_value = {"ok": False, "error": "non valide"}
        body = json.dumps({"settings": {"interactive": "no"}}).encode("utf-8")
        request = Request(
            f"{self.url}/api/settings/mascot",
            data=body,
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with patch("winzi_window.minimize_main_window") as minimize:
            with urlopen(request, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
        self.assertFalse(payload["ok"])
        minimize.assert_not_called()

    def test_show_main_window_endpoint_uses_window_helper(self):
        with patch("winzi_window.show_main_window", return_value=True):
            request = Request(
                f"{self.url}/api/main-window/show",
                data=b"{}",
                headers={"Content-Type": "application/json", "Origin": self.url},
                method="POST",
            )
            with urlopen(request, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, {"ok": True})

    def test_explicit_exit_requests_force_shutdown(self):
        self.server.request_force_shutdown = Mock()
        request = Request(
            f"{self.url}/api/app/exit",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, {"ok": True})
        self.server.request_force_shutdown.assert_called_once_with()

    def test_autonomous_mode_keeps_managed_server_alive_without_windows(self):
        self.server.managed = True
        autonomous = {
            "interactive": True,
            "autonomous": True,
            "show_chat": True,
            "always_on_top": True,
        }
        self.bridge.get_mascot_settings.return_value = {"ok": True, "settings": autonomous}
        self.server.add_presence()
        self.server.remove_presence()
        try:
            self.assertIsNone(self.server._shutdown_timer)
            self.assertFalse(self.server.stopping.is_set())
        finally:
            with self.server._presence_lock:
                self.server._cancel_shutdown_timer()

    def test_normal_mode_schedules_shutdown_when_last_window_closes(self):
        self.server.managed = True
        self.bridge.get_mascot_settings.return_value = {
            "ok": True,
            "settings": {"interactive": True, "autonomous": False},
        }
        self.server.add_presence()
        self.server.remove_presence()
        try:
            self.assertIsNotNone(self.server._shutdown_timer)
        finally:
            with self.server._presence_lock:
                self.server._cancel_shutdown_timer()

    def test_voice_settings_endpoints_are_forwarded_to_the_bridge(self):
        settings_payload = {
            "ok": True,
            "enabled": False,
            "available": True,
            "engine": "windows-sapi",
            "engine_error": "",
            "voice": {"enabled": False, "state": "idle"},
        }
        self.bridge.get_voice_settings.return_value = settings_payload
        with urlopen(f"{self.url}/api/settings/voice", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, settings_payload)

        self.bridge.set_voice_enabled.return_value = {
            **settings_payload,
            "enabled": True,
        }
        request = Request(
            f"{self.url}/api/settings/voice",
            data=json.dumps({"enabled": True}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertTrue(payload["ok"])
        self.bridge.set_voice_enabled.assert_called_once_with(True)

        invalid_request = Request(
            f"{self.url}/api/settings/voice",
            data=json.dumps({"enabled": "yes"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(invalid_request, timeout=2) as response:
            json.loads(response.read().decode("utf-8"))
        self.bridge.set_voice_enabled.assert_called_with("yes")

        missing_request = Request(
            f"{self.url}/api/settings/voice",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(missing_request, timeout=2) as response:
            json.loads(response.read().decode("utf-8"))
        self.bridge.set_voice_enabled.assert_called_with(None)

    def test_voice_state_and_skip_endpoints_are_forwarded(self):
        state_payload = {
            "ok": True,
            "voice": {
                "enabled": True,
                "state": "speaking",
                "current": {"id": "v1", "text": "Ciao", "state": "speaking"},
                "queue": [],
            },
        }
        self.bridge.get_voice_state.return_value = state_payload
        with urlopen(f"{self.url}/api/voice", timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, state_payload)

        skip_payload = {
            "ok": True,
            "skipped": "v1",
            "voice": {**state_payload["voice"], "state": "idle", "current": None},
        }
        self.bridge.skip_voice.return_value = skip_payload
        request = Request(
            f"{self.url}/api/voice/skip",
            data=b"{}",
            headers={"Content-Type": "application/json", "Origin": self.url},
            method="POST",
        )
        with urlopen(request, timeout=2) as response:
            payload = json.loads(response.read().decode("utf-8"))
        self.assertEqual(payload, skip_payload)
        self.bridge.skip_voice.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

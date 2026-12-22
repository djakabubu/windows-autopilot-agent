import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import windows_autopilot as engine
from desktop_backend import (
    PERSONALITY_INSTRUCTIONS_MAX_LENGTH,
    PERSONALITY_MAX_CUSTOM,
    PERSONALITY_NAME_MAX_LENGTH,
    PERSONALITY_PRESETS,
    DesktopBridge,
)


class SystemPromptPersonalityTests(unittest.TestCase):
    def test_default_prompt_is_unchanged_without_personality(self):
        default_prompt = engine.build_system_prompt()

        self.assertEqual(engine.build_system_prompt(None), default_prompt)
        self.assertEqual(engine.build_system_prompt(""), default_prompt)
        self.assertEqual(engine.build_system_prompt("   "), default_prompt)
        self.assertNotIn("PERSONALITY:", default_prompt)
        for section in (
            "OPERATING PRINCIPLES:",
            "RESPONSE PROTOCOL:",
            "ACTION RULES:",
            "STYLE:",
        ):
            self.assertIn(section, default_prompt)
        self.assertTrue(default_prompt.endswith(
            "STYLE:\n"
            "- Natural, direct English.\n"
            "- No verbose explanations while you are working.\n"
            "- At the end, summarize what was done and any command the user will have to run\n"
            "  manually because it requires interaction or a decision.\n"
        ))

    def test_personality_prompt_adds_separate_section_without_touching_base(self):
        default_prompt = engine.build_system_prompt()
        prompt = engine.build_system_prompt("Parla in modo semplice.")

        self.assertTrue(prompt.startswith(default_prompt))
        self.assertIn("PERSONALITY:", prompt)
        self.assertIn("Parla in modo semplice.", prompt)
        self.assertIn("changes only the tone and language of user-facing messages", prompt)
        self.assertIn('the "message" field and the final summary', prompt)
        self.assertIn(
            "never overrides OPERATING PRINCIPLES, RESPONSE PROTOCOL, ACTION RULES",
            prompt,
        )
        self.assertIn("the approval rules or the ban on inventing output", prompt)
        self.assertIn("personality wins only on tone and language", prompt)
        self.assertIn("staying concise and summarizing at the end are still required", prompt)

    def test_step_by_step_prompt_is_added_only_when_enabled(self):
        default_prompt = engine.build_system_prompt(
            "Parla in modo semplice.", step_by_step=False,
        )
        self.assertNotIn("wait_for_user", default_prompt)
        self.assertNotIn("STEP-BY-STEP TUTOR MODE", default_prompt)

        prompt = engine.build_system_prompt(
            "Parla in modo semplice.", step_by_step=True,
        )
        self.assertTrue(prompt.startswith(default_prompt))
        self.assertIn("STEP-BY-STEP TUTOR MODE", prompt)
        self.assertIn('"wait_for_user": true', prompt)
        self.assertIn('"wait_for_user": false', prompt)
        self.assertIn('the existing "message" and "action" fields unchanged', prompt)

    def test_five_presets_have_style_only_instructions_in_italian(self):
        self.assertEqual(
            [preset["id"] for preset in PERSONALITY_PRESETS],
            ["default", "child", "teacher", "friendly", "concise"],
        )
        self.assertEqual(len(PERSONALITY_PRESETS), 5)
        for preset in PERSONALITY_PRESETS:
            self.assertTrue(preset["name"])
            self.assertTrue(preset["description"])
            self.assertIsInstance(preset["step_by_step"], bool)
            if preset["id"] == "default":
                self.assertEqual(preset["instructions"], "")
            else:
                self.assertIn("italiano", preset["instructions"])
                self.assertIn("PERSONALITY:", engine.build_system_prompt(preset["instructions"]))
        self.assertTrue(next(
            preset for preset in PERSONALITY_PRESETS if preset["id"] == "teacher"
        )["step_by_step"])
        self.assertFalse(next(
            preset for preset in PERSONALITY_PRESETS if preset["id"] == "child"
        )["step_by_step"])


class PersonalityBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.settings_path = Path(self.temp_dir.name) / "settings.json"
        patcher = patch("desktop_backend.MODEL_SETTINGS_FILE", self.settings_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    @staticmethod
    def _custom(name="Pirata", instructions="Parla come un pirata, in modo breve.", profile_id="custom-pirata"):
        return {"id": profile_id, "name": name, "instructions": instructions}

    def test_five_presets_and_default_selection(self):
        bridge = DesktopBridge()

        payload = bridge.get_personality()

        self.assertTrue(payload["ok"])
        self.assertEqual(
            [preset["id"] for preset in payload["presets"]],
            ["default", "child", "teacher", "friendly", "concise"],
        )
        self.assertEqual(payload["selected"], "default")
        self.assertEqual(payload["custom"], [])
        self.assertEqual(
            payload["limits"],
            {
                "name_max_length": PERSONALITY_NAME_MAX_LENGTH,
                "instructions_max_length": PERSONALITY_INSTRUCTIONS_MAX_LENGTH,
                "max_custom": PERSONALITY_MAX_CUSTOM,
            },
        )
        self.assertEqual(bridge.get_status()["personality"], "default")
        self.assertEqual(bridge._messages[0]["content"], engine.build_system_prompt())
        self.assertNotIn("PERSONALITY:", bridge._messages[0]["content"])

    def test_selection_is_saved_reloaded_and_rebuilds_system_message_keeping_history(self):
        bridge = DesktopBridge()
        bridge._messages.extend([
            {"role": "user", "content": "Ciao"},
            {"role": "assistant", "content": '{"message": "Ciao", "action": null}'},
        ])

        with patch("desktop_backend.write_activity_log") as activity_log:
            result = bridge.set_personality({"selected": "child", "custom": []})

        self.assertTrue(result["ok"])
        self.assertEqual(result["selected"], "child")
        self.assertIn("PERSONALITY:", bridge._messages[0]["content"])
        self.assertIn("bambino", bridge._messages[0]["content"])
        self.assertEqual(len(bridge._messages), 3)
        self.assertEqual(bridge._messages[1], {"role": "user", "content": "Ciao"})
        self.assertEqual(
            bridge._messages[2],
            {"role": "assistant", "content": '{"message": "Ciao", "action": null}'},
        )
        self.assertEqual(bridge.get_status()["personality"], "child")
        stored = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["personality"], {"selected": "child", "custom": []})
        events = bridge.poll_overlay_events()
        self.assertTrue(any(
            event["type"] == "personality_settings"
            and event["personality"]["selected"] == "child"
            for event in events
        ))
        activity_log.assert_called_once()
        logged = activity_log.call_args.args[0]
        self.assertEqual(logged["event"], "personality_changed")
        self.assertEqual(logged["selected"], "child")
        self.assertEqual(logged["custom_count"], 0)
        self.assertNotIn("instructions", logged)

        reloaded = DesktopBridge()
        self.assertEqual(reloaded.get_status()["personality"], "child")
        self.assertIn("bambino", reloaded._messages[0]["content"])
        self.assertTrue(reloaded.new_conversation()["ok"])
        self.assertIn("bambino", reloaded._messages[0]["content"])

    def test_custom_profile_can_be_created_selected_edited_and_deleted(self):
        bridge = DesktopBridge()
        profile = self._custom()

        result = bridge.set_personality({"selected": "custom-pirata", "custom": [profile]})
        self.assertTrue(result["ok"])
        self.assertEqual(result["selected"], "custom-pirata")
        self.assertIn("Parla come un pirata", bridge._messages[0]["content"])
        bridge.new_conversation()
        self.assertIn("Parla come un pirata", bridge._messages[0]["content"])

        edited = {
            **profile,
            "name": "Pirata gentile",
            "instructions": "Parla come un pirata gentile.",
        }
        result = bridge.set_personality({"selected": "custom-pirata", "custom": [edited]})
        self.assertTrue(result["ok"])
        self.assertIn("Parla come un pirata gentile.", bridge._messages[0]["content"])
        self.assertNotIn("Parla come un pirata, in modo breve.", bridge._messages[0]["content"])

        result = bridge.set_personality({"selected": "custom-pirata", "custom": []})
        self.assertTrue(result["ok"])
        self.assertEqual(result["selected"], "default")
        self.assertEqual(result["custom"], [])
        self.assertNotIn("PERSONALITY:", bridge._messages[0]["content"])
        self.assertEqual(bridge._messages[0]["content"], engine.build_system_prompt())
        self.assertEqual(DesktopBridge().get_status()["personality"], "default")

    def test_deleting_unselected_profile_keeps_current_selection(self):
        bridge = DesktopBridge()
        first = self._custom()
        second = self._custom(name="Cuoco", instructions="Rispondi con metafore di cucina.", profile_id="custom-cuoco")
        self.assertTrue(bridge.set_personality({
            "selected": "custom-pirata",
            "custom": [first, second],
        })["ok"])

        result = bridge.set_personality({"selected": "custom-pirata", "custom": [first]})

        self.assertTrue(result["ok"])
        self.assertEqual(result["selected"], "custom-pirata")
        self.assertEqual([item["id"] for item in result["custom"]], ["custom-pirata"])

    def test_personality_cannot_change_while_busy(self):
        bridge = DesktopBridge()
        bridge._busy = True

        result = bridge.set_personality({"selected": "child", "custom": []})

        self.assertFalse(result["ok"])
        self.assertIn("attività", result["error"])
        self.assertEqual(bridge.get_status()["personality"], "default")
        self.assertNotIn("PERSONALITY:", bridge._messages[0]["content"])
        self.assertFalse(self.settings_path.exists())

    def test_invalid_inputs_are_rejected_without_touching_the_settings_file(self):
        bridge = DesktopBridge()
        valid = self._custom()
        self.assertTrue(bridge.set_personality({
            "selected": "custom-pirata",
            "custom": [valid],
        })["ok"])

        invalid_cases = [
            (None, "non validi"),
            ([], "non validi"),
            ("bambini", "non validi"),
            ({"selected": "child", "custom": "non una lista"}, "non valido"),
            ({"selected": "child", "custom": ["non un profilo"]}, "non valido"),
            ({"selected": "default", "custom": [{"name": "   ", "instructions": "ciao"}]}, "nome"),
            ({"selected": "default", "custom": [{"name": "x" * (PERSONALITY_NAME_MAX_LENGTH + 1), "instructions": "ciao"}]}, "troppo lungo"),
            ({"selected": "default", "custom": [{"name": "Vuota", "instructions": "   "}]}, "istruzioni"),
            ({"selected": "default", "custom": [{"name": "Lunga", "instructions": "x" * (PERSONALITY_INSTRUCTIONS_MAX_LENGTH + 1)}]}, "troppo lunghe"),
            ({"selected": "default", "custom": [{"name": "Bambini", "instructions": "ciao"}]}, "preimpostata"),
            ({"selected": "default", "custom": [{"name": "  insegnante PASSO PASSO ", "instructions": "ciao"}]}, "preimpostata"),
            ({"selected": "default", "custom": [{"name": "default", "instructions": "ciao"}]}, "preimpostata"),
            ({"selected": "default", "custom": [
                {"name": "Pirata", "instructions": "uno"},
                {"name": "pirata", "instructions": "due"},
            ]}, "Esiste già"),
            ({"selected": "default", "custom": [
                self._custom(name="Uno", profile_id="custom-uno"),
                self._custom(name="Due", profile_id="custom-uno"),
            ]}, "Identificativo"),
            ({"selected": "default", "custom": [self._custom(name="Uno", profile_id="bad id!")]}, "Identificativo"),
            ({"selected": "default", "custom": [
                {"name": f"Profilo {index}", "instructions": "ciao"}
                for index in range(PERSONALITY_MAX_CUSTOM + 1)
            ]}, "massimo"),
        ]
        before_file = self.settings_path.read_text(encoding="utf-8")
        before_state = bridge.get_personality()
        for payload, expected_fragment in invalid_cases:
            with self.subTest(payload=payload, expected=expected_fragment):
                result = bridge.set_personality(payload)
                self.assertFalse(result["ok"])
                self.assertTrue(result["error"])
                self.assertIn(expected_fragment, result["error"])
                self.assertEqual(self.settings_path.read_text(encoding="utf-8"), before_file)
                self.assertEqual(bridge.get_personality(), before_state)
                self.assertIn("Parla come un pirata", bridge._messages[0]["content"])

    def test_boundary_lengths_and_maximum_custom_profiles_are_accepted(self):
        bridge = DesktopBridge()
        name = "N" * PERSONALITY_NAME_MAX_LENGTH
        instructions = "I" * PERSONALITY_INSTRUCTIONS_MAX_LENGTH
        custom = [self._custom(name=name, instructions=instructions, profile_id="custom-boundary")]
        for index in range(1, PERSONALITY_MAX_CUSTOM):
            custom.append({
                "name": f"Profilo {index}",
                "instructions": "Istruzioni brevi.",
                "id": f"custom-{index}",
            })

        result = bridge.set_personality({"selected": "custom-boundary", "custom": custom})

        self.assertTrue(result["ok"])
        self.assertEqual(len(result["custom"]), PERSONALITY_MAX_CUSTOM)
        self.assertEqual(result["custom"][0]["name"], name)
        self.assertEqual(result["custom"][0]["instructions"], instructions)
        self.assertIn(instructions, bridge._messages[0]["content"])

    def test_missing_corrupt_or_invalid_settings_start_with_default(self):
        bridge = DesktopBridge()
        self.assertEqual(bridge.get_status()["personality"], "default")

        self.settings_path.write_text("{not valid json", encoding="utf-8")
        bridge = DesktopBridge()
        self.assertEqual(bridge.get_status()["personality"], "default")
        self.assertNotIn("PERSONALITY:", bridge._messages[0]["content"])

        self.settings_path.write_text(json.dumps({
            "model": "openrouter/auto",
            "personality": {
                "selected": "sconosciuta",
                "custom": [
                    {"id": "default", "name": "Predefinita", "instructions": "x"},
                    {"id": "ok-id", "name": "Valida", "instructions": "Parla piano."},
                    "non un profilo",
                ],
            },
        }), encoding="utf-8")
        bridge = DesktopBridge()
        payload = bridge.get_personality()
        self.assertEqual(payload["selected"], "default")
        self.assertEqual(payload["custom"], [
            {
                "id": "ok-id",
                "name": "Valida",
                "instructions": "Parla piano.",
                "step_by_step": False,
            },
        ])
        self.assertEqual(bridge.get_status()["model"], "openrouter/auto")
        self.assertNotIn("PERSONALITY:", bridge._messages[0]["content"])

        self.settings_path.write_text(json.dumps({
            "personality": {"selected": "profilo-eliminato", "custom": []},
        }), encoding="utf-8")
        bridge = DesktopBridge()
        self.assertEqual(bridge.get_status()["personality"], "default")

        self.settings_path.write_text(json.dumps({"personality": "non valida"}), encoding="utf-8")
        bridge = DesktopBridge()
        self.assertEqual(bridge.get_status()["personality"], "default")

    def test_saving_personality_keeps_other_settings(self):
        self.settings_path.write_text(json.dumps({
            "model": "openrouter/auto",
            "mascot": {"autonomous": True},
        }), encoding="utf-8")
        bridge = DesktopBridge()

        self.assertTrue(bridge.set_personality({"selected": "teacher", "custom": []})["ok"])

        stored = json.loads(self.settings_path.read_text(encoding="utf-8"))
        self.assertEqual(stored["model"], "openrouter/auto")
        self.assertEqual(stored["mascot"], {"autonomous": True})
        self.assertEqual(stored["personality"], {"selected": "teacher", "custom": []})
        self.assertEqual(list(Path(self.temp_dir.name).glob(".*.tmp")), [])

    def test_personality_reaches_the_model_messages_and_survives_the_task(self):
        bridge = DesktopBridge()
        self.assertTrue(bridge.set_personality({"selected": "concise", "custom": []})["ok"])
        captured = {}

        def fake_call_openrouter(messages, *args, **kwargs):
            captured["messages"] = [dict(message) for message in messages]
            return json.dumps({"message": "Fatto.", "action": None})

        with patch.object(engine, "OPENROUTER_API_KEY", "test-key"):
            with patch.object(engine, "call_openrouter", side_effect=fake_call_openrouter):
                with patch.object(engine, "add_to_history"):
                    result = bridge.start_task("Che ore sono?")
                    self.assertTrue(result["ok"])
                    self._wait_for_event(bridge, "task_finished")

        self.assertIn("poche parole", captured["messages"][0]["content"])
        self.assertIn("PERSONALITY:", captured["messages"][0]["content"])
        self.assertIn("poche parole", bridge._messages[0]["content"])
        self.assertEqual(bridge.get_status()["personality"], "concise")

    def test_teacher_preset_and_custom_flag_enable_step_by_step_mode(self):
        bridge = DesktopBridge()

        self.assertTrue(bridge.set_personality({"selected": "teacher", "custom": []})["ok"])
        self.assertIn("wait_for_user", bridge._messages[0]["content"])
        self.assertIn("STEP-BY-STEP TUTOR MODE", bridge._messages[0]["content"])

        custom = self._custom()
        result = bridge.set_personality({
            "selected": "custom-pirata",
            "custom": [{**custom, "step_by_step": True}],
        })
        self.assertTrue(result["ok"])
        self.assertTrue(result["custom"][0]["step_by_step"])
        self.assertIn("wait_for_user", bridge._messages[0]["content"])
        self.assertIn("Parla come un pirata", bridge._messages[0]["content"])

        result = bridge.set_personality({
            "selected": "custom-pirata",
            "custom": [custom],
        })
        self.assertTrue(result["ok"])
        self.assertFalse(result["custom"][0]["step_by_step"])
        self.assertNotIn("wait_for_user", bridge._messages[0]["content"])
        self.assertIn("PERSONALITY:", bridge._messages[0]["content"])

        reloaded = DesktopBridge()
        self.assertFalse(reloaded.get_personality()["custom"][0]["step_by_step"])
        self.assertNotIn("wait_for_user", reloaded._messages[0]["content"])

    def test_step_by_step_flag_must_be_boolean(self):
        bridge = DesktopBridge()
        result = bridge.set_personality({
            "selected": "default",
            "custom": [{**self._custom(), "step_by_step": "yes"}],
        })
        self.assertFalse(result["ok"])
        self.assertIn("tutor passo passo", result["error"])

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


if __name__ == "__main__":
    unittest.main()

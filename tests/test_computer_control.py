import json
import unittest
from unittest.mock import patch

import windows_autopilot as agent


class ComputerActionRiskTests(unittest.TestCase):
    def test_screenshot_and_cursor_move_are_safe(self):
        self.assertEqual(
            agent.assess_computer_action({"kind": "screenshot"}).level, "SAFE"
        )
        self.assertEqual(
            agent.assess_computer_action(
                {"kind": "mouse", "operation": "move", "x": 1, "y": 2}
            ).level,
            "SAFE",
        )

    def test_cursor_path_is_safe_and_normalized(self):
        self.assertEqual(
            agent.assess_computer_action(
                {"kind": "mouse", "operation": "path", "points": [[1, 2], [3, 4]]}
            ).level,
            "SAFE",
        )
        _, action, error = agent.normalize_agent_response({
            "message": "Draw",
            "action": {
                "type": "computer",
                "kind": "mouse",
                "operation": "path",
                "points": [[1, 2], [3, 4]],
                "duration": 2,
            },
        })
        self.assertIsNone(error)
        self.assertEqual(action["points"], [[1, 2], [3, 4]])
        self.assertEqual(action["duration"], 2.0)

    def test_click_and_typing_require_caution(self):
        self.assertEqual(
            agent.assess_computer_action(
                {"kind": "mouse", "operation": "click", "x": 1, "y": 2}
            ).level,
            "CAUTION",
        )
        self.assertEqual(
            agent.assess_computer_action(
                {"kind": "keyboard", "operation": "type", "text": "dir"}
            ).level,
            "CAUTION",
        )

    def test_session_disrupting_hotkeys_are_dangerous(self):
        for keys in (["alt", "f4"], ["win", "l"], ["ctrl", "alt", "delete"], ["enter"]):
            with self.subTest(keys=keys):
                self.assertEqual(
                    agent.assess_computer_action(
                        {"kind": "keyboard", "operation": "hotkey", "keys": keys}
                    ).level,
                    "DANGEROUS",
                )

    def test_hotkey_aliases_are_normalized(self):
        self.assertEqual(
            agent.assess_computer_action(
                {"kind": "keyboard", "operation": "hotkey", "keys": ["Control", "Alt", "Delete"]}
            ).level,
            "DANGEROUS",
        )


class ComputerActionNormalizationTests(unittest.TestCase):
    def test_valid_computer_action_is_normalized(self):
        message, action, error = agent.normalize_agent_response({
            "message": "Click it",
            "action": {
                "type": "computer",
                "kind": "mouse",
                "operation": "click",
                "x": "10",
                "y": 20,
                "clicks": 9,
            },
        })
        self.assertEqual(message, "Click it")
        self.assertIsNone(error)
        self.assertEqual(action["x"], 10)
        self.assertEqual(action["clicks"], 3)
        self.assertEqual(action["button"], "left")

    def test_invalid_computer_action_reports_error(self):
        _, action, error = agent.normalize_agent_response({
            "message": "Click it",
            "action": {"type": "computer", "kind": "mouse", "operation": "click", "x": "abc", "y": 1},
        })
        self.assertIsNone(action)
        self.assertIn("integer", error)

    def test_unknown_computer_kind_is_rejected(self):
        _, action, error = agent.normalize_agent_response({
            "message": "Do it",
            "action": {"type": "computer", "kind": "teleport"},
        })
        self.assertIsNone(action)
        self.assertIn("Unsupported computer action kind", error)


class ScreenshotFlowTests(unittest.TestCase):
    def _run(self, responses, **kwargs):
        messages = [{"role": "system", "content": "system"}]
        seen = []

        def fake_call(msgs, model, **_kwargs):
            seen.append(agent._has_image(msgs))
            return responses.pop(0)

        with patch.object(agent, "call_openrouter", side_effect=fake_call):
            events = list(agent.iter_task_events(
                "look at the screen",
                messages,
                "test-model",
                4,
                stream=False,
                approval_levels=set(),
                computer_approval_levels=set(),
                **kwargs,
            ))
        return events, messages, seen

    def test_screenshot_is_sent_to_the_model_and_emitted_to_the_ui(self):
        events, messages, seen = self._run([
            json.dumps({
                "message": "Looking.",
                "action": {"type": "computer", "kind": "screenshot", "monitor": 0},
            }),
            json.dumps({"message": "Seen.", "action": None}),
        ])

        self.assertEqual(seen, [False, True])
        result = next(event for event in events if event["type"] == "command_result")
        self.assertTrue(result["image"].startswith("data:image/png;base64,"))
        self.assertTrue(result["imagePath"].endswith(".png"))
        self.assertTrue(agent._has_image(messages))

    def test_vision_model_is_used_only_when_an_image_is_present(self):
        messages = [{"role": "system", "content": "system"}]
        models = []

        def fake_call(msgs, model, **_kwargs):
            models.append(model)
            if agent._has_image(msgs):
                return json.dumps({"message": "Seen.", "action": None})
            return json.dumps({
                "message": "Looking.",
                "action": {"type": "computer", "kind": "screenshot"},
            })

        with patch.object(agent, "call_openrouter", side_effect=fake_call):
            list(agent.iter_task_events(
                "look",
                messages,
                "text-model",
                4,
                stream=False,
                approval_levels=set(),
                computer_approval_levels=set(),
                vision_model="vision-model",
            ))

        self.assertEqual(models, ["text-model", "vision-model"])

    def test_model_without_image_support_falls_back_to_text(self):
        messages = [{"role": "system", "content": "system"}]
        calls = {"count": 0}

        def fake_call(msgs, model, **_kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise agent.ImageNotSupported("HTTP 400: image input not supported")
            if calls["count"] == 1:
                return json.dumps({
                    "message": "Looking.",
                    "action": {"type": "computer", "kind": "screenshot"},
                })
            return json.dumps({"message": "No image.", "action": None})

        with patch.object(agent, "call_openrouter", side_effect=fake_call):
            events = list(agent.iter_task_events(
                "look",
                messages,
                "test-model",
                4,
                stream=False,
                approval_levels=set(),
                computer_approval_levels=set(),
            ))

        self.assertIn("notice", [event["type"] for event in events])
        self.assertFalse(agent._has_image(messages))
        self.assertTrue(any(
            isinstance(message.get("content"), str)
            and "SCREENSHOT CAPTURED" in message["content"]
            for message in messages
        ))

    def test_computer_approval_levels_are_independent_from_shell_levels(self):
        messages = [{"role": "system", "content": "system"}]
        responses = [
            json.dumps({
                "message": "Clicking.",
                "action": {"type": "computer", "kind": "mouse", "operation": "click", "x": 5, "y": 5},
            }),
            json.dumps({"message": "Done.", "action": None}),
        ]
        task = agent.iter_task_events(
            "click",
            messages,
            "test-model",
            3,
            stream=False,
            approval_levels={"SAFE", "CAUTION", "DANGEROUS"},
            computer_approval_levels=set(),
        )

        with patch.object(agent, "call_openrouter", side_effect=responses):
            with patch("computer_control.execute_computer_action", return_value={"ok": True, "detail": "clicked"}):
                events = list(task)

        self.assertNotIn("approval_required", [event["type"] for event in events])

    def test_rejected_computer_action_is_not_executed(self):
        messages = [{"role": "system", "content": "system"}]
        responses = [
            json.dumps({
                "message": "Typing.",
                "action": {"type": "computer", "kind": "keyboard", "operation": "type", "text": "format c:"},
            }),
            json.dumps({"message": "Nothing typed.", "action": None}),
        ]
        task = agent.iter_task_events(
            "type",
            messages,
            "test-model",
            3,
            stream=False,
            approval_levels=set(),
            computer_approval_levels={"CAUTION"},
        )

        with patch.object(agent, "call_openrouter", side_effect=responses):
            with patch("computer_control.execute_computer_action") as execute:
                event = next(task)
                emitted = []
                while True:
                    emitted.append(event)
                    decision = "no" if event["type"] == "approval_required" else None
                    try:
                        event = task.send(decision)
                    except StopIteration:
                        break
                execute.assert_not_called()

        rejection = next(event for event in emitted if event["type"] == "command_result")
        self.assertEqual(rejection["code"], 125)


if __name__ == "__main__":
    unittest.main()

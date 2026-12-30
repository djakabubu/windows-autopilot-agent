"""Headless tests for the Topmost Winzi overlay renderer and layout."""

from __future__ import annotations

import sys
import time
import unittest

import desktop_overlay as overlay


def _pixels(frame: bytes):
    for offset in range(0, len(frame), 4):
        yield frame[offset:offset + 4]


class MascotRenderingTests(unittest.TestCase):
    def test_renderer_follows_dpi_scale_and_outputs_valid_premultiplied_frames(self) -> None:
        for scale, expected_size in ((1.0, 120), (1.25, 150), (1.5, 180), (2.0, 240)):
            renderer = overlay.MascotRenderer(scale)
            self.assertEqual(renderer.size, expected_size)
            frame = renderer.render("idle")
            self.assertEqual(len(frame), expected_size * expected_size * 4)
            alpha_values = [pixel[3] for pixel in _pixels(frame)]
            self.assertEqual(max(alpha_values), 255)
            self.assertEqual(min(alpha_values), 0)
            self.assertGreater(sum(1 for value in alpha_values if 0 < value < 255), 100)

    def test_frame_is_premultiplied_and_edges_are_antialiased(self) -> None:
        frame = overlay.MascotRenderer(2.0).render("idle")
        size = 240
        for blue, green, red, alpha in _pixels(frame):
            self.assertLessEqual(blue, alpha)
            self.assertLessEqual(green, alpha)
            self.assertLessEqual(red, alpha)
        # Transparent sprite corners and an opaque body interior.
        for x, y in ((0, 0), (size - 1, 0), (0, size - 1), (size - 1, size - 1)):
            index = (y * size + x) * 4
            self.assertEqual(frame[index + 3], 0)
        interior = ((20 * 2) * size + (35 * 2)) * 4
        self.assertEqual(frame[interior + 3], 255)

    def test_every_expression_renders_and_differs(self) -> None:
        renderer = overlay.MascotRenderer(1.0)
        states = ("idle", "thinking", "approval", "acting", "speaking", "success", "error")
        frames = {state: renderer.render(state, phase=0.4) for state in states}
        self.assertEqual(len(frames["thinking"]), 120 * 120 * 4)
        for left, right in (
            ("idle", "error"),
            ("idle", "success"),
            ("idle", "thinking"),
            ("idle", "speaking"),
            ("success", "error"),
        ):
            differences = sum(
                1 for a, b in zip(frames[left], frames[right]) if a != b
            )
            self.assertGreater(differences, 40, f"{left} and {right} should look different")

    def test_blink_and_expression_crossfade_have_intermediate_frames(self) -> None:
        renderer = overlay.MascotRenderer(1.0)
        open_eye = renderer.render("idle", blink=0.0)
        half_blink = renderer.render("idle", blink=0.5)
        closed_eye = renderer.render("idle", blink=1.0)
        self.assertEqual(len({open_eye, half_blink, closed_eye}), 3)

        old = renderer.render("idle", transition=0.0, previous_state="idle")
        early = renderer.render("error", transition=0.25, previous_state="idle")
        late = renderer.render("error", transition=0.75, previous_state="idle")
        new = renderer.render("error", transition=1.0, previous_state="idle")
        self.assertEqual(len({old, early, late, new}), 4)

    def test_gaze_moves_both_eyes_together_and_blink_changes_eye_pixels(self) -> None:
        renderer = overlay.MascotRenderer(2.0)
        center = renderer.render("idle", gaze=(0.0, 0.0))
        left = renderer.render("idle", gaze=(-1.2, 0.0))
        right = renderer.render("idle", gaze=(1.2, 0.0))
        self.assertNotEqual(center, left)
        self.assertNotEqual(center, right)
        self.assertNotEqual(left, right)
        self.assertNotEqual(renderer.render("idle", blink=0.0),
                            renderer.render("idle", blink=0.6))

    def test_eyes_mouth_and_eyebrows_share_a_vertical_axis(self) -> None:
        self.assertAlmostEqual(
            (overlay.EYE_LEFT[0] + overlay.EYE_RIGHT[0]) / 2.0,
            overlay.FACE_CENTER_X,
        )
        self.assertEqual(overlay.EYE_LEFT[1], overlay.EYE_RIGHT[1])
        self.assertEqual(overlay.MOUTH_CENTER[0], overlay.FACE_CENTER_X)
        for state, brows in overlay.BROWS_BY_STATE.items():
            self.assertEqual(len(brows), 2, state)
            left, right = brows
            self.assertEqual(len(left), 2)
            self.assertEqual(len(right), 2)
            # Each brow sits above its own eye, and the two brows mirror each other.
            left_mid_x = (left[0][0] + left[1][0]) / 2.0
            right_mid_x = (right[0][0] + right[1][0]) / 2.0
            self.assertAlmostEqual(left_mid_x, overlay.EYE_LEFT[0], delta=0.5)
            self.assertAlmostEqual(right_mid_x, overlay.EYE_RIGHT[0], delta=0.5)
            # left runs outer->inner, right runs inner->outer, so mirror-pair them
            # outer with outer and inner with inner.
            for (lx, ly), (rx, ry) in zip(left, reversed(right)):
                self.assertAlmostEqual(lx + rx, 2.0 * overlay.FACE_CENTER_X, places=6)
                self.assertAlmostEqual(ly, ry, places=6)
                self.assertLess(ly, overlay.EYE_LEFT[1] - 2.0)
                self.assertLess(ry, overlay.EYE_RIGHT[1] - 2.0)
            # Inner ends are raised for surprise/thinking, lowered for error.
            if state == "error":
                self.assertGreater(left[1][1], left[0][1])
                self.assertGreater(right[0][1], right[1][1])
            else:
                self.assertLess(left[1][1], left[0][1])
                self.assertLess(right[0][1], right[1][1])

    def test_traced_body_is_smoothed_and_stays_inside_the_sprite(self) -> None:
        self.assertGreater(len(overlay.BODY_PATH), len(overlay.BODY_POINTS))
        xs = [point[0] for point in overlay.BODY_PATH]
        ys = [point[1] for point in overlay.BODY_PATH]
        self.assertGreaterEqual(min(xs), 0.0)
        self.assertLessEqual(max(xs), float(overlay.MASCOT_SIZE))
        self.assertGreaterEqual(min(ys), 0.0)
        self.assertLessEqual(max(ys), float(overlay.MASCOT_SIZE))


class BubbleLayoutTests(unittest.TestCase):
    def _check_inside(
        self,
        placement: overlay.BubblePlacement,
        width: int,
        height: int,
        work: tuple[int, int, int, int],
        margin: int,
    ) -> None:
        left, top, right, bottom = work
        self.assertGreaterEqual(placement.x, left + margin)
        self.assertLessEqual(placement.x + width, right - margin)
        self.assertGreaterEqual(placement.y, top + margin)
        self.assertLessEqual(placement.y + height, bottom - margin)
        self.assertGreaterEqual(placement.tail_x, 0)
        self.assertLessEqual(placement.tail_x, width)

    def test_bubble_above_mascot_stays_on_screen_and_points_at_it(self) -> None:
        work = (0, 0, 1920, 1080)
        placement = overlay.compute_bubble_placement(
            mascot_center_x=1833.0,
            mascot_top=952.0,
            mascot_bottom=1039.0,
            bubble_width=300,
            bubble_height=180,
            work_area=work,
            margin=6,
            tail_inset=24,
            overlap=2,
        )
        self.assertEqual(placement.tail_side, "above")
        self.assertEqual(placement.x, 1920 - 6 - 300)
        self.assertEqual(placement.y, 952 + 2 - 180)
        self.assertEqual(placement.tail_x, 1833 - placement.x)
        self._check_inside(placement, 300, 180, work, 6)

    def test_bubble_flips_below_when_mascot_is_at_top_edge(self) -> None:
        work = (0, 0, 1920, 1080)
        placement = overlay.compute_bubble_placement(
            mascot_center_x=960.0,
            mascot_top=4.0,
            mascot_bottom=95.0,
            bubble_width=300,
            bubble_height=180,
            work_area=work,
            margin=6,
            tail_inset=24,
            overlap=2,
        )
        self.assertEqual(placement.tail_side, "below")
        self.assertEqual(placement.x, 960 - 150)
        self.assertEqual(placement.y, 95 - 2)
        self.assertEqual(placement.tail_x, 150)
        self._check_inside(placement, 300, 180, work, 6)

    def test_bubble_clamps_to_left_right_edges_and_keeps_tail_inside(self) -> None:
        work = (0, 0, 1920, 1080)
        for center_x, expected_x in ((30.0, 6), (10.0, 6), (1910.0, 1614)):
            placement = overlay.compute_bubble_placement(
                mascot_center_x=center_x,
                mascot_top=900.0,
                mascot_bottom=991.0,
                bubble_width=300,
                bubble_height=180,
                work_area=work,
                margin=6,
                tail_inset=24,
                overlap=2,
            )
            self.assertEqual(placement.x, expected_x)
            self.assertGreaterEqual(placement.tail_x, 24)
            self.assertLessEqual(placement.tail_x, 276)
            self._check_inside(placement, 300, 180, work, 6)

    def test_bubble_works_on_negative_coordinate_monitor(self) -> None:
        work = (-1920, 0, 0, 1040)
        placement = overlay.compute_bubble_placement(
            mascot_center_x=-1873.0,
            mascot_top=920.0,
            mascot_bottom=1007.0,
            bubble_width=300,
            bubble_height=180,
            work_area=work,
            margin=6,
            tail_inset=24,
            overlap=2,
        )
        self.assertEqual(placement.x, -1920 + 6)
        self.assertEqual(placement.tail_x, -1873 - placement.x)
        self._check_inside(placement, 300, 180, work, 6)

    def test_bubble_outline_and_tail_never_leave_the_canvas(self) -> None:
        for tail_side in ("above", "below"):
            for width in (300, 180, 100, 40):
                u = 1.0
                border = max(1, int(round(2 * u)))
                edge = 2
                tail_h = 12
                tail_inset = max(edge + 1, min(24, max(edge + 1, width // 3)))
                tail_half = max(1.0, min(12.0, float(tail_inset - edge)))
                total_h = 180
                body_top = edge + (tail_h if tail_side == "below" else 0)
                body_bottom = total_h - edge - (tail_h if tail_side == "above" else 0)
                tail_x = width / 2.0
                points = overlay.bubble_outline_points(
                    width=width,
                    height=total_h,
                    inset=edge,
                    body_top=body_top,
                    body_bottom=body_bottom,
                    radius=10,
                    tail_side=tail_side,
                    tail_x=tail_x,
                    tail_half=tail_half,
                    tail_height=tail_h,
                )
                xs = [point[0] for point in points]
                ys = [point[1] for point in points]
                self.assertGreaterEqual(min(xs), edge - 1e-6)
                self.assertLessEqual(max(xs), width - edge + 1e-6)
                self.assertGreaterEqual(min(ys), edge - 1e-6)
                self.assertLessEqual(max(ys), total_h - edge + 1e-6)
                tip_y = total_h - edge if tail_side == "above" else edge
                self.assertTrue(any(abs(y - tip_y) < 1e-6 for y in ys))

    def test_mascot_clamp_handles_offscreen_and_negative_positions(self) -> None:
        work = (-1920, 0, 0, 1040)
        self.assertEqual(overlay.clamp_mascot_position(-5000, -50, 120, work), (-1920, 0))
        self.assertEqual(overlay.clamp_mascot_position(500, 5000, 120, work), (-120, 920))
        self.assertEqual(overlay.clamp_mascot_position(-500, 300, 120, work), (-500, 300))

    def test_dpi_scale_mapping(self) -> None:
        self.assertAlmostEqual(overlay._dpi_to_scale(96), 1.0)
        self.assertAlmostEqual(overlay._dpi_to_scale(120), 1.25)
        self.assertAlmostEqual(overlay._dpi_to_scale(144), 1.5)
        self.assertAlmostEqual(overlay._dpi_to_scale(192), 2.0)
        self.assertAlmostEqual(overlay._dpi_to_scale(1), 0.5)
        self.assertAlmostEqual(overlay._dpi_to_scale(1000), 4.0)

    @unittest.skipIf(sys.platform == "win32", "Linux fallback check")
    def test_non_windows_environment_helpers_have_safe_fallbacks(self) -> None:
        self.assertEqual(overlay._monitor_work_area(100, 100, 1280, 720), (0, 0, 1280, 720))
        self.assertEqual(overlay._get_dpi_for_point(100, 100), 96)


class _FakeRoot:
    def __init__(self) -> None:
        self.pointer = (0, 0)
        self.scheduled: list[tuple[int, object]] = []
        self.cancelled: list[str] = []
        self._next_job = 0

    def winfo_pointerx(self) -> int:
        return self.pointer[0]

    def winfo_pointery(self) -> int:
        return self.pointer[1]

    def after(self, milliseconds: int, callback):
        self._next_job += 1
        job = f"job-{self._next_job}"
        self.scheduled.append((milliseconds, callback))
        return job

    def after_cancel(self, job: str) -> None:
        self.cancelled.append(job)


class AnimationStateTests(unittest.TestCase):
    def _overlay(self) -> tuple[overlay.WinziOverlay, _FakeRoot]:
        instance = overlay.WinziOverlay()
        root = _FakeRoot()
        instance._root = root
        instance._visible = True
        instance._capturing = False
        instance._closing = False
        instance._mascot_x = 0
        instance._mascot_y = 0
        instance._scale = 1.0
        instance._size = overlay.MASCOT_SIZE
        return instance, root

    def test_state_change_starts_and_finishes_a_smooth_crossfade(self) -> None:
        instance, root = self._overlay()
        paints: list[tuple[bool, float]] = []
        instance._paint_mascot = lambda force=False: paints.append(
            (force, instance._transition)
        )  # type: ignore[method-assign]
        instance._set_state("thinking")
        self.assertEqual(instance._state, "thinking")
        self.assertEqual(instance._previous_state, "idle")
        self.assertEqual(instance._transition, 0.0)

        for _ in range(4):
            instance._frame_last = time.monotonic() - 0.08
            instance._frame()
        self.assertIsNone(instance._previous_state)
        self.assertEqual(instance._transition, 1.0)
        self.assertGreaterEqual(len(paints), 4)
        self.assertEqual(root.scheduled[-1], (overlay.FRAME_MS, instance._frame))

    def test_blink_and_gaze_are_eased_over_time(self) -> None:
        instance, root = self._overlay()
        painted: list[tuple[float, float, float]] = []
        instance._paint_mascot = lambda force=False: painted.append(
            (instance._blink_amount, instance._gaze_x, instance._gaze_y)
        )  # type: ignore[method-assign]
        root.pointer = (instance._mascot_x + 200, instance._mascot_y + 20)
        instance._blink_target = 1.0
        instance._frame_last = time.monotonic() - 0.03
        instance._frame()
        self.assertGreater(instance._blink_amount, 0.0)
        self.assertLess(instance._blink_amount, 1.0)
        self.assertGreater(instance._gaze_x, 0.0)
        self.assertLess(instance._gaze_x, 1.6)

        for _ in range(10):
            instance._frame_last = time.monotonic() - 0.033
            instance._frame()
        self.assertEqual(instance._blink_amount, 1.0)
        previous_gaze = instance._gaze_x
        instance._blink_target = 0.0
        instance._frame_last = time.monotonic() - 0.033
        instance._frame()
        self.assertLess(instance._blink_amount, 1.0)
        self.assertGreater(instance._gaze_x, previous_gaze)

    def test_blink_scheduler_uses_close_pause_and_random_rest(self) -> None:
        instance, root = self._overlay()
        instance._schedule_blink()
        self.assertEqual(instance._blink_target, 1.0)
        self.assertEqual(root.scheduled[-1][0], 140)
        instance._end_blink()
        self.assertEqual(instance._blink_target, 0.0)
        delay, callback = root.scheduled[-1]
        self.assertTrue(2400 <= delay <= 4800)
        self.assertEqual(callback, instance._schedule_blink)

    def test_hidden_overlay_does_not_keep_animating(self) -> None:
        instance, root = self._overlay()
        instance._visible = False
        instance._frame()
        self.assertEqual(root.scheduled, [])

    def test_compat_helpers_render_frame_and_clamp_gaze(self) -> None:
        instance, root = self._overlay()
        root.pointer = (10000, 10000)
        gaze_x, gaze_y = instance._gaze()
        self.assertEqual(gaze_x, 1.6)
        self.assertEqual(gaze_y, 1.0)
        frame = instance._compose_frame()
        self.assertEqual(len(frame), overlay.MASCOT_SIZE * overlay.MASCOT_SIZE * 4)
        self.assertIsNotNone(instance._renderer)

    def test_content_helpers_preserve_approval_and_truncate_long_text(self) -> None:
        instance, _ = self._overlay()
        instance._title = "Serve la tua conferma"
        instance._detail = "Rischio CAUTION: decidi tu."
        instance._approval = {
            "id": "a1",
            "risk": "DANGEROUS",
            "reason": "Il comando modifica file.",
            "reasons": ["tocca il disco", "non è reversibile"],
            "command": "Remove-Item -Recurse C:\\temp",
        }
        detail, approval_text, command = instance._effective_texts()
        self.assertEqual(detail, instance._detail)
        self.assertIn("Il comando modifica file.", approval_text)
        self.assertIn("• tocca il disco", approval_text)
        self.assertIn("Remove-Item", command)
        self.assertEqual(instance._status_color(), overlay.RISK_COLORS["DANGEROUS"])
        self.assertEqual(instance._truncate("abcdefghij", 5), "abcd…")
        self.assertEqual(instance._truncate("abc", 5), "abc")
        self.assertEqual(instance._truncate("abc", 0), "")
        self.assertEqual(instance._short("  a   b  ", 10), "a b")
        self.assertEqual(instance._short("abcdefghij", 5), "abcd…")


class _FakeWindow:
    def __init__(self) -> None:
        self.actions: list[str] = []

    def deiconify(self) -> None:
        self.actions.append("deiconify")

    def withdraw(self) -> None:
        self.actions.append("withdraw")


class MainWindowVisibilityTests(unittest.TestCase):
    def _overlay(self) -> overlay.WinziOverlay:
        instance = overlay.WinziOverlay()
        instance._root = _FakeRoot()
        instance._mascot = _FakeWindow()  # type: ignore[assignment]
        instance._bubble = _FakeWindow()  # type: ignore[assignment]
        return instance

    def test_title_matcher_accepts_edge_app_title_and_browser_tabs(self) -> None:
        for title in (
            "Winzi",
            " Winzi ",
            "Winzi - Personal - Microsoft Edge",
            "Winzi (1)",
        ):
            self.assertTrue(overlay._is_winzi_main_window_title(title), title)
        for title in ("", "tk", "WinziApp", "Altro - Winzi", "Windows Autopilot"):
            self.assertFalse(overlay._is_winzi_main_window_title(title), title)

    def test_minimized_only_with_existing_iconic_winzi_windows(self) -> None:
        self.assertFalse(overlay._main_window_minimized([]))
        self.assertTrue(overlay._main_window_minimized([("Winzi", True)]))
        self.assertFalse(overlay._main_window_minimized([("Winzi", False)]))
        self.assertFalse(
            overlay._main_window_minimized([("Winzi", True), ("Winzi - Edge", False)])
        )

    @unittest.skipIf(sys.platform == "win32", "Linux fallback check")
    def test_window_detection_is_disabled_off_windows(self) -> None:
        self.assertFalse(overlay._winzi_main_window_minimized())

    def test_show_is_blocked_while_main_window_is_visible(self) -> None:
        instance = self._overlay()
        instance._minimized = False
        instance._show()
        self.assertFalse(instance._visible)
        self.assertEqual(instance._mascot.actions, [])
        self.assertEqual(instance._bubble.actions, [])

    def test_transition_to_minimized_shows_mascot_only_without_approval(self) -> None:
        instance = self._overlay()
        calls: list[tuple[bool, bool]] = []

        def record_show(click_through: bool = True, bubble: bool = True) -> None:
            calls.append((click_through, bubble))

        instance._show = record_show  # type: ignore[method-assign]
        instance._apply_main_window_state(True)
        self.assertTrue(instance._minimized)
        self.assertEqual(calls, [(True, False)])
        instance._apply_main_window_state(True)
        self.assertEqual(calls, [(True, False)])

    def test_transition_to_minimized_shows_approval_bubble(self) -> None:
        instance = self._overlay()
        instance._approval = {"id": "a1"}
        calls: list[tuple[bool, bool]] = []

        def record_show(click_through: bool = True, bubble: bool = True) -> None:
            calls.append((click_through, bubble))

        instance._show = record_show  # type: ignore[method-assign]
        instance._apply_main_window_state(True)
        self.assertEqual(calls, [(False, True)])

    def test_restoring_main_window_hides_overlay(self) -> None:
        instance = self._overlay()
        instance._minimized = True
        instance._visible = True
        instance._bubble_visible = True
        instance._apply_main_window_state(False)
        self.assertFalse(instance._minimized)
        self.assertFalse(instance._visible)
        self.assertFalse(instance._bubble_visible)
        self.assertEqual(instance._mascot.actions, ["withdraw"])
        self.assertEqual(instance._bubble.actions, ["withdraw"])

    def test_idle_hide_keeps_mascot_while_minimized_but_hides_bubble(self) -> None:
        instance = self._overlay()
        instance._minimized = True
        instance._visible = True
        instance._bubble_visible = True
        instance._hide()
        self.assertTrue(instance._visible)
        self.assertFalse(instance._bubble_visible)
        self.assertEqual(instance._mascot.actions, [])
        self.assertEqual(instance._bubble.actions, ["withdraw"])

    def test_idle_hide_removes_overlay_when_main_window_is_visible(self) -> None:
        instance = self._overlay()
        instance._minimized = False
        instance._visible = True
        instance._bubble_visible = True
        instance._hide()
        self.assertFalse(instance._visible)
        self.assertEqual(instance._mascot.actions, ["withdraw"])
        self.assertEqual(instance._bubble.actions, ["withdraw"])

    def test_capture_finish_respects_main_window_state(self) -> None:
        instance = self._overlay()
        calls: list[tuple[bool, bool]] = []

        def record_show(click_through: bool = True, bubble: bool = True) -> None:
            calls.append((click_through, bubble))

        instance._show = record_show  # type: ignore[method-assign]
        instance._capturing = True
        instance._end_capture()
        self.assertEqual(calls, [])
        instance._capturing = True
        instance._minimized = True
        instance._visible = False
        instance._approval = None
        instance._end_capture()
        self.assertEqual(calls, [(True, False)])

    def test_poll_reads_main_window_state_before_events(self) -> None:
        instance = self._overlay()
        applied: list[bool] = []
        instance._apply_main_window_state = applied.append  # type: ignore[method-assign]
        original_state = overlay._winzi_main_window_minimized
        original_request = overlay._request_json
        overlay._winzi_main_window_minimized = lambda: True  # type: ignore[assignment]
        overlay._request_json = lambda path, body=None: []  # type: ignore[assignment]
        try:
            instance._poll()
        finally:
            overlay._winzi_main_window_minimized = original_state  # type: ignore[assignment]
            overlay._request_json = original_request  # type: ignore[assignment]
        self.assertEqual(applied, [True])
        self.assertEqual(instance._root.scheduled[-1], (overlay.POLL_MS, instance._poll))


class StepByStepOverlayTests(unittest.TestCase):
    def _overlay(self) -> overlay.WinziOverlay:
        instance = overlay.WinziOverlay()
        instance._root = _FakeRoot()
        instance._visible = False
        instance._minimized = True
        instance._refresh = lambda *args, **kwargs: None  # type: ignore[method-assign]
        return instance

    def test_continue_event_shows_button_and_click_sends_once(self):
        instance = self._overlay()
        instance._handle_event({
            "type": "continue_required",
            "id": "c1",
            "text": "Adesso apro Word.",
            "step": 2,
        })
        self.assertEqual(instance._continue["id"], "c1")
        self.assertEqual(instance._detail, "Adesso apro Word.")
        self.assertEqual(instance._title, "Serve un tuo Avanti")
        self.assertFalse(instance._continuing)

        calls: list[tuple[str, object]] = []
        original = overlay._request_json

        def fake_request(path, body=None):
            calls.append((path, body))
            return {"ok": True}

        overlay._request_json = fake_request  # type: ignore[assignment]
        try:
            instance._continue_next()
            instance._continue_next()
        finally:
            overlay._request_json = original  # type: ignore[assignment]

        self.assertEqual(calls, [("/api/continue", {"continueId": "c1"})])
        self.assertTrue(instance._continuing)
        instance._handle_event({"type": "continue_decided", "id": "c1", "accepted": True})
        self.assertIsNone(instance._continue)
        self.assertFalse(instance._continuing)
        self.assertEqual(instance._state, "acting")

    def test_continue_error_allows_retry(self):
        instance = self._overlay()
        instance._handle_event({
            "type": "continue_required", "id": "c1", "text": "Passo", "step": 1,
        })
        calls: list[tuple[str, object]] = []
        responses = [
            {"ok": False, "error": "Richiesta non più attiva."},
            {"ok": True},
        ]
        original = overlay._request_json

        def fake_request(path, body=None):
            calls.append((path, body))
            return responses.pop(0)

        overlay._request_json = fake_request  # type: ignore[assignment]
        try:
            instance._continue_next()
            self.assertFalse(instance._continuing)
            self.assertEqual(instance._continue["id"], "c1")
            self.assertIn("non più attiva", instance._detail)
            instance._continue_next()
            self.assertTrue(instance._continuing)
        finally:
            overlay._request_json = original  # type: ignore[assignment]
        self.assertEqual(len(calls), 2)

    def test_snapshot_reconstructs_continue_and_finish_clears_it(self):
        instance = self._overlay()
        instance._visible = True
        refreshes: list[bool] = []
        instance._refresh = lambda *args, **kwargs: refreshes.append(  # type: ignore[method-assign]
            bool(kwargs.get("click_through", args[0] if args else True))
        )
        instance._apply_snapshot({
            "ok": True,
            "busy": True,
            "messages": [],
            "approval": None,
            "continue": {"id": "c1", "text": "Passo", "step": 1},
            "state": "speaking",
        })
        self.assertEqual(instance._continue["id"], "c1")
        self.assertEqual(refreshes, [False])

        instance._handle_event({"type": "task_finished"})
        self.assertIsNone(instance._continue)
        self.assertFalse(instance._continuing)

    def test_conversation_reset_clears_continue(self):
        instance = self._overlay()
        instance._continue = {"id": "c1", "text": "Passo", "step": 1}
        instance._continuing = True
        instance._apply_conversation_reset()
        self.assertIsNone(instance._continue)
        self.assertFalse(instance._continuing)


class InteractionAndChatHelperTests(unittest.TestCase):
    def test_interaction_tracker_distinguishes_click_double_click_and_drag(self):
        tracker = overlay.InteractionTracker(
            move_threshold=4, double_click_ms=300, double_click_distance=6,
        )
        tracker.press(100, 100, 0.0)
        self.assertEqual(tracker.release(101, 101, 0.05), "single")
        tracker.press(101, 101, 0.1)
        self.assertEqual(tracker.release(102, 101, 0.15), "double")

        tracker.press(100, 100, 1.0)
        self.assertFalse(tracker.move(102, 101))
        self.assertEqual(tracker.release(102, 101, 1.05), "single")

        tracker.press(100, 100, 2.0)
        self.assertTrue(tracker.move(120, 100))
        self.assertEqual(tracker.release(120, 100, 2.05), "drag")
        tracker.press(120, 100, 2.1)
        self.assertFalse(tracker.move(121, 100))
        self.assertEqual(tracker.release(121, 100, 2.15), "single")

    def test_mascot_settings_normalization_enforces_autonomous_interactive(self):
        self.assertEqual(
            overlay.normalize_mascot_settings({"autonomous": True, "interactive": False}),
            {
                "interactive": True,
                "autonomous": True,
                "show_chat": True,
                "always_on_top": True,
            },
        )
        self.assertEqual(
            overlay.normalize_mascot_settings(
                {"always_on_top": False},
                base={"interactive": False, "show_chat": False},
            ),
            {
                "interactive": False,
                "autonomous": False,
                "show_chat": False,
                "always_on_top": False,
            },
        )

    def test_overlay_visibility_respects_minimized_and_autonomous_rules(self):
        self.assertTrue(overlay.overlay_should_show(True, True, False))
        self.assertFalse(overlay.overlay_should_show(False, True, True))
        self.assertFalse(overlay.overlay_should_show(False, False, False))
        self.assertTrue(overlay.overlay_should_show(False, False, True))

    def test_chat_window_stays_inside_work_area_and_negative_monitor(self):
        for work in ((0, 0, 1920, 1080), (-1920, 0, 0, 1040), (0, 0, 360, 320)):
            width, height = overlay.chat_window_size(1.0, work)
            left, top, right, bottom = work
            self.assertLessEqual(width, right - left)
            self.assertLessEqual(height, bottom - top)
            for mascot_x in (left, (left + right) // 2, right - 120):
                x, y = overlay.compute_chat_placement(
                    mascot_center_x=mascot_x + 47,
                    mascot_top=top + 4,
                    mascot_bottom=bottom - 20,
                    chat_width=width,
                    chat_height=height,
                    work_area=work,
                    margin=8,
                )
                self.assertGreaterEqual(x, left + 8 - 1)
                self.assertLessEqual(x + width, right - 8 + 1)
                self.assertGreaterEqual(y, top + 8 - 1)
                self.assertLessEqual(y + height, bottom - 8 + 1)

    def test_chat_transcript_formats_all_message_kinds(self):
        entries = overlay.chat_transcript_entries([
            {"id": "1", "kind": "user", "text": "Ciao"},
            {"id": "2", "kind": "assistant", "text": "Come posso aiutarti?"},
            {"id": "3", "kind": "notice", "text": "Attività fermata."},
            {"id": "4", "kind": "error", "text": "Errore di rete"},
            {
                "id": "5",
                "kind": "result",
                "command": "Get-Date",
                "stdout": "2026",
                "stderr": "",
                "code": 0,
                "duration": 1.2,
            },
        ])
        self.assertEqual([tag for tag, _text in entries], [
            "user", "assistant", "notice", "error", "result",
        ])
        self.assertIn("Tu\nCiao", entries[0][1])
        self.assertIn("Winzi\nCome posso aiutarti?", entries[1][1])
        self.assertEqual(entries[2][1], "Attività fermata.")
        self.assertIn("Errore\nErrore di rete", entries[3][1])
        self.assertIn("Comando completato", entries[4][1])
        self.assertIn("Get-Date", entries[4][1])
        self.assertIn("2026", entries[4][1])

    def test_overlay_applies_settings_and_syncs_conversation_events(self):
        instance = overlay.WinziOverlay()
        root = _FakeRoot()
        instance._root = root
        instance._visible = False
        instance._minimized = True
        instance._chat_open = False
        instance._refresh = lambda *args, **kwargs: None  # type: ignore[method-assign]
        instance._apply_mascot_settings(
            {"interactive": False, "autonomous": False, "show_chat": False, "always_on_top": False}
        )
        self.assertFalse(instance._mascot_settings["always_on_top"])
        instance._handle_event({"type": "conversation_message", "message": {"id": "m1", "kind": "user", "text": "ciao"}})
        instance._handle_event({"type": "conversation_message", "message": {"id": "m1", "kind": "user", "text": "ciao aggiornato"}})
        self.assertEqual(len(instance._conversation), 1)
        self.assertEqual(instance._conversation[0]["text"], "ciao aggiornato")
        instance._handle_event({"type": "conversation_reset"})
        self.assertEqual(instance._conversation, [])
        instance._busy = True
        instance._handle_event({"type": "conversation_message", "message": {"id": "m2", "kind": "result", "command": "x", "code": 0}})
        self.assertEqual(instance._conversation[-1]["kind"], "result")

    def test_status_event_updates_busy_and_chat_controls(self):
        instance = overlay.WinziOverlay()
        instance._root = _FakeRoot()
        instance._visible = True
        instance._minimized = True
        instance._refresh = lambda *args, **kwargs: None  # type: ignore[method-assign]
        instance._handle_event({"type": "status", "status": "acting", "step": 1, "max_steps": 5})
        self.assertTrue(instance._busy)
        self.assertEqual(instance._state, "acting")
        instance._handle_event({"type": "status", "status": "idle"})
        self.assertFalse(instance._busy)
        self.assertEqual(instance._title, "Attività fermata")

    def test_poll_shows_mascot_when_main_window_closed_in_autonomous_mode(self):
        instance = overlay.WinziOverlay()
        instance._root = _FakeRoot()
        instance._mascot_settings["autonomous"] = True
        applied: list[bool] = []
        instance._apply_main_window_state = applied.append  # type: ignore[method-assign]
        original_min = overlay._winzi_main_window_minimized
        original_present = overlay._winzi_main_window_present
        original_request = overlay._request_json
        overlay._winzi_main_window_minimized = lambda: False  # type: ignore[assignment]
        overlay._winzi_main_window_present = lambda: False  # type: ignore[assignment]
        overlay._request_json = lambda path, body=None: []  # type: ignore[assignment]
        try:
            instance._poll()
        finally:
            overlay._winzi_main_window_minimized = original_min  # type: ignore[assignment]
            overlay._winzi_main_window_present = original_present  # type: ignore[assignment]
            overlay._request_json = original_request  # type: ignore[assignment]
        self.assertEqual(applied, [True])

    def test_disabled_interactive_mode_ignores_single_and_double_clicks(self):
        instance = overlay.WinziOverlay()
        instance._mascot_settings["interactive"] = False
        instance._toggle_chat = lambda: (_ for _ in ()).throw(AssertionError("chat opened"))  # type: ignore[method-assign]
        instance._show_main_window = lambda: (_ for _ in ()).throw(AssertionError("window opened"))  # type: ignore[method-assign]
        instance._handle_single_click()
        instance._handle_double_click()

    def test_decide_ignores_duplicate_and_allows_retry_after_error(self):
        instance = overlay.WinziOverlay()
        instance._root = _FakeRoot()
        instance._visible = True
        instance._minimized = True
        instance._refresh = lambda *args, **kwargs: None  # type: ignore[method-assign]
        instance._approval = {"id": "a1", "command": "x", "risk": "CAUTION"}
        calls: list[tuple[str, object]] = []
        original = overlay._request_json
        def fake_request(path, body=None):
            calls.append((path, body))
            return {"ok": True}
        overlay._request_json = fake_request  # type: ignore[assignment]
        try:
            instance._decide(True)
            instance._decide(False)
        finally:
            overlay._request_json = original  # type: ignore[assignment]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "/api/approval")
        self.assertEqual(calls[0][1], {"approvalId": "a1", "approved": True})
        self.assertTrue(instance._deciding)
        instance._handle_event({"type": "approval_decided", "id": "a1", "approved": True})
        self.assertIsNone(instance._approval)
        self.assertFalse(instance._deciding)


class _FakeWidget:
    def __init__(self) -> None:
        self.config: dict[str, object] = {}
        self.mapped = False
        self.pack_options: dict[str, object] = {}

    def configure(self, **options) -> None:
        self.config.update(options)

    def winfo_ismapped(self) -> bool:
        return self.mapped

    def pack(self, **options) -> None:
        self.mapped = True
        self.pack_options = options

    def pack_forget(self) -> None:
        self.mapped = False


def _voice_snapshot(active: bool) -> dict[str, object]:
    if not active:
        return {
            "enabled": True,
            "available": True,
            "engine": "fake",
            "engine_error": "",
            "state": "idle",
            "current": None,
            "queue": [],
            "queue_length": 0,
            "last_error": "",
        }
    return {
        "enabled": True,
        "available": True,
        "engine": "fake",
        "engine_error": "",
        "state": "speaking",
        "current": {
            "id": "v1",
            "kind": "assistant",
            "text": "Ciao",
            "state": "speaking",
        },
        "queue": [
            {"id": "v2", "kind": "notice", "text": "Nota", "state": "queued"},
        ],
        "queue_length": 1,
        "last_error": "",
    }


class VoiceOverlayTests(unittest.TestCase):
    def _overlay(self) -> overlay.WinziOverlay:
        instance = overlay.WinziOverlay()
        instance._root = _FakeRoot()
        instance._minimized = True
        instance._visible = True
        return instance

    def test_voice_state_event_makes_bubble_interactive_and_idle_releases_it(self):
        instance = self._overlay()
        refreshes: list[bool] = []
        instance._refresh = lambda *args, **kwargs: refreshes.append(  # type: ignore[method-assign]
            bool(kwargs.get("click_through", args[0] if args else True))
        )
        instance._handle_event({
            "type": "voice_state",
            "voice": _voice_snapshot(True),
        })
        self.assertTrue(instance._has_active_voice())
        self.assertTrue(instance._has_pending_attention())
        self.assertEqual(refreshes[-1], False)
        self.assertEqual(instance._voice["current"]["text"], "Ciao")

        instance._handle_event({
            "type": "voice_state",
            "voice": _voice_snapshot(False),
        })
        self.assertFalse(instance._has_active_voice())
        self.assertFalse(instance._has_pending_attention())
        self.assertEqual(refreshes[-1], True)

    def test_snapshot_restores_active_voice_for_the_skip_control(self):
        instance = self._overlay()
        instance._visible = False
        instance._refresh = lambda *args, **kwargs: None  # type: ignore[method-assign]
        instance._apply_snapshot({
            "ok": True,
            "busy": True,
            "messages": [],
            "approval": None,
            "continue": None,
            "state": "speaking",
            "voice": _voice_snapshot(True),
        })
        self.assertTrue(instance._has_active_voice())
        self.assertEqual(instance._voice["current"]["id"], "v1")

    def test_skip_control_posts_once_and_ignores_duplicate_clicks(self):
        instance = self._overlay()
        instance._visible = False
        instance._voice = _voice_snapshot(True)
        calls: list[tuple[str, object]] = []
        original = overlay._request_json

        def fake_request(path, body=None):
            calls.append((path, body))
            return {"ok": True, "voice": _voice_snapshot(False)}

        overlay._request_json = fake_request  # type: ignore[assignment]
        try:
            instance._skip_voice()
            self.assertEqual(calls, [("/api/voice/skip", {})])
            self.assertFalse(instance._has_active_voice())

            instance._voice = _voice_snapshot(True)
            instance._voice_skipping = True
            instance._skip_voice()
            self.assertEqual(len(calls), 1)
        finally:
            overlay._request_json = original  # type: ignore[assignment]

    def test_active_voice_keeps_bubble_clickable_and_open_until_finished(self):
        instance = self._overlay()
        instance._mascot = _FakeWindow()  # type: ignore[assignment]
        instance._bubble = _FakeWindow()  # type: ignore[assignment]
        instance._voice = _voice_snapshot(True)
        instance._minimized = False
        calls: list[tuple[bool, bool]] = []

        def record_show(click_through: bool = True, bubble: bool = True) -> None:
            calls.append((click_through, bubble))

        instance._show = record_show  # type: ignore[method-assign]
        instance._apply_main_window_state(True)
        self.assertEqual(calls, [(False, True)])

        instance._visible = True
        instance._bubble_visible = True
        instance._hide()
        self.assertTrue(instance._bubble_visible)
        self.assertEqual(instance._bubble.actions, [])

        instance._voice = _voice_snapshot(False)
        instance._hide()
        self.assertFalse(instance._bubble_visible)
        self.assertEqual(instance._bubble.actions, ["withdraw"])

    def test_compact_chat_shows_and_enables_skip_voice_control(self):
        instance = self._overlay()
        instance._chat_window = object()
        instance._chat_status = _FakeWidget()  # type: ignore[assignment]
        instance._chat_dot = None
        instance._chat_buttons = {"skip_voice": _FakeWidget()}
        instance._chat_voice_frame = _FakeWidget()
        instance._chat_voice_label = _FakeWidget()
        instance._chat_footer = _FakeWidget()
        instance._voice = _voice_snapshot(True)

        instance._refresh_chat_controls()

        button = instance._chat_buttons["skip_voice"]
        self.assertEqual(button.config["state"], "normal")
        self.assertEqual(button.config["text"], "Salta lettura")
        self.assertTrue(instance._chat_voice_frame.mapped)
        self.assertIn("in coda", instance._chat_voice_label.config["text"])

        instance._voice = _voice_snapshot(False)
        instance._refresh_chat_controls()
        self.assertEqual(button.config["state"], "disabled")
        self.assertFalse(instance._chat_voice_frame.mapped)


if __name__ == "__main__":
    unittest.main()

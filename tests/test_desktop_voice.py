"""Headless tests for the desktop voice queue and coordinator."""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
import types
import unittest
from unittest import mock

from desktop_voice import (
    EdgeTtsEngine,
    FallbackVoiceEngine,
    VoiceCoordinator,
    VoiceCancelled,
    VoiceError,
    _edge_default_voice,
    _synthesize_edge_audio,
)


class FakeVoiceEngine:
    """Controllable speech engine used to test ordering and cancellation."""

    name = "fake"
    available = True

    def __init__(self, hold: bool = True, fail_once=(), fail_always=()) -> None:
        self.hold = hold
        self.fail_once = set(fail_once)
        self.fail_always = set(fail_always)
        self.calls: list[str] = []
        self.started: list[str] = []
        self._condition = threading.Condition()
        self._release_events: list[threading.Event] = []

    def speak(self, text, on_started, cancel_event) -> None:
        with self._condition:
            self.calls.append(text)
            release = threading.Event()
            self._release_events.append(release)
            self._condition.notify_all()
        if text in self.fail_always:
            raise VoiceError("Motore voce di prova non disponibile.")
        if text in self.fail_once:
            self.fail_once.remove(text)
            raise VoiceError("Errore di avvio del motore voce di prova.")
        if cancel_event.is_set():
            raise VoiceCancelled()
        on_started()
        with self._condition:
            self.started.append(text)
            self._condition.notify_all()
        if self.hold:
            while not release.is_set():
                if cancel_event.is_set():
                    raise VoiceCancelled()
                release.wait(0.01)
        if cancel_event.is_set():
            raise VoiceCancelled()

    def release(self, text: str) -> None:
        with self._condition:
            for index in range(len(self.calls)):
                if self.calls[index] == text and not self._release_events[index].is_set():
                    self._release_events[index].set()
                    return
        raise AssertionError(f"Nessuna lettura attiva per {text!r}")

    def release_all(self) -> None:
        with self._condition:
            for event in self._release_events:
                event.set()

    def wait_for_calls(self, count: int, timeout: float = 3.0) -> None:
        with self._condition:
            if not self._condition.wait_for(
                lambda: len(self.calls) >= count, timeout=timeout,
            ):
                raise AssertionError(
                    f"Attese {count} chiamate voce, viste {self.calls!r}"
                )

    def wait_for_started(self, text: str, timeout: float = 3.0) -> None:
        with self._condition:
            if not self._condition.wait_for(
                lambda: text in self.started, timeout=timeout,
            ):
                raise AssertionError(
                    f"Atteso avvio di {text!r}, avviati {self.started!r}"
                )


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Condizione non raggiunta entro il tempo previsto.")


class VoiceCoordinatorTests(unittest.TestCase):
    def _coordinator(self, engine=None, enabled: bool = True):
        engine = engine or FakeVoiceEngine()
        coordinator = VoiceCoordinator(engine=engine, enabled=enabled)
        self.addCleanup(coordinator.shutdown)
        return coordinator, engine

    def test_queue_plays_one_voice_at_a_time_in_fifo_order(self):
        coordinator, engine = self._coordinator()
        first, wait_first = coordinator.enqueue("Prima voce.", "assistant")
        second, wait_second = coordinator.enqueue("Seconda voce.", "notice")

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertFalse(wait_first)
        self.assertTrue(wait_second)
        engine.wait_for_started("Prima voce.")
        self.assertEqual(engine.calls, ["Prima voce."])
        snapshot = coordinator.snapshot()
        self.assertEqual(snapshot["state"], "speaking")
        self.assertEqual(snapshot["current"]["text"], "Prima voce.")
        self.assertEqual([item["text"] for item in snapshot["queue"]], ["Seconda voce."])

        engine.release("Prima voce.")
        engine.wait_for_started("Seconda voce.")
        self.assertEqual(engine.calls, ["Prima voce.", "Seconda voce."])
        engine.release("Seconda voce.")
        _wait_until(lambda: coordinator.snapshot()["state"] == "idle")
        history = coordinator.history()
        self.assertEqual([entry["state"] for entry in history], ["finished", "finished"])

    def test_only_allowed_kinds_and_full_text_are_kept(self):
        coordinator, engine = self._coordinator(enabled=True)
        long_text = "Messaggio lungo. " + ("parola " * 90)
        item, must_wait = coordinator.enqueue(long_text, "assistant")
        self.assertIsNotNone(item)
        self.assertFalse(must_wait)
        self.assertIsNone(coordinator.enqueue(long_text, "status")[0])
        self.assertIsNone(coordinator.enqueue(long_text, "approval")[0])
        self.assertIsNone(coordinator.enqueue(long_text, "command_result")[0])
        self.assertIsNone(coordinator.enqueue("   ", "assistant")[0])
        engine.wait_for_started(long_text)
        snapshot = coordinator.snapshot()
        self.assertEqual(snapshot["current"]["text"], long_text)
        self.assertGreater(len(snapshot["current"]["text"]), 320)
        engine.release(long_text)
        _wait_until(lambda: coordinator.snapshot()["state"] == "idle")

    def test_disabled_voice_drops_bubbles_without_starting_worker(self):
        coordinator, engine = self._coordinator(enabled=False)
        self.assertEqual(coordinator.enqueue("Non leggere.", "assistant"), (None, False))
        time.sleep(0.05)
        self.assertEqual(engine.calls, [])

    def test_skip_stops_current_starts_next_and_is_idempotent(self):
        coordinator, engine = self._coordinator()
        first, _ = coordinator.enqueue("Prima.", "assistant")
        second, _ = coordinator.enqueue("Seconda.", "assistant")
        engine.wait_for_started("Prima.")

        result = coordinator.skip()
        self.assertTrue(result["ok"])
        self.assertEqual(result["skipped"], first.id)
        engine.wait_for_started("Seconda.")
        self.assertEqual(engine.calls, ["Prima.", "Seconda."])

        engine.release("Seconda.")
        _wait_until(lambda: coordinator.snapshot()["state"] == "idle")
        history = coordinator.history()
        self.assertEqual([entry["state"] for entry in history], ["skipped", "finished"])
        self.assertEqual(history[1]["id"], second.id)

        idle_result = coordinator.skip()
        self.assertTrue(idle_result["ok"])
        self.assertIsNone(idle_result["skipped"])

    def test_disable_cancels_current_clears_queue_and_unblocks_wait(self):
        coordinator, engine = self._coordinator()
        first, _ = coordinator.enqueue("Prima.", "assistant")
        second, _ = coordinator.enqueue("Seconda.", "assistant")
        engine.wait_for_started("Prima.")
        wait_result: list[bool] = []
        waiter = threading.Thread(
            target=lambda: wait_result.append(coordinator.wait_started(second)),
        )
        waiter.start()
        time.sleep(0.05)
        self.assertEqual(wait_result, [])

        coordinator.disable()
        waiter.join(timeout=2)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(wait_result, [False])
        _wait_until(lambda: coordinator.snapshot()["current"] is None)
        snapshot = coordinator.snapshot()
        self.assertFalse(snapshot["enabled"])
        self.assertEqual(snapshot["queue"], [])
        states = {entry["id"]: entry["state"] for entry in coordinator.history()}
        self.assertEqual(states[first.id], "skipped")
        self.assertEqual(states[second.id], "skipped")
        self.assertEqual(engine.calls, ["Prima."])

    def test_engine_failure_reports_error_and_next_bubble_still_plays(self):
        engine = FakeVoiceEngine(fail_once={"Prima."})
        coordinator, engine = self._coordinator(engine=engine)
        first, _ = coordinator.enqueue("Prima.", "assistant")
        second, _ = coordinator.enqueue("Seconda.", "notice")
        self.assertFalse(coordinator.wait_started(first))
        engine.wait_for_started("Seconda.")
        engine.release("Seconda.")
        _wait_until(lambda: coordinator.snapshot()["state"] == "idle")
        history = {entry["text"]: entry for entry in coordinator.history()}
        self.assertEqual(history["Prima."]["state"], "failed")
        self.assertIn("motore voce", history["Prima."]["error"].lower())
        self.assertEqual(history["Seconda."]["state"], "finished")

    def test_wait_started_returns_true_only_when_audio_has_started(self):
        coordinator, engine = self._coordinator()
        item, _ = coordinator.enqueue("Voce unica.", "assistant")
        self.assertTrue(coordinator.wait_started(item, timeout=2))
        engine.release("Voce unica.")
        _wait_until(lambda: coordinator.snapshot()["state"] == "idle")



class EdgeVoiceEngineTests(unittest.TestCase):
    def test_default_voice_is_italian_neural_and_env_can_override(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("WINZI_VOICE", None)
            self.assertEqual(_edge_default_voice(), "it-IT-IsabellaNeural")
        with mock.patch.dict(os.environ, {"WINZI_VOICE": "it-IT-DiegoNeural"}):
            self.assertEqual(_edge_default_voice(), "it-IT-DiegoNeural")

    def test_edge_engine_plays_mp3_and_removes_temporary_file(self):
        calls: list[tuple[str, str]] = []
        played: list[tuple[str, bytes]] = []
        started: list[bool] = []

        def synthesize(text, voice, cancel_event):
            calls.append((text, voice))
            return b"ID3test-audio"

        def play(path, on_started, cancel_event):
            with open(path, "rb") as stream:
                played.append((path, stream.read()))
            on_started()

        engine = EdgeTtsEngine(
            synthesize=synthesize,
            play=play,
            cooldown_seconds=0,
        )
        self.assertTrue(engine.available)
        engine.speak(
            "Ciao, sono Winzi.",
            lambda: started.append(True),
            threading.Event(),
        )

        self.assertEqual(calls, [("Ciao, sono Winzi.", "it-IT-IsabellaNeural")])
        self.assertEqual(started, [True])
        self.assertEqual(played[0][1], b"ID3test-audio")
        self.assertFalse(os.path.exists(played[0][0]))

    def test_edge_failure_uses_cooldown_and_falls_back_offline(self):
        attempts: list[str] = []
        fallback = FakeVoiceEngine(hold=False)

        def synthesize(text, voice, cancel_event):
            attempts.append(text)
            raise VoiceError("rete assente")

        engine = FallbackVoiceEngine([
            EdgeTtsEngine(
                synthesize=synthesize,
                play=lambda path, started, cancel: started(),
                cooldown_seconds=60,
            ),
            fallback,
        ])
        started: list[bool] = []
        engine.speak("Primo.", lambda: started.append(True), threading.Event())
        engine.speak("Secondo.", lambda: started.append(True), threading.Event())

        self.assertEqual(attempts, ["Primo."])
        self.assertEqual(fallback.calls, ["Primo.", "Secondo."])
        self.assertEqual(started, [True, True])

    def test_fallback_is_not_used_after_audio_has_started(self):
        fallback = FakeVoiceEngine(hold=False)

        def play(path, on_started, cancel_event):
            on_started()
            raise VoiceError("riproduzione interrotta")

        engine = FallbackVoiceEngine([
            EdgeTtsEngine(
                synthesize=lambda text, voice, cancel: b"ID3",
                play=play,
                cooldown_seconds=0,
            ),
            fallback,
        ])
        with self.assertRaises(VoiceError):
            engine.speak("Ciao.", lambda: None, threading.Event())
        self.assertEqual(fallback.calls, [])

    def test_edge_engine_propagates_skip_during_synthesis(self):
        cancel = threading.Event()

        def synthesize(text, voice, cancel_event):
            cancel_event.set()
            raise VoiceCancelled()

        engine = EdgeTtsEngine(
            synthesize=synthesize,
            play=lambda path, started, cancel: started(),
            cooldown_seconds=0,
        )
        with self.assertRaises(VoiceCancelled):
            engine.speak("Ciao.", lambda: None, cancel)

    def test_edge_audio_collects_only_audio_chunks_from_library(self):
        received: list[tuple[str, str, dict]] = []

        class FakeCommunicate:
            def __init__(self, text, voice, **kwargs):
                received.append((text, voice, kwargs))

            async def stream(self):
                yield {"type": "audio", "data": b"abc"}
                yield {"type": "SentenceBoundary", "text": "abc"}
                yield {"type": "audio", "data": b"def"}

        fake_module = types.ModuleType("edge_tts")
        fake_module.Communicate = FakeCommunicate
        with mock.patch.dict(sys.modules, {"edge_tts": fake_module}):
            audio = _synthesize_edge_audio("Testo completo.", "it-IT-IsabellaNeural")

        self.assertEqual(audio, b"abcdef")
        self.assertEqual(received[0][0], "Testo completo.")
        self.assertEqual(received[0][1], "it-IT-IsabellaNeural")

    def test_edge_audio_synthesis_stops_promptly_on_cancel(self):
        class SlowCommunicate:
            def __init__(self, *args, **kwargs):
                pass

            async def stream(self):
                yield {"type": "audio", "data": b"abc"}
                await asyncio.sleep(5)

        fake_module = types.ModuleType("edge_tts")
        fake_module.Communicate = SlowCommunicate
        cancel = threading.Event()
        cancel.set()
        started = time.monotonic()
        with mock.patch.dict(sys.modules, {"edge_tts": fake_module}):
            with self.assertRaises(VoiceCancelled):
                _synthesize_edge_audio("Ciao.", "it-IT-IsabellaNeural", cancel)
        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    unittest.main()

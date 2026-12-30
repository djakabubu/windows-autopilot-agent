"""Text-to-speech coordinator for Winzi.

Only the Python standard library is used. On Windows 10/11 the chosen speech
engine is the built-in Microsoft Speech API (System.Speech), exposed through
Windows PowerShell: it is free, needs no account or API key, works offline,
respects local privacy, and selects an Italian voice when one is installed
(otherwise it uses the default system voice). Edge TTS was considered as the
free online alternative, but it requires network access and an unofficial web
service/protocol dependency; System.Speech ships with Windows and is lighter.
On other systems, when no voice is installed, or when PowerShell fails, errors
are reported and the agent loop keeps working without waiting forever.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, Optional

# Only these user-facing message kinds are read aloud. Status updates,
# approvals, command output and internal reasoning are never spoken.
VOICE_MESSAGE_KINDS = frozenset({"assistant", "notice", "error"})
VOICE_HISTORY_LIMIT = 100
VOICE_STARTUP_TIMEOUT_SECONDS = 20.0


class VoiceError(RuntimeError):
    """Raised when the selected speech engine cannot read a message."""


class VoiceCancelled(RuntimeError):
    """Raised internally when the current utterance is skipped or disabled."""


class VoiceEngine:
    """Small base class for speech engines used by VoiceCoordinator."""

    name = "base"

    @property
    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return "Motore voce non disponibile."

    def speak(
        self,
        text: str,
        on_started: Callable[[], None],
        cancel_event: threading.Event,
    ) -> None:  # pragma: no cover - interface only
        raise NotImplementedError


class UnavailableVoiceEngine(VoiceEngine):
    """Placeholder engine used where Windows SAPI is not available."""

    name = "unavailable"

    def __init__(self, reason: str = "") -> None:
        self._reason = reason or (
            "La lettura ad alta voce usa le voci di Windows ed è disponibile "
            "solo su Windows 10/11."
        )

    @property
    def available(self) -> bool:
        return False

    def unavailable_reason(self) -> str:
        return self._reason

    def speak(
        self,
        text: str,
        on_started: Callable[[], None],
        cancel_event: threading.Event,
    ) -> None:
        raise VoiceError(self._reason)


# The script is intentionally ASCII-only; the message text arrives on stdin as
# UTF-8 so quotes, accents and long texts need no command-line escaping.
_WINDOWS_SAPI_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  [Console]::InputEncoding = [System.Text.Encoding]::UTF8
  Add-Type -AssemblyName System.Speech
  $synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
  $voices = @($synth.GetInstalledVoices() | Where-Object { $_.Enabled })
  if ($voices.Count -eq 0) {
    [Console]::Error.WriteLine('Nessuna voce di sistema installata.')
    exit 3
  }
  $italian = $voices | Where-Object { $_.VoiceInfo.Culture.Name -like 'it*' } | Select-Object -First 1
  if ($italian) {
    $synth.SelectVoice($italian.VoiceInfo.Name)
  }
  $text = [Console]::In.ReadToEnd()
  if ([string]::IsNullOrWhiteSpace($text)) {
    exit 0
  }
  [Console]::Out.WriteLine('STARTED')
  [Console]::Out.Flush()
  $synth.Speak($text)
  $synth.Dispose()
  exit 0
} catch {
  [Console]::Error.WriteLine($_.Exception.Message)
  exit 1
}
"""


class WindowsSapiEngine(VoiceEngine):
    """Offline Windows speech through System.Speech in Windows PowerShell."""

    name = "windows-sapi"

    def __init__(self, executable: Optional[str] = None) -> None:
        detected = executable or shutil.which("powershell.exe") or shutil.which("powershell")
        self._executable = detected if sys.platform == "win32" else None

    @property
    def available(self) -> bool:
        return sys.platform == "win32" and bool(self._executable)

    def unavailable_reason(self) -> str:
        if sys.platform != "win32":
            return (
                "La lettura ad alta voce usa le voci di Windows ed è disponibile "
                "solo su Windows 10/11."
            )
        return (
            "Windows PowerShell non è disponibile: impossibile usare il motore "
            "vocale di Windows."
        )

    def speak(
        self,
        text: str,
        on_started: Callable[[], None],
        cancel_event: threading.Event,
    ) -> None:
        if not self.available:
            raise VoiceError(self.unavailable_reason())
        try:
            process = subprocess.Popen(
                [
                    str(self._executable),
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-Command",
                    _WINDOWS_SAPI_SCRIPT,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise VoiceError(f"Impossibile avviare il motore voce: {exc}") from exc

        started_signal = threading.Event()
        stderr_chunks: list[str] = []

        def write_stdin() -> None:
            try:
                if process.stdin is not None:
                    process.stdin.write(text.encode("utf-8"))
                    process.stdin.flush()
                    process.stdin.close()
            except OSError:
                pass

        def read_stdout() -> None:
            try:
                if process.stdout is not None:
                    for raw_line in iter(process.stdout.readline, b""):
                        line = raw_line.decode("utf-8", "replace").strip()
                        if line == "STARTED":
                            started_signal.set()
            except OSError:
                pass

        def read_stderr() -> None:
            try:
                if process.stderr is not None:
                    data = process.stderr.read()
                    if data:
                        stderr_chunks.append(data.decode("utf-8", "replace").strip())
            except OSError:
                pass

        threading.Thread(target=write_stdin, daemon=True).start()
        threading.Thread(target=read_stdout, daemon=True).start()
        stderr_thread = threading.Thread(target=read_stderr, daemon=True)
        stderr_thread.start()

        started = False
        launched_at = time.monotonic()
        try:
            while process.poll() is None:
                if cancel_event.is_set():
                    self._terminate(process)
                    raise VoiceCancelled()
                if not started and started_signal.is_set():
                    started = True
                    on_started()
                if (
                    not started
                    and time.monotonic() - launched_at > VOICE_STARTUP_TIMEOUT_SECONDS
                ):
                    self._terminate(process)
                    raise VoiceError(
                        "Il motore voce non ha risposto in tempo. Riproverò con "
                        "il prossimo fumetto."
                    )
                time.sleep(0.015)
            if cancel_event.is_set():
                raise VoiceCancelled()
            if not started and started_signal.is_set():
                started = True
                on_started()
            stderr_thread.join(timeout=0.5)
            if process.returncode != 0:
                detail = " ".join(chunk for chunk in stderr_chunks if chunk).strip()
                if not detail:
                    detail = f"codice di uscita {process.returncode}"
                raise VoiceError(f"Impossibile leggere il fumetto: {detail}")
            if not started_signal.is_set():
                detail = " ".join(chunk for chunk in stderr_chunks if chunk).strip()
                raise VoiceError(
                    "Il motore voce si è chiuso prima di iniziare la lettura."
                    + (f" {detail}" if detail else "")
                )
        finally:
            if process.poll() is None:
                self._terminate(process)

    @staticmethod
    def _terminate(process: subprocess.Popen[bytes]) -> None:
        try:
            process.terminate()
        except OSError:
            pass
        try:
            process.wait(timeout=1.5)
        except Exception:
            try:
                process.kill()
            except OSError:
                pass


def create_default_voice_engine() -> VoiceEngine:
    """Pick the lightest available engine for the current system."""
    if sys.platform == "win32":
        engine = WindowsSapiEngine()
        if engine.available:
            return engine
        return UnavailableVoiceEngine(engine.unavailable_reason())
    return UnavailableVoiceEngine()


class VoiceItem:
    """One message waiting to be read (or already read) by the coordinator."""

    def __init__(self, text: str, kind: str) -> None:
        self.id = uuid.uuid4().hex
        self.text = text
        self.kind = kind
        self.state = "queued"
        self.error = ""
        self.cancel_event = threading.Event()
        self.started_event = threading.Event()
        self.skip_requested = False

    def public(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "kind": self.kind,
            # The complete message is kept here even when the bubble shortens
            # its visual text to 320 characters.
            "text": self.text,
            "state": self.state,
        }
        if self.error:
            payload["error"] = self.error
        return payload


class VoiceCoordinator:
    """Single-worker FIFO speech queue shared by every Winzi surface."""

    def __init__(
        self,
        engine: Optional[VoiceEngine] = None,
        enabled: bool = False,
        notify: Optional[Callable[[dict[str, Any]], None]] = None,
    ) -> None:
        self.engine = engine or create_default_voice_engine()
        self._enabled = bool(enabled)
        self._notify = notify
        self._condition = threading.Condition()
        self._queue: deque[VoiceItem] = deque()
        self._current: Optional[VoiceItem] = None
        self._history: list[dict[str, Any]] = []
        self._last_event: Optional[dict[str, Any]] = None
        self._last_error = ""
        self._stopping = False
        self._worker: Optional[threading.Thread] = None

    # ------------------------------------------------------------- properties

    @property
    def enabled(self) -> bool:
        with self._condition:
            return self._enabled

    @property
    def available(self) -> bool:
        return bool(getattr(self.engine, "available", False))

    @property
    def engine_name(self) -> str:
        return str(getattr(self.engine, "name", "unknown"))

    def unavailable_reason(self) -> str:
        getter = getattr(self.engine, "unavailable_reason", None)
        if callable(getter):
            try:
                return str(getter())
            except Exception:
                pass
        return "Motore voce non disponibile."

    def snapshot(self) -> dict[str, Any]:
        with self._condition:
            return self._snapshot_locked()

    def _snapshot_locked(self) -> dict[str, Any]:
        if self._current is not None:
            state = self._current.state
        elif self._queue:
            state = "queued"
        else:
            state = "idle"
        return {
            "enabled": self._enabled,
            "available": self.available,
            "engine": self.engine_name,
            "engine_error": "" if self.available else self.unavailable_reason(),
            "state": state,
            "current": self._current.public() if self._current else None,
            "queue": [item.public() for item in self._queue],
            "queue_length": len(self._queue),
            "last_error": self._last_error,
            "last_event": dict(self._last_event) if self._last_event else None,
        }

    def history(self) -> list[dict[str, Any]]:
        with self._condition:
            return [dict(entry) for entry in self._history]

    # ------------------------------------------------------------- lifecycle

    def enable(self) -> None:
        with self._condition:
            if self._stopping:
                return
            self._enabled = True
            snapshot = self._snapshot_locked()
        self._notify_event({"type": "voice_state", "voice": snapshot})

    def disable(self) -> None:
        skipped: list[VoiceItem] = []
        with self._condition:
            self._enabled = False
            while self._queue:
                item = self._queue.popleft()
                item.skip_requested = True
                item.cancel_event.set()
                self._finalize_locked(item, "skipped")
                skipped.append(item)
            if self._current is not None:
                current = self._current
                current.skip_requested = True
                current.cancel_event.set()
            snapshot = self._snapshot_locked()
        for item in skipped:
            self._notify_item("voice_skipped", item)
        self._notify_event({"type": "voice_state", "voice": snapshot})

    def shutdown(self) -> None:
        with self._condition:
            self._stopping = True
            self._enabled = False
            while self._queue:
                item = self._queue.popleft()
                item.skip_requested = True
                item.cancel_event.set()
                self._finalize_locked(item, "skipped")
            if self._current is not None:
                self._current.skip_requested = True
                self._current.cancel_event.set()
            self._condition.notify_all()
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=2.0)

    # --------------------------------------------------------------- queueing

    def enqueue(
        self, text: Any, kind: str,
    ) -> tuple[Optional[VoiceItem], bool]:
        """Queue one user-facing message.

        Returns (item, must_wait). ``must_wait`` is True only when another
        utterance is already playing or queued, so the agent pauses before its
        next reasoning step until this item really starts. When the voice is
        free the agent keeps working immediately.
        """
        if kind not in VOICE_MESSAGE_KINDS:
            return None, False
        message = str(text or "")
        if not message.strip():
            return None, False
        with self._condition:
            if not self._enabled or self._stopping:
                return None, False
            item = VoiceItem(message, kind)
            must_wait = self._current is not None or bool(self._queue)
            self._queue.append(item)
            self._last_event = {
                "id": item.id,
                "kind": item.kind,
                "state": "queued",
            }
            self._ensure_worker_locked()
            snapshot = self._snapshot_locked()
        self._notify_item("voice_queued", item)
        self._notify_event({"type": "voice_state", "voice": snapshot})
        return item, must_wait

    def wait_started(
        self,
        item: Optional[VoiceItem],
        cancel_event: Optional[threading.Event] = None,
        timeout: Optional[float] = None,
    ) -> bool:
        """Wait until ``item`` starts playing (or is skipped/failed/disabled).

        Returns True when the utterance actually started, False when it ended
        or was cancelled before starting. Callers never wait for the end of the
        speech itself.
        """
        if item is None:
            return False
        deadline = time.monotonic() + timeout if timeout else None
        while True:
            if item.state == "speaking":
                return True
            if item.state in {"finished", "skipped", "failed"}:
                return False
            if item.cancel_event.is_set() or item.skip_requested:
                return False
            if cancel_event is not None and cancel_event.is_set():
                return False
            if deadline is not None and time.monotonic() >= deadline:
                return False
            item.started_event.wait(0.02)

    def skip(self) -> dict[str, Any]:
        """Stop only the current utterance and move to the next queued one."""
        skipped_item: Optional[VoiceItem] = None
        events: list[tuple[str, VoiceItem]] = []
        with self._condition:
            if self._current is not None:
                current = self._current
                if current.skip_requested or current.cancel_event.is_set():
                    result: dict[str, Any] = {
                        "ok": True,
                        "skipped": None,
                        "already_skipping": True,
                    }
                else:
                    current.skip_requested = True
                    current.cancel_event.set()
                    skipped_item = current
                    result = {"ok": True, "skipped": current.id}
            elif self._queue:
                item = self._queue.popleft()
                item.skip_requested = True
                item.cancel_event.set()
                self._finalize_locked(item, "skipped")
                skipped_item = item
                events.append(("voice_skipped", item))
                result = {"ok": True, "skipped": item.id}
            else:
                result = {"ok": True, "skipped": None, "idle": True}
            snapshot = self._snapshot_locked()
        for kind, item in events:
            self._notify_item(kind, item)
        if events:
            self._notify_event({"type": "voice_state", "voice": snapshot})
        result["voice"] = snapshot
        return result

    # ---------------------------------------------------------------- worker

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="winzi-voice",
            daemon=True,
        )
        self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            with self._condition:
                while not self._queue and not self._stopping:
                    self._condition.wait(0.25)
                if self._stopping:
                    self._current = None
                    return
                item = self._queue.popleft()
                self._current = item
            started_here = False

            def on_started() -> None:
                nonlocal started_here
                if started_here:
                    return
                started_here = True
                started_snapshot: Optional[dict[str, Any]] = None
                with self._condition:
                    if (
                        item is not self._current
                        or item.cancel_event.is_set()
                        or item.skip_requested
                        or item.state != "queued"
                    ):
                        return
                    item.state = "speaking"
                    self._last_error = ""
                    self._last_event = {
                        "id": item.id,
                        "kind": item.kind,
                        "state": "speaking",
                    }
                    item.started_event.set()
                    started_snapshot = self._snapshot_locked()
                self._notify_item("voice_started", item)
                if started_snapshot is not None:
                    self._notify_event({"type": "voice_state", "voice": started_snapshot})

            final_state = "finished"
            error_text = ""
            try:
                self.engine.speak(item.text, on_started, item.cancel_event)
                if item.cancel_event.is_set() or item.skip_requested:
                    final_state = "skipped"
            except VoiceCancelled:
                final_state = "skipped"
            except Exception as exc:
                final_state = "failed"
                error_text = str(exc).strip() or "Errore sconosciuto del motore voce."

            already_finalized = False
            with self._condition:
                if item.state in {"finished", "skipped", "failed"}:
                    already_finalized = True
                    final_state = item.state
                else:
                    item.error = error_text
                    self._finalize_locked(item, final_state)
                if self._current is item:
                    self._current = None
                snapshot = self._snapshot_locked()
            if not already_finalized:
                self._notify_item(f"voice_{final_state}", item)
            self._notify_event({"type": "voice_state", "voice": snapshot})

    def _finalize_locked(self, item: VoiceItem, state: str) -> None:
        item.state = state
        item.started_event.set()
        self._record_history_locked(item)
        self._last_event = {
            "id": item.id,
            "kind": item.kind,
            "state": state,
        }
        if state == "failed":
            self._last_error = item.error or "Errore sconosciuto del motore voce."

    def _record_history_locked(self, item: VoiceItem) -> None:
        self._history.append(item.public())
        if len(self._history) > VOICE_HISTORY_LIMIT:
            del self._history[:-VOICE_HISTORY_LIMIT]

    def _notify_item(self, event_type: str, item: VoiceItem) -> None:
        self._notify_event({
            "type": event_type,
            "item": item.public(),
        })

    def _notify_event(self, event: dict[str, Any]) -> None:
        callback = self._notify
        if callback is None:
            return
        try:
            callback(event)
        except Exception:
            # A broken listener must never break playback.
            pass

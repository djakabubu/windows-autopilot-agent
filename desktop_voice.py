"""Text-to-speech coordinator for Winzi.

Only the Python standard library is used. The preferred engine is the neural
Italian voice of Microsoft Edge Read Aloud (Edge TTS), reached directly over a
TLS WebSocket with no API key or account; it needs an internet connection and
sounds much more natural than the desktop voices built into Windows. When the
network is unavailable, Winzi falls back to the offline Windows engines: the
OneCore natural voices (Windows.Media.SpeechSynthesis, e.g. Microsoft
Cosimo/Elsa) through Windows PowerShell, and finally the classic System.Speech
(SAPI) voice. On other systems, when no voice is installed, or when every
engine fails, errors are reported and the agent loop keeps working without
waiting forever.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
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
    _script = _WINDOWS_SAPI_SCRIPT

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
                    self._script,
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



_WINDOWS_NATURAL_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
try {
  [Console]::InputEncoding = [System.Text.Encoding]::UTF8
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  $null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
  $synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
  $text = [Console]::In.ReadToEnd()
  if ([string]::IsNullOrWhiteSpace($text)) { exit 0 }
  $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 } | Select-Object -First 1
  if ($null -eq $asTask) { throw 'AsTask WinRT non disponibile.' }
  function Wait-WinRt {
    param($Operation, $ResultType)
    $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $null = $task.Wait()
    return $task.Result
  }
  $op = $synth.SynthesizeTextToStreamAsync($text)
  $stream = Wait-WinRt -Operation $op -ResultType ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
  $bytes = New-Object byte[] $stream.Size
  $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
  $loadOp = $reader.LoadAsync([uint32]$stream.Size)
  $null = Wait-WinRt -Operation $loadOp -ResultType ([uint32])
  $null = $reader.ReadBytes($bytes)
  [Console]::Out.WriteLine('STARTED')
  [Console]::Out.Flush()
  $pcm = [System.IO.MemoryStream]::new($bytes)
  $player = [System.Media.SoundPlayer]::new($pcm)
  $player.PlaySync()
  exit 0
} catch {
  [Console]::Error.WriteLine($_.Exception.Message)
  exit 1
}
"""


class WindowsNaturalEngine(WindowsSapiEngine):
    """Offline natural OneCore voices via WinRT in Windows PowerShell."""

    name = "windows-natural"
    _script = _WINDOWS_NATURAL_SCRIPT


# --------------------------------------------------------------------------
# Edge neural voices (free, no API key, needs internet)
# --------------------------------------------------------------------------

EDGE_DEFAULT_VOICE = "it-IT-IsabellaNeural"
EDGE_SYNTHESIS_TIMEOUT_SECONDS = 25.0
EDGE_COOLDOWN_SECONDS = 45.0
EDGE_MAX_AUDIO_BYTES = 30_000_000
EDGE_RECEIVE_TIMEOUT_SECONDS = 12


def _edge_default_voice() -> str:
    """Return the configured Italian neural voice (env override allowed)."""
    configured = os.environ.get("WINZI_VOICE", "").strip()
    if configured and configured.replace("-", "").replace("_", "").isalnum():
        return configured
    return EDGE_DEFAULT_VOICE


def _edge_package_available() -> bool:
    """Return True when the optional edge-tts package can be imported."""
    try:
        import edge_tts  # noqa: F401
        return True
    except Exception:
        return False


def _synthesize_edge_audio(
    text: str,
    voice: str,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = EDGE_SYNTHESIS_TIMEOUT_SECONDS,
) -> bytes:
    """Synthesize the full text with Edge neural voices as one MP3.

    The network stream runs in an asyncio task behind a queue so skipping or
    disabling the voice cancels synthesis within a fraction of a second.
    """
    try:
        import edge_tts
    except ImportError as exc:
        raise VoiceError(
            "Il componente per la voce neurale Edge non è installato."
        ) from exc

    import asyncio

    async def collect() -> bytes:
        communicate = edge_tts.Communicate(
            text,
            voice,
            rate="+0%",
            pitch="+0Hz",
            receive_timeout=EDGE_RECEIVE_TIMEOUT_SECONDS,
            max_retries=1,
        )
        queue: "asyncio.Queue[tuple[str, Any]]" = asyncio.Queue()

        async def producer() -> None:
            try:
                async for item in communicate.stream():
                    await queue.put(("item", item))
                await queue.put(("done", None))
            except BaseException as exc:  # handed to the consumer thread
                await queue.put(("error", exc))

        task = asyncio.create_task(producer())
        audio = bytearray()
        deadline = asyncio.get_running_loop().time() + timeout
        try:
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    raise VoiceCancelled()
                if asyncio.get_running_loop().time() >= deadline:
                    raise VoiceError("Edge TTS non ha risposto in tempo.")
                try:
                    kind, payload = await asyncio.wait_for(
                        queue.get(), timeout=0.2
                    )
                except asyncio.TimeoutError:
                    continue
                if kind == "item":
                    if payload.get("type") == "audio":
                        audio.extend(payload.get("data", b""))
                        if len(audio) > EDGE_MAX_AUDIO_BYTES:
                            raise VoiceError("Audio troppo lungo da Edge TTS.")
                elif kind == "error":
                    raise payload
                else:
                    break
        finally:
            task.cancel()
            try:
                await task
            except BaseException:
                pass
        if not audio:
            raise VoiceError("Edge TTS non ha restituito audio.")
        return bytes(audio)

    try:
        return asyncio.run(collect())
    except VoiceCancelled:
        raise
    except VoiceError:
        raise
    except Exception as exc:
        detail = str(exc).strip() or exc.__class__.__name__
        raise VoiceError(detail) from exc


def _windows_short_path(path: str) -> str:
    try:
        import ctypes
        from ctypes import wintypes

        get_short = ctypes.windll.kernel32.GetShortPathNameW
        get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_short.restype = wintypes.DWORD
        needed = get_short(path, None, 0)
        if not needed:
            return path
        buffer = ctypes.create_unicode_buffer(needed)
        if get_short(path, buffer, needed):
            return buffer.value
    except Exception:
        pass
    return path


def _mci_send(command: str, allow_error: bool = False) -> str:
    import ctypes
    from ctypes import wintypes

    try:
        winmm = ctypes.WinDLL("winmm")
        send = winmm.mciSendStringW
        send.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, wintypes.HWND]
        send.restype = wintypes.DWORD
        reply = ctypes.create_unicode_buffer(128)
        code = send(command, reply, len(reply), None)
        if code == 0:
            return reply.value
        if allow_error:
            return ""
        error = ctypes.create_unicode_buffer(256)
        winmm.mciGetErrorStringW(code, error, len(error))
        raise VoiceError(f"Riproduzione audio non riuscita: {error.value or code}")
    except VoiceError:
        raise
    except Exception as exc:
        if allow_error:
            return ""
        raise VoiceError(f"Riproduzione audio non riuscita: {exc}") from exc


def _play_mp3_mci(
    path: str,
    on_started: Callable[[], None],
    cancel_event: threading.Event,
) -> None:
    """Play an MP3 with the native Windows MCI API and support skipping."""
    if sys.platform != "win32":
        raise VoiceError("La riproduzione audio è disponibile solo su Windows.")
    alias = "winzi_voice"
    short_path = _windows_short_path(path)
    _mci_send(f"close {alias}", allow_error=True)
    try:
        _mci_send(f'open "{short_path}" type mpegvideo alias {alias}')
        _mci_send(f"play {alias}")
        on_started()
        while True:
            if cancel_event.is_set():
                _mci_send(f"stop {alias}", allow_error=True)
                raise VoiceCancelled()
            mode = _mci_send(f"status {alias} mode").strip().lower()
            if mode == "stopped":
                break
            time.sleep(0.05)
    finally:
        _mci_send(f"close {alias}", allow_error=True)


class EdgeTtsEngine(VoiceEngine):
    """Natural Italian speech through Microsoft Edge's free online voices."""

    name = "edge-tts"

    def __init__(
        self,
        voice: Optional[str] = None,
        synthesize: Optional[
            Callable[[str, str, Optional[threading.Event]], bytes]
        ] = None,
        play: Optional[
            Callable[[str, Callable[[], None], threading.Event], None]
        ] = None,
        cooldown_seconds: float = EDGE_COOLDOWN_SECONDS,
    ) -> None:
        self._voice = voice or _edge_default_voice()
        self._synthesize = synthesize
        self._play = play
        self._cooldown_seconds = cooldown_seconds
        self._cooldown_until = 0.0

    @property
    def available(self) -> bool:
        if self._synthesize is not None and self._play is not None:
            return True
        return sys.platform == "win32" and _edge_package_available()

    def unavailable_reason(self) -> str:
        if sys.platform != "win32":
            return "La voce neurale Edge è disponibile solo su Windows."
        if not _edge_package_available():
            return (
                "La voce neurale Edge non è pronta: il componente edge-tts "
                "non è installato. Verrà usata la voce locale di Windows se "
                "disponibile."
            )
        return (
            "La voce neurale Edge non è disponibile: serve una connessione "
            "internet. Verrà usata la voce locale di Windows se installata."
        )

    def speak(
        self,
        text: str,
        on_started: Callable[[], None],
        cancel_event: threading.Event,
    ) -> None:
        if not self.available:
            raise VoiceError(self.unavailable_reason())
        if time.monotonic() < self._cooldown_until:
            raise VoiceError(
                "La voce neurale Edge non era raggiungibile poco fa; "
                "riproverò più tardi."
            )
        voice = self._voice
        try:
            if self._synthesize is not None:
                audio = self._synthesize(text, voice, cancel_event)
            else:
                audio = _synthesize_edge_audio(text, voice, cancel_event)
        except VoiceCancelled:
            raise
        except Exception as exc:
            self._cooldown_until = time.monotonic() + self._cooldown_seconds
            detail = str(exc).strip() or exc.__class__.__name__
            raise VoiceError(
                "Voce neurale Edge non disponibile (serve la connessione "
                f"internet): {detail}"
            ) from exc
        if not audio:
            self._cooldown_until = time.monotonic() + self._cooldown_seconds
            raise VoiceError("La voce neurale Edge non ha prodotto audio.")
        handle, path = tempfile.mkstemp(prefix="winzi-voice-", suffix=".mp3")
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(audio)
            started = False

            def mark_started() -> None:
                nonlocal started
                if not started:
                    started = True
                    on_started()

            try:
                if self._play is not None:
                    self._play(path, mark_started, cancel_event)
                else:
                    _play_mp3_mci(path, mark_started, cancel_event)
            except VoiceCancelled:
                raise
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                raise VoiceError(
                    f"Impossibile riprodurre la voce neurale Edge: {detail}"
                ) from exc
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass


class FallbackVoiceEngine(VoiceEngine):
    """Try engines in order, but only fall back before speech has started."""

    def __init__(self, engines: list[VoiceEngine]) -> None:
        self._engines = [engine for engine in engines if engine is not None]
        self.name = self._engines[0].name if self._engines else "unavailable"

    @property
    def available(self) -> bool:
        return any(getattr(engine, "available", False) for engine in self._engines)

    def unavailable_reason(self) -> str:
        reasons: list[str] = []
        for engine in self._engines:
            getter = getattr(engine, "unavailable_reason", None)
            if callable(getter):
                try:
                    reason = str(getter()).strip()
                except Exception:
                    reason = ""
                if reason and reason not in reasons:
                    reasons.append(reason)
        return " ".join(reasons) or "Motore voce non disponibile."

    def speak(
        self,
        text: str,
        on_started: Callable[[], None],
        cancel_event: threading.Event,
    ) -> None:
        errors: list[str] = []
        for engine in self._engines:
            if not getattr(engine, "available", False):
                continue
            started = False

            def forward_started() -> None:
                nonlocal started
                if started:
                    return
                started = True
                on_started()

            try:
                engine.speak(text, forward_started, cancel_event)
                return
            except VoiceCancelled:
                raise
            except Exception as exc:
                detail = str(exc).strip() or exc.__class__.__name__
                if started:
                    raise VoiceError(detail) from exc
                errors.append(detail)
        raise VoiceError(" ".join(errors) or self.unavailable_reason())


def create_default_voice_engine() -> VoiceEngine:
    """Use the neural Edge voice first, then the offline Windows engines."""
    if sys.platform == "win32":
        engines: list[VoiceEngine] = [EdgeTtsEngine()]
        natural = WindowsNaturalEngine()
        if natural.available:
            engines.append(natural)
        sapi = WindowsSapiEngine()
        if sapi.available:
            engines.append(sapi)
        usable = [engine for engine in engines if engine.available]
        if len(usable) == 1:
            return usable[0]
        if usable:
            return FallbackVoiceEngine(usable)
        return UnavailableVoiceEngine(sapi.unavailable_reason())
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

"""Local desktop bridge between the React UI and the Windows agent engine."""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import openrouter_models
import windows_autopilot as engine
from activity_log import write_activity_log


def _local_app_data() -> Path:
    return Path(
        os.environ.get(
            "LOCALAPPDATA",
            str(Path.home() / "AppData" / "Local"),
        )
    ) / "WindowsAutopilotAgent"


MODEL_SETTINGS_FILE = _local_app_data() / "settings.json"
MODEL_CATALOG_FILE = _local_app_data() / "models_cache.json"

# The overlay is hidden before a screenshot; wait (briefly) for its confirmation
# so it never ends up in the captured image. Skipped when no overlay is running.
OVERLAY_ALIVE_SECONDS = 2.0
OVERLAY_HIDE_TIMEOUT = 1.5
OVERLAY_SETTLE_SECONDS = 0.15

DEFAULT_APPROVAL_LEVELS = ["SAFE", "CAUTION", "DANGEROUS"]
ALLOWED_LEVELS = {"SAFE", "CAUTION", "DANGEROUS"}


def _load_settings() -> dict[str, Any]:
    try:
        with MODEL_SETTINGS_FILE.open("r", encoding="utf-8") as settings_file:
            data = json.load(settings_file)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _valid_levels(value: Any) -> Optional[list[str]]:
    if not isinstance(value, list) or any(
        not isinstance(level, str) or level not in ALLOWED_LEVELS for level in value
    ):
        return None
    return [level for level in DEFAULT_APPROVAL_LEVELS if level in set(value)]


def load_saved_model() -> str:
    model = _load_settings().get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    return engine.DEFAULT_MODEL


def save_model(model: str) -> bool:
    try:
        MODEL_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = _load_settings()
        data["model"] = model
        MODEL_SETTINGS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


class DesktopBridge:
    """Expose a small, approval-gated API to the embedded React application."""

    def __init__(self) -> None:
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._overlay_events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._overlay_hidden = threading.Event()
        self._overlay_seen_at = 0.0
        self._lock = threading.Lock()
        self._busy = False
        self._cancel_event: Optional[threading.Event] = None
        self._pending_approval: Optional[dict[str, Any]] = None
        self._messages = [{"role": "system", "content": engine.build_system_prompt()}]
        self._model = load_saved_model()
        self._model_catalog = openrouter_models.ModelCatalog(MODEL_CATALOG_FILE)
        self._approval_levels = set(DEFAULT_APPROVAL_LEVELS)
        self._computer_approval_levels = set(DEFAULT_APPROVAL_LEVELS)

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "configured": bool(engine.OPENROUTER_API_KEY),
                "busy": self._busy,
                "model": self._model,
                "approval_levels": sorted(self._approval_levels),
                "computer_approval_levels": sorted(self._computer_approval_levels),
                "vision_model": engine.VISION_MODEL,
            }

    def set_approval_levels(self, levels: Any) -> dict[str, Any]:
        validated = _valid_levels(levels)
        if validated is None:
            return {"ok": False, "error": "Selezione dei livelli di conferma non valida."}
        with self._lock:
            if self._busy:
                return {"ok": False, "error": "Non puoi cambiare le conferme durante un'attività."}
            self._approval_levels = set(validated)
        return {"ok": True}

    def set_computer_approval_levels(self, levels: Any) -> dict[str, Any]:
        validated = _valid_levels(levels)
        if validated is None:
            return {"ok": False, "error": "Selezione dei livelli di conferma non valida."}
        with self._lock:
            if self._busy:
                return {"ok": False, "error": "Non puoi cambiare le conferme durante un'attività."}
            self._computer_approval_levels = set(validated)
        return {"ok": True}

    def set_model(self, model: Any) -> dict[str, Any]:
        if not isinstance(model, str) or not model.strip():
            return {"ok": False, "error": "Inserisci un identificativo modello valido."}
        selected_model = model.strip()
        if len(selected_model) > 200:
            return {"ok": False, "error": "Il nome del modello è troppo lungo (massimo 200 caratteri)."}
        with self._lock:
            if self._busy:
                return {"ok": False, "error": "Non puoi cambiare modello durante un'attività."}
            if not save_model(selected_model):
                return {"ok": False, "error": "Impossibile salvare il modello nelle impostazioni locali."}
            self._model = selected_model
        return {"ok": True}

    def get_models(
        self,
        refresh: bool = False,
        query: str = "",
        provider: str = "",
        capabilities: Any = None,
        sort: str = "name",
        order: str = "",
        max_input_price: Any = None,
        max_output_price: Any = None,
        free_only: bool = False,
    ) -> dict[str, Any]:
        payload = self._model_catalog.get(refresh=bool(refresh))
        try:
            models = openrouter_models.filter_models(
                payload["models"],
                query=query,
                provider=provider,
                capabilities=capabilities,
                max_input_price=max_input_price,
                max_output_price=max_output_price,
                free_only=bool(free_only),
            )
            models = openrouter_models.sort_models(models, sort=sort, order=order)
        except ValueError as exc:
            return {
                "ok": False,
                "models": [],
                "count": 0,
                "total": 0,
                "fetched_at": payload.get("fetched_at"),
                "source": payload.get("source", "none"),
                "stale": True,
                "error": str(exc),
            }
        result = dict(payload)
        result["models"] = models
        result["count"] = len(models)
        result["total"] = len(payload.get("models") or [])
        return result

    def poll_events(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        while True:
            try:
                result.append(self._events.get_nowait())
            except queue.Empty:
                return result

    def poll_overlay_events(self) -> list[dict[str, Any]]:
        self._overlay_seen_at = time.monotonic()
        with self._lock:
            overlay_events = self._overlay_events
        if overlay_events is None:
            return []
        result: list[dict[str, Any]] = []
        while True:
            try:
                result.append(overlay_events.get_nowait())
            except queue.Empty:
                return result

    def start_task(self, prompt: str) -> dict[str, Any]:
        request = str(prompt or "").strip()
        if not request:
            return {"ok": False, "error": "Scrivi una richiesta prima di inviarla."}
        if not engine.OPENROUTER_API_KEY:
            return {
                "ok": False,
                "error": (
                    "OPENROUTER_API_KEY non è configurata. Impostala nelle "
                    "variabili d'ambiente di Windows e riavvia l'app."
                ),
            }

        with self._lock:
            if self._busy:
                return {"ok": False, "error": "È già in corso una richiesta."}
            self._busy = True
            self._cancel_event = threading.Event()
            approval_levels = set(self._approval_levels)
            computer_approval_levels = set(self._computer_approval_levels)
            self._log_activity("user_request", text=request)
            worker = threading.Thread(
                target=self._run_task,
                args=(
                    request,
                    approval_levels,
                    computer_approval_levels,
                    self._cancel_event,
                ),
                name="windows-agent-task",
                daemon=True,
            )
            worker.start()

        engine.add_to_history(request)
        return {"ok": True}

    def respond_to_approval(self, approval_id: str, approved: bool) -> dict[str, Any]:
        with self._lock:
            pending = self._pending_approval
            if not pending or pending["id"] != approval_id:
                return {"ok": False, "error": "La richiesta di conferma non è più attiva."}
            if pending["event"].is_set():
                return {"ok": False, "error": "La decisione per questo comando è già stata inviata."}
            self._log_activity(
                "approval_decision",
                command=pending["command"],
                approved=bool(approved),
            )
            pending["approved"] = bool(approved)
            pending["event"].set()
        self._emit({
            "type": "approval_decided",
            "id": approval_id,
            "approved": bool(approved),
        })
        return {"ok": True}

    def new_conversation(self) -> dict[str, Any]:
        with self._lock:
            if self._busy:
                return {"ok": False, "error": "Attendi la fine dell'attività in corso."}
            self._messages = [
                {"role": "system", "content": engine.build_system_prompt()}
            ]
        return {"ok": True}

    def cancel_task(self) -> dict[str, Any]:
        with self._lock:
            if not self._busy or not self._cancel_event:
                return {"ok": False, "error": "Non c'è nessuna attività da fermare."}
            self._cancel_event.set()
            if self._pending_approval:
                self._pending_approval["approved"] = False
                self._pending_approval["event"].set()
            self._log_activity("task_cancelled")
        return {"ok": True}

    def shutdown(self) -> None:
        with self._lock:
            if self._cancel_event:
                self._cancel_event.set()
            if self._pending_approval:
                self._pending_approval["approved"] = False
                self._pending_approval["event"].set()

    def _log_activity(self, event: str, **details: Any) -> None:
        write_activity_log({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": "desktop",
            "event": event,
            **details,
        })

    def _emit(self, event: dict[str, Any]) -> None:
        self._events.put(event)
        self._overlay_events.put(event)

    def acknowledge_overlay_hidden(self) -> dict[str, Any]:
        self._overlay_hidden.set()
        return {"ok": True}

    def begin_screen_capture(self) -> None:
        """Hide the overlay and wait for it to confirm before the screenshot."""
        self._overlay_hidden.clear()
        self._emit({"type": "capture_starting"})
        if time.monotonic() - self._overlay_seen_at < OVERLAY_ALIVE_SECONDS:
            self._overlay_hidden.wait(OVERLAY_HIDE_TIMEOUT)
            time.sleep(OVERLAY_SETTLE_SECONDS)

    def end_screen_capture(self) -> None:
        self._emit({"type": "capture_finished"})

    def _run_task(
        self,
        prompt: str,
        approval_levels: set[str],
        computer_approval_levels: set[str],
        cancel_event: threading.Event,
    ) -> None:
        task = engine.iter_task_events(
            prompt,
            self._messages,
            self._model,
            engine.MAX_STEPS,
            stream=False,
            show_progress=False,
            hidden_window=True,
            approval_levels=approval_levels,
            computer_approval_levels=computer_approval_levels,
            vision_model=engine.VISION_MODEL,
            cancel_event=cancel_event,
        )
        try:
            event = next(task)
            while True:
                decision: Optional[str] = None
                event_type = event["type"]

                if event_type == "approval_required":
                    self._log_activity(
                        "command_proposed",
                        command=event["command"],
                        risk=event["level"],
                        reason=event["reason"],
                    )
                    approval_id = uuid.uuid4().hex
                    approval_event = threading.Event()
                    pending = {
                        "id": approval_id,
                        "event": approval_event,
                        "approved": False,
                        "command": event["command"],
                    }
                    with self._lock:
                        self._pending_approval = pending
                    self._emit({
                        "type": "approval",
                        "id": approval_id,
                        "command": event["command"],
                        "reason": event["reason"],
                        "risk": event["level"],
                        "reasons": event["reasons"],
                        "kind": event.get("kind", "shell"),
                    })
                    approval_event.wait()
                    decision = "yes" if pending["approved"] else "no"
                    with self._lock:
                        if self._pending_approval is pending:
                            self._pending_approval = None
                elif event_type == "status":
                    self._emit(event)
                elif event_type == "capture_starting":
                    self.begin_screen_capture()
                elif event_type == "capture_finished":
                    self.end_screen_capture()
                elif event_type == "assistant":
                    self._emit({"type": "message", "text": event["message"]})
                elif event_type == "command_result":
                    self._log_activity(
                        "command_result",
                        command=event["command"],
                        stdout=event["stdout"],
                        stderr=event["stderr"],
                        exit_code=event["code"],
                        duration_seconds=event["duration"],
                    )
                    payload = {"type": "command_result", **event}
                    image_path = event.get("imagePath")
                    if image_path:
                        payload.pop("image", None)
                        payload["imageUrl"] = (
                            "/api/screenshot/" + os.path.basename(str(image_path))
                        )
                    self._emit(payload)
                elif event_type == "step_limit":
                    self._emit({
                        "type": "notice",
                        "text": (
                            f"Raggiunto il limite di {event['max_steps']} passaggi. "
                            "L'attività è stata fermata in modo sicuro."
                        ),
                    })
                    decision = "stop"
                elif event_type == "error":
                    self._emit({"type": "error", "text": event["message"]})
                elif event_type == "complete":
                    self._emit({"type": "status", "status": "success"})
                elif event_type == "stopped":
                    self._emit({"type": "status", "status": "idle"})

                event = task.send(decision)
        except StopIteration as result:
            self._messages = result.value
        except engine.TaskCancelled:
            self._emit({"type": "status", "status": "idle"})
        except Exception as exc:
            self._emit({
                "type": "error",
                "text": f"Errore imprevisto del backend: {exc}",
            })
        finally:
            with self._lock:
                if self._pending_approval:
                    self._pending_approval["approved"] = False
                    self._pending_approval["event"].set()
                    self._pending_approval = None
                self._busy = False
                if self._cancel_event is cancel_event:
                    self._cancel_event = None
            self._emit({"type": "task_finished"})

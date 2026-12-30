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
from desktop_voice import VoiceCoordinator, create_default_voice_engine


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
DEFAULT_MASCOT_SETTINGS = {
    "interactive": True,
    "autonomous": False,
    "show_chat": True,
    "always_on_top": True,
}
DEFAULT_PERSONALITY_ID = "default"
PERSONALITY_NAME_MAX_LENGTH = 40
PERSONALITY_INSTRUCTIONS_MAX_LENGTH = 2000
PERSONALITY_MAX_CUSTOM = 20
PERSONALITY_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "default",
        "name": "Predefinita",
        "description": "Il comportamento di oggi, diretta e concisa.",
        "instructions": "",
        "step_by_step": False,
    },
    {
        "id": "child",
        "name": "Bambini",
        "description": (
            "Frasi brevi e parole semplici, tono incoraggiante, ogni termine "
            "tecnico spiegato con un esempio quotidiano."
        ),
        "instructions": (
            "Parla come faresti con un bambino: usa frasi brevi e parole "
            "semplici, con un tono incoraggiante. Spiega ogni termine tecnico "
            "con un esempio quotidiano. Evita dettagli spaventosi. Scrivi i "
            "messaggi per l'utente in italiano."
        ),
        "step_by_step": False,
    },
    {
        "id": "teacher",
        "name": "Insegnante passo passo",
        "description": (
            "Annuncia il passo e il perché, spiega ogni risultato e chiude con "
            "un riepilogo."
        ),
        "instructions": (
            "Comportati come un insegnante che spiega passo passo: annuncia il "
            "passaggio che stai per fare e perché, dopo ogni risultato spiega "
            "che cosa è successo, procedi un passo alla volta eseguendo una "
            "sola azione per risposta e chiudi con un riepilogo semplice e "
            "comprensibile. Scrivi i messaggi per l'utente in italiano."
        ),
        "step_by_step": True,
    },
    {
        "id": "friendly",
        "name": "Amichevole",
        "description": (
            "Tono caloroso e colloquiale, linguaggio semplice, sempre concisa."
        ),
        "instructions": (
            "Usa un tono caloroso e colloquiale, con un linguaggio semplice e "
            "un breve incoraggiamento, restando sempre concisa. Scrivi i "
            "messaggi per l'utente in italiano."
        ),
        "step_by_step": False,
    },
    {
        "id": "concise",
        "name": "Conciso",
        "description": "Poche parole, elenchi brevi, nessun convenevole.",
        "instructions": (
            "Usa poche parole: elenchi brevi, nessun convenevole, solo quello "
            "che serve. Scrivi i messaggi per l'utente in italiano."
        ),
        "step_by_step": False,
    },
)
_PRESET_IDS = {preset["id"] for preset in PERSONALITY_PRESETS}
_PRESET_NAMES = {preset["name"].casefold() for preset in PERSONALITY_PRESETS}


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


def normalize_mascot_settings(
    value: Any,
    base: Optional[dict[str, Any]] = None,
    strict: bool = False,
) -> Optional[dict[str, bool]]:
    """Validate and complete mascot settings; invalid updates return None."""
    result: dict[str, bool] = dict(DEFAULT_MASCOT_SETTINGS)
    if isinstance(base, dict):
        for key in DEFAULT_MASCOT_SETTINGS:
            if isinstance(base.get(key), bool):
                result[key] = bool(base[key])
    if value is None:
        return result
    if not isinstance(value, dict):
        return None if strict else result
    for key, item in value.items():
        if key not in DEFAULT_MASCOT_SETTINGS:
            if strict:
                return None
            continue
        if not isinstance(item, bool):
            if strict:
                return None
            continue
        result[key] = item
    if result["autonomous"]:
        result["interactive"] = True
    return result


def load_mascot_settings() -> dict[str, bool]:
    return normalize_mascot_settings(_load_settings().get("mascot")) or dict(
        DEFAULT_MASCOT_SETTINGS
    )


def save_mascot_settings(settings: dict[str, bool]) -> bool:
    try:
        MODEL_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = _load_settings()
        data["mascot"] = normalize_mascot_settings(settings) or dict(
            DEFAULT_MASCOT_SETTINGS
        )
        MODEL_SETTINGS_FILE.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return True
    except OSError:
        return False


def mascot_autonomous_enabled() -> bool:
    return bool(load_mascot_settings()["autonomous"])


def load_voice_enabled() -> bool:
    """Return the saved voice preference; missing or invalid means disabled."""
    return _load_settings().get("voice_enabled") is True


def save_voice_enabled(enabled: bool) -> bool:
    """Persist the voice flag without touching model, mascot or personality."""
    temp_file: Optional[Path] = None
    try:
        MODEL_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = _load_settings()
        data["voice_enabled"] = bool(enabled)
        temp_file = MODEL_SETTINGS_FILE.with_name(
            f".{MODEL_SETTINGS_FILE.name}.{uuid.uuid4().hex}.tmp"
        )
        temp_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp_file, MODEL_SETTINGS_FILE)
        return True
    except OSError:
        if temp_file is not None:
            try:
                temp_file.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def _empty_personality() -> dict[str, Any]:
    return {"selected": DEFAULT_PERSONALITY_ID, "custom": []}


def _valid_custom_profile_id(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if not candidate or len(candidate) > 64:
        return None
    if not all(char.isalnum() or char in "-_" for char in candidate):
        return None
    if candidate in _PRESET_IDS:
        return None
    return candidate


def _normalize_personality(
    value: Any,
    strict: bool = False,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Validate personality settings.

    In strict mode (API updates) every problem is returned as a clear Italian
    error message. In non-strict mode (loading the file) invalid entries are
    dropped and a missing or unusable selection falls back to the default.
    """
    if value is None:
        if strict:
            return None, "Dati della personalità non validi."
        return _empty_personality(), None
    if not isinstance(value, dict):
        if strict:
            return None, "Dati della personalità non validi."
        return _empty_personality(), None

    raw_custom = value.get("custom", [])
    if raw_custom is None:
        raw_custom = []
    if not isinstance(raw_custom, list):
        if strict:
            return None, "Elenco delle personalità personalizzate non valido."
        raw_custom = []
    if strict and len(raw_custom) > PERSONALITY_MAX_CUSTOM:
        return None, (
            f"Puoi creare al massimo {PERSONALITY_MAX_CUSTOM} personalità personalizzate."
        )

    custom: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seen_ids: set[str] = set()
    reserved_names = _PRESET_NAMES | {preset_id.casefold() for preset_id in _PRESET_IDS}
    for item in raw_custom:
        if len(custom) >= PERSONALITY_MAX_CUSTOM:
            break
        if not isinstance(item, dict):
            if strict:
                return None, "Profilo di personalità non valido."
            continue
        raw_name = item.get("name")
        raw_instructions = item.get("instructions")
        raw_step_by_step = item.get("step_by_step", False)
        if strict and not isinstance(raw_step_by_step, bool):
            return None, "Il flag tutor passo passo non è valido."
        if not isinstance(raw_name, str) or not isinstance(raw_instructions, str):
            if strict:
                return None, "Nome e istruzioni della personalità sono obbligatori."
            continue
        name = raw_name.strip()
        instructions = raw_instructions.strip()
        if not name:
            if strict:
                return None, "Il nome della personalità è obbligatorio."
            continue
        if len(name) > PERSONALITY_NAME_MAX_LENGTH:
            if strict:
                return None, (
                    "Il nome della personalità è troppo lungo "
                    f"(massimo {PERSONALITY_NAME_MAX_LENGTH} caratteri)."
                )
            continue
        if name.casefold() in reserved_names:
            if strict:
                return None, (
                    f"«{name}» è il nome di una personalità preimpostata: "
                    "scegli un altro nome."
                )
            continue
        if name.casefold() in seen_names:
            if strict:
                return None, f"Esiste già una personalità chiamata «{name}»."
            continue
        if not instructions:
            if strict:
                return None, "Le istruzioni della personalità sono obbligatorie."
            continue
        if len(instructions) > PERSONALITY_INSTRUCTIONS_MAX_LENGTH:
            if strict:
                return None, (
                    "Le istruzioni sono troppo lunghe "
                    f"(massimo {PERSONALITY_INSTRUCTIONS_MAX_LENGTH} caratteri)."
                )
            continue

        raw_id = item.get("id")
        candidate_id = _valid_custom_profile_id(raw_id)
        if candidate_id is None or candidate_id in seen_ids:
            if strict and raw_id not in (None, ""):
                return None, "Identificativo del profilo personalizzato non valido."
            candidate_id = uuid.uuid4().hex
            while candidate_id in seen_ids:
                candidate_id = uuid.uuid4().hex

        seen_names.add(name.casefold())
        seen_ids.add(candidate_id)
        custom.append({
            "id": candidate_id,
            "name": name,
            "instructions": instructions,
            "step_by_step": bool(raw_step_by_step) if isinstance(raw_step_by_step, bool) else False,
        })

    raw_selected = value.get("selected")
    selected = raw_selected.strip() if isinstance(raw_selected, str) else ""
    if selected not in (_PRESET_IDS | seen_ids):
        selected = DEFAULT_PERSONALITY_ID
    return {"selected": selected, "custom": custom}, None


def load_personality() -> dict[str, Any]:
    state, _ = _normalize_personality(
        _load_settings().get("personality"), strict=False,
    )
    return state or _empty_personality()


def save_personality(state: dict[str, Any]) -> bool:
    temp_file: Optional[Path] = None
    try:
        MODEL_SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = _load_settings()
        data["personality"] = {
            "selected": state.get("selected", DEFAULT_PERSONALITY_ID),
            "custom": [dict(profile) for profile in state.get("custom", [])],
        }
        temp_file = MODEL_SETTINGS_FILE.with_name(
            f".{MODEL_SETTINGS_FILE.name}.{uuid.uuid4().hex}.tmp"
        )
        temp_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(temp_file, MODEL_SETTINGS_FILE)
        return True
    except OSError:
        if temp_file is not None:
            try:
                temp_file.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def personality_instructions(state: dict[str, Any]) -> Optional[str]:
    selected = state.get("selected")
    if selected == DEFAULT_PERSONALITY_ID:
        return None
    for preset in PERSONALITY_PRESETS:
        if preset["id"] == selected:
            return preset["instructions"] or None
    for profile in state.get("custom") or []:
        if profile.get("id") == selected:
            return str(profile.get("instructions") or "") or None
    return None


def personality_step_by_step(state: dict[str, Any]) -> bool:
    """Return whether the selected personality uses step-by-step tutor mode."""
    selected = state.get("selected")
    for preset in PERSONALITY_PRESETS:
        if preset["id"] == selected:
            return bool(preset.get("step_by_step"))
    for profile in state.get("custom") or []:
        if profile.get("id") == selected:
            return bool(profile.get("step_by_step"))
    return False


def personality_payload(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "selected": state.get("selected", DEFAULT_PERSONALITY_ID),
        "custom": [dict(profile) for profile in state.get("custom", [])],
        "presets": [
            {
                "id": preset["id"],
                "name": preset["name"],
                "description": preset["description"],
                "instructions": preset["instructions"],
                "step_by_step": bool(preset.get("step_by_step")),
            }
            for preset in PERSONALITY_PRESETS
        ],
        "limits": {
            "name_max_length": PERSONALITY_NAME_MAX_LENGTH,
            "instructions_max_length": PERSONALITY_INSTRUCTIONS_MAX_LENGTH,
            "max_custom": PERSONALITY_MAX_CUSTOM,
        },
    }


class DesktopBridge:
    """Expose a small, approval-gated API to the embedded React application."""

    def __init__(self, voice_engine: Any = None) -> None:
        self._events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._overlay_events: queue.Queue[dict[str, Any]] = queue.Queue()
        self._overlay_hidden = threading.Event()
        self._overlay_seen_at = 0.0
        self._lock = threading.RLock()
        self._busy = False
        self._task_state = "idle"
        self._cancel_event: Optional[threading.Event] = None
        self._pending_approval: Optional[dict[str, Any]] = None
        self._pending_continue: Optional[dict[str, Any]] = None
        self._personality = load_personality()
        self._messages = [
            {
                "role": "system",
                "content": engine.build_system_prompt(
                    personality=personality_instructions(self._personality),
                    step_by_step=personality_step_by_step(self._personality),
                ),
            }
        ]
        self._conversation: list[dict[str, Any]] = []
        self._model = load_saved_model()
        self._mascot_settings = load_mascot_settings()
        self._voice_enabled = load_voice_enabled()
        self._voice = VoiceCoordinator(
            engine=voice_engine or create_default_voice_engine(),
            enabled=self._voice_enabled,
            notify=self._on_voice_event,
        )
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
                "mascot_settings": dict(self._mascot_settings),
                "personality": self._personality["selected"],
                "voice_enabled": self._voice_enabled,
                "voice_available": self._voice.available,
                "voice": self._voice.snapshot(),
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

    def get_mascot_settings(self) -> dict[str, Any]:
        with self._lock:
            return {
                "ok": True,
                "settings": dict(self._mascot_settings),
            }

    def set_mascot_settings(self, value: Any) -> dict[str, Any]:
        with self._lock:
            updated = normalize_mascot_settings(
                value, base=self._mascot_settings, strict=True,
            )
            if updated is None:
                return {"ok": False, "error": "Impostazioni della mascotte non valide."}
            if not save_mascot_settings(updated):
                return {
                    "ok": False,
                    "error": "Impossibile salvare le impostazioni della mascotte.",
                }
            self._mascot_settings = updated
            self._log_activity("mascot_settings", settings=dict(updated))
        self._emit({"type": "mascot_settings", "settings": dict(updated)})
        return {"ok": True, "settings": dict(updated)}

    def get_voice_settings(self) -> dict[str, Any]:
        snapshot = self._voice.snapshot()
        with self._lock:
            enabled = self._voice_enabled
        return {
            "ok": True,
            "enabled": enabled,
            "available": snapshot["available"],
            "engine": snapshot["engine"],
            "engine_error": snapshot.get("engine_error", ""),
            "voice": snapshot,
        }

    def set_voice_enabled(self, enabled: Any) -> dict[str, Any]:
        if not isinstance(enabled, bool):
            return {
                "ok": False,
                "error": (
                    "Impostazione della voce non valida: indica se attivare o "
                    "disattivare la lettura ad alta voce."
                ),
            }
        with self._lock:
            if not save_voice_enabled(enabled):
                return {
                    "ok": False,
                    "error": (
                        "Impossibile salvare l'impostazione della voce nelle "
                        "impostazioni locali."
                    ),
                }
            self._voice_enabled = enabled
        if enabled:
            self._voice.enable()
        else:
            self._voice.disable()
        self._log_activity("voice_settings", enabled=enabled)
        payload = self.get_voice_settings()
        self._emit({"type": "voice_settings", "voice": payload["voice"]})
        return payload

    def get_voice_state(self) -> dict[str, Any]:
        return {"ok": True, "voice": self._voice.snapshot()}

    def skip_voice(self) -> dict[str, Any]:
        result = self._voice.skip()
        payload: dict[str, Any] = {
            "ok": bool(result.get("ok", True)),
            "skipped": result.get("skipped"),
            "voice": result.get("voice") or self._voice.snapshot(),
        }
        if result.get("already_skipping"):
            payload["already_skipping"] = True
        if result.get("idle"):
            payload["idle"] = True
        return payload

    def _on_voice_event(self, event: dict[str, Any]) -> None:
        if event.get("type") == "voice_failed":
            item = event.get("item") or {}
            self._log_activity(
                "voice_failed",
                kind=item.get("kind"),
                error=item.get("error"),
            )
        self._emit(dict(event))

    def get_personality(self) -> dict[str, Any]:
        with self._lock:
            return {"ok": True, **personality_payload(self._personality)}

    def set_personality(self, value: Any) -> dict[str, Any]:
        if isinstance(value, dict) and isinstance(value.get("personality"), dict):
            value = value["personality"]
        normalized, error = _normalize_personality(value, strict=True)
        if normalized is None:
            return {
                "ok": False,
                "error": error or "Impostazioni della personalità non valide.",
            }
        with self._lock:
            if self._busy:
                return {
                    "ok": False,
                    "error": "Non puoi cambiare personalità durante un'attività.",
                }
            if not save_personality(normalized):
                return {
                    "ok": False,
                    "error": "Impossibile salvare la personalità nelle impostazioni locali.",
                }
            self._personality = normalized
            self._apply_personality_prompt()
            self._log_activity(
                "personality_changed",
                selected=normalized["selected"],
                custom_count=len(normalized["custom"]),
            )
            payload = personality_payload(normalized)
        self._emit({"type": "personality_settings", "personality": payload})
        return {"ok": True, **payload}

    def _apply_personality_prompt(self) -> None:
        """Rebuild the system message in place, keeping the conversation."""
        prompt = engine.build_system_prompt(
            personality=personality_instructions(self._personality),
            step_by_step=personality_step_by_step(self._personality),
        )
        if self._messages and isinstance(self._messages[0], dict):
            self._messages[0]["content"] = prompt
        else:
            self._messages = [{"role": "system", "content": prompt}]

    def get_conversation_snapshot(self) -> dict[str, Any]:
        with self._lock:
            pending = self._pending_approval
            approval = None
            if pending:
                approval = {
                    "id": pending.get("id", ""),
                    "command": pending.get("command", ""),
                    "reason": pending.get("reason", ""),
                    "risk": pending.get("risk", "CAUTION"),
                    "reasons": list(pending.get("reasons") or []),
                    "kind": pending.get("kind", "shell"),
                }
            pending_continue = self._pending_continue
            continue_request = None
            if pending_continue:
                continue_request = {
                    "id": pending_continue.get("id", ""),
                    "text": pending_continue.get("text", ""),
                    "step": pending_continue.get("step"),
                }
            return {
                "ok": True,
                "busy": self._busy,
                "messages": [dict(message) for message in self._conversation],
                "approval": approval,
                "continue": continue_request,
                "state": self._task_state,
                "mascot_settings": dict(self._mascot_settings),
                "voice": self._voice.snapshot(),
            }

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
            self._task_state = "thinking"
            self._cancel_event = threading.Event()
            approval_levels = set(self._approval_levels)
            computer_approval_levels = set(self._computer_approval_levels)
            step_by_step = personality_step_by_step(self._personality)
            self._log_activity("user_request", text=request)
            user_message = self._append_conversation_message(
                {"kind": "user", "text": request}
            )
            self._emit({"type": "conversation_message", "message": user_message})
            worker = threading.Thread(
                target=self._run_task,
                args=(
                    request,
                    approval_levels,
                    computer_approval_levels,
                    self._cancel_event,
                    step_by_step,
                ),
                name="windows-agent-task",
                daemon=True,
            )
            worker.start()

        engine.add_to_history(request)
        return {"ok": True, "message": user_message}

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

    def respond_to_continue(self, continue_id: str) -> dict[str, Any]:
        """Confirm one step-by-step tutor pause (idempotent clicks rejected)."""
        with self._lock:
            pending = self._pending_continue
            if not pending or pending["id"] != continue_id:
                return {
                    "ok": False,
                    "error": "La richiesta di Avanti non è più attiva.",
                }
            if pending["event"].is_set():
                return {
                    "ok": False,
                    "error": "Hai già confermato questo passaggio.",
                }
            self._log_activity(
                "continue_decision",
                step=pending.get("step"),
            )
            pending["accepted"] = True
            pending["event"].set()
        self._emit({
            "type": "continue_decided",
            "id": continue_id,
            "accepted": True,
        })
        return {"ok": True}

    def new_conversation(self) -> dict[str, Any]:
        with self._lock:
            if self._busy:
                return {"ok": False, "error": "Attendi la fine dell'attività in corso."}
            self._messages = [
                {
                    "role": "system",
                    "content": engine.build_system_prompt(
                        personality=personality_instructions(self._personality),
                        step_by_step=personality_step_by_step(self._personality),
                    ),
                }
            ]
            self._conversation = []
            self._pending_continue = None
        self._emit({"type": "conversation_reset"})
        return {"ok": True}

    def cancel_task(self) -> dict[str, Any]:
        pending_id: Optional[str] = None
        pending_continue_id: Optional[str] = None
        with self._lock:
            if not self._busy or not self._cancel_event:
                return {"ok": False, "error": "Non c'è nessuna attività da fermare."}
            self._cancel_event.set()
            if self._pending_approval:
                pending_id = str(self._pending_approval.get("id") or "")
                self._pending_approval["approved"] = False
                self._pending_approval["event"].set()
            if self._pending_continue:
                pending_continue_id = str(self._pending_continue.get("id") or "")
                self._pending_continue["accepted"] = False
                self._pending_continue["event"].set()
            self._log_activity("task_cancelled")
            stopped_message = self._append_conversation_message(
                {"kind": "notice", "text": "Attività fermata."}
            )
        if pending_id:
            self._emit({
                "type": "approval_decided",
                "id": pending_id,
                "approved": False,
            })
        if pending_continue_id:
            self._emit({
                "type": "continue_decided",
                "id": pending_continue_id,
                "accepted": False,
            })
        self._emit({"type": "conversation_message", "message": stopped_message})
        self._voice.enqueue("Attività fermata.", "notice")
        return {"ok": True}

    def shutdown(self) -> None:
        with self._lock:
            if self._cancel_event:
                self._cancel_event.set()
            if self._pending_approval:
                self._pending_approval["approved"] = False
                self._pending_approval["event"].set()
            if self._pending_continue:
                self._pending_continue["accepted"] = False
                self._pending_continue["event"].set()
        self._voice.shutdown()

    def _append_conversation_message(self, message: dict[str, Any]) -> dict[str, Any]:
        """Store one UI-visible message and return it (caller emits the event)."""
        record = dict(message)
        record.setdefault("id", uuid.uuid4().hex)
        with self._lock:
            self._conversation.append(record)
            if len(self._conversation) > 500:
                del self._conversation[:-500]
        return record

    def _record_message(self, message: dict[str, Any]) -> dict[str, Any]:
        record = self._append_conversation_message(message)
        self._emit({"type": "conversation_message", "message": record})
        return record

    def _log_activity(self, event: str, **details: Any) -> None:
        write_activity_log({
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": "desktop",
            "event": event,
            **details,
        })

    def _emit(self, event: dict[str, Any]) -> None:
        kind = event.get("type")
        if kind == "status":
            status = event.get("status")
            if status in {"thinking", "acting", "success", "idle"}:
                self._task_state = str(status)
        elif kind == "approval":
            self._task_state = "approval"
        elif kind == "approval_decided":
            self._task_state = "acting" if event.get("approved") else "error"
        elif kind == "continue_required":
            self._task_state = "speaking"
        elif kind == "continue_decided":
            self._task_state = "acting" if event.get("accepted") else "idle"
        elif kind in {"message", "notice"}:
            self._task_state = "speaking"
        elif kind == "error":
            self._task_state = "error"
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
        step_by_step: bool = False,
    ) -> None:
        pending_voice: dict[str, Any] = {"item": None}

        def queue_voice(text: str, kind: str) -> None:
            """Queue a user-facing bubble and remember a needed wait."""
            item, must_wait = self._voice.enqueue(text, kind)
            # If more than one bubble is waiting, the oldest one starts first
            # (FIFO), so waiting for it is enough to keep the loop in order.
            if item is not None and must_wait and pending_voice["item"] is None:
                pending_voice["item"] = item

        def wait_voice_before_reasoning() -> None:
            """Pause only when a queued bubble has not started yet."""
            item = pending_voice.get("item")
            pending_voice["item"] = None
            if item is not None:
                self._voice.wait_started(item, cancel_event)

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
            step_by_step=step_by_step,
            wait_before_reasoning=wait_voice_before_reasoning,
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
                        "reason": event.get("reason", ""),
                        "risk": event.get("level", "CAUTION"),
                        "reasons": list(event.get("reasons") or []),
                        "kind": event.get("kind", "shell"),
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
                elif event_type == "continue_required":
                    continue_id = uuid.uuid4().hex
                    continue_event = threading.Event()
                    pending_continue = {
                        "id": continue_id,
                        "event": continue_event,
                        "accepted": False,
                        "text": str(event.get("text") or ""),
                        "step": event.get("step"),
                    }
                    with self._lock:
                        self._pending_continue = pending_continue
                    self._emit({
                        "type": "continue_required",
                        "id": continue_id,
                        "text": pending_continue["text"],
                        "step": pending_continue["step"],
                    })
                    continue_event.wait()
                    with self._lock:
                        accepted = (
                            bool(pending_continue["accepted"])
                            and not cancel_event.is_set()
                        )
                        if self._pending_continue is pending_continue:
                            self._pending_continue = None
                    decision = "continue" if accepted else "stop"
                elif event_type == "status":
                    self._emit(event)
                elif event_type == "capture_starting":
                    self.begin_screen_capture()
                elif event_type == "capture_finished":
                    self.end_screen_capture()
                elif event_type == "assistant":
                    text = event["message"]
                    self._record_message({"kind": "assistant", "text": text})
                    self._emit({"type": "message", "text": text})
                    queue_voice(str(text or ""), "assistant")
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
                    recorded = {
                        "kind": "result",
                        "command": payload.get("command", ""),
                        "stdout": payload.get("stdout", ""),
                        "stderr": payload.get("stderr", ""),
                        "code": payload.get("code", 1),
                        "duration": payload.get("duration", 0.0),
                    }
                    if payload.get("imageUrl"):
                        recorded["imageUrl"] = payload["imageUrl"]
                    if payload.get("imagePath"):
                        recorded["imagePath"] = payload["imagePath"]
                    self._record_message(recorded)
                    self._emit(payload)
                elif event_type == "notice":
                    text = str(event.get("text") or "")
                    if text:
                        self._record_message({"kind": "notice", "text": text})
                        self._emit({"type": "notice", "text": text})
                        queue_voice(text, "notice")
                elif event_type == "step_limit":
                    text = (
                        f"Raggiunto il limite di {event['max_steps']} passaggi. "
                        "L'attività è stata fermata in modo sicuro."
                    )
                    self._record_message({"kind": "notice", "text": text})
                    self._emit({"type": "notice", "text": text})
                    queue_voice(text, "notice")
                    decision = "stop"
                elif event_type == "error":
                    text = str(event.get("message") or "")
                    self._record_message({"kind": "error", "text": text})
                    self._emit({"type": "error", "text": text})
                    queue_voice(text, "error")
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
            text = f"Errore imprevisto del backend: {exc}"
            self._record_message({"kind": "error", "text": text})
            self._emit({"type": "error", "text": text})
            self._voice.enqueue(text, "error")
        finally:
            with self._lock:
                if self._pending_approval:
                    self._pending_approval["approved"] = False
                    self._pending_approval["event"].set()
                    self._pending_approval = None
                if self._pending_continue:
                    self._pending_continue["accepted"] = False
                    self._pending_continue["event"].set()
                    self._pending_continue = None
                self._busy = False
                if self._cancel_event is cancel_event:
                    self._cancel_event = None
            self._emit({"type": "task_finished"})

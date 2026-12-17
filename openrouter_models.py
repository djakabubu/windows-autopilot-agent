"""Live OpenRouter model catalog: fetch, normalize, cache, filter and sort.

The module uses only the Python standard library so the desktop app keeps
working without extra packages. The catalog is fetched from the public
OpenRouter ``/models`` endpoint, normalized for the UI, cached in memory and
on disk, and exposed through the local desktop server (``GET /api/models``).
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import windows_autopilot as engine


DEFAULT_CACHE_TTL_SECONDS = int(os.getenv("AGENT_MODELS_CACHE_TTL", "21600"))
FETCH_TIMEOUT_SECONDS = float(os.getenv("AGENT_MODELS_TIMEOUT", "10"))
MAX_RESPONSE_BYTES = 8 * 1024 * 1024

# Stable machine keys exposed to the UI; the UI supplies localized labels.
CAPABILITY_ORDER = (
    "tools",
    "reasoning",
    "vision",
    "audio",
    "file",
    "video",
    "structured_outputs",
    "web_search",
)

SORT_KEYS = (
    "name",
    "provider",
    "input_price",
    "output_price",
    "context_length",
    "created",
)


class ModelCatalogError(RuntimeError):
    """Raised when the remote OpenRouter catalog cannot be read."""


def _to_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _price_per_million(value: Any) -> Optional[float]:
    per_token = _to_float(value)
    if per_token is None:
        return None
    return round(per_token * 1_000_000, 6)


def _to_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number >= 0 else None


def _string_list(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return [value.strip() for value in values if isinstance(value, str) and value.strip()]


def _provider_id(model_id: str) -> str:
    if "/" in model_id:
        return model_id.split("/", 1)[0].strip().lower()
    return model_id.strip().lower()


def _provider_name(name: str, provider: str) -> str:
    if ":" in name:
        prefix = name.split(":", 1)[0].strip()
        if prefix:
            return prefix
    return provider


def _capabilities(
    raw: dict[str, Any],
    parameters: list[str],
    input_modalities: list[str],
    output_modalities: list[str],
) -> list[str]:
    parameter_set = set(parameters)
    capabilities: list[str] = []
    if "tools" in parameter_set:
        capabilities.append("tools")
    if (
        "reasoning" in parameter_set
        or "include_reasoning" in parameter_set
        or isinstance(raw.get("reasoning"), dict)
    ):
        capabilities.append("reasoning")
    if "image" in input_modalities:
        capabilities.append("vision")
    if "audio" in input_modalities or "audio" in output_modalities:
        capabilities.append("audio")
    if "file" in input_modalities:
        capabilities.append("file")
    if "video" in input_modalities:
        capabilities.append("video")
    if "structured_outputs" in parameter_set or "response_format" in parameter_set:
        capabilities.append("structured_outputs")
    if "web_search_options" in parameter_set:
        capabilities.append("web_search")
    return capabilities


def normalize_model(raw: Any) -> Optional[dict[str, Any]]:
    """Convert one OpenRouter model entry into the stable UI shape."""
    if not isinstance(raw, dict):
        return None
    model_id = raw.get("id")
    if not isinstance(model_id, str) or not model_id.strip():
        return None
    model_id = model_id.strip()

    name = raw.get("name")
    name = name.strip() if isinstance(name, str) and name.strip() else model_id
    description = raw.get("description")
    description = description.strip() if isinstance(description, str) else ""

    architecture = raw.get("architecture") if isinstance(raw.get("architecture"), dict) else {}
    input_modalities = _string_list(architecture.get("input_modalities"))
    output_modalities = _string_list(architecture.get("output_modalities"))
    parameters = _string_list(raw.get("supported_parameters"))

    pricing = raw.get("pricing") if isinstance(raw.get("pricing"), dict) else {}
    input_price = _price_per_million(pricing.get("prompt"))
    output_price = _price_per_million(pricing.get("completion"))
    request_price = _to_float(pricing.get("request"))

    top_provider = raw.get("top_provider") if isinstance(raw.get("top_provider"), dict) else {}
    context_length = _to_int(raw.get("context_length"))
    if context_length is None:
        context_length = _to_int(top_provider.get("context_length"))
    max_completion_tokens = _to_int(top_provider.get("max_completion_tokens"))

    provider = _provider_id(model_id)
    is_free = (
        input_price == 0
        and output_price == 0
        and (request_price is None or request_price == 0)
    )

    return {
        "id": model_id,
        "name": name,
        "provider": provider,
        "provider_name": _provider_name(name, provider),
        "description": description,
        "context_length": context_length,
        "max_completion_tokens": max_completion_tokens,
        "input_price_per_million": input_price,
        "output_price_per_million": output_price,
        "request_price": request_price,
        "input_modalities": input_modalities,
        "output_modalities": output_modalities,
        "capabilities": _capabilities(raw, parameters, input_modalities, output_modalities),
        "created": _to_int(raw.get("created")),
        "is_free": is_free,
        "is_moderated": bool(top_provider.get("is_moderated", False)),
    }


def normalize_catalog(payload: Any) -> list[dict[str, Any]]:
    """Normalize an OpenRouter ``/models`` response into a model list."""
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ModelCatalogError("Risposta del catalogo OpenRouter non valida.")
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in payload["data"]:
        model = normalize_model(entry)
        if model is None or model["id"] in seen:
            continue
        seen.add(model["id"])
        models.append(model)
    return models


def fetch_openrouter_catalog(
    base_url: Optional[str] = None,
    timeout: Optional[float] = None,
) -> list[dict[str, Any]]:
    """Download and normalize the full OpenRouter model catalog."""
    base = (base_url or engine.OPENROUTER_BASE_URL or "https://openrouter.ai/api/v1").rstrip("/")
    url = f"{base}/models"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"WindowsAutopilotAgent/{getattr(engine, 'VERSION', '0')}",
            "HTTP-Referer": getattr(engine, "HTTP_REFERER", ""),
            "X-Title": getattr(engine, "X_TITLE", "Windows Autopilot"),
        },
    )
    try:
        with urllib.request.urlopen(
            request,
            timeout=timeout if timeout is not None else FETCH_TIMEOUT_SECONDS,
        ) as response:
            raw_body = response.read(MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        raise ModelCatalogError(
            f"OpenRouter ha risposto con errore HTTP {exc.code}."
        ) from exc
    except urllib.error.URLError as exc:
        raise ModelCatalogError(
            f"Impossibile raggiungere OpenRouter: {exc.reason}."
        ) from exc
    except (OSError, TimeoutError) as exc:
        raise ModelCatalogError(
            f"Impossibile raggiungere OpenRouter: {exc}."
        ) from exc

    if len(raw_body) > MAX_RESPONSE_BYTES:
        raise ModelCatalogError("Il catalogo OpenRouter è troppo grande.")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ModelCatalogError("Risposta JSON del catalogo OpenRouter non valida.") from exc

    models = normalize_catalog(payload)
    if not models:
        raise ModelCatalogError("OpenRouter non ha restituito modelli.")
    return models


def _validate_capabilities(capabilities: Any) -> list[str]:
    if capabilities is None:
        return []
    if isinstance(capabilities, str):
        values = [part.strip() for part in capabilities.split(",") if part.strip()]
    elif isinstance(capabilities, (list, tuple, set)):
        values = []
        for item in capabilities:
            if not isinstance(item, str):
                raise ValueError("Funzionalità non validi.")
            values.extend(part.strip() for part in item.split(",") if part.strip())
    else:
        raise ValueError("Funzionalità non valide.")
    invalid = [value for value in values if value not in CAPABILITY_ORDER]
    if invalid:
        raise ValueError(f"Funzionalità non supportata: {invalid[0]}.")
    return list(dict.fromkeys(values))


def filter_models(
    models: Iterable[dict[str, Any]],
    query: str = "",
    provider: str = "",
    capabilities: Any = None,
    max_input_price: Optional[float] = None,
    max_output_price: Optional[float] = None,
    free_only: bool = False,
) -> list[dict[str, Any]]:
    """Filter the catalog by free text, provider, capabilities and price."""
    terms = [term for term in str(query or "").strip().lower().split() if term]
    provider_filter = str(provider or "").strip().lower()
    required_capabilities = _validate_capabilities(capabilities)
    max_input = _to_float(max_input_price)
    max_output = _to_float(max_output_price)
    if max_input_price is not None and max_input is None:
        raise ValueError("Prezzo massimo di input non valido.")
    if max_output_price is not None and max_output is None:
        raise ValueError("Prezzo massimo di output non valido.")

    filtered: list[dict[str, Any]] = []
    for model in models:
        if terms:
            haystack = " ".join(
                str(model.get(field, ""))
                for field in ("id", "name", "provider", "provider_name", "description")
            ).lower()
            if not all(term in haystack for term in terms):
                continue
        if provider_filter and str(model.get("provider", "")).lower() != provider_filter:
            continue
        if required_capabilities:
            model_capabilities = set(model.get("capabilities") or [])
            if not all(capability in model_capabilities for capability in required_capabilities):
                continue
        if max_input is not None:
            price = model.get("input_price_per_million")
            if price is None or price > max_input:
                continue
        if max_output is not None:
            price = model.get("output_price_per_million")
            if price is None or price > max_output:
                continue
        if free_only and not model.get("is_free"):
            continue
        filtered.append(model)
    return filtered


def _sort_with_none_last(
    models: list[dict[str, Any]],
    value_getter: Callable[[dict[str, Any]], Any],
    descending: bool,
    tie_breaker: Callable[[dict[str, Any]], Any],
) -> list[dict[str, Any]]:
    present: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for model in models:
        if value_getter(model) is None:
            missing.append(model)
        else:
            present.append(model)
    present.sort(key=tie_breaker)
    present.sort(key=value_getter, reverse=descending)
    missing.sort(key=tie_breaker)
    return present + missing


def sort_models(
    models: Iterable[dict[str, Any]],
    sort: str = "name",
    order: str = "",
) -> list[dict[str, Any]]:
    """Sort models by name, provider, price, context length or creation date."""
    sort_key = str(sort or "name").strip().lower()
    if sort_key not in SORT_KEYS:
        raise ValueError(f"Ordinamento non supportato: {sort}.")
    direction = str(order or "").strip().lower()
    if direction not in {"", "asc", "desc"}:
        raise ValueError(f"Direzione di ordinamento non valida: {order}.")
    if not direction:
        direction = "desc" if sort_key in {"context_length", "created"} else "asc"
    descending = direction == "desc"

    items = list(models)
    by_name = lambda model: (str(model.get("name") or model.get("id") or "").lower(), str(model.get("id", "")).lower())

    if sort_key == "name":
        return sorted(items, key=by_name, reverse=descending)
    if sort_key == "provider":
        return sorted(
            items,
            key=lambda model: (
                str(model.get("provider_name") or model.get("provider") or "").lower(),
                str(model.get("name") or model.get("id") or "").lower(),
            ),
            reverse=descending,
        )
    if sort_key == "input_price":
        return _sort_with_none_last(
            items,
            lambda model: model.get("input_price_per_million"),
            descending,
            by_name,
        )
    if sort_key == "output_price":
        return _sort_with_none_last(
            items,
            lambda model: model.get("output_price_per_million"),
            descending,
            by_name,
        )
    if sort_key == "context_length":
        return _sort_with_none_last(
            items,
            lambda model: model.get("context_length"),
            descending,
            by_name,
        )
    return _sort_with_none_last(
        items,
        lambda model: model.get("created"),
        descending,
        by_name,
    )


class ModelCatalog:
    """Thread-safe catalog service with TTL cache and offline fallback."""

    def __init__(
        self,
        cache_file: Path,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        fetch_models: Optional[Callable[[], list[dict[str, Any]]]] = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._cache_file = Path(cache_file)
        self._ttl_seconds = max(0.0, float(ttl_seconds))
        self._fetch_models = fetch_models or fetch_openrouter_catalog
        self._clock = clock
        self._lock = threading.Lock()
        self._models: Optional[list[dict[str, Any]]] = None
        self._fetched_at: Optional[float] = None
        self._disk_loaded = False

    def _load_disk_cache(self) -> None:
        self._disk_loaded = True
        try:
            with self._cache_file.open("r", encoding="utf-8") as cache:
                data = json.load(cache)
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        models = data.get("models")
        fetched_at = _to_float(data.get("fetched_at"))
        if not isinstance(models, list) or fetched_at is None:
            return
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for entry in models:
            if not isinstance(entry, dict):
                continue
            model_id = entry.get("id")
            if not isinstance(model_id, str) or not model_id or model_id in seen:
                continue
            if not isinstance(entry.get("capabilities"), list):
                continue
            seen.add(model_id)
            normalized.append(entry)
        if normalized:
            self._models = normalized
            self._fetched_at = fetched_at

    def _write_disk_cache(self, models: list[dict[str, Any]], fetched_at: float) -> None:
        try:
            self._cache_file.parent.mkdir(parents=True, exist_ok=True)
            temporary = self._cache_file.with_suffix(self._cache_file.suffix + ".tmp")
            temporary.write_text(
                json.dumps(
                    {
                        "version": 1,
                        "fetched_at": fetched_at,
                        "fetched_at_iso": _iso_timestamp(fetched_at),
                        "models": models,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            temporary.replace(self._cache_file)
        except OSError:
            # The catalog still works from memory when the disk cache cannot be written.
            pass

    def get(self, refresh: bool = False) -> dict[str, Any]:
        """Return the catalog, fetching from OpenRouter when needed."""
        with self._lock:
            if not self._disk_loaded:
                self._load_disk_cache()
            now = self._clock()
            has_models = self._models is not None and bool(self._models)
            is_fresh = (
                has_models
                and self._fetched_at is not None
                and now - self._fetched_at < self._ttl_seconds
            )
            error: Optional[str] = None

            if refresh or not is_fresh:
                try:
                    fetched = self._fetch_models()
                    if not isinstance(fetched, list) or not fetched:
                        raise ModelCatalogError("OpenRouter non ha restituito modelli.")
                    self._models = fetched
                    self._fetched_at = now
                    self._write_disk_cache(fetched, now)
                    return {
                        "ok": True,
                        "models": list(fetched),
                        "count": len(fetched),
                        "total": len(fetched),
                        "fetched_at": _iso_timestamp(now),
                        "source": "openrouter",
                        "stale": False,
                        "error": None,
                    }
                except Exception as exc:  # noqa: BLE001 - surfaced to the UI
                    error = str(exc) or "Impossibile scaricare il catalogo modelli da OpenRouter."

            if has_models and self._fetched_at is not None:
                stale = not is_fresh or refresh
                return {
                    "ok": True,
                    "models": list(self._models or []),
                    "count": len(self._models or []),
                    "total": len(self._models or []),
                    "fetched_at": _iso_timestamp(self._fetched_at),
                    "source": "stale-cache" if stale else "cache",
                    "stale": stale,
                    "error": error,
                }

            return {
                "ok": False,
                "models": [],
                "count": 0,
                "total": 0,
                "fetched_at": None,
                "source": "none",
                "stale": True,
                "error": error or "Catalogo modelli non disponibile.",
            }


def _iso_timestamp(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()

import json
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

import openrouter_models
from openrouter_models import (
    ModelCatalog,
    ModelCatalogError,
    fetch_openrouter_catalog,
    filter_models,
    normalize_catalog,
    normalize_model,
    sort_models,
)


def raw_model(model_id, name, prompt, completion, **extra):
    entry = {
        "id": model_id,
        "name": name,
        "description": f"Description for {name}",
        "context_length": 128000,
        "architecture": {
            "input_modalities": ["text"],
            "output_modalities": ["text"],
        },
        "pricing": {"prompt": prompt, "completion": completion},
        "top_provider": {
            "context_length": 128000,
            "max_completion_tokens": 8192,
            "is_moderated": False,
        },
        "supported_parameters": ["tools", "response_format"],
        "created": 1700000000,
    }
    entry.update(extra)
    return entry


SAMPLE_PAYLOAD = {
    "data": [
        raw_model(
            "anthropic/claude-x",
            "Anthropic: Claude X",
            "0.000003",
            "0.000015",
            context_length=200000,
            architecture={
                "input_modalities": ["text", "image", "file"],
                "output_modalities": ["text"],
            },
            supported_parameters=["tools", "reasoning", "response_format"],
            created=1700000100,
        ),
        raw_model(
            "openai/gpt-free",
            "OpenAI: GPT Free",
            "0",
            "0",
            supported_parameters=["tools"],
            created=1700000200,
        ),
        raw_model(
            "google/gemini-media",
            "Google: Gemini Media",
            "0.000001",
            "0.000002",
            context_length=1000000,
            architecture={
                "input_modalities": ["text", "audio", "video"],
                "output_modalities": ["text"],
            },
            supported_parameters=["web_search_options", "structured_outputs"],
            created=1700000300,
        ),
        raw_model(
            "meta-llama/llama-weird",
            "Meta: Llama Weird",
            "-1",
            "not-a-number",
            context_length=None,
            top_provider={"context_length": None, "max_completion_tokens": None},
            created=None,
        ),
        {
            "id": "google/lyria-request",
            "name": "Google: Lyria Request",
            "description": "",
            "context_length": 1048576,
            "architecture": {"input_modalities": ["text", "audio"], "output_modalities": ["text", "audio"]},
            "pricing": {"prompt": "0", "completion": "0", "request": "0.1"},
            "top_provider": {},
            "supported_parameters": [],
        },
        {"name": "Missing id"},
        "not a dict",
        raw_model("openai/gpt-free", "Duplicate", "0", "0"),
    ]
}


class NormalizationTests(unittest.TestCase):
    def setUp(self):
        self.models = normalize_catalog(SAMPLE_PAYLOAD)
        self.by_id = {model["id"]: model for model in self.models}

    def test_catalog_skips_invalid_and_duplicate_entries(self):
        self.assertEqual(
            list(self.by_id),
            [
                "anthropic/claude-x",
                "openai/gpt-free",
                "google/gemini-media",
                "meta-llama/llama-weird",
                "google/lyria-request",
            ],
        )

    def test_prices_are_converted_to_dollars_per_million_tokens(self):
        claude = self.by_id["anthropic/claude-x"]
        self.assertEqual(claude["input_price_per_million"], 3.0)
        self.assertEqual(claude["output_price_per_million"], 15.0)
        self.assertIsNone(claude["request_price"])
        self.assertFalse(claude["is_free"])

    def test_provider_and_display_name_are_derived_from_id_and_name(self):
        claude = self.by_id["anthropic/claude-x"]
        self.assertEqual(claude["provider"], "anthropic")
        self.assertEqual(claude["provider_name"], "Anthropic")
        weird = self.by_id["meta-llama/llama-weird"]
        self.assertEqual(weird["provider"], "meta-llama")
        self.assertEqual(weird["provider_name"], "Meta")

    def test_context_capabilities_and_modalities_are_normalized(self):
        claude = self.by_id["anthropic/claude-x"]
        self.assertEqual(claude["context_length"], 200000)
        self.assertEqual(claude["max_completion_tokens"], 8192)
        self.assertEqual(
            claude["capabilities"],
            ["tools", "reasoning", "vision", "file", "structured_outputs"],
        )
        media = self.by_id["google/gemini-media"]
        self.assertEqual(
            media["capabilities"],
            ["audio", "video", "structured_outputs", "web_search"],
        )
        self.assertEqual(media["input_modalities"], ["text", "audio", "video"])

    def test_free_and_per_request_pricing_are_distinguished(self):
        free = self.by_id["openai/gpt-free"]
        self.assertTrue(free["is_free"])
        lyria = self.by_id["google/lyria-request"]
        self.assertEqual(lyria["input_price_per_million"], 0.0)
        self.assertEqual(lyria["output_price_per_million"], 0.0)
        self.assertEqual(lyria["request_price"], 0.1)
        self.assertFalse(lyria["is_free"])

    def test_invalid_or_negative_prices_and_missing_fields_become_none(self):
        weird = self.by_id["meta-llama/llama-weird"]
        self.assertIsNone(weird["input_price_per_million"])
        self.assertIsNone(weird["output_price_per_million"])
        self.assertIsNone(weird["context_length"])
        self.assertIsNone(weird["created"])
        self.assertFalse(weird["is_free"])

    def test_normalize_model_rejects_non_dict_or_missing_id(self):
        self.assertIsNone(normalize_model(None))
        self.assertIsNone(normalize_model({"name": "No id"}))
        minimal = normalize_model({"id": "provider/model"})
        self.assertEqual(minimal["name"], "provider/model")
        self.assertEqual(minimal["provider"], "provider")
        self.assertEqual(minimal["capabilities"], [])

    def test_invalid_payload_raises_catalog_error(self):
        with self.assertRaises(ModelCatalogError):
            normalize_catalog({"models": []})
        with self.assertRaises(ModelCatalogError):
            normalize_catalog([])


class FilterAndSortTests(unittest.TestCase):
    def setUp(self):
        self.models = normalize_catalog(SAMPLE_PAYLOAD)

    def ids(self, models):
        return [model["id"] for model in models]

    def test_search_matches_name_provider_and_family_across_terms(self):
        self.assertEqual(
            self.ids(filter_models(self.models, query="claude")),
            ["anthropic/claude-x"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, query="  GOOGLE   gemini ")),
            ["google/gemini-media"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, query="openai free")),
            ["openai/gpt-free"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, query="provider/model")),
            [],
        )

    def test_filters_by_provider(self):
        self.assertEqual(
            self.ids(filter_models(self.models, provider="google")),
            ["google/gemini-media", "google/lyria-request"],
        )
        self.assertEqual(filter_models(self.models, provider="unknown"), [])

    def test_capability_filter_requires_all_requested_capabilities(self):
        self.assertEqual(
            self.ids(filter_models(self.models, capabilities=["tools", "reasoning"])),
            ["anthropic/claude-x"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, capabilities="vision,file")),
            ["anthropic/claude-x"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, capabilities=["web_search"])),
            ["google/gemini-media"],
        )

    def test_capability_filter_validates_names(self):
        with self.assertRaises(ValueError):
            filter_models(self.models, capabilities=["teleport"])
        with self.assertRaises(ValueError):
            filter_models(self.models, capabilities=42)

    def test_filters_by_price_and_free_models(self):
        self.assertEqual(
            self.ids(filter_models(self.models, max_input_price=1.0)),
            ["openai/gpt-free", "google/gemini-media", "google/lyria-request"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, max_output_price=2.0)),
            ["openai/gpt-free", "google/gemini-media", "google/lyria-request"],
        )
        self.assertEqual(
            self.ids(filter_models(self.models, free_only=True)),
            ["openai/gpt-free"],
        )
        with self.assertRaises(ValueError):
            filter_models(self.models, max_input_price=-5)
        with self.assertRaises(ValueError):
            filter_models(self.models, max_output_price="abc")

    def test_sort_by_name_and_provider(self):
        self.assertEqual(
            self.ids(sort_models(self.models, sort="name", order="asc"))[:2],
            ["anthropic/claude-x", "google/gemini-media"],
        )
        self.assertEqual(
            self.ids(sort_models(self.models, sort="name", order="desc"))[0],
            "openai/gpt-free",
        )
        self.assertEqual(
            self.ids(sort_models(self.models, sort="provider", order="asc"))[0],
            "anthropic/claude-x",
        )

    def test_sort_by_price_keeps_missing_prices_last(self):
        ascending = self.ids(sort_models(self.models, sort="input_price", order="asc"))
        self.assertEqual(ascending[0], "google/lyria-request")
        self.assertEqual(ascending[1], "openai/gpt-free")
        self.assertEqual(ascending[2], "google/gemini-media")
        self.assertEqual(ascending[3], "anthropic/claude-x")
        self.assertEqual(ascending[-1], "meta-llama/llama-weird")

        descending = self.ids(sort_models(self.models, sort="output_price", order="desc"))
        self.assertEqual(descending[0], "anthropic/claude-x")
        self.assertEqual(descending[1], "google/gemini-media")
        self.assertEqual(descending[-1], "meta-llama/llama-weird")

    def test_sort_by_context_length_defaults_to_largest_first(self):
        self.assertEqual(
            self.ids(sort_models(self.models, sort="context_length")),
            [
                "google/lyria-request",
                "google/gemini-media",
                "anthropic/claude-x",
                "openai/gpt-free",
                "meta-llama/llama-weird",
            ],
        )
        self.assertEqual(
            self.ids(sort_models(self.models, sort="context_length", order="asc"))[-1],
            "meta-llama/llama-weird",
        )

    def test_invalid_sort_or_order_raises_value_error(self):
        with self.assertRaises(ValueError):
            sort_models(self.models, sort="random")
        with self.assertRaises(ValueError):
            sort_models(self.models, sort="name", order="sideways")


class ModelCatalogCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.cache_file = Path(self.temp_dir.name) / "models_cache.json"
        self.models = normalize_catalog(SAMPLE_PAYLOAD)

    def test_fetches_once_then_uses_cache_until_ttl_expires(self):
        now = [1000.0]
        calls = []

        def fetch():
            calls.append(1)
            return self.models

        catalog = ModelCatalog(
            self.cache_file,
            ttl_seconds=100,
            fetch_models=fetch,
            clock=lambda: now[0],
        )
        first = catalog.get()
        self.assertTrue(first["ok"])
        self.assertEqual(first["source"], "openrouter")
        self.assertFalse(first["stale"])
        self.assertEqual(first["count"], 5)
        self.assertTrue(first["fetched_at"])

        now[0] += 50
        second = catalog.get()
        self.assertEqual(second["source"], "cache")
        self.assertFalse(second["stale"])
        self.assertEqual(len(calls), 1)

        now[0] += 60
        third = catalog.get()
        self.assertEqual(third["source"], "openrouter")
        self.assertEqual(len(calls), 2)

    def test_refresh_forces_a_new_download(self):
        now = [1000.0]
        calls = []

        def fetch():
            calls.append(1)
            return self.models

        catalog = ModelCatalog(
            self.cache_file,
            ttl_seconds=1000,
            fetch_models=fetch,
            clock=lambda: now[0],
        )
        catalog.get()
        refreshed = catalog.get(refresh=True)
        self.assertEqual(refreshed["source"], "openrouter")
        self.assertEqual(len(calls), 2)

    def test_disk_cache_survives_a_new_instance_and_works_offline(self):
        now = [1000.0]
        writer = ModelCatalog(
            self.cache_file,
            ttl_seconds=100,
            fetch_models=lambda: self.models,
            clock=lambda: now[0],
        )
        self.assertEqual(writer.get()["source"], "openrouter")
        self.assertTrue(self.cache_file.is_file())

        def failing_fetch():
            raise ModelCatalogError("rete assente")

        fresh_reader = ModelCatalog(
            self.cache_file,
            ttl_seconds=100,
            fetch_models=failing_fetch,
            clock=lambda: now[0],
        )
        cached = fresh_reader.get()
        self.assertTrue(cached["ok"])
        self.assertEqual(cached["source"], "cache")
        self.assertEqual(cached["count"], 5)
        self.assertIsNone(cached["error"])

        now[0] += 500
        stale_reader = ModelCatalog(
            self.cache_file,
            ttl_seconds=100,
            fetch_models=failing_fetch,
            clock=lambda: now[0],
        )
        stale = stale_reader.get()
        self.assertTrue(stale["ok"])
        self.assertTrue(stale["stale"])
        self.assertEqual(stale["source"], "stale-cache")
        self.assertEqual(stale["count"], 5)
        self.assertIn("rete assente", stale["error"])

    def test_failed_fetch_without_cache_reports_error(self):
        def failing_fetch():
            raise ModelCatalogError("rete assente")

        catalog = ModelCatalog(
            self.cache_file,
            fetch_models=failing_fetch,
            clock=lambda: 1000.0,
        )
        result = catalog.get()
        self.assertFalse(result["ok"])
        self.assertEqual(result["models"], [])
        self.assertEqual(result["source"], "none")
        self.assertIn("rete assente", result["error"])

    def test_failed_refresh_keeps_existing_models_and_reports_error(self):
        state = {"fail": False}

        def fetch():
            if state["fail"]:
                raise ModelCatalogError("timeout")
            return self.models

        catalog = ModelCatalog(
            self.cache_file,
            ttl_seconds=100,
            fetch_models=fetch,
            clock=lambda: 1000.0,
        )
        catalog.get()
        state["fail"] = True
        refreshed = catalog.get(refresh=True)
        self.assertTrue(refreshed["ok"])
        self.assertTrue(refreshed["stale"])
        self.assertEqual(refreshed["count"], 5)
        self.assertIn("timeout", refreshed["error"])

    def test_corrupt_disk_cache_is_ignored(self):
        self.cache_file.write_text("not json", encoding="utf-8")
        catalog = ModelCatalog(
            self.cache_file,
            fetch_models=lambda: self.models,
            clock=lambda: 1000.0,
        )
        result = catalog.get()
        self.assertEqual(result["source"], "openrouter")
        self.assertTrue(result["ok"])


class FetchCatalogTests(unittest.TestCase):
    class FakeResponse:
        def __init__(self, body):
            self.body = body

        def read(self, *_args):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

    def test_fetch_uses_configured_base_url_and_normalizes_response(self):
        body = json.dumps({"data": SAMPLE_PAYLOAD["data"]}).encode("utf-8")
        with patch("openrouter_models.urllib.request.urlopen", return_value=self.FakeResponse(body)) as urlopen:
            models = fetch_openrouter_catalog(base_url="https://example.test/api/v1/", timeout=5)
        self.assertEqual(len(models), 5)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://example.test/api/v1/models")
        self.assertEqual(urlopen.call_args.kwargs["timeout"], 5)

    def test_fetch_wraps_http_and_network_errors(self):
        http_error = urllib.error.HTTPError("https://example.test/models", 503, "down", {}, None)
        with patch("openrouter_models.urllib.request.urlopen", side_effect=http_error):
            with self.assertRaises(ModelCatalogError) as raised:
                fetch_openrouter_catalog(base_url="https://example.test")
        self.assertIn("503", str(raised.exception))

        with patch("openrouter_models.urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            with self.assertRaises(ModelCatalogError) as raised:
                fetch_openrouter_catalog(base_url="https://example.test")
        self.assertIn("offline", str(raised.exception))

    def test_fetch_rejects_invalid_json_and_empty_catalog(self):
        with patch("openrouter_models.urllib.request.urlopen", return_value=self.FakeResponse(b"not json")):
            with self.assertRaises(ModelCatalogError):
                fetch_openrouter_catalog(base_url="https://example.test")
        with patch("openrouter_models.urllib.request.urlopen", return_value=self.FakeResponse(b'{"data": []}')):
            with self.assertRaises(ModelCatalogError):
                fetch_openrouter_catalog(base_url="https://example.test")


if __name__ == "__main__":
    unittest.main()

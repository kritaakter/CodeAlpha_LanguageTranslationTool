"""
Tests for the Flask web layer (routes, validation, JSON error responses).

Run from the project folder with:
    python -m unittest discover -s tests -v

The translation step is replaced by a mock, so these tests run offline.
Provider logic (Google / MyMemory / fallback) is tested in test_translator.py.
"""

import os
import sys
import unittest
from unittest.mock import patch

# Make `import app` work no matter where the tests are started from.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as app_module  # noqa: E402
import translator  # noqa: E402
from translator import TranslationResult  # noqa: E402

MAX_CHARS = app_module.MAX_CHARS


def fake_result(text="ok", provider="MyMemory", source="en"):
    return TranslationResult(text=text, provider=provider, source=source)


class TranslatorApiTests(unittest.TestCase):
    """Tests for the Flask routes using Flask's built-in test client."""

    def setUp(self):
        translator.reset_state()
        app_module.app.config["TESTING"] = True
        self.client = app_module.app.test_client()

    def post(self, payload):
        return self.client.post("/api/translate", json=payload)

    # ---- pages and language list -----------------------------------------
    def test_home_page_loads(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Language Translator", response.data)

    def test_languages_endpoint_contains_required_languages(self):
        data = self.client.get("/api/languages").get_json()
        codes = {item["code"] for item in data["languages"]}
        for code in ("en", "bn", "hi", "ar", "fr", "es", "de", "ja", "zh-CN"):
            self.assertIn(code, codes)
        self.assertEqual(data["max_chars"], MAX_CHARS)
        self.assertGreater(len(data["languages"]), 50)

    # ---- validation -------------------------------------------------------
    def test_empty_text_is_rejected(self):
        response = self.post({"text": "", "source": "auto", "target": "bn"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "empty_text")

    def test_whitespace_only_text_is_rejected(self):
        response = self.post({"text": "   \n\t ", "source": "auto", "target": "bn"})
        self.assertEqual(response.status_code, 400)

    def test_text_over_limit_is_rejected(self):
        response = self.post({"text": "a" * (MAX_CHARS + 1), "source": "auto", "target": "bn"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "text_too_long")

    def test_text_at_limit_is_accepted(self):
        with patch.object(app_module, "translate_text", return_value=fake_result()):
            response = self.post({"text": "a" * MAX_CHARS, "source": "auto", "target": "bn"})
        self.assertEqual(response.status_code, 200)

    def test_invalid_target_language_is_rejected(self):
        response = self.post({"text": "Hello", "source": "auto", "target": "xx"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "invalid_target")

    def test_auto_is_not_a_valid_target(self):
        response = self.post({"text": "Hello", "source": "en", "target": "auto"})
        self.assertEqual(response.status_code, 400)

    def test_invalid_source_language_is_rejected(self):
        response = self.post({"text": "Hello", "source": "zz", "target": "fr"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "invalid_source")

    def test_same_source_and_target_is_rejected(self):
        response = self.post({"text": "Hello", "source": "en", "target": "en"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.get_json()["code"], "same_language")

    def test_non_json_body_is_rejected(self):
        response = self.client.post("/api/translate", data="not json", content_type="text/plain")
        self.assertEqual(response.status_code, 400)

    def test_non_string_text_is_rejected(self):
        response = self.post({"text": 12345, "source": "auto", "target": "fr"})
        self.assertEqual(response.status_code, 400)

    # ---- successful translation (mocked) ---------------------------------
    def test_successful_translation_returns_text_and_provider(self):
        with patch.object(app_module, "translate_text",
                          return_value=fake_result("Bonjour", "Google Translate")) as mocked:
            response = self.post({"text": "Hello", "source": "en", "target": "fr"})
        self.assertEqual(response.status_code, 200)
        body = response.get_json()
        self.assertEqual(body["translation"], "Bonjour")
        self.assertEqual(body["provider"], "Google Translate")
        self.assertEqual(body["target"], "fr")
        mocked.assert_called_once_with("Hello", "en", "fr")

    def test_bengali_to_english_and_back_are_routed_correctly(self):
        with patch.object(app_module, "translate_text", return_value=fake_result("Hello")) as mocked:
            self.post({"text": "হ্যালো", "source": "bn", "target": "en"})
        mocked.assert_called_once_with("হ্যালো", "bn", "en")

    def test_auto_detect_source_is_allowed(self):
        with patch.object(app_module, "translate_text", return_value=fake_result("Hola")):
            response = self.post({"text": "Hello", "source": "auto", "target": "es"})
        self.assertEqual(response.status_code, 200)

    def test_unicode_text_round_trips(self):
        with patch.object(app_module, "translate_text", return_value=fake_result("こんにちは")):
            response = self.post({"text": "Hello", "source": "en", "target": "ja"})
        self.assertEqual(response.get_json()["translation"], "こんにちは")

    # ---- errors raised by the translation layer ---------------------------
    def assert_error(self, error, status, code):
        with patch.object(app_module, "translate_text", side_effect=error):
            response = self.post({"text": "Hello", "source": "en", "target": "fr"})
        self.assertEqual(response.status_code, status)
        body = response.get_json()
        self.assertEqual(body["code"], code)
        self.assertTrue(body["error"])          # friendly message is present
        return body

    def test_rate_limit_returns_429_with_message(self):
        body = self.assert_error(translator.RateLimitedError("Please wait about 5 minutes."), 429, "rate_limited")
        self.assertIn("5 minutes", body["error"])

    def test_network_error_returns_503(self):
        self.assert_error(translator.NetworkError("offline"), 503, "network_error")

    def test_service_error_returns_502(self):
        self.assert_error(translator.ServiceError("down"), 502, "service_error")

    def test_translation_not_found_returns_422(self):
        self.assert_error(translator.NoTranslationError("none"), 422, "no_translation")

    def test_unsupported_language_returns_400(self):
        self.assert_error(translator.UnsupportedLanguageError("nope"), 400, "unsupported_language")

    def test_unexpected_error_returns_500(self):
        self.assert_error(RuntimeError("boom"), 500, "server_error")

    def test_empty_service_result_returns_502(self):
        with patch.object(app_module, "translate_text", return_value=fake_result("")):
            response = self.post({"text": "Hello", "source": "en", "target": "fr"})
        self.assertEqual(response.status_code, 502)

    def test_unknown_api_route_returns_json_404(self):
        response = self.client.get("/api/does-not-exist")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.get_json()["code"], "not_found")


if __name__ == "__main__":
    unittest.main()

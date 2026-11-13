"""
Tests for translator.py: text splitting, language support, the MyMemory
client, the Google wrapper and the fallback chain.

Run from the project folder with:
    python -m unittest discover -s tests -v

All tests run OFFLINE: network calls are replaced by mocks, or by a tiny local
HTTP server that imitates MyMemory. Two live tests at the bottom talk to the
real services; they are skipped unless you set  RUN_LIVE_TESTS=1.
"""

import json
import os
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

import requests
from deep_translator.exceptions import TooManyRequests, TranslationNotFound

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import translator as tr  # noqa: E402


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def mm_response(text="ok", status=200, http_status=200, **extra):
    """A fake `requests` response shaped like MyMemory's JSON."""
    response = MagicMock()
    response.status_code = http_status
    body = {"responseData": {"translatedText": text}, "responseStatus": status}
    body.update(extra)
    response.json.return_value = body
    return response


class BaseTest(unittest.TestCase):
    """Resets cooldowns/caches and provider settings before every test."""

    def setUp(self):
        tr.reset_state()
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        for name in ("TRANSLATION_PROVIDERS", "MYMEMORY_EMAIL", "MYMEMORY_URL"):
            os.environ.pop(name, None)


# --------------------------------------------------------------------------
# Splitting long text
# --------------------------------------------------------------------------

class SplitIntoChunksTests(unittest.TestCase):
    def check(self, text, limit=450):
        chunks = tr.split_into_chunks(text, limit)
        self.assertEqual("".join(chunks), text, "joining the chunks must give back the original text")
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), limit)
        return chunks

    def test_short_text_is_one_chunk(self):
        self.assertEqual(self.check("Hello world."), ["Hello world."])

    def test_long_english_text_is_split_under_byte_limit(self):
        chunks = self.check("This is a sentence. " * 200)
        self.assertGreater(len(chunks), 1)

    def test_long_bengali_text_respects_byte_limit_not_character_limit(self):
        # 300 Bengali characters = ~900 bytes, so it must be split even though 300 < 500 chars.
        text = "আমি বাংলায় কথা বলি। " * 40
        chunks = self.check(text)
        self.assertGreater(len(chunks), 1)

    def test_newlines_are_preserved(self):
        text = "Line one.\n\nLine two.\nLine three."
        self.check(text, limit=12)
        self.assertIn("\n\n", "".join(tr.split_into_chunks(text, 12)))

    def test_text_without_spaces_is_hard_split(self):
        self.check("あ" * 500)                      # CJK without punctuation
        self.check("x" * 2000)                      # one giant "word"

    def test_chunks_prefer_sentence_boundaries(self):
        chunks = tr.split_into_chunks("First one. Second one. Third one.", 25)
        self.assertEqual(chunks[0], "First one. Second one. ")

    def test_decimal_numbers_are_not_split(self):
        self.assertEqual(tr.split_into_chunks("Pi is 3.14159 roughly."), ["Pi is 3.14159 roughly."])


# --------------------------------------------------------------------------
# Language support (Bengali and English are the key requirement)
# --------------------------------------------------------------------------

class LanguageSupportTests(unittest.TestCase):
    def test_mymemory_knows_bengali_and_english(self):
        self.assertEqual(tr.mymemory_codes("bn")[0], "bn-IN")
        self.assertEqual(tr.mymemory_codes("en")[0], "en-GB")
        self.assertIn("bn", tr.mymemory_codes("bn"))        # bare ISO code is the retry option

    def test_both_providers_support_bn_en_in_both_directions(self):
        for provider in (tr.GoogleProvider(), tr.MyMemoryProvider()):
            self.assertTrue(provider.supports("bn", "en"), provider.label)
            self.assertTrue(provider.supports("en", "bn"), provider.label)
            self.assertTrue(provider.supports(tr.AUTO, "bn"), provider.label)

    def test_all_languages_named_in_the_brief_work_with_mymemory(self):
        for code in ("en", "bn", "hi", "ar", "fr", "es", "de", "ja", "zh-CN"):
            self.assertTrue(tr.mymemory_codes(code), code)

    def test_chinese_simplified_keeps_its_exact_code(self):
        self.assertEqual(tr.mymemory_codes("zh-CN"), ["zh-CN"])

    def test_google_legacy_hebrew_code_is_mapped(self):
        self.assertTrue(tr.mymemory_codes("iw"))

    def test_unknown_language_is_unsupported(self):
        self.assertEqual(tr.mymemory_codes("xx"), [])
        self.assertFalse(tr.MyMemoryProvider().supports("en", "xx"))

    def test_script_based_source_guess(self):
        self.assertEqual(tr.guess_source_language("আমি ভালো আছি"), "bn")
        self.assertEqual(tr.guess_source_language("Hello, how are you?"), "en")
        self.assertEqual(tr.guess_source_language("नमस्ते दुनिया"), "hi")
        self.assertEqual(tr.guess_source_language("مرحبا بالعالم"), "ar")
        self.assertEqual(tr.guess_source_language("こんにちは世界"), "ja")      # kana wins over Han
        self.assertEqual(tr.guess_source_language("你好，世界"), "zh-CN")


# --------------------------------------------------------------------------
# MyMemory provider (HTTP mocked)
# --------------------------------------------------------------------------

class MyMemoryProviderTests(BaseTest):
    def setUp(self):
        super().setUp()
        self.provider = tr.MyMemoryProvider()

    def test_english_to_bengali_sends_correct_request(self):
        with patch("translator.requests.get", return_value=mm_response("হ্যালো")) as get:
            text, source = self.provider.translate("Hello", "en", "bn")
        self.assertEqual((text, source), ("হ্যালো", "en"))
        params = get.call_args.kwargs["params"]
        self.assertEqual(params["q"], "Hello")
        self.assertEqual(params["langpair"], "en-GB|bn-IN")
        self.assertIn("timeout", get.call_args.kwargs)          # never wait forever

    def test_bengali_to_english(self):
        with patch("translator.requests.get", return_value=mm_response("Hello")) as get:
            text, _ = self.provider.translate("হ্যালো", "bn", "en")
        self.assertEqual(text, "Hello")
        self.assertEqual(get.call_args.kwargs["params"]["langpair"], "bn-IN|en-GB")

    def test_auto_detect_uses_script_guess(self):
        with patch("translator.requests.get", return_value=mm_response("Hello")) as get:
            _, source = self.provider.translate("হ্যালো", tr.AUTO, "en")
        self.assertEqual(source, "bn")
        self.assertTrue(get.call_args.kwargs["params"]["langpair"].startswith("bn-IN|"))

    def test_auto_detect_same_language_returns_text_without_a_request(self):
        with patch("translator.requests.get") as get:
            text, _ = self.provider.translate("Hello", tr.AUTO, "en")
        self.assertEqual(text, "Hello")
        get.assert_not_called()

    def test_email_parameter_is_sent_when_configured(self):
        os.environ["MYMEMORY_EMAIL"] = "student@example.com"
        with patch("translator.requests.get", return_value=mm_response()) as get:
            self.provider.translate("Hello", "en", "bn")
        self.assertEqual(get.call_args.kwargs["params"]["de"], "student@example.com")

    def test_no_email_parameter_by_default(self):
        with patch("translator.requests.get", return_value=mm_response()) as get:
            self.provider.translate("Hello", "en", "bn")
        self.assertNotIn("de", get.call_args.kwargs["params"])

    def test_html_entities_in_the_answer_are_decoded(self):
        with patch("translator.requests.get", return_value=mm_response("It&#39;s fine")):
            text, _ = self.provider.translate("এটা ঠিক আছে", "bn", "en")
        self.assertEqual(text, "It's fine")

    def test_long_text_is_sent_in_several_requests_and_reassembled_in_order(self):
        text = "".join(f"Sentence number {i}. " for i in range(120))
        sent = []

        def fake_get(url, params, timeout):
            sent.append(params["q"])
            self.assertLessEqual(len(params["q"].encode("utf-8")), 450)
            return mm_response("T:" + params["q"])

        with patch("translator.requests.get", side_effect=fake_get):
            result, _ = self.provider.translate(text, "en", "bn")
        self.assertGreater(len(sent), 3)
        # Requests run in parallel (so `sent` is in arrival order), but the result
        # must follow the order of the original text:
        expected = [chunk.strip() for chunk in tr.split_into_chunks(text)]
        self.assertCountEqual(sent, expected)
        positions = [result.index("T:" + chunk) for chunk in expected]
        self.assertEqual(positions, sorted(positions))

    def test_paragraph_breaks_survive_translation(self):
        with patch("translator.requests.get", side_effect=lambda url, params, timeout: mm_response(params["q"].upper())):
            result, _ = self.provider.translate("First line.\n\nSecond line.", "en", "bn")
        self.assertEqual(result, "FIRST LINE.\n\nSECOND LINE.")

    # ---- error handling ---------------------------------------------------
    def test_quota_warning_inside_http_200_is_a_rate_limit_not_a_translation(self):
        warning = "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY."
        with patch("translator.requests.get", return_value=mm_response(warning, status=200)):
            with self.assertRaises(tr.RateLimitedError):
                self.provider.translate("Hello", "en", "bn")

    def test_quota_finished_flag_is_a_rate_limit(self):
        with patch("translator.requests.get", return_value=mm_response("x", quotaFinished=True)):
            with self.assertRaises(tr.RateLimitedError):
                self.provider.translate("Hello", "en", "bn")

    def test_http_429_is_a_rate_limit(self):
        with patch("translator.requests.get", return_value=mm_response(http_status=429)):
            with self.assertRaises(tr.RateLimitedError):
                self.provider.translate("Hello", "en", "bn")

    def test_http_500_is_a_service_error(self):
        with patch("translator.requests.get", return_value=mm_response(http_status=500)):
            with self.assertRaises(tr.ServiceError):
                self.provider.translate("Hello", "en", "bn")

    def test_connection_error_is_a_network_error(self):
        with patch("translator.requests.get", side_effect=requests.exceptions.ConnectionError()):
            with self.assertRaises(tr.NetworkError):
                self.provider.translate("Hello", "en", "bn")

    def test_timeout_is_a_network_error(self):
        with patch("translator.requests.get", side_effect=requests.exceptions.Timeout()):
            with self.assertRaises(tr.NetworkError):
                self.provider.translate("Hello", "en", "bn")

    def test_invalid_json_is_a_service_error(self):
        bad = MagicMock(status_code=200)
        bad.json.side_effect = ValueError("not json")
        with patch("translator.requests.get", return_value=bad):
            with self.assertRaises(tr.ServiceError):
                self.provider.translate("Hello", "en", "bn")

    def test_empty_translation_is_reported(self):
        with patch("translator.requests.get", return_value=mm_response("")):
            with self.assertRaises(tr.NoTranslationError):
                self.provider.translate("Hello", "en", "bn")

    def test_rejected_language_codes_are_retried_with_bare_iso_codes(self):
        def fake_get(url, params, timeout):
            if "-" in params["langpair"]:               # pretend regional codes are not accepted
                return mm_response("'EN-GB' IS AN INVALID SOURCE LANGUAGE", status=403)
            return mm_response("হ্যালো")

        with patch("translator.requests.get", side_effect=fake_get) as get:
            text, _ = self.provider.translate("Hello", "en", "bn")
            self.assertEqual(text, "হ্যালো")
            self.assertEqual(get.call_args.kwargs["params"]["langpair"], "en|bn")
            calls_after_first = get.call_count
            self.provider.translate("Hi", "en", "bn")           # the working pair is remembered
            self.assertEqual(get.call_count, calls_after_first + 1)

    def test_pair_rejected_with_every_spelling_is_unsupported(self):
        with patch("translator.requests.get", return_value=mm_response("INVALID LANGUAGE", status=403)):
            with self.assertRaises(tr.UnsupportedLanguageError):
                self.provider.translate("Hello", "en", "bn")


# --------------------------------------------------------------------------
# End-to-end against a local fake MyMemory server (real HTTP, real threads)
# --------------------------------------------------------------------------

class _FakeMyMemory(BaseHTTPRequestHandler):
    """Imitates MyMemory: 'translates' by wrapping the text in brackets."""
    seen = []

    def do_GET(self):  # noqa: N802 (name required by http.server)
        query = parse_qs(urlparse(self.path).query)
        text, pair = query["q"][0], query["langpair"][0]
        type(self).seen.append((text, pair))
        body = json.dumps({"responseData": {"translatedText": f"[{pair}] {text}"}, "responseStatus": 200}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class LocalFakeServerTests(BaseTest):
    def setUp(self):
        super().setUp()
        _FakeMyMemory.seen = []
        self.server = HTTPServer(("127.0.0.1", 0), _FakeMyMemory)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        os.environ["MYMEMORY_URL"] = f"http://127.0.0.1:{self.server.server_port}/get"
        os.environ["TRANSLATION_PROVIDERS"] = "mymemory"

    def test_bengali_text_survives_real_http_round_trip(self):
        result = tr.translate("আমি ভালো আছি", "bn", "en")
        self.assertEqual(result.text, "[bn-IN|en-GB] আমি ভালো আছি")
        self.assertEqual(result.provider, "MyMemory")

    def test_5000_character_text_is_chunked_and_returned_in_order(self):
        text = " ".join(f"Word{i}." for i in range(700))[:5000]
        result = tr.translate(text, "en", "bn")
        self.assertGreater(len(_FakeMyMemory.seen), 5)
        for sent, _ in _FakeMyMemory.seen:
            self.assertLessEqual(len(sent.encode("utf-8")), 450)
        expected = [chunk.strip() for chunk in tr.split_into_chunks(text)]
        self.assertCountEqual([sent for sent, _ in _FakeMyMemory.seen], expected)
        indexes = [result.text.index(f"] {chunk}") for chunk in expected]
        self.assertEqual(sorted(indexes), indexes)           # output follows the original text order


# --------------------------------------------------------------------------
# Google provider (deep-translator mocked)
# --------------------------------------------------------------------------

class GoogleProviderTests(BaseTest):
    def run_with(self, **mock_kwargs):
        with patch("translator.GoogleTranslator") as cls:
            cls.return_value.translate.configure_mock(**mock_kwargs)
            return tr.GoogleProvider().translate("Hello", "en", "bn"), cls

    def test_success(self):
        (text, source), cls = self.run_with(return_value="হ্যালো")
        self.assertEqual(text, "হ্যালো")
        cls.assert_called_with(source="en", target="bn")

    def test_429_becomes_rate_limited(self):
        with self.assertRaises(tr.RateLimitedError):
            self.run_with(side_effect=TooManyRequests())

    def test_connection_error_becomes_network_error(self):
        with self.assertRaises(tr.NetworkError):
            self.run_with(side_effect=requests.exceptions.ConnectionError())

    def test_translation_not_found(self):
        with self.assertRaises(tr.NoTranslationError):
            self.run_with(side_effect=TranslationNotFound("Hello"))

    def test_empty_result(self):
        with self.assertRaises(tr.NoTranslationError):
            self.run_with(return_value="")


# --------------------------------------------------------------------------
# Fallback chain
# --------------------------------------------------------------------------

class FallbackChainTests(BaseTest):
    def google(self, **kwargs):
        """Patch deep-translator's GoogleTranslator."""
        patcher = patch("translator.GoogleTranslator")
        cls = patcher.start()
        self.addCleanup(patcher.stop)
        cls.return_value.translate.configure_mock(**kwargs)
        return cls

    def mymemory(self, **kwargs):
        patcher = patch("translator.requests.get", **kwargs)
        mocked = patcher.start()
        self.addCleanup(patcher.stop)
        return mocked

    def test_google_is_used_first_when_it_works(self):
        self.google(return_value="Bonjour")
        mm = self.mymemory(return_value=mm_response("unused"))
        result = tr.translate("Hello", "en", "fr")
        self.assertEqual((result.text, result.provider), ("Bonjour", "Google Translate"))
        mm.assert_not_called()

    def test_google_429_falls_back_to_mymemory(self):
        self.google(side_effect=TooManyRequests())
        self.mymemory(return_value=mm_response("হ্যালো"))
        result = tr.translate("Hello", "en", "bn")
        self.assertEqual((result.text, result.provider), ("হ্যালো", "MyMemory"))

    def test_rate_limited_provider_is_skipped_during_cooldown(self):
        cls = self.google(side_effect=TooManyRequests())
        self.mymemory(return_value=mm_response("হ্যালো"))
        tr.translate("Hello", "en", "bn")
        tr.translate("Thanks", "en", "bn")
        self.assertEqual(cls.return_value.translate.call_count, 1)      # second call never touched Google

    def test_cooldown_ends(self):
        cls = self.google(side_effect=TooManyRequests())
        self.mymemory(return_value=mm_response("ok"))
        tr.translate("Hello", "en", "bn")
        tr._REGISTRY["google"].clear_cooldown()          # simulate the cooldown timer running out
        tr.translate("Hello", "en", "bn")
        self.assertEqual(cls.return_value.translate.call_count, 2)

    def test_google_network_error_falls_back(self):
        self.google(side_effect=requests.exceptions.ConnectionError())
        self.mymemory(return_value=mm_response("হ্যালো"))
        self.assertEqual(tr.translate("Hello", "en", "bn").provider, "MyMemory")

    def test_both_rate_limited_gives_a_helpful_429(self):
        self.google(side_effect=TooManyRequests())
        self.mymemory(return_value=mm_response("MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS"))
        with self.assertRaises(tr.RateLimitedError) as ctx:
            tr.translate("Hello", "en", "bn")
        self.assertIn("Google Translate", ctx.exception.message)
        self.assertIn("MyMemory", ctx.exception.message)
        self.assertIn("wait", ctx.exception.message.lower())

    def test_everything_offline_gives_network_error(self):
        self.google(side_effect=requests.exceptions.ConnectionError())
        self.mymemory(side_effect=requests.exceptions.ConnectionError())
        with self.assertRaises(tr.NetworkError) as ctx:
            tr.translate("Hello", "en", "bn")
        self.assertIn("internet connection", ctx.exception.message)

    def test_unexpected_google_failure_still_falls_back(self):
        self.google(side_effect=RuntimeError("weird"))
        self.mymemory(return_value=mm_response("হ্যালো"))
        self.assertEqual(tr.translate("Hello", "en", "bn").provider, "MyMemory")

    def test_everything_broken_gives_service_error(self):
        self.google(side_effect=RuntimeError("weird"))
        self.mymemory(return_value=mm_response(http_status=500))
        with self.assertRaises(tr.ServiceError) as ctx:
            tr.translate("Hello", "en", "bn")
        self.assertIn("try again later", ctx.exception.message)

    def test_language_missing_from_mymemory_still_reports_google_problem(self):
        self.google(side_effect=TooManyRequests())
        self.mymemory(return_value=mm_response("unused"))
        with self.assertRaises(tr.RateLimitedError) as ctx:
            tr.translate("Hello", "en", "om")               # Oromo: Google has it, MyMemory does not
        self.assertIn("backup", ctx.exception.message)

    def test_provider_order_can_be_changed(self):
        os.environ["TRANSLATION_PROVIDERS"] = "mymemory,google"
        cls = self.google(return_value="Bonjour")
        self.mymemory(return_value=mm_response("Salut"))
        result = tr.translate("Hello", "en", "fr")
        self.assertEqual(result.provider, "MyMemory")
        cls.return_value.translate.assert_not_called()

    def test_unknown_provider_names_are_ignored(self):
        os.environ["TRANSLATION_PROVIDERS"] = "nonsense,mymemory"
        self.assertEqual([p.name for p in tr.configured_providers()], ["mymemory"])

    def test_all_unknown_names_fall_back_to_defaults(self):
        os.environ["TRANSLATION_PROVIDERS"] = "nonsense"
        self.assertEqual([p.name for p in tr.configured_providers()], ["google", "mymemory"])


# --------------------------------------------------------------------------
# Live tests - real services, real internet (skipped by default)
# --------------------------------------------------------------------------

@unittest.skipUnless(os.environ.get("RUN_LIVE_TESTS") == "1",
                     "Set RUN_LIVE_TESTS=1 to run tests that use the real translation services")
class LiveTranslationTests(BaseTest):
    """These call the real services. A rate limit is reported as 'skipped', not as a failure."""

    def run_live(self, provider, text, source, target):
        try:
            return provider.translate(text, source, target)[0]
        except tr.RateLimitedError as exc:
            self.skipTest(f"{provider.label} is rate-limited right now: {exc.message}")

    @staticmethod
    def has_bengali(text):
        return any("ঀ" <= ch <= "৿" for ch in text)

    def test_mymemory_english_to_bengali(self):
        self.assertTrue(self.has_bengali(self.run_live(tr.MyMemoryProvider(), "Thank you very much", "en", "bn")))

    def test_mymemory_bengali_to_english(self):
        result = self.run_live(tr.MyMemoryProvider(), "আপনাকে অনেক ধন্যবাদ", "bn", "en")
        self.assertTrue(result.isascii() and "thank" in result.lower(), result)

    def test_google_english_to_bengali(self):
        self.assertTrue(self.has_bengali(self.run_live(tr.GoogleProvider(), "Thank you very much", "en", "bn")))

    def test_full_chain_bengali_to_english(self):
        result = tr.translate("আপনি কেমন আছেন?", "bn", "en")
        self.assertTrue(result.text.isascii(), result.text)


if __name__ == "__main__":
    unittest.main()

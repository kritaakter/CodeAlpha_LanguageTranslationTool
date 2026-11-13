"""
translator.py - translation providers with automatic fallback
=============================================================

The web app (app.py) calls ``translate()`` from this module. It tries a list
of free translation providers, in order, and returns the first success:

1. ``google``    - Google Translate through the ``deep-translator`` library.
                   Best quality, but it is an unofficial endpoint and it
                   rate-limits (HTTP 429) quickly.
2. ``mymemory``  - the free MyMemory API (https://mymemory.translated.net).
                   No API key needed. Limits (from MyMemory's own docs):
                     * 500 bytes of text per request  -> we split long text
                     * 5,000 characters/day anonymously, or 50,000/day when
                       an e-mail address is sent in the ``de`` parameter
                       -> set the MYMEMORY_EMAIL environment variable.

When a provider answers "rate limited" it is put on a *cooldown*, so the next
requests skip it instead of hammering a service that already said no.

Environment variables (all optional)
------------------------------------
TRANSLATION_PROVIDERS  Order of providers, e.g. "google,mymemory" (default)
                       or "mymemory,google" or just "mymemory".
MYMEMORY_EMAIL         Your e-mail address; raises the MyMemory daily quota.
MYMEMORY_URL           Override the MyMemory endpoint (used by the tests).
"""

import html
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from functools import lru_cache

import requests
from deep_translator import GoogleTranslator
from deep_translator.constants import MY_MEMORY_LANGUAGES_TO_CODES
from deep_translator.exceptions import (
    BaseError,
    InvalidSourceOrTargetLanguage,
    LanguageNotSupportedException,
    NotValidLength,
    NotValidPayload,
    RequestError,
    ServerException,
    TooManyRequests,
    TranslationNotFound,
)

logger = logging.getLogger("translator")

AUTO = "auto"                       # "detect the source language"
DEFAULT_PROVIDERS = "google,mymemory"

# MyMemory limits the ``q`` parameter to 500 *bytes* (not characters). Bengali,
# Hindi, Arabic, Japanese... use 2-3 bytes per character, so we stay well below.
MYMEMORY_MAX_CHUNK_BYTES = 450
MYMEMORY_DEFAULT_URL = "https://api.mymemory.translated.net/get"
MYMEMORY_TIMEOUT = (5, 15)          # (connect, read) seconds per HTTP request
MYMEMORY_TOTAL_TIMEOUT = 60         # whole translation, all chunks, seconds
MYMEMORY_WORKERS = 3                # parallel chunk requests (kept low on purpose)
GOOGLE_TIMEOUT = 20                 # deep-translator has no timeout of its own


# --------------------------------------------------------------------------
# Errors - each one knows its HTTP status and machine-readable code, so the
# Flask layer can turn it into a JSON response without any extra logic.
# --------------------------------------------------------------------------

class TranslationError(Exception):
    """Base class for every error this module raises on purpose."""
    status = 500
    code = "server_error"

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class InvalidTextError(TranslationError):
    status, code = 400, "invalid_text"


class UnsupportedLanguageError(TranslationError):
    status, code = 400, "unsupported_language"


class RateLimitedError(TranslationError):
    status, code = 429, "rate_limited"


class NoTranslationError(TranslationError):
    status, code = 422, "no_translation"


class ServiceError(TranslationError):
    status, code = 502, "service_error"


class NetworkError(TranslationError):
    status, code = 503, "network_error"


class _InvalidLanguagePair(Exception):
    """Internal: MyMemory rejected the language codes we sent (try alternatives)."""


@dataclass
class TranslationResult:
    """What ``translate()`` returns."""
    text: str          # the translated text
    provider: str      # human-readable provider name, e.g. "MyMemory"
    source: str        # source language actually used ("auto" if the provider detected it)


# --------------------------------------------------------------------------
# Text helpers (pure functions - easy to unit-test)
# --------------------------------------------------------------------------

# A "piece" ends after sentence punctuation followed by whitespace, after CJK
# sentence punctuation, or after a newline. Trailing whitespace stays attached
# to the piece so the original layout can be rebuilt exactly.
_PIECE_END = re.compile(r"(?:[.!?।॥؟۔…]+[\"'”’)\]]*(?=\s)|[。！？]+|\n)\s*")


def _byte_len(text):
    return len(text.encode("utf-8"))


def _hard_split(text, max_bytes):
    """Last resort: cut a long run with no spaces (URL, CJK) into small parts."""
    parts, current, size = [], "", 0
    for ch in text:
        ch_size = _byte_len(ch)
        if size + ch_size > max_bytes and current:
            parts.append(current)
            current, size = "", 0
        current += ch
        size += ch_size
    if current:
        parts.append(current)
    return parts


def split_into_chunks(text, max_bytes=MYMEMORY_MAX_CHUNK_BYTES):
    """
    Split ``text`` into chunks of at most ``max_bytes`` UTF-8 bytes.

    Chunks break at sentence ends / newlines when possible, then at spaces,
    and only as a last resort in the middle of a word. Whitespace is kept, so
    ``"".join(chunks) == text`` always holds.
    """
    pieces, start = [], 0
    for match in _PIECE_END.finditer(text):
        pieces.append(text[start:match.end()])
        start = match.end()
    if start < len(text):
        pieces.append(text[start:])

    # Break any piece that is still too big into word-sized parts.
    small = []
    for piece in pieces:
        if _byte_len(piece) <= max_bytes:
            small.append(piece)
            continue
        for word in re.findall(r"\S+\s*|\s+", piece):
            small.extend([word] if _byte_len(word) <= max_bytes else _hard_split(word, max_bytes))

    # Greedily pack the small parts into chunks.
    chunks, current, size = [], "", 0
    for part in small:
        part_size = _byte_len(part)
        if current and size + part_size > max_bytes:
            chunks.append(current)
            current, size = "", 0
        current += part
        size += part_size
    if current:
        chunks.append(current)
    return chunks


# Unicode blocks used to guess the source language from the script alone.
_SCRIPTS = [
    ("bn", [(0x0980, 0x09FF)]),                     # Bengali
    ("hi", [(0x0900, 0x097F)]),                     # Devanagari (Hindi)
    ("ar", [(0x0600, 0x06FF), (0x0750, 0x077F)]),   # Arabic
    ("iw", [(0x0590, 0x05FF)]),                     # Hebrew
    ("ru", [(0x0400, 0x04FF)]),                     # Cyrillic
    ("el", [(0x0370, 0x03FF)]),                     # Greek
    ("th", [(0x0E00, 0x0E7F)]),                     # Thai
    ("ko", [(0xAC00, 0xD7AF), (0x1100, 0x11FF)]),   # Hangul
    ("zh-CN", [(0x4E00, 0x9FFF)]),                  # Han characters
]
_KANA = [(0x3040, 0x30FF)]                          # Hiragana + Katakana


def guess_source_language(text):
    """
    Rough source-language guess from the writing system.

    Used only when MyMemory has to handle "Detect language", because MyMemory
    needs an explicit source language. Reliable for distinct scripts (Bengali,
    Hindi, Arabic, Japanese ...); any Latin-script text is assumed to be
    English, so pick the source language yourself for French, German, etc.
    """
    def count(ranges):
        return sum(1 for ch in text if any(lo <= ord(ch) <= hi for lo, hi in ranges))

    if count(_KANA):                                # kana means Japanese, even with Han characters
        return "ja"
    best_code, best_count = "en", 0
    for code, ranges in _SCRIPTS:
        found = count(ranges)
        if found > best_count:
            best_code, best_count = code, found
    return best_code


# --------------------------------------------------------------------------
# MyMemory language codes
# --------------------------------------------------------------------------

# Codes that differ between Google's list (used by our dropdowns) and ISO.
_CODE_ALIASES = {"iw": "he", "jw": "jv"}


def _build_mymemory_index():
    index = {}
    for full in MY_MEMORY_LANGUAGES_TO_CODES.values():
        index.setdefault(full.lower(), []).append(full)            # "bn-in"
        index.setdefault(full.split("-")[0].lower(), []).append(full)  # "bn"
    return index


_MYMEMORY_INDEX = _build_mymemory_index()


def mymemory_codes(code):
    """
    Codes to try for ``code`` with MyMemory, best first; ``[]`` if unsupported.

    ``bn`` -> ``["bn-IN", "bn"]``: the regional form comes from deep-translator's
    language table, the bare ISO form is what MyMemory's documentation shows.
    If the first is rejected, the second is tried automatically.
    """
    code = _CODE_ALIASES.get(code, code)
    found = _MYMEMORY_INDEX.get(code.lower(), [])
    if not found:
        return []
    return found[:1] if found[0].lower() == code.lower() else [found[0], code]


# --------------------------------------------------------------------------
# Providers
# --------------------------------------------------------------------------

@lru_cache(maxsize=1)
def supported_languages():
    """``{"english": "en", "bengali": "bn", ...}`` - the list shown in the UI."""
    return GoogleTranslator(source=AUTO, target="en").get_supported_languages(as_dict=True)


class Provider:
    """Base class: a name, a cooldown timer and the translate() contract."""
    name = "base"
    label = "Base"
    cooldown_seconds = 300      # how long to skip this provider after "rate limited"

    def __init__(self):
        self._lock = threading.Lock()
        self._cooldown_until = 0.0

    def cooldown_remaining(self):
        with self._lock:
            return max(0.0, self._cooldown_until - time.monotonic())

    def start_cooldown(self, seconds=None):
        with self._lock:
            self._cooldown_until = time.monotonic() + (seconds or self.cooldown_seconds)

    def clear_cooldown(self):
        with self._lock:
            self._cooldown_until = 0.0

    def supports(self, source, target):
        raise NotImplementedError

    def translate(self, text, source, target):
        """Return ``(translated_text, source_used)`` or raise a TranslationError."""
        raise NotImplementedError


class GoogleProvider(Provider):
    """Google Translate via deep-translator."""
    name = "google"
    label = "Google Translate"
    cooldown_seconds = 300

    _pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="google")

    def supports(self, source, target):
        codes = set(supported_languages().values())
        return (source == AUTO or source in codes) and target in codes

    def translate(self, text, source, target):
        # deep-translator sends its HTTP request without a timeout, so it runs
        # in a worker thread and we stop waiting after GOOGLE_TIMEOUT seconds.
        future = self._pool.submit(lambda: GoogleTranslator(source=source, target=target).translate(text))
        try:
            result = future.result(timeout=GOOGLE_TIMEOUT)
        except FutureTimeout:
            raise NetworkError("Google Translate did not answer in time.")
        except TooManyRequests:
            raise RateLimitedError("Google Translate returned HTTP 429 (too many requests).")
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            raise NetworkError(f"Could not connect to Google Translate: {exc}")
        except (NotValidPayload, NotValidLength) as exc:
            raise InvalidTextError(f"The text could not be translated: {exc}")
        except TranslationNotFound:
            raise NoTranslationError("Google Translate found no translation.")
        except (LanguageNotSupportedException, InvalidSourceOrTargetLanguage) as exc:
            raise UnsupportedLanguageError(str(exc))
        except (BaseError, RequestError, ServerException, requests.exceptions.RequestException) as exc:
            raise ServiceError(f"Google Translate error: {exc}")
        except Exception as exc:  # noqa: BLE001 - e.g. a parsing error when Google changes its page
            logger.exception("Unexpected error from Google Translate")
            raise ServiceError(f"Google Translate failed unexpectedly: {exc}")

        if not result:
            raise NoTranslationError("Google Translate returned an empty result.")
        return result, source


class MyMemoryProvider(Provider):
    """
    The free MyMemory API, called directly with ``requests`` (instead of
    deep-translator's wrapper) so we can add timeouts, split text by bytes and
    notice quota warnings, which MyMemory delivers inside a normal HTTP 200.
    """
    name = "mymemory"
    label = "MyMemory"
    cooldown_seconds = 600

    def __init__(self):
        super().__init__()
        self._pair_cache = {}   # (source, target) -> code pair that MyMemory accepted

    def reset(self):
        self.clear_cooldown()
        self._pair_cache.clear()

    # ---- support -------------------------------------------------------
    def supports(self, source, target):
        return bool(mymemory_codes(target)) and (source == AUTO or bool(mymemory_codes(source)))

    # ---- main entry ----------------------------------------------------
    def translate(self, text, source, target):
        if source == AUTO:
            source = guess_source_language(text)
            if source == target:            # e.g. English text, target English
                return text, source

        source_codes, target_codes = mymemory_codes(source), mymemory_codes(target)
        if not source_codes or not target_codes:
            raise UnsupportedLanguageError("MyMemory does not support this language pair.")

        chunks = split_into_chunks(text)
        todo = [i for i, chunk in enumerate(chunks) if chunk.strip()]
        if not todo:
            raise InvalidTextError("There is no text to translate.")

        results = list(chunks)              # whitespace-only chunks stay as they are
        deadline = time.monotonic() + MYMEMORY_TOTAL_TIMEOUT

        try:
            # The first chunk also finds out which code spelling MyMemory accepts.
            pair, results[todo[0]] = self._first_chunk(
                chunks[todo[0]], source, target, source_codes, target_codes, deadline)

            rest = todo[1:]
            if rest:
                with ThreadPoolExecutor(max_workers=MYMEMORY_WORKERS) as pool:
                    futures = {i: pool.submit(self._translate_chunk, chunks[i], pair, deadline) for i in rest}
                    try:
                        for i, future in futures.items():
                            results[i] = future.result()
                    except BaseException:
                        for future in futures.values():
                            future.cancel()
                        raise
        except _InvalidLanguagePair:
            raise UnsupportedLanguageError("MyMemory does not accept this language pair.")

        return "".join(results), source

    # ---- internals -----------------------------------------------------
    def _first_chunk(self, chunk, source, target, source_codes, target_codes, deadline):
        key = (source, target)
        cached = self._pair_cache.get(key)
        if cached:
            try:
                return cached, self._translate_chunk(chunk, cached, deadline)
            except _InvalidLanguagePair:
                self._pair_cache.pop(key, None)

        attempts = max(len(source_codes), len(target_codes))
        for i in range(attempts):
            pair = (source_codes[i % len(source_codes)], target_codes[i % len(target_codes)])
            try:
                translated = self._translate_chunk(chunk, pair, deadline)
            except _InvalidLanguagePair:
                logger.info("MyMemory rejected language pair %s|%s", *pair)
                continue
            self._pair_cache[key] = pair
            return pair, translated
        raise _InvalidLanguagePair()

    def _translate_chunk(self, chunk, pair, deadline):
        """Translate one chunk, keeping its leading/trailing whitespace (newlines)."""
        core = chunk.strip()
        lead = chunk[: len(chunk) - len(chunk.lstrip())]
        trail = chunk[len(chunk.rstrip()):]
        return lead + self._call(core, pair, deadline) + trail

    def _call(self, text, pair, deadline):
        """One HTTP request to MyMemory. Returns the translated string."""
        if time.monotonic() > deadline:
            raise NetworkError("MyMemory took too long to answer.")

        params = {"q": text, "langpair": f"{pair[0]}|{pair[1]}"}
        email = os.environ.get("MYMEMORY_EMAIL", "").strip()
        if email:
            params["de"] = email            # raises the daily quota to 50,000 chars

        url = os.environ.get("MYMEMORY_URL", MYMEMORY_DEFAULT_URL)
        try:
            response = requests.get(url, params=params, timeout=MYMEMORY_TIMEOUT)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as exc:
            raise NetworkError(f"Could not connect to MyMemory: {exc}")
        except requests.exceptions.RequestException as exc:
            raise ServiceError(f"MyMemory request failed: {exc}")

        if response.status_code == 429:
            raise RateLimitedError("MyMemory returned HTTP 429 (too many requests).")
        if response.status_code >= 400:
            raise ServiceError(f"MyMemory returned HTTP {response.status_code}.")

        try:
            data = response.json()
        except ValueError:
            raise ServiceError("MyMemory returned a response that is not valid JSON.")
        return self._read_body(data)

    @staticmethod
    def _read_body(data):
        """
        Interpret MyMemory's JSON. The format below is the commonly observed
        one (``responseData.translatedText`` plus ``responseStatus``); it is
        read defensively because the API documents very little about it.
        """
        if not isinstance(data, dict):
            raise ServiceError("MyMemory returned an unexpected response.")

        response_data = data.get("responseData")
        translated = response_data.get("translatedText") if isinstance(response_data, dict) else None
        translated = translated if isinstance(translated, str) else ""
        upper = translated.upper()

        try:
            status = int(data.get("responseStatus", 200))
        except (TypeError, ValueError):
            status = 200

        # Quota used up: reported inside a normal response, so check explicitly.
        if status == 429 or data.get("quotaFinished") or "MYMEMORY WARNING" in upper:
            raise RateLimitedError("MyMemory daily quota is used up.")
        if status in (400, 403) or ("INVALID" in upper and "LANGUAGE" in upper):
            raise _InvalidLanguagePair()
        if status != 200:
            raise ServiceError(f"MyMemory returned status {status}.")
        if not translated.strip():
            raise NoTranslationError("MyMemory returned an empty translation.")

        return html.unescape(translated)     # the API can return HTML entities (&#39;)


# --------------------------------------------------------------------------
# Provider chain
# --------------------------------------------------------------------------

_REGISTRY = {"google": GoogleProvider(), "mymemory": MyMemoryProvider()}


def configured_providers():
    """Providers in the order set by TRANSLATION_PROVIDERS (default: google, mymemory)."""
    names = os.environ.get("TRANSLATION_PROVIDERS", DEFAULT_PROVIDERS).split(",")
    providers = []
    for name in (n.strip().lower() for n in names if n.strip()):
        provider = _REGISTRY.get(name)
        if provider is None:
            logger.warning("Unknown provider %r in TRANSLATION_PROVIDERS - ignored", name)
        elif provider not in providers:
            providers.append(provider)
    return providers or [_REGISTRY[n] for n in DEFAULT_PROVIDERS.split(",")]


def reset_state():
    """Clear cooldowns and caches (used by the tests)."""
    for provider in _REGISTRY.values():
        provider.clear_cooldown()
    _REGISTRY["mymemory"].reset()


def _wait_text(seconds):
    if seconds <= 0:
        return "Please try again in a little while."
    if seconds < 90:
        return f"Please wait about {int(seconds) + 1} seconds and try again."
    return f"Please wait about {int(seconds // 60) + 1} minutes and try again."


def _final_error(failures):
    """Pick the most helpful single error from the list of (provider, error) failures."""
    errors = [error for _, error in failures]

    rate_limited = [(p, e) for p, e in failures if isinstance(e, RateLimitedError)]
    if rate_limited:
        names = " and ".join(p.label for p, _ in rate_limited)
        waits = [p.cooldown_remaining() for p, _ in rate_limited if p.cooldown_remaining() > 0]
        message = (f"{names} {'is' if len(rate_limited) == 1 else 'are'} rate-limited or over "
                   f"the free quota right now. {_wait_text(min(waits) if waits else 0)}")
        for provider, error in failures:
            if isinstance(error, UnsupportedLanguageError):
                message += f" ({provider.label} could not be used as a backup for this language.)"
        return RateLimitedError(message)

    if all(isinstance(e, UnsupportedLanguageError) for e in errors):
        return UnsupportedLanguageError("The selected language pair is not supported by the available translation services.")
    if any(isinstance(e, NetworkError) for e in errors):
        return NetworkError("Could not reach the translation service. Please check your internet connection and try again.")
    if any(isinstance(e, NoTranslationError) for e in errors):
        return NoTranslationError("No translation was found for this text.")
    return ServiceError("The translation service returned an error. Please try again later.")


def translate(text, source, target):
    """
    Translate ``text`` using the first provider that works.

    Returns a ``TranslationResult`` or raises a ``TranslationError`` subclass
    whose ``message`` is safe to show to the user.
    """
    failures = []
    for provider in configured_providers():
        if not provider.supports(source, target):
            failures.append((provider, UnsupportedLanguageError(f"{provider.label} does not support this language pair.")))
            continue

        remaining = provider.cooldown_remaining()
        if remaining > 0:
            logger.info("Skipping %s (cooling down for %.0fs more)", provider.label, remaining)
            failures.append((provider, RateLimitedError(f"{provider.label} is cooling down.")))
            continue

        try:
            translated, source_used = provider.translate(text, source, target)
        except InvalidTextError:
            raise                               # the text itself is the problem; no point trying another provider
        except RateLimitedError as exc:
            logger.warning("%s rate limit: %s", provider.label, exc.message)
            provider.start_cooldown()
            failures.append((provider, exc))
        except TranslationError as exc:
            logger.warning("%s failed (%s): %s", provider.label, exc.code, exc.message)
            failures.append((provider, exc))
        else:
            logger.info("Translated %d characters with %s", len(text), provider.label)
            return TranslationResult(text=translated, provider=provider.label, source=source_used)

    raise _final_error(failures)

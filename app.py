"""
CodeAlpha AI Internship - Task 1: Language Translation Tool
===========================================================

A small Flask web application that translates text between languages using
free translation services (no API key needed):

* Google Translate through the ``deep-translator`` library, and
* MyMemory as an automatic fallback when Google rate-limits (HTTP 429).

The providers, fallback logic and error classes live in ``translator.py``.
This file only contains the web layer: routes, input validation and JSON
error responses.

Routes
------
GET  /               -> serves the web interface (templates/index.html)
GET  /api/languages  -> JSON list of supported languages
POST /api/translate  -> translates text, expects JSON:
                        {"text": "...", "source": "auto|<code>", "target": "<code>"}

Run it with:  python app.py   then open http://127.0.0.1:5000
"""

import logging
import os

from flask import Flask, jsonify, render_template, request

import translator
from translator import TranslationError

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

MAX_CHARS = 5000          # Maximum number of characters accepted per request
AUTO = translator.AUTO    # Special "source language" value: detect automatically

# Languages shown at the top of the dropdowns (keys of deep-translator's
# language table, lower-case). Anything not supported by the library is skipped.
POPULAR_LANGUAGES = [
    "english", "bengali", "hindi", "arabic", "french",
    "spanish", "german", "japanese", "chinese (simplified)",
]

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("app")

app = Flask(__name__)
# Reject unreasonably large request bodies early (5000 CJK chars is ~15 KB).
app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
# Keep non-ASCII characters readable in JSON responses.
app.json.ensure_ascii = False


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def get_languages():
    """
    Return the languages offered in the UI as ``{"english": "en", ...}``.

    The table is bundled with deep-translator, so this needs no network access.
    """
    return translator.supported_languages()


def language_codes():
    """Set of valid language codes (e.g. {"en", "bn", ...})."""
    return set(get_languages().values())


def error_response(message, status, code):
    """Build a consistent JSON error payload the frontend can display."""
    return jsonify({"error": message, "code": code}), status


def translate_text(text, source, target):
    """
    Translate ``text`` with the configured providers (see translator.py).

    Returns a ``translator.TranslationResult``; raises a ``TranslationError``
    whose message is already written for the end user. Kept as a separate
    function so the tests can replace it.
    """
    return translator.translate(text, source, target)


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

@app.get("/")
def index():
    """Serve the single-page user interface."""
    return render_template("index.html", max_chars=MAX_CHARS)


@app.get("/api/languages")
def api_languages():
    """Return the list of supported languages for the dropdown menus."""
    languages = get_languages()
    items = [
        {"code": code, "name": name.title()}
        for name, code in sorted(languages.items())
    ]
    popular = [languages[name] for name in POPULAR_LANGUAGES if name in languages]
    return jsonify({"languages": items, "popular": popular, "max_chars": MAX_CHARS})


@app.post("/api/translate")
def api_translate():
    """Validate the request, call the translation service and return JSON."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response("Request body must be valid JSON.", 400, "bad_request")

    text = data.get("text", "")
    source = str(data.get("source", AUTO)).strip()
    target = str(data.get("target", "")).strip()

    # ---- Input validation -------------------------------------------------
    if not isinstance(text, str) or not text.strip():
        return error_response("Please enter some text to translate.", 400, "empty_text")

    if len(text) > MAX_CHARS:
        return error_response(
            f"Text is too long ({len(text)} characters). The limit is {MAX_CHARS}.",
            400, "text_too_long",
        )

    valid = language_codes()
    if source != AUTO and source not in valid:
        return error_response("The selected source language is not supported.", 400, "invalid_source")

    if target not in valid:
        return error_response("The selected target language is not supported.", 400, "invalid_target")

    if source == target:
        return error_response(
            "Source and target languages are the same. Please choose different languages.",
            400, "same_language",
        )

    # ---- Call the translation providers ------------------------------------
    # translator.py tries each provider in turn and converts every failure
    # (rate limit, no internet, service down ...) into a TranslationError that
    # carries a friendly message and the right HTTP status.
    try:
        result = translate_text(text, source, target)
    except TranslationError as exc:
        logger.warning("Translation failed (%s): %s", exc.code, exc.message)
        return error_response(exc.message, exc.status, exc.code)
    except Exception:  # noqa: BLE001 - last-resort safety net
        logger.exception("Unexpected error during translation")
        return error_response("An unexpected error occurred. Please try again.", 500, "server_error")

    if not result.text:
        return error_response("The service returned an empty translation. Please try again.", 502, "empty_result")

    return jsonify({
        "translation": result.text,
        "source": result.source,
        "target": target,
        "provider": result.provider,
        "characters": len(text),
    })


# --------------------------------------------------------------------------
# JSON error handlers for API paths (HTML pages keep Flask's defaults)
# --------------------------------------------------------------------------

@app.errorhandler(413)
def payload_too_large(_error):
    return error_response("The request is too large.", 413, "payload_too_large")


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return error_response("Endpoint not found.", 404, "not_found")
    return error


@app.errorhandler(405)
def method_not_allowed(error):
    if request.path.startswith("/api/"):
        return error_response("Method not allowed.", 405, "method_not_allowed")
    return error


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    # Debug mode gives auto-reload while developing. Set FLASK_DEBUG=0 to disable.
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    # Bound to localhost only, so the app is not exposed to your network.
    app.run(host="127.0.0.1", port=port, debug=debug)

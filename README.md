# Language Translation Tool

**CodeAlpha Artificial Intelligence Internship – Task 1**

A modern, responsive web application that translates text between more than 100 languages. The backend is written in **Python + Flask** and uses free translation services, so **no paid API key is needed**: **Google Translate** (through the **deep-translator** library) with an automatic fallback to **MyMemory** when Google rate-limits (HTTP 429). The frontend is plain **HTML, CSS and JavaScript** and talks to the backend with the `fetch` API.

## Features

- Translate text between 100+ languages, including English, Bengali, Hindi, Arabic, French, Spanish, German, Japanese and Chinese (Simplified and Traditional)
- **Automatic fallback** between two free providers, with a cooldown after a rate limit (see [Translation providers](#translation-providers-and-their-limits))
- **Detect language** option for the source language
- Text input with a **5000-character limit** and a live character counter
- Separate output area (switches to right-to-left layout for Arabic, Urdu, Hebrew, etc.)
- **Swap languages**, **Clear text** and **Copy translation** buttons
- Loading spinner while translating
- Clear error messages for: empty input, text that is too long, invalid language selection, identical source/target, no internet connection, request timeout, rate limiting and translation-service errors
- Validation on both the frontend (JavaScript) and the backend (Flask)
- Light and dark theme (remembers your choice)
- Keyboard shortcut: **Ctrl + Enter** translates
- Responsive layout for desktop, tablet and phone

## Technology

| Part      | Technology                         |
|-----------|------------------------------------|
| Backend   | Python 3.9+, Flask                 |
| Translation | Google Translate via deep-translator, MyMemory REST API (fallback) |
| Frontend  | HTML5, CSS3, JavaScript (fetch API) |
| Tests     | Python `unittest`                  |

## Project Structure

```
CodeAlpha_LanguageTranslationTool/
├── app.py               # Flask backend: routes, validation, JSON error responses
├── translator.py        # Translation providers, fallback, cooldown, text splitting
├── check_providers.py   # Diagnostic: which providers work on your computer?
├── requirements.txt     # Python dependencies
├── README.md            # This file
├── .gitignore
├── templates/
│   └── index.html       # Page structure
├── static/
│   ├── style.css        # Styling (light/dark theme, responsive)
│   └── script.js        # Frontend logic and fetch calls
└── tests/
    ├── test_app.py          # Tests for the Flask routes
    └── test_translator.py   # Tests for providers, fallback and text splitting
```

## Translation providers and their limits

`translator.py` tries the providers in this order and uses the first that works:

| # | Provider | Key needed? | Strengths | Limitations |
|---|----------|-------------|-----------|-------------|
| 1 | **Google Translate** (deep-translator) | No | Best translation quality, 133 languages | Unofficial web endpoint: rate-limits by IP and answers **HTTP 429** when it decides you sent too much. No uptime guarantee. |
| 2 | **MyMemory** (`api.mymemory.translated.net`) | No | Lists Bengali (`bn`) and English (`en`) as supported; covers 121 of the app's 133 languages | **5,000 characters per day** anonymously (**50,000/day** if you set `MYMEMORY_EMAIL`); each request is limited to 500 bytes, so long text is automatically split into pieces; quality can be uneven because it mixes translation memories with machine translation. |

(The MyMemory limits are the ones published on its [usage limits page](https://mymemory.translated.net/doc/usagelimits.php) and [API spec](https://mymemory.translated.net/doc/spec.php).)

How errors are handled:

- **Google answers 429 →** the request is retried on MyMemory, and Google is skipped for 5 minutes so the app does not keep hitting a service that already refused.
- **MyMemory quota used up →** reported as a rate limit (MyMemory can deliver its quota warning inside an ordinary response, so the code checks for it explicitly instead of showing it as a "translation"); MyMemory is skipped for 10 minutes.
- **Both rate-limited →** the page shows a clear "please wait about N minutes" message (HTTP 429).
- **No internet / timeouts →** "Could not reach the translation service…" (HTTP 503).
- **A provider is down or misbehaves →** the next provider is tried; if all fail you get a service error (HTTP 502).

The small line under the translation shows which service answered (for example `33 characters · via MyMemory`).

Things to know:

- **"Detect language" with MyMemory:** MyMemory needs an explicit source language, so when it is the one answering, the source is guessed from the writing system (Bengali, Hindi, Arabic, Japanese, Chinese, Korean, Cyrillic, Greek, Thai, Hebrew are recognised). **Any Latin-script text is assumed to be English**, so choose the source language yourself for French, German, Spanish, etc. Google detects the language properly.
- **12 Google-only languages** (for example Corsican, Oromo, Kurdish (Kurmanji)) are not offered by MyMemory, so they have no fallback.
- Both services are free public endpoints with no service guarantee. For a production product, use a paid API with a key.

### Optional settings (environment variables)

| Variable | Default | Meaning |
|----------|---------|---------|
| `TRANSLATION_PROVIDERS` | `google,mymemory` | Provider order. Use `mymemory` alone if Google keeps rate-limiting you, or `mymemory,google` to prefer MyMemory. |
| `MYMEMORY_EMAIL` | *(empty)* | Your own e-mail address. MyMemory then allows 50,000 characters/day instead of 5,000. It is only sent to MyMemory, in the `de` parameter. |
| `PORT` | `5000` | Port the server listens on |
| `FLASK_DEBUG` | `1` | Set to `0` to turn off debug/auto-reload |

## Installation (Windows + VS Code)

### 1. Prerequisites

- **Python 3.9 or newer** – download from <https://www.python.org/downloads/> and tick **"Add python.exe to PATH"** during installation.
- **VS Code** with the official **Python** extension.

Check Python in a terminal:

```powershell
python --version
```

### 2. Open the project in VS Code

1. Extract the ZIP file.
2. In VS Code choose **File → Open Folder…** and select `CodeAlpha_LanguageTranslationTool`.
3. Open the built-in terminal with **Ctrl + `** (PowerShell is fine).

### 3. Create and activate a virtual environment

```powershell
python -m venv venv
venv\Scripts\Activate.ps1
```

If PowerShell says *"running scripts is disabled"*, run this once for the current terminal and activate again:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
venv\Scripts\Activate.ps1
```

Using Command Prompt (cmd) instead? Activate with:

```bat
venv\Scripts\activate.bat
```

When it works, your prompt starts with `(venv)`.

> VS Code tip: press **Ctrl + Shift + P → "Python: Select Interpreter"** and pick the one inside `venv`.

### 4. Install the dependencies

```powershell
pip install -r requirements.txt
```

## Running the application

```powershell
python app.py
```

Then open **<http://127.0.0.1:5000>** in your browser. Press **Ctrl + C** in the terminal to stop the server.

An internet connection is required while translating, because the text is sent to the translation services.

Examples with the optional settings (PowerShell; they last only for that terminal window):

```powershell
$env:PORT = "8000"                              # use another port
$env:TRANSLATION_PROVIDERS = "mymemory"         # skip Google completely
$env:MYMEMORY_EMAIL = "your.name@example.com"   # larger MyMemory daily quota
python app.py
```

### Check which providers work on your computer

```powershell
python check_providers.py
```

This sends a real English → Bengali and Bengali → English request to each provider and prints `OK` or `FAILED` with the reason (for example `rate_limited`). Run it first if translation fails.

## Running the tests

With the virtual environment active, from the project folder:

```powershell
python -m unittest discover -s tests -v
```

The tests cover the web layer (routes, validation, error responses) and the translation layer: Bengali/English support in both providers, splitting long text, the MyMemory client (success, quota warnings, HTTP 429, timeouts, bad responses), the Google wrapper, and the fallback chain with cooldowns. They run **offline**: the network is replaced by mocks and by a small local server that imitates MyMemory.

Four extra tests call the **real** services (Bengali ↔ English). They are skipped by default; to run them (internet required):

```powershell
$env:RUN_LIVE_TESTS = "1"
python -m unittest discover -s tests -v
```

If a service is rate-limiting you at that moment, its live test is reported as *skipped* with the reason, not as a failure.

## How it works

1. `script.js` loads the language list from `GET /api/languages` and fills the dropdowns.
2. When you click **Translate**, it validates the input and sends  
   `POST /api/translate` with `{"text": "...", "source": "auto", "target": "bn"}`.
3. `app.py` validates the request again and calls `translator.translate()`, which tries Google Translate and then MyMemory, and returns `{"translation": "...", "provider": "..."}` as JSON.
4. If anything fails, the backend returns `{"error": "...", "code": "..."}` with a suitable HTTP status and the page shows the message.

### API reference

**`GET /api/languages`** – returns `{"languages": [{"code": "en", "name": "English"}, ...], "popular": [...], "max_chars": 5000}`

**`POST /api/translate`**

| Status | Meaning |
|--------|---------|
| 200 | Success: `{"translation", "source", "target", "provider", "characters"}` |
| 400 | Empty text, text over 5000 characters, invalid or identical languages, bad JSON |
| 422 | The service found no translation |
| 429 | Every available provider is rate-limited or over its free quota – wait and try again |
| 502 | Translation service returned an error |
| 503 | No internet connection / service unreachable / timeout |
| 500 | Unexpected server error |

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `python` is not recognised | Reinstall Python with *Add to PATH* ticked, or try `py` instead of `python` |
| `ModuleNotFoundError: flask` | Activate the virtual environment, then run `pip install -r requirements.txt` |
| "Could not reach the translation service" | Check your internet connection, VPN or firewall, then try again. `python check_providers.py` shows which service is blocked. |
| "…rate-limited or over the free quota…" (HTTP 429) | Google and/or MyMemory refused the request. Wait the time shown. To reduce it: set `MYMEMORY_EMAIL` (bigger daily quota), set `TRANSLATION_PROVIDERS=mymemory`, avoid repeated clicks, or switch network (the limit is per IP address). |
| Translation looks lower quality than before | The fallback (MyMemory) answered. The line under the output says `via MyMemory`. Google answers again once its cooldown ends. |
| Port 5000 already in use | Run with another port: `$env:PORT = "8000"; python app.py` |
| Bengali/Hindi/Arabic text shows as boxes | Update your browser or install a Noto Sans font for that script |

## Notes

- Both providers are free public endpoints with no guaranteed uptime or quota. They are well suited to learning projects and demos; for production use, a paid, keyed service would be more reliable.
- The server binds to `127.0.0.1`, so it is only reachable from your own computer.

---

Submitted for the **CodeAlpha AI Internship – Task 1: Language Translation Tool**.

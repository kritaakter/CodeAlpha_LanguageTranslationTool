/* =========================================================================
   Language Translator - frontend logic
   CodeAlpha AI Internship, Task 1

   Talks to the Flask backend with the fetch API:
     GET  /api/languages  -> fills the language dropdowns
     POST /api/translate  -> translates the text
   ========================================================================= */

(() => {
  "use strict";

  // ---------- Constants ----------
  const DEFAULT_MAX_CHARS = 5000;           // overwritten by the value the server reports
  const REQUEST_TIMEOUT_MS = 90000;         // give up after 90 s (long texts are translated in several chunks)
  const AUTO = "auto";                      // "detect language" option value
  // Languages written right-to-left: the output box switches direction for them.
  const RTL_CODES = new Set(["ar", "he", "iw", "fa", "ur", "ps", "sd", "ug", "yi"]);

  // ---------- DOM references ----------
  const $ = (id) => document.getElementById(id);
  const el = {
    source: $("sourceLang"),
    target: $("targetLang"),
    input: $("inputText"),
    output: $("outputText"),
    outputMeta: $("outputMeta"),
    counter: $("charCounter"),
    translateBtn: $("translateBtn"),
    translateLabel: $("translateLabel"),
    btnSpinner: $("btnSpinner"),
    loading: $("loadingOverlay"),
    swapBtn: $("swapBtn"),
    clearBtn: $("clearBtn"),
    copyBtn: $("copyBtn"),
    copyLabel: $("copyLabel"),
    errorBanner: $("errorBanner"),
    errorText: $("errorText"),
    errorClose: $("errorClose"),
    themeToggle: $("themeToggle"),
  };

  // ---------- State ----------
  let maxChars = DEFAULT_MAX_CHARS;
  let languages = [];            // [{code, name}, ...]
  let languagesLoaded = false;
  let lastTranslation = "";      // text currently shown in the output box
  let errorKind = "";            // lets us clear the "offline" message when we come back online
  let copyTimer = null;

  /** Error that carries a message returned by our own backend. */
  class ApiError extends Error {}

  // ======================================================================
  // Messages
  // ======================================================================

  /** Show a dismissible error message above the panels. */
  function showError(message, kind = "") {
    errorKind = kind;
    el.errorText.textContent = message;
    el.errorBanner.hidden = false;
  }

  function hideError() {
    errorKind = "";
    el.errorBanner.hidden = true;
    el.errorText.textContent = "";
  }

  // ======================================================================
  // Languages
  // ======================================================================

  /** Fetch the supported languages from the backend and fill both dropdowns. */
  async function loadLanguages() {
    try {
      const res = await fetch("/api/languages");
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      languages = data.languages || [];
      if (data.max_chars) maxChars = data.max_chars;
      buildSelect(el.source, data.popular || [], true);
      buildSelect(el.target, data.popular || [], false);

      // Sensible defaults: detect the source language, translate into Bengali.
      el.source.value = AUTO;
      el.target.value = languages.some((l) => l.code === "bn") ? "bn" : "en";

      el.source.disabled = false;
      el.target.disabled = false;
      languagesLoaded = true;
      updateCounter();
      if (errorKind === "languages") hideError();
    } catch (err) {
      languagesLoaded = false;
      showError(
        "Could not load the language list. Make sure the Flask server is running, then click Translate to retry.",
        "languages"
      );
    }
  }

  /** Fill a <select>: optional "Detect language", a "Popular" group, then all languages. */
  function buildSelect(select, popularCodes, includeAuto) {
    select.innerHTML = "";

    if (includeAuto) {
      select.add(new Option("Detect language", AUTO));
    }

    const byCode = new Map(languages.map((l) => [l.code, l]));

    const popularGroup = document.createElement("optgroup");
    popularGroup.label = "Popular";
    popularCodes.forEach((code) => {
      const lang = byCode.get(code);
      if (lang) popularGroup.appendChild(new Option(lang.name, lang.code));
    });
    select.appendChild(popularGroup);

    const allGroup = document.createElement("optgroup");
    allGroup.label = "All languages";
    languages.forEach((lang) => allGroup.appendChild(new Option(lang.name, lang.code)));
    select.appendChild(allGroup);
  }

  /** Is `code` one of the languages the server told us about? */
  function isValidLanguage(code, allowAuto) {
    if (allowAuto && code === AUTO) return true;
    return languages.some((l) => l.code === code);
  }

  // ======================================================================
  // Input helpers
  // ======================================================================

  /** Update the "123 / 5000" counter and its warning colours. */
  function updateCounter() {
    const length = el.input.value.length;
    el.counter.textContent = `${length.toLocaleString()} / ${maxChars.toLocaleString()}`;
    el.counter.classList.toggle("is-full", length >= maxChars);
    el.counter.classList.toggle("is-near", length >= maxChars * 0.9 && length < maxChars);
  }

  /** Show/hide the loading state on the button and output panel. */
  function setLoading(isLoading) {
    el.translateBtn.disabled = isLoading;
    el.swapBtn.disabled = isLoading;
    el.btnSpinner.hidden = !isLoading;
    el.translateLabel.textContent = isLoading ? "Translating…" : "Translate";
    el.loading.hidden = !isLoading;
    el.translateBtn.setAttribute("aria-busy", String(isLoading));
  }

  /** Put translated text in the output box (or reset it when `text` is empty). */
  function setOutput(text, targetCode = "", provider = "") {
    lastTranslation = text || "";
    el.output.textContent = lastTranslation;
    el.output.classList.toggle("is-empty", !lastTranslation);
    el.output.dir = RTL_CODES.has(targetCode) ? "rtl" : "ltr";
    el.copyBtn.disabled = !lastTranslation;
    // Small info line under the output: length, plus which service translated it.
    el.outputMeta.textContent = lastTranslation
      ? `${lastTranslation.length.toLocaleString()} characters` + (provider ? ` · via ${provider}` : "")
      : "";
  }

  // ======================================================================
  // Actions
  // ======================================================================

  /** Validate the form, call the backend and display the result. */
  async function translate() {
    hideError();

    // The language list may have failed to load earlier - try again first.
    if (!languagesLoaded) {
      await loadLanguages();
      if (!languagesLoaded) return;
    }

    const text = el.input.value;
    const source = el.source.value;
    const target = el.target.value;

    // ---- Client-side validation (the server validates again) ----
    if (!text.trim()) {
      showError("Please enter some text to translate.");
      el.input.focus();
      return;
    }
    if (text.length > maxChars) {
      showError(`Your text is ${text.length} characters long. The limit is ${maxChars}.`);
      return;
    }
    if (!isValidLanguage(source, true) || !isValidLanguage(target, false)) {
      showError("Please choose valid source and target languages.");
      return;
    }
    if (source === target) {
      showError("Source and target languages are the same. Please choose different languages.");
      return;
    }
    if (!navigator.onLine) {
      showError("You appear to be offline. Please check your internet connection and try again.", "offline");
      return;
    }

    // ---- Send the request ----
    setLoading(true);
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

    try {
      const res = await fetch("/api/translate", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text, source, target }),
        signal: controller.signal,
      });

      let data = null;
      try { data = await res.json(); } catch (_) { /* non-JSON error page */ }

      if (!res.ok) {
        throw new ApiError((data && data.error) || `The server returned an error (${res.status}).`);
      }
      setOutput(data.translation, target, data.provider);
    } catch (err) {
      if (err.name === "AbortError") {
        showError("The request timed out. Please try again.");
      } else if (err instanceof ApiError) {
        showError(err.message);
      } else if (!navigator.onLine) {
        showError("You appear to be offline. Please check your internet connection and try again.", "offline");
      } else {
        showError("Could not reach the server. Make sure the Flask app is still running and try again.");
      }
    } finally {
      clearTimeout(timer);
      setLoading(false);
    }
  }

  /** Swap source and target languages (and move the translation into the input). */
  function swapLanguages() {
    hideError();
    if (el.source.value === AUTO) {
      showError("Choose a specific source language to swap. \"Detect language\" can't be used as a target.");
      return;
    }

    const oldSource = el.source.value;
    el.source.value = el.target.value;
    el.target.value = oldSource;

    // If there is a translation, it becomes the new input and is translated back.
    if (lastTranslation) {
      el.input.value = lastTranslation;
      setOutput("");
      updateCounter();
      translate();
    }
  }

  /** Clear the input, the output and any error message. */
  function clearAll() {
    el.input.value = "";
    setOutput("");
    hideError();
    updateCounter();
    el.input.focus();
  }

  /** Copy the translation to the clipboard (with a fallback for older browsers). */
  async function copyTranslation() {
    if (!lastTranslation) {
      showError("There is no translation to copy yet.");
      return;
    }
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(lastTranslation);
      } else {
        // Fallback: select a hidden textarea and use the legacy copy command.
        const helper = document.createElement("textarea");
        helper.value = lastTranslation;
        helper.style.position = "fixed";
        helper.style.opacity = "0";
        document.body.appendChild(helper);
        helper.select();
        const ok = document.execCommand("copy");
        document.body.removeChild(helper);
        if (!ok) throw new Error("copy failed");
      }
      flashCopied();
    } catch (_) {
      showError("Could not copy automatically. Please select the text and press Ctrl+C.");
    }
  }

  /** Briefly change the Copy button to "Copied!". */
  function flashCopied() {
    el.copyLabel.textContent = "Copied!";
    el.copyBtn.classList.add("is-success");
    clearTimeout(copyTimer);
    copyTimer = setTimeout(() => {
      el.copyLabel.textContent = "Copy";
      el.copyBtn.classList.remove("is-success");
    }, 1800);
  }

  /** Toggle between light and dark theme and remember the choice. */
  function toggleTheme() {
    const next = document.documentElement.getAttribute("data-theme") === "dark" ? "light" : "dark";
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem("theme", next); } catch (_) { /* storage blocked */ }
  }

  // ======================================================================
  // Event wiring
  // ======================================================================

  el.translateBtn.addEventListener("click", translate);
  el.swapBtn.addEventListener("click", swapLanguages);
  el.clearBtn.addEventListener("click", clearAll);
  el.copyBtn.addEventListener("click", copyTranslation);
  el.errorClose.addEventListener("click", hideError);
  el.themeToggle.addEventListener("click", toggleTheme);
  el.input.addEventListener("input", updateCounter);

  // Ctrl+Enter (or Cmd+Enter) translates from inside the textarea.
  el.input.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      if (!el.translateBtn.disabled) translate();
    }
  });

  // Tell the user when the connection drops or returns.
  window.addEventListener("offline", () =>
    showError("You are offline. Translation needs an internet connection.", "offline"));
  window.addEventListener("online", () => {
    if (errorKind === "offline") hideError();
  });

  // ---------- Start ----------
  updateCounter();
  loadLanguages();
})();

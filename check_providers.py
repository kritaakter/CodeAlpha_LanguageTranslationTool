"""
check_providers.py - find out which translation services work on THIS computer
==============================================================================

Run it from the project folder (with the virtual environment active):

    python check_providers.py

It sends a real English -> Bengali and Bengali -> English request to every
provider and prints OK / FAILED with the reason (rate limit, no internet ...).
Nothing here is mocked, so it needs an internet connection.
"""

import translator as tr

SAMPLES = [
    ("English -> Bengali", "Thank you very much", "en", "bn"),
    ("Bengali -> English", "আপনাকে অনেক ধন্যবাদ", "bn", "en"),
]


def main():
    any_ok = False
    for provider in (tr.GoogleProvider(), tr.MyMemoryProvider()):
        print(f"\n=== {provider.label} ===")
        for title, text, source, target in SAMPLES:
            try:
                result, _ = provider.translate(text, source, target)
                print(f"  OK      {title}: {text!r} -> {result!r}")
                any_ok = True
            except tr.TranslationError as exc:
                print(f"  FAILED  {title}: [{exc.code}] {exc.message}")
            except Exception as exc:  # noqa: BLE001
                print(f"  FAILED  {title}: {type(exc).__name__}: {exc}")

    print("\nResult:", "at least one provider works - the app can translate."
          if any_ok else "no provider worked - check your internet connection / VPN / firewall.")


if __name__ == "__main__":
    main()

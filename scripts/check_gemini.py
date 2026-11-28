#!/usr/bin/env python3
"""Check that a Gemini API key works by listing models. Makes no generateContent call.

Reads the key from $GEMINI_API_KEY. Prints the Flash models that support generateContent.
Exit code 1 if the key is missing or rejected. Standard library only.
"""
import json
import os
import sys
import urllib.error
import urllib.request

URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000"


def main() -> int:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        print("GEMINI_API_KEY is not set", file=sys.stderr)
        return 1
    req = urllib.request.Request(URL, headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            models = json.load(resp).get("models", [])
    except urllib.error.HTTPError as exc:
        print(f"Gemini API returned HTTP {exc.code}: {exc.read()[:300].decode(errors='replace')}", file=sys.stderr)
        return 1
    gen = sorted(m["name"] for m in models if "generateContent" in m.get("supportedGenerationMethods", []))
    print(f"Gemini key OK: {len(gen)} models support generateContent. Flash models:")
    print("\n".join(n for n in gen if "flash" in n) or "(none)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

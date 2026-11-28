# news-briefing

Free daily AI audio news briefing: RSS → Gemini → edge-tts → podcast feed.

This repo is the **engine**: reusable code only. It holds no personal config or data and runs no jobs with real data. A separate private **instance** repo holds the config (sources, interests, weights), the archive and the secrets, and runs the scheduled workflows. Those workflows check out a tagged version of this engine (e.g. `v1.0`) and keep using it until the instance changes its pin.

Work in progress. Today the engine contains:

| Path | What it does |
|---|---|
| `scripts/check_feeds.py` | Checks a sources file: each feed parses and isn't quiet, and how much filter-stage input it produces |
| `scripts/check_gemini.py` | Checks a Gemini API key by listing models (no generation calls) |
| `examples/sources.example.yaml` | Example sources file |
| `examples/workflows/` | Workflow templates for an instance repo |

## Use it from an instance repo

1. Create a private repo with your own `sources.yaml` (start from `examples/sources.example.yaml`).
2. Add a file `engine-version` containing the tag to use, e.g. `v1.0`.
3. Copy the templates from `examples/workflows/` into `.github/workflows/`.

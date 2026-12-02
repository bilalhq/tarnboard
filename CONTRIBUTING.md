# Contributing

Thanks for helping. A few ground rules keep the project easy to run anywhere:

- **Standard library only.** The app must keep working offline with nothing but Python 3.10+. Please do not add
  dependencies, CDN links or build steps.
- **Tests.** Run `python -m unittest discover -s tests -t .` before opening a pull request, and add tests for
  behaviour you change. CI runs them on Linux, Windows and macOS.
- **Database changes** go in a new entry at the end of `MIGRATIONS` in `web_tracker/store.py`. Never edit an
  existing migration: installed copies have already run it.
- **Security.** Keep user text out of `innerHTML` unless it goes through `escapeHtml`, keep inline scripts and styles
  out of the pages (the Content-Security-Policy blocks them), and use parameterised SQL.
- Report security problems privately, as described in [SECURITY.md](SECURITY.md), not in public issues.

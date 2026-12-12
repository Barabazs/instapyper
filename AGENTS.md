# instapyper

Async client and Typer CLI for the Instapaper API v2, built on Instapaper's official sync SDK
(`instapaper-api`, imported as `instapaper`). Published to PyPI.

## Commands

```bash
uv sync                           # install (dev group pulls in the CLI + keyring extras tests need)
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run ty check .                  # type checker is astral ty, not mypy
```

## Architecture

- `instapyper/__init__.py`: re-exports the SDK's sync client, models and errors, so users
  import everything from `instapyper`. `__version__` must stay above the imports (circular import).
- `instapyper/async_client.py`: `AsyncInstapaper` on `httpx`. A mirror of the SDK's sync client:
  same resources, method names, signatures, models and errors. It reimplements the SDK's small
  private helpers rather than importing private SDK names.
- `instapyper/cli.py`: Typer CLI (`instapyper` entry point) on the SDK's sync client. The token
  resolves `INSTAPAPER_ACCESS_TOKEN` → config `access_token` → config `oauth_token` (a v1 login)
  → keyring. The config file is written 0600 (temp file + `os.replace`, never in place).
  API text (titles, tags, filenames, error messages) must never reach Rich as markup:
  `[pdf] Report` loses `[pdf]` and `Why [/b] matters` raises `MarkupError`. Print it through
  `quiet_print`/`error_with_hint` (which pass `markup=False`) and wrap table cells in `escape()`.
- `instapyper/xauth.py`: username/password → token bridge, with a stdlib OAuth 1.0a signer.
  Delete it (and `login --password`) in the first release after xAuth shuts off on 2027-09-30.
- `instapyper/text.py`: `html_to_text`.

## The async client must track the SDK

`tests/test_sdk_parity.py` runs every case through the SDK (recording `Transport`) and the async
client (`pytest-httpx`) and compares requests, results and errors. It also compares public
method names and signatures per resource. When the SDK adds a method, that test fails until
`async_client.py` gets the same method and a parity case. User-Agent is the one intended
difference and isn't compared.

## Instapaper API v2 quirks (verified against the live API 2026-12-12)

- Base `https://www.instapaper.com/api/2`, `Authorization: Bearer <token>`. A v1 `oauth_token`
  works as the bearer token on its own.
- The published `openapi.json` documents only `/bookmarks*`. `/me`, `/folders`, `/tags` and
  highlights exist and match the SDK's models.
- Highlights carry an undocumented `drawable` field. The SDK's model drops it.
- Errors are real HTTP statuses with `{"error": {"code", "message"}}`.
- Write paths verified by a live smoke test (2026-12-12), through both the CLI and the async
  client: save, like, tags, update, folders, move, archive, parse, highlights, delete, sync.
- A tag's slug is just its lowercased name, spaces kept (`Instapyper Smoke` → `instapyper smoke`).
  `?tag=` matched both, so whether it takes the name or the slug is still open.
- `created_tags` also lists an existing tag that `update_tags` attaches by name.
- Acting on a deleted bookmark returns 400 (`BadRequestError`), not 404.
- There is no endpoint to delete a tag.

## Testing

Async and xAuth use `pytest-httpx`. CLI tests drive the SDK's real client through a `FakeAPI`
`Transport` and isolate config (`XDG_CONFIG_HOME`), env vars and keyring per test. Without
the `api` fixture, any request fails the test instead of reaching the real API. Shared
payloads live in `tests/payloads.py`. `asyncio_mode = "auto"`, so `@pytest.mark.asyncio` isn't
needed.

## Releasing

- Version lives only in `instapyper/__init__.py` (hatch dynamic version).
- Stays on 0.0.x; breaking changes ship as patch bumps (`feat!` → patch).
- Publishing: bump version → tag + publish a GitHub release → workflow builds and publishes
  to PyPI via OIDC trusted publishing. `uv lock --check` runs first, so keep the lockfile fresh.
- `exclude-newer = "1 week"`: a new SDK release can't be locked until it is 7 days old.

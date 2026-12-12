# Plan: migrate instapyper to Instapaper API v2 on top of the official SDK

Status: approved 2026-12-12 (all five decisions taken as recommended). Implementation starts on or after 2026-12-14, once the dependency cooldown allows `instapaper-api` 1.1.0.

## Goal

Instapaper launched API v2 on 2026-09-29 together with an official, sync-only, zero-dependency
Python SDK (`instapaper-api`, import name `instapaper`). xAuth, which `login(username, password)`
depends on, shuts off on **2027-09-30**. After that, instapyper's own v1 client has no reason to
exist.

instapyper becomes **the async client and the CLI for API v2**, built on the official SDK:

- Sync API: the SDK's `Instapaper`, re-exported. We stop maintaining a sync client.
- Models and errors: the SDK's frozen dataclasses and exception hierarchy, used by both clients.
  We stop maintaining models.
- Async API: our own `AsyncInstapaper` on `httpx`. It mirrors the SDK's resource layout
  method-for-method and returns the SDK's model types.
- CLI: ported to the SDK's sync client, with new v2 commands.

## What we know, and how

Verified live on 2026-12-12 with read-only GETs against the user's account:

| Fact | Evidence |
|---|---|
| A v1 xAuth `oauth_token`, sent alone with no secret, works as `Authorization: Bearer` on `/api/2` | `/me`, `/bookmarks`, `/folders`, `/tags` and highlights all returned 200 |
| A made-up token is rejected | 401 `{"error": {"code": 401, "message": "Authentication failed"}}` |
| `/me`, `/folders`, `/tags` and `/bookmarks/{id}/highlights` exist, although `openapi.json` documents only `/bookmarks*` | 200, same field names and types as the SDK's models |
| Highlights carry an extra, undocumented `drawable` field (null) | live response; the SDK's `Highlight` drops it |

From `https://www.instapaper.com/api/2/openapi.json` and the SDK source
(`github.com/Instapaper/instapaper-api-python`, 1.1.0, 2026-12-07):

- Base URL `https://www.instapaper.com/api/2`. JSON bodies, REST verbs.
- Errors use real HTTP statuses (400/401/402/403/429/5xx) with body `{"error": {"code", "message"}}`.
  The v1 pattern of error items inside an HTTP 200 body is gone.
- Bookmark booleans are real booleans. The key is `id`, not `bookmark_id`. `starred` becomes
  `liked`. `hash` is gone. New fields: `archived`, `folder_id`, `author`, `image`, `pubtime`,
  `category`, and nested `progress{percentage,timestamp}`.
- New features: `since` sync with `deleted_ids`, offset paging up to 500 per page with no
  overall cap, text/Markdown upload (Premium), tag add/remove/create/rename, saving private
  content, `/parse` (structured metadata plus body HTML).

Not verified: any write endpoint, upload, parse, and behaviour for tokens of a third-party
(non-owner) app. The live smoke test in Phase 5 covers the write paths.

## Assumptions

- `from_dict` on the SDK's models is a stable public contract. The models module docstring says
  "Every model is a frozen dataclass built with `from_dict`".
- The SDK keeps semver: anything we rely on holds within `>=1.1,<2`.
- Library users accept a breaking 0.0.x release. Per the versioning policy it ships as a patch bump.
- Most CLI users run their own registered app, so `/parse` counts as personal use and needs no
  Instaparser key.

## Target layout

```
instapyper/
  __init__.py      re-exports the SDK's Instapaper, OAuth, models and errors; exports AsyncInstapaper, html_to_text, xauth_access_token
  async_client.py  AsyncInstapaper plus AsyncBookmarks/AsyncFolders/AsyncTags/AsyncHighlights (httpx)
  text.py          html_to_text (moved out of models.py; used by the CLI's `bookmarks text`)
  xauth.py         deprecated username/password → access token bridge, removed after 2027-09-30
  cli.py           ported to the SDK's sync client
```

Removed: `client.py`, `models.py`, `exceptions.py`.
Dependencies: add `instapaper-api>=1.1,<2`. Drop `requests`, `requests-oauthlib` and
`typing_extensions` if nothing else needs it. Keep `httpx`. Drop `authlib` too: `xauth.py` signs
its one request with a small stdlib OAuth 1.0a HMAC-SHA1 signer. (Changed during Phase 4: a fresh
install resolves authlib 1.9, which prints a deprecation warning about httpx on every import.)

### Async client

```python
async with AsyncInstapaper(access_token) as client:
    me = await client.me()
    page = await client.bookmarks.list(section="archive", limit=100)
    async for b in client.bookmarks.iterate(folder_id=123):
        ...
    changes = await client.bookmarks.sync(since=last_sync)
    await client.bookmarks.like(b.id)
```

- Constructor: `AsyncInstapaper(access_token, *, base_url=..., timeout=..., http_client: httpx.AsyncClient | None = None)`.
- Every public method on the SDK's `Bookmarks`, `Folders`, `Tags` and `Highlights` gets an async
  twin with the same name, the same parameters and the same return type (the SDK's model).
  `iterate()` becomes an async generator.
- Errors: non-2xx responses go through the SDK's public `api_error_from_response(status, body)`.
  `httpx.TransportError` becomes `InstapaperConnectionError`. `OAuth` stays sync and comes from
  the SDK.
- The SDK's argument checks (`_check_since`, `_check_page_size`, the section/folder/tag rules,
  `update_tags` body building, `reorder` position checks, upload filename and content-type
  detection) live in private helpers. **We don't import private names.** We reimplement them
  (~100 lines), and the parity tests below make sure they behave the same.

### Parity tests (replace `test_model_parity.py`)

Model drift is impossible now, because both clients use the SDK's models. What can still drift
is how requests are built. The new tests catch that:

1. **Request parity.** For each method and a table of argument sets, run the SDK with a
   recording `Transport` (public: `Transport`, `HTTPRequest`, `HTTPResponse`) and our async
   client under `pytest-httpx`, both fed the same canned response. Assert the same method, path,
   query and JSON or multipart body, and an equal returned dataclass. Frozen dataclasses compare
   by value.
2. **Error parity.** The same invalid arguments raise the same exception type on both clients.
   The same 4xx/5xx bodies map to the same `APIError` subclass.
3. **Surface parity.** `inspect` every public method of the SDK's resource classes and assert
   the async twin exists with the same parameter names and defaults. This fails the build the
   day an SDK upgrade adds a method.

## Authentication and credentials

**Library.** Takes an access token only: a personal access token from the app's page, an
OAuth2 token from `OAuth.exchange_code`, or an existing v1 `oauth_token`, which we verified
works. The OAuth token secret and the consumer key/secret are no longer used for API calls.

**xAuth bridge** (until 2027-09-30): `xauth_access_token(consumer_key, consumer_secret, username, password) -> str`.
It makes one OAuth1-signed POST to `/api/1.1/oauth/access_token` and returns `oauth_token`. It
emits `DeprecationWarning` with the shutdown date and is deleted in the first release after it.

**CLI credential resolution**, first hit wins:

1. `INSTAPAPER_ACCESS_TOKEN` env var
2. config `access_token`
3. config `oauth_token` (legacy, from a v1 login)
4. keyring `access_token`, then keyring `oauth_token`

`INSTAPAPER_CONSUMER_KEY`/`_SECRET` are only needed by `login --password`.

**`instapyper login`**:

- Default: prompt (hidden input) for a personal access token, check it with `me()`, save it as
  `access_token`, and remove the legacy `oauth_token`/`oauth_token_secret` keys. `--token-stdin`
  is the non-interactive form.
- `--password`: the xAuth path, needs consumer key/secret, works until 2027-09-30. It stores
  the returned token as `access_token`.
- `--keyring` keeps its current meaning.

**`logout`** clears both the new and the legacy keys in the config file and the keyring.

Existing CLI users notice nothing: their stored `oauth_token` is picked up by step 3.

## CLI command mapping

| Today | v2 | Notes |
|---|---|---|
| `user` | `user` | Now also shows `premium` |
| `bookmarks list --folder unread\|starred\|archive\|<name\|id> --limit` | `bookmarks list --section home\|archive\|liked --folder <name\|id> --tag <name> --limit --offset --all` | `--folder unread/starred/archive` maps to the new sections with a deprecation hint. `--all` uses `iterate()`. `--limit` max 500 |
| `bookmarks add URL --folder --tags` | same, plus `--archive`, `--title`, `--description`, `--no-canonicalize` | `save()` |
| — | `bookmarks upload FILE --folder --tags --archive` | New. Premium only (403 otherwise) |
| `bookmarks star/unstar` | `bookmarks like/unlike` | Keep `star`/`unstar` as hidden aliases for one release |
| `bookmarks archive/unarchive/move/delete` | same | `move` uses `move_to_folder` |
| `bookmarks progress ID P` | same | `update(progress=)` |
| — | `bookmarks edit ID --title --description` | New |
| — | `bookmarks tag ID --add a,b --remove <id>` | New. `--remove` also accepts tag names, resolved through `tags list` |
| `bookmarks text ID` | same, plus `--html` | `parse()` → `content.body` → `html_to_text`. Handle 402 (Instaparser quota) with a hint |
| — | `bookmarks sync --since <ts\|ISO>` | New. Prints changed bookmarks and deleted IDs, or JSON |
| `folders list/create/delete/order` | same | `reorder` now returns the new order, so print it |
| — | `tags list/create/rename` | New |
| `highlights list/create/delete` | same, plus `create --note` | JSON output: `highlight_id` → `id` |

All `--json` outputs switch to the v2 field names (`id`, `liked`, `archived`, …). That is a
breaking change for scripts that parse them, so it goes in the release notes.

## Breaking changes for library users (release notes and README migration section)

| 0.0.7 | 0.0.8 |
|---|---|
| `Instapaper(consumer_key, consumer_secret)` + `login(user, pw)` | `Instapaper(access_token)`; `xauth_access_token(...)` to convert, until 2027-09-30 |
| `login_with_token(token, secret)` | `Instapaper(token)`: the v1 token works as is, the secret is not needed |
| `client.get_bookmarks(folder=, limit=)` | `client.bookmarks.list(section=, folder_id=, tag=, limit=, offset=)` |
| `client.add_bookmark(url, ...)` | `client.bookmarks.save(url, ...)` |
| `client.star_bookmark(id)` / `bookmark.star()` | `client.bookmarks.like(id)`. Models no longer carry methods |
| `bookmark.bookmark_id`, `.starred`, `.hash`, `.progress` (float), `.progress_timestamp`, `.extra` | `.id`, `.liked`, gone, `.progress.percentage`, `.progress.timestamp`, gone |
| `bookmark.html` / `.text` (lazy) | `client.bookmarks.parse(id).content.body`; `html_to_text(...)` |
| `get_bookmarks_with_highlights` | No v2 equivalent. Call `highlights.list(id)` per bookmark |
| `get_folders/create_folder/delete_folder/set_folder_order` | `folders.list/create/delete/reorder` |
| `InvalidRequestError` | `BadRequestError`. `InstapaperError`, `AuthenticationError`, `RateLimitError`, `NotFoundError` and `ServerError` keep their names but are now the SDK's classes. `.code` → `.status` |
| `AsyncBookmark`, `AsyncFolder`, `AsyncHighlight` | Gone: async returns the same SDK models |

## Phases

All phases land on one branch and ship as one release, because the CLI cannot keep working on
the old client once it is removed. One conventional commit per phase.

1. **Dependency + groundwork.** Add `instapaper-api>=1.1,<2` (see the cooldown note). Move
   `html_to_text` to `text.py`. Add `xauth.py` with tests (`pytest-httpx`). Nothing removed yet.
2. **Async client + parity tests.** `async_client.py` rewritten as above. Add
   `tests/test_sdk_parity.py` (request, error and surface parity) and port
   `test_async_client.py`.
3. **CLI port.** Credential resolution, `login`/`logout`, every command in the mapping table,
   new commands, `--json` field names. Port `test_cli.py` and add tests for legacy-config
   pickup and alias commands.
4. **Remove v1.** Delete `client.py`, `models.py`, `exceptions.py`, `test_client.py`,
   `test_models.py` and `test_model_parity.py`. Drop `requests` and `requests-oauthlib`. Update
   `__init__.py` exports. `uv lock`.
5. **Docs + release.** README (usage, CLI, migration table, "API v2 coverage" replacing the
   "100% of the Full API" claim), AGENTS.md (architecture, API quirks re-verified, the "sync/async
   duplication is deliberate" section replaced by the parity tests above), pyproject
   description. Live smoke test (below). Bump to 0.0.8 (`feat!`).

## Live smoke test (Phase 5, needs the user's go-ahead: it writes to the account)

On a throwaway bookmark with a unique URL: save → like → unlike → tag add (a new tag name) →
tag remove → update title and progress → move to a folder → archive → unarchive → parse →
create a highlight with a note → list highlights → delete the highlight → delete the bookmark.
Then `sync --since <start time>` and check the deleted ID appears in `deleted_ids`. Clean up
the test tag with `tags rename` (there is no tag delete endpoint). Run the same sequence once
through the CLI and once through `AsyncInstapaper`.

## Risks and open points

- **Dependency cooldown.** `instapaper-api` 1.1.0 was uploaded 2026-12-07, so with
  `exclude-newer = "1 week"` uv won't resolve it until **2026-12-14**. 1.0.0 lacks `upload()`
  and the TEXT/MARKDOWN categories. Either start Phase 1 on or after the 14th, or add a reviewed
  `exclude-newer-package` exception the way the certifi one was done.
- **Young upstream.** 1.0.0 is 2.5 months old. An SDK bug becomes our bug. Mitigation: the
  `<2` pin, the parity suite, and filing issues upstream.
- **SDK gaps we inherit.** `BookmarkCategory` stops at 6, while the spec defines 7 (chat),
  which gets reported as ARTICLE. Highlight `drawable` is dropped. File both upstream; don't
  patch locally.
- **Undocumented endpoints.** `/me`, `/folders`, `/tags` and highlights work but aren't in the
  spec, so they could change without notice. The surface-parity test plus the smoke test are
  the tripwire.
- **`parse` for third-party apps.** Non-personal use needs an Instaparser key (403), and the
  free quota can run out (402). The CLI passes `INSTAPAPER_INSTAPARSER_KEY` through when it is
  set.
- **Unapproved apps.** A 403 "unapproved applications may only be used with their owner's
  account" is possible for anyone pointing the CLI at someone else's app key. Surface it with a
  hint.
- **Name confusion.** `instapaper` (SDK) vs `instapyper` (us). The README must say which import
  is which.

## Decisions (taken 2026-12-12)

1. **Async approach:** native `httpx`, not `asyncio.to_thread`.
2. **Sync re-export:** `instapyper` re-exports the SDK's `Instapaper`, `OAuth`, models and errors.
3. **xAuth bridge:** keep `xauth_access_token` and `login --password` until 2027-09-30, then delete.
4. **CLI aliases:** hidden `star`/`unstar` and the old `--folder unread/starred/archive` values for one release.
5. **Start date:** wait for the cooldown. Phase 1 starts on or after 2026-12-14 with `instapaper-api>=1.1,<2`; no `exclude-newer-package` exception.
   *Revised 2026-12-12:* the work was built on 1.0.0 first. The user then asked for a manual review of 1.1.0 and allowed a one-time
   `exclude-newer-package` exception once it passed (wheel = sdist = GitHub tag, trusted-publishing provenance, diff limited
   to `upload()` and two categories). See the comment in `pyproject.toml`.

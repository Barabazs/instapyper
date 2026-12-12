# instapyper

An async client and a command-line tool for the [Instapaper API v2](https://blog.instapaper.com/2026/09/29/instapaper-api-v2/),
built on Instapaper's official Python SDK, [`instapaper-api`](https://pypi.org/project/instapaper-api/).

- **`AsyncInstapaper`**: the official SDK is sync-only. This is the same API on `httpx`, with the
  same method names, arguments, models and errors. Tests check that both send identical requests.
- **`instapyper` CLI**: bookmarks, folders, tags and highlights from the terminal, with `--json`
  output for scripts.
- **The sync client**: `instapyper.Instapaper` *is* the SDK's client, re-exported so one import
  gives you both.
- Python 3.10+, fully typed.

## Installation

```bash
pip install instapyper          # library
pip install "instapyper[cli]"   # plus the CLI
pip install "instapyper[all]"   # plus keyring support
```

## Getting a token

Every request uses an access token. Create a personal access token for your account on
[your applications page](https://www.instapaper.com/developers/applications). To act for other
users, use OAuth 2 with `instapyper.OAuth` (the SDK's flow).

An access token from instapyper 0.0.7 or earlier (`oauth_token`) still works as a v2 token. You
don't need its secret.

## Usage

### Async

```python
import asyncio
from instapyper import AsyncInstapaper

async def main():
    async with AsyncInstapaper(access_token) as client:
        page = await client.bookmarks.list(section="home", limit=10)
        for bookmark in page.bookmarks:
            print(bookmark.id, bookmark.title, bookmark.progress.percentage)

        saved = await client.bookmarks.save("https://example.com", tags=["reading"])
        await client.bookmarks.like(saved.id)
        await client.bookmarks.archive(saved.id)

        # A .txt or .md file (path, bytes or file object); Premium only
        await client.bookmarks.upload("notes.md", tags=["drafts"])

        async for bookmark in client.bookmarks.iterate(section="archive"):
            ...  # pages through everything

        changes = await client.bookmarks.sync(since=1765500000)
        print(len(changes.bookmarks), "changed,", len(changes.deleted_ids), "deleted")

asyncio.run(main())
```

Pass your own `httpx.AsyncClient` with `http_client=` to share a connection pool. instapyper
won't close a client it didn't create.

### Sync

```python
from instapyper import Instapaper  # the same class as instapaper.Instapaper

client = Instapaper(access_token)
for bookmark in client.bookmarks.iterate(section="home"):
    print(bookmark.title)
```

See the [SDK's documentation](https://pypi.org/project/instapaper-api/) for the full sync API.
The async client mirrors it: `bookmarks`, `folders`, `tags` and `highlights` resources, plus
`me()`.

### Article text

```python
from instapyper import html_to_text

article = await client.bookmarks.parse(bookmark_id)
print(html_to_text(article.content.body))
```

### Errors

All errors are the SDK's classes, re-exported: `InstapaperError` is the base, and API errors are
`APIError` subclasses with a `.status` (`AuthenticationError`, `BadRequestError`,
`QuotaExceededError`, `PermissionDeniedError`, `NotFoundError`, `RateLimitError`, `ServerError`).
Network failures raise `InstapaperConnectionError`.

## CLI

```bash
instapyper login                         # paste a personal access token
instapyper bookmarks list                # home; -F archive|liked|<folder>, --tag, --all
instapyper bookmarks add https://example.com --tags "tech,ai" -F Reading
instapyper bookmarks upload notes.md     # .txt or .md file; Premium
instapyper bookmarks archive 12345 67890
instapyper bookmarks tag 12345 --add later --remove inbox
instapyper bookmarks sync --since 2026-12-01 --json   # local time; or a Unix timestamp
instapyper bookmarks text 12345 > article.txt
instapyper folders list
instapyper tags list
instapyper highlights create 12345 "a quote" --note "why it matters"
instapyper cheatsheet                    # more examples
```

The CLI reads the token from `INSTAPAPER_ACCESS_TOKEN`, then the config file
(`~/.config/instapyper/config.json`, written with mode 0600), then the system keyring
(`login --keyring`). Output is a table by default. Use `--plain` for tab-separated output and
`--json` for the full models.

## Upgrading from 0.0.7

0.0.8 moves to API v2. If you are logged in with the 0.0.7 CLI, it keeps working with your
saved credentials.

**Username and password login.** Instapaper turns off xAuth on **2027-09-30**. Until then,
`instapyper login --password` and `xauth_access_token(consumer_key, consumer_secret, username,
password)` exchange a password for an access token. Both warn that they are deprecated.

**Library:**

| 0.0.7 | 0.0.8 |
|---|---|
| `Instapaper(consumer_key, consumer_secret)` + `login(user, pw)` | `Instapaper(access_token)` |
| `login_with_token(token, secret)` | `Instapaper(token)`: the secret isn't needed |
| `client.get_bookmarks(folder=, limit=)` | `client.bookmarks.list(section=, folder_id=, tag=, limit=, offset=)` |
| `client.add_bookmark(url, ...)` | `client.bookmarks.save(url, ...)` |
| `client.star_bookmark(id)`, `bookmark.star()` | `client.bookmarks.like(id)`; models no longer have methods |
| `bookmark.bookmark_id`, `.starred`, `.progress`, `.progress_timestamp` | `.id`, `.liked`, `.progress.percentage`, `.progress.timestamp` |
| `bookmark.hash`, `.extra` | Removed |
| `bookmark.html`, `.text` | `client.bookmarks.parse(id).content.body`, then `html_to_text(...)` |
| `get_bookmarks_with_highlights` | `client.highlights.list(bookmark_id)` per bookmark |
| `get_folders`, `create_folder`, `delete_folder`, `set_folder_order` | `folders.list`, `.create`, `.delete`, `.reorder` |
| `InvalidRequestError`, `error.code` | `BadRequestError`, `error.status` |
| `AsyncBookmark`, `AsyncFolder`, `AsyncHighlight` | The SDK's `Bookmark`, `Folder`, `Highlight` |

**CLI:** `star`/`unstar` are now `like`/`unlike`, and `-F starred`/`-F unread` are now
`-F liked`/`-F home`. The old names still work in 0.0.8 with a warning. `--json` output uses the
v2 field names (`id`, `liked`, nested `progress`). Folder order positions start at 1.
`bookmarks list --tag` now searches the whole account on its own, so it can no longer be
combined with `--all` or `-F` (that exits 2): drop `--all` from scripts that used both.

## Imports: `instapaper` vs `instapyper`

`instapaper` is Instapaper's official SDK, which instapyper installs. `instapyper` is this
package. Import from `instapyper` and you get both: the SDK's client, models and errors,
plus `AsyncInstapaper`, `html_to_text` and `xauth_access_token`.

## Built With

Built with [Claude Code](https://claude.ai/code).

## License

MIT

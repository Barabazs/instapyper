"""Async client for the Instapaper API v2.

``AsyncInstapaper`` mirrors the official SDK's sync ``instapaper.Instapaper`` method for method:
the same resources, method names, parameters, validation, and return types (the SDK's models).
``tests/test_sdk_parity.py`` checks that both send identical requests and fail the same way.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import uuid
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import IO, TYPE_CHECKING, Any, Literal

import anyio.to_thread
import httpx
from instapaper import (
    APIError,
    Bookmark,
    BookmarkChanges,
    BookmarkList,
    Folder,
    Highlight,
    InstapaperConnectionError,
    ParsedArticle,
    Tag,
    TagChanges,
    User,
)
from instapaper.errors import api_error_from_response

from . import __version__

if TYPE_CHECKING:
    import builtins
    from types import TracebackType

DEFAULT_BASE_URL = "https://www.instapaper.com"
DEFAULT_TIMEOUT = 30.0
USER_AGENT = f"instapyper/{__version__}"

SECTIONS = ("home", "archive", "liked", "folder", "tag")
MAX_PAGE_SIZE = 500

_BODY_METHODS = {"POST", "PUT", "PATCH"}


# --- Argument checks. These match the SDK's private helpers in instapaper/resources.py. ---


def _check_page_size(value: int, name: str) -> None:
    if not 1 <= value <= MAX_PAGE_SIZE:
        raise ValueError(f"{name} must be between 1 and {MAX_PAGE_SIZE}")


def _check_since(since: int | float | datetime) -> int:
    since = int(since.timestamp()) if isinstance(since, datetime) else int(since)
    # The API treats since=0 as "no since", which silently returns the home list instead.
    if since < 1:
        raise ValueError("since must be a positive Unix timestamp")
    return since


def _path_id(value: int | str) -> str:
    return urllib.parse.quote(str(value), safe="")


def _query_string(params: Mapping[str, Any] | None) -> str:
    if not params:
        return ""
    return urllib.parse.urlencode(
        [(key, str(value)) for key, value in params.items() if value is not None]
    )


UploadContentType = Literal["text/plain", "text/markdown"]
UPLOAD_CONTENT_TYPES = ("text/plain", "text/markdown")
_UPLOAD_EXTENSIONS: dict[str, UploadContentType] = {
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".markdown": "text/markdown",
}


def _read_upload(
    file: str | os.PathLike[str] | bytes | IO[bytes], filename: str | None
) -> tuple[bytes, str]:
    """The bytes to upload and their filename."""
    if isinstance(file, (str, os.PathLike)):
        # Same calls as the SDK, so a path whose __fspath__ returns bytes fails the same way.
        with open(file, "rb") as handle:  # ty: ignore[no-matching-overload]
            content = handle.read()
        return content, filename or os.path.basename(os.fspath(file))  # ty: ignore[invalid-return-type]
    if isinstance(file, (bytes, bytearray)):
        content = bytes(file)
        name = None
    else:
        content = file.read()
        if isinstance(content, str):
            content = content.encode("utf-8")
        name = getattr(file, "name", None)
        name = os.path.basename(name) if isinstance(name, str) else None
    filename = filename or name
    if not filename:
        raise ValueError(
            "filename is required when uploading bytes or a file object without a name"
        )
    return content, filename


# --- Multipart encoding. Matches the SDK's private helpers in instapaper/_http.py. ---


@dataclass(frozen=True)
class _FilePart:
    """A file in a multipart form."""

    filename: str
    content: bytes
    content_type: str


def _quote_form_name(value: str) -> str:
    # Escape the way browsers do, so a name can't break out of its quotes.
    return value.replace("\r", "%0D").replace("\n", "%0A").replace('"', "%22")


def _encode_multipart(form: Mapping[str, str | _FilePart]) -> tuple[bytes, str]:
    """Encode fields and files as multipart/form-data. Returns (body, content type)."""
    boundary = uuid.uuid4().hex
    while any(isinstance(v, _FilePart) and boundary.encode() in v.content for v in form.values()):
        boundary = uuid.uuid4().hex

    chunks: list[bytes] = []
    for name, value in form.items():
        disposition = f'form-data; name="{_quote_form_name(name)}"'
        if isinstance(value, _FilePart):
            disposition += f'; filename="{_quote_form_name(value.filename)}"'
            headers = (
                f"Content-Disposition: {disposition}\r\nContent-Type: {value.content_type}\r\n"
            )
            content = value.content
        else:
            headers = f"Content-Disposition: {disposition}\r\n"
            content = value.encode("utf-8")
        chunks.append(f"--{boundary}\r\n{headers}\r\n".encode() + content + b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _decode_body(body: bytes) -> Any:
    """JSON when possible, raw text otherwise, None when empty."""
    if not body or not body.strip():
        return None
    text = body.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except ValueError:
        return text


class _AsyncRequester:
    """Sends authenticated requests to ``/api/2`` and turns responses into data or errors."""

    def __init__(
        self, access_token: str, base_url: str, timeout: float, http_client: httpx.AsyncClient
    ) -> None:
        self.access_token = access_token
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.http_client = http_client

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        form: Mapping[str, str | _FilePart] | None = None,
    ) -> Any:
        url = f"{self.base_url}/api/2{path}"
        query = _query_string(params)
        if query:
            url = f"{url}?{query}"

        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        content: bytes | None = None
        if form is not None:
            content, headers["Content-Type"] = _encode_multipart(form)
        elif json_body is not None:
            content = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif method in _BODY_METHODS:
            content = b""

        try:
            # Redirects are not followed (httpx's default), so the token never leaves the host.
            response = await self.http_client.request(
                method, url, headers=headers, content=content, timeout=self.timeout
            )
        except httpx.TransportError as error:
            raise InstapaperConnectionError(f"Could not reach Instapaper: {error}") from error
        except httpx.RequestError as error:
            # The rest of httpx's request failures (a body it can't decode, for example): still
            # an InstapaperError, as the README promises for network problems.
            raise InstapaperConnectionError(f"Request to Instapaper failed: {error}") from error

        data = _decode_body(response.content)
        if not 200 <= response.status_code < 300:
            raise api_error_from_response(response.status_code, data)
        if isinstance(data, str):
            raise APIError(
                response.status_code, "The API returned a response that wasn't JSON", data
            )
        return data

    async def request_object(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json_body: Mapping[str, Any] | None = None,
        form: Mapping[str, str | _FilePart] | None = None,
    ) -> Mapping[str, Any]:
        data = await self.request(method, path, params=params, json_body=json_body, form=form)
        if not isinstance(data, Mapping):
            raise APIError(200, "The API returned an unexpected response", data)
        return data


class _AsyncResource:
    def __init__(self, requester: _AsyncRequester) -> None:
        self._requester = requester


class AsyncBookmarks(_AsyncResource):
    """List, save, upload, update, move, like, tag, delete, and read bookmarks."""

    async def list(
        self,
        *,
        section: str | None = None,
        folder_id: int | None = None,
        tag: str | None = None,
        limit: int = 25,
        offset: int = 0,
    ) -> BookmarkList:
        """Fetch one page of bookmarks.

        ``section`` is ``home`` (the default), ``archive``, ``liked``, ``folder``, or ``tag``.
        Passing ``folder_id`` or ``tag`` on its own implies that section.
        """
        if folder_id is not None and tag is not None:
            raise ValueError("folder_id and tag can't be used together")
        if section is not None and section not in SECTIONS:
            raise ValueError(f"section must be one of: {', '.join(SECTIONS)}")
        # The API ignores folder_id and tag whenever section is sent, so a mismatch would
        # silently return a different list.
        if section is not None and folder_id is not None and section != "folder":
            raise ValueError("folder_id can only be used with section='folder'")
        if section is not None and tag is not None and section != "tag":
            raise ValueError("tag can only be used with section='tag'")
        _check_page_size(limit, "limit")
        data = await self._requester.request_object(
            "GET",
            "/bookmarks",
            params={
                "section": section,
                "folder_id": folder_id,
                "tag": tag,
                "limit": limit,
                "offset": offset,
            },
        )
        return BookmarkList.from_dict(data)

    async def iterate(
        self,
        *,
        section: str | None = None,
        folder_id: int | None = None,
        tag: str | None = None,
        page_size: int = 100,
    ) -> AsyncIterator[Bookmark]:
        """Yield every bookmark in a section, fetching pages as needed."""
        _check_page_size(page_size, "page_size")
        offset = 0
        while True:
            page = await self.list(
                section=section, folder_id=folder_id, tag=tag, limit=page_size, offset=offset
            )
            for bookmark in page.bookmarks:
                yield bookmark
            offset += len(page.bookmarks)
            if len(page.bookmarks) < page_size or offset >= page.total:
                return

    async def changes(
        self, since: int | float | datetime, *, limit: int = MAX_PAGE_SIZE, offset: int = 0
    ) -> BookmarkChanges:
        """Fetch one page of everything changed since a Unix timestamp, across every section."""
        _check_page_size(limit, "limit")
        data = await self._requester.request_object(
            "GET",
            "/bookmarks",
            params={"since": _check_since(since), "limit": limit, "offset": offset},
        )
        return BookmarkChanges.from_dict(data)

    async def sync(
        self, since: int | float | datetime, *, page_size: int = MAX_PAGE_SIZE
    ) -> BookmarkChanges:
        """Fetch everything changed since a Unix timestamp, across all pages.

        Record the time before you call this and pass it as ``since`` next time.
        """
        _check_page_size(page_size, "page_size")
        bookmarks: builtins.list[Bookmark] = []
        deleted_ids: builtins.list[int] = []
        offset = 0
        total = 0
        while True:
            page = await self.changes(since, limit=page_size, offset=offset)
            bookmarks.extend(page.bookmarks)
            deleted_ids.extend(page.deleted_ids)
            total = page.total
            # Deleted bookmarks take up slots in a page just like changed ones do.
            count = len(page.bookmarks) + len(page.deleted_ids)
            offset += count
            if count < page_size:
                return BookmarkChanges(bookmarks=bookmarks, deleted_ids=deleted_ids, total=total)

    async def save(
        self,
        url: str | None = None,
        *,
        title: str | None = None,
        description: str | None = None,
        folder_id: int | None = None,
        archived: bool | None = None,
        canonicalize: bool | None = None,
        tags: Iterable[str] | None = None,
        content: str | None = None,
        private_source: str | None = None,
    ) -> Bookmark:
        """Save a URL, or private content with no URL (``private_source`` plus ``content``)."""
        if url and private_source:
            raise ValueError("Pass either url or private_source, not both")
        if not url and not private_source:
            raise ValueError(
                "url is required unless you're saving private content with private_source"
            )
        if private_source and not content:
            raise ValueError("private_source requires content")

        body: dict[str, Any] = {}
        optional = {
            "url": url,
            "title": title,
            "description": description,
            "folder_id": folder_id,
            "archived": archived,
            "canonicalize": canonicalize,
            "content": content,
            "private_source": private_source,
        }
        for key, value in optional.items():
            if value is not None:
                body[key] = value
        if tags is not None:
            body["tags"] = [{"name": name} for name in tags]
        return Bookmark.from_dict(
            await self._requester.request_object("POST", "/bookmarks", json_body=body)
        )

    async def upload(
        self,
        file: str | os.PathLike[str] | bytes | IO[bytes],
        *,
        filename: str | None = None,
        content_type: UploadContentType | None = None,
        folder_id: int | None = None,
        archived: bool | None = None,
        tags: Iterable[str] | None = None,
    ) -> Bookmark:
        """Save a plain text or Markdown file as a bookmark. Requires a Premium account.

        ``file`` is a path, the file's bytes, or a binary file object; paths and file objects
        are read on a worker thread. ``filename`` is required with bytes. The content type
        comes from a ``.txt``, ``.md`` or ``.markdown`` extension unless you pass
        ``content_type``. ``archived`` is ignored when ``folder_id`` is set. Uploading a file
        the account already has returns the existing bookmark instead of creating a duplicate.
        """
        if isinstance(file, (bytes, bytearray)):
            content, name = _read_upload(file, filename)
        else:
            content, name = await anyio.to_thread.run_sync(_read_upload, file, filename)
        if content_type is None:
            content_type = _UPLOAD_EXTENSIONS.get(os.path.splitext(name)[1].lower())
            if content_type is None:
                raise ValueError(
                    "Only plain text and Markdown files can be uploaded. "
                    "Use a .txt, .md or .markdown filename, or pass content_type."
                )
        elif content_type not in UPLOAD_CONTENT_TYPES:
            raise ValueError(f"content_type must be one of: {', '.join(UPLOAD_CONTENT_TYPES)}")

        form: dict[str, str | _FilePart] = {"file": _FilePart(name, content, content_type)}
        if folder_id is not None:
            form["folder_id"] = str(int(folder_id))
        if archived is not None:
            form["archived"] = "1" if archived else "0"
        if tags is not None:
            form["tags"] = json.dumps([{"name": tag} for tag in tags])
        return Bookmark.from_dict(
            await self._requester.request_object("POST", "/bookmarks/upload", form=form)
        )

    async def update(
        self,
        bookmark_id: int,
        *,
        title: str | None = None,
        description: str | None = None,
        progress: float | None = None,
        progress_timestamp: int | None = None,
    ) -> Bookmark:
        """Update a bookmark's title, description, or reading progress (0.0 to 1.0)."""
        body: dict[str, Any] = {}
        if title is not None:
            body["title"] = title
        if description is not None:
            body["description"] = description
        if progress is not None:
            if not 0.0 <= progress <= 1.0:
                raise ValueError("progress must be between 0.0 and 1.0")
            timestamp = int(time.time()) if progress_timestamp is None else int(progress_timestamp)
            body["progress"] = {"percentage": float(progress), "timestamp": timestamp}
        elif progress_timestamp is not None:
            raise ValueError("progress_timestamp requires progress")
        if not body:
            raise ValueError("Nothing to update: pass title, description, or progress")
        data = await self._requester.request_object(
            "POST", f"/bookmarks/{_path_id(bookmark_id)}", json_body=body
        )
        return Bookmark.from_dict(data)

    async def delete(self, bookmark_id: int) -> None:
        """Permanently delete a bookmark. This is not the same as archiving."""
        await self._requester.request("DELETE", f"/bookmarks/{_path_id(bookmark_id)}")

    async def _move(self, bookmark_id: int, section: str) -> Bookmark:
        data = await self._requester.request_object(
            "POST", f"/bookmarks/{_path_id(bookmark_id)}/move", json_body={"section": section}
        )
        return Bookmark.from_dict(data)

    async def archive(self, bookmark_id: int) -> Bookmark:
        return await self._move(bookmark_id, "archive")

    async def unarchive(self, bookmark_id: int) -> Bookmark:
        """Move a bookmark back to the home list."""
        return await self._move(bookmark_id, "home")

    async def move_to_folder(self, bookmark_id: int, folder_id: int) -> Bookmark:
        return await self._move(bookmark_id, str(folder_id))

    async def like(self, bookmark_id: int) -> Bookmark:
        return Bookmark.from_dict(
            await self._requester.request_object("POST", f"/bookmarks/{_path_id(bookmark_id)}/like")
        )

    async def unlike(self, bookmark_id: int) -> Bookmark:
        return Bookmark.from_dict(
            await self._requester.request_object(
                "DELETE", f"/bookmarks/{_path_id(bookmark_id)}/like"
            )
        )

    async def update_tags(
        self,
        bookmark_id: int,
        *,
        add: Iterable[str | int] = (),
        remove: Iterable[int] = (),
    ) -> TagChanges:
        """Add tags (names, created if new, or IDs) and remove tags (IDs) on a bookmark."""
        add_tags: builtins.list[dict[str, Any]] = []
        for item in add:
            if isinstance(item, bool) or not isinstance(item, (str, int)):
                raise TypeError("add takes tag names (str) or tag IDs (int)")
            add_tags.append({"name": item} if isinstance(item, str) else {"id": item})
        remove_tags: builtins.list[dict[str, Any]] = []
        for tag_id in remove:
            if isinstance(tag_id, bool) or not isinstance(tag_id, int):
                raise TypeError("remove takes tag IDs (int)")
            remove_tags.append({"id": tag_id})
        if not add_tags and not remove_tags:
            raise ValueError("Pass at least one tag to add or remove")

        body: dict[str, Any] = {}
        if add_tags:
            body["add_tags"] = add_tags
        if remove_tags:
            body["remove_tags"] = remove_tags
        data = await self._requester.request_object(
            "POST", f"/bookmarks/{_path_id(bookmark_id)}/tags", json_body=body
        )
        return TagChanges.from_dict(data)

    async def parse(
        self,
        bookmark_id: int,
        *,
        use_cache: bool = True,
        force: bool = False,
        content: str | None = None,
        instaparser_api_key: str | None = None,
    ) -> ParsedArticle:
        """Fetch the parsed, reader-ready text of a saved article.

        Pass ``content`` to have HTML you already have parsed instead of fetching the URL.
        Applications reading accounts other than their owner's need an ``instaparser_api_key``.
        """
        path = f"/bookmarks/{_path_id(bookmark_id)}/parse"
        if content is not None:
            body: dict[str, Any] = {"use_cache": use_cache, "force": force, "content": content}
            if instaparser_api_key is not None:
                body["instaparser_api_key"] = instaparser_api_key
            data = await self._requester.request_object("POST", path, json_body=body)
        else:
            params = {
                "use_cache": None if use_cache else "0",
                "force": "1" if force else None,
                "instaparser_api_key": instaparser_api_key,
            }
            data = await self._requester.request_object("GET", path, params=params)
        return ParsedArticle.from_dict(data)


class AsyncFolders(_AsyncResource):
    """The user-created folders. Home, archive, and liked are not folders."""

    async def list(self) -> builtins.list[Folder]:
        """All folders, in the user's own order."""
        data = await self._requester.request_object("GET", "/folders")
        return [Folder.from_dict(item) for item in data.get("folders") or []]

    async def create(self, title: str) -> Folder:
        return Folder.from_dict(
            await self._requester.request_object("POST", "/folders", json_body={"title": title})
        )

    async def delete(self, folder_id: int) -> None:
        """Delete a folder. Its bookmarks move back to the home list."""
        await self._requester.request("DELETE", f"/folders/{_path_id(folder_id)}")

    async def reorder(self, positions: Mapping[int, int]) -> builtins.list[Folder]:
        """Set folder positions from a ``{folder_id: position}`` mapping.

        Folders you leave out keep their positions. Returns the full list in its new order.
        """
        if not positions:
            raise ValueError("Pass at least one folder position")
        order = [
            {"folder_id": int(folder_id), "position": int(position)}
            for folder_id, position in positions.items()
        ]
        # The API silently skips entries without a truthy position.
        if any(entry["position"] < 1 for entry in order):
            raise ValueError("Folder positions must be 1 or greater")
        data = await self._requester.request_object(
            "POST", "/folders/reorder", json_body={"order": order}
        )
        return [Folder.from_dict(item) for item in data.get("folders") or []]


class AsyncTags(_AsyncResource):
    """The user's tags. To tag a bookmark, use ``client.bookmarks.update_tags``."""

    async def list(self) -> builtins.list[Tag]:
        data = await self._requester.request_object("GET", "/tags")
        return [Tag.from_dict(item) for item in data.get("tags") or []]

    async def create(self, name: str) -> Tag:
        return Tag.from_dict(
            await self._requester.request_object("POST", "/tags", json_body={"name": name})
        )

    async def rename(self, tag_id: int, name: str) -> Tag:
        return Tag.from_dict(
            await self._requester.request_object(
                "POST", f"/tags/{_path_id(tag_id)}", json_body={"name": name}
            )
        )


class AsyncHighlights(_AsyncResource):
    """Passages a user has marked inside an article."""

    async def list(self, bookmark_id: int) -> builtins.list[Highlight]:
        data = await self._requester.request_object(
            "GET", f"/bookmarks/{_path_id(bookmark_id)}/highlights"
        )
        return [Highlight.from_dict(item) for item in data.get("highlights") or []]

    async def create(
        self, bookmark_id: int, text: str, *, note: str | None = None, position: int = 0
    ) -> Highlight:
        """Create a highlight. Accounts without Premium are limited to five a month.

        ``position`` is which occurrence of ``text`` in the article body to highlight,
        counting from 0.
        """
        if not text or not text.strip():
            raise ValueError("text can't be empty")
        body: dict[str, Any] = {"text": text, "position": position}
        if note is not None:
            body["note"] = note
        data = await self._requester.request_object(
            "POST", f"/bookmarks/{_path_id(bookmark_id)}/highlights", json_body=body
        )
        return Highlight.from_dict(data)

    async def delete(self, highlight_id: int) -> None:
        """Delete a highlight. Raises ``BadRequestError`` if it doesn't exist."""
        await self._requester.request("DELETE", f"/highlights/{_path_id(highlight_id)}")


class AsyncInstapaper:
    """Async client for the Instapaper API v2.

    Example:
        >>> async with AsyncInstapaper("your-access-token") as client:
        ...     async for bookmark in client.bookmarks.iterate():
        ...         print(bookmark.title)

    Args:
        access_token: A personal access token, an OAuth 2 token, or a v1 ``oauth_token``.
        base_url: Override the API host, e.g. for testing.
        timeout: Seconds to wait for each request.
        http_client: Use your own ``httpx.AsyncClient``. You stay responsible for closing it.
    """

    def __init__(
        self,
        access_token: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if not access_token:
            raise ValueError("access_token is required")
        self._owns_client = http_client is None
        self._http_client = http_client or httpx.AsyncClient()
        self._requester = _AsyncRequester(access_token, base_url, timeout, self._http_client)
        self.bookmarks = AsyncBookmarks(self._requester)
        self.folders = AsyncFolders(self._requester)
        self.tags = AsyncTags(self._requester)
        self.highlights = AsyncHighlights(self._requester)

    async def me(self) -> User:
        """The account the access token belongs to. A 401 means the token isn't valid."""
        return User.from_dict(await self._requester.request_object("GET", "/me"))

    async def close(self) -> None:
        """Close the HTTP client, unless it was passed in."""
        if self._owns_client:
            await self._http_client.aclose()

    async def __aenter__(self) -> AsyncInstapaper:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.close()

    def __repr__(self) -> str:
        return f"AsyncInstapaper(base_url={self._requester.base_url!r})"

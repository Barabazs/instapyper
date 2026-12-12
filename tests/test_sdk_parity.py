"""AsyncInstapaper must behave exactly like the official SDK's sync client.

Each case runs the same call through both clients against the same canned responses, then
checks that they sent the same requests and returned equal models (or raised the same error).
The surface test fails as soon as an SDK upgrade adds or changes a public method.
"""

from __future__ import annotations

import inspect
import io
import json
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import httpx
import instapaper
import pytest
from instapaper import HTTPRequest, HTTPResponse
from instapaper import resources as sdk_resources

from instapyper import (
    AsyncBookmarks,
    AsyncFolders,
    AsyncHighlights,
    AsyncInstapaper,
    AsyncTags,
    InstapaperConnectionError,
)

from .payloads import BOOKMARK, BOOKMARK_2, FOLDER, HIGHLIGHT, PARSED, TAG, TOKEN

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pytest_httpx import HTTPXMock


@dataclass
class Case:
    id: str
    resource: str | None  # None for client-level methods like me()
    method: str
    args: tuple = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    responses: list[tuple[int, Any]] = field(default_factory=lambda: [(200, BOOKMARK)])


CASES = [
    Case("me", None, "me", responses=[(200, {"id": 1, "username": "u", "premium": True})]),
    Case(
        "list default",
        "bookmarks",
        "list",
        responses=[(200, {"bookmarks": [BOOKMARK], "total": 1})],
    ),
    Case(
        "list archive",
        "bookmarks",
        "list",
        kwargs={"section": "archive", "limit": 500, "offset": 50},
        responses=[(200, {"bookmarks": [], "total": 0})],
    ),
    Case(
        "list tag with spaces",
        "bookmarks",
        "list",
        kwargs={"tag": "deep work & more"},
        responses=[(200, {"bookmarks": [BOOKMARK], "total": 1})],
    ),
    Case(
        "list folder",
        "bookmarks",
        "list",
        kwargs={"section": "folder", "folder_id": 5},
        responses=[(200, {"bookmarks": [BOOKMARK], "total": 1})],
    ),
    Case(
        "iterate two pages",
        "bookmarks",
        "iterate",
        kwargs={"page_size": 1},
        responses=[
            (200, {"bookmarks": [BOOKMARK], "total": 2}),
            (200, {"bookmarks": [BOOKMARK_2], "total": 2}),
        ],
    ),
    Case(
        "iterate short page stops",
        "bookmarks",
        "iterate",
        kwargs={"folder_id": 5, "page_size": 2},
        responses=[(200, {"bookmarks": [BOOKMARK], "total": 9})],
    ),
    Case(
        "changes",
        "bookmarks",
        "changes",
        args=(1700000000,),
        kwargs={"limit": 10, "offset": 3},
        responses=[(200, {"bookmarks": [BOOKMARK], "total": 2, "deleted_ids": [55]})],
    ),
    Case(
        "sync two pages",
        "bookmarks",
        "sync",
        args=(1700000000,),
        kwargs={"page_size": 2},
        responses=[
            (200, {"bookmarks": [BOOKMARK], "total": 3, "deleted_ids": [55]}),
            (200, {"bookmarks": [BOOKMARK_2], "total": 3, "deleted_ids": []}),
        ],
    ),
    Case("save url", "bookmarks", "save", args=("https://example.com/a",)),
    Case(
        "save everything",
        "bookmarks",
        "save",
        args=("https://example.com/a",),
        kwargs={
            "title": "A",
            "description": "d",
            "folder_id": 5,
            "archived": True,
            "canonicalize": False,
            "tags": ["x", "y"],
        },
    ),
    Case(
        "save private",
        "bookmarks",
        "save",
        kwargs={"private_source": "Notes", "content": "<p>x</p>", "title": "T"},
    ),
    Case(
        "update",
        "bookmarks",
        "update",
        args=(101,),
        kwargs={"title": "New", "progress": 0.5, "progress_timestamp": 1700000500},
    ),
    Case("delete", "bookmarks", "delete", args=(101,), responses=[(200, None)]),
    Case("archive", "bookmarks", "archive", args=(101,)),
    Case("unarchive", "bookmarks", "unarchive", args=(101,)),
    Case("move_to_folder", "bookmarks", "move_to_folder", args=(101, 5)),
    Case("like", "bookmarks", "like", args=(101,)),
    Case("unlike", "bookmarks", "unlike", args=(101,)),
    Case(
        "update_tags",
        "bookmarks",
        "update_tags",
        args=(101,),
        kwargs={"add": ["new", 7], "remove": [8]},
        responses=[(200, {"tags": [TAG], "created_tags": [{**TAG, "baton": None}]})],
    ),
    Case("parse get", "bookmarks", "parse", args=(101,), responses=[(200, PARSED)]),
    Case(
        "parse get options",
        "bookmarks",
        "parse",
        args=(101,),
        kwargs={"use_cache": False, "force": True, "instaparser_api_key": "k"},
        responses=[(200, PARSED)],
    ),
    Case(
        "parse post content",
        "bookmarks",
        "parse",
        args=(101,),
        kwargs={"content": "<p>x</p>", "instaparser_api_key": "k"},
        responses=[(200, PARSED)],
    ),
    Case("folders list", "folders", "list", responses=[(200, {"folders": [FOLDER]})]),
    Case("folders create", "folders", "create", args=("Reading",), responses=[(200, FOLDER)]),
    Case("folders delete", "folders", "delete", args=(5,), responses=[(200, None)]),
    Case(
        "folders reorder",
        "folders",
        "reorder",
        args=({5: 2, 6: 1},),
        responses=[(200, {"folders": [FOLDER]})],
    ),
    Case("tags list", "tags", "list", responses=[(200, {"tags": [TAG]})]),
    Case("tags create", "tags", "create", args=("Python",), responses=[(200, TAG)]),
    Case("tags rename", "tags", "rename", args=(7, "Py"), responses=[(200, TAG)]),
    Case(
        "highlights list",
        "highlights",
        "list",
        args=(101,),
        responses=[(200, {"highlights": [HIGHLIGHT]})],
    ),
    Case(
        "highlights create",
        "highlights",
        "create",
        args=(101, "quote"),
        kwargs={"note": "n", "position": 2},
        responses=[(200, HIGHLIGHT)],
    ),
    Case("highlights delete", "highlights", "delete", args=(9,), responses=[(200, None)]),
]

UPLOAD_CASES = [
    Case(
        "upload markdown bytes, every option",
        "bookmarks",
        "upload",
        args=(b"# Title\n\nBody",),
        kwargs={"filename": "notes.MD", "folder_id": 5, "archived": True, "tags": ["a", "b c"]},
    ),
    Case(
        "upload text bytes", "bookmarks", "upload", args=(b"plain",), kwargs={"filename": "a.txt"}
    ),
    Case(
        "upload content_type overrides the extension",
        "bookmarks",
        "upload",
        args=(b"x",),
        kwargs={"filename": "README", "content_type": "text/markdown", "archived": False},
    ),
    Case(
        "upload escapes the filename",
        "bookmarks",
        "upload",
        args=(bytearray(b"x"),),
        kwargs={"filename": 'we"ird\r\nname.txt'},
    ),
]
CASES += UPLOAD_CASES

# Calls both clients must reject before sending anything.
INVALID_CALLS = [
    ("bookmarks", "list", (), {"folder_id": 1, "tag": "x"}),
    ("bookmarks", "list", (), {"section": "nope"}),
    ("bookmarks", "list", (), {"section": "archive", "folder_id": 1}),
    ("bookmarks", "list", (), {"section": "home", "tag": "x"}),
    ("bookmarks", "list", (), {"limit": 0}),
    ("bookmarks", "list", (), {"limit": 501}),
    ("bookmarks", "changes", (0,), {}),
    ("bookmarks", "save", (), {}),
    ("bookmarks", "save", ("https://x",), {"private_source": "s", "content": "c"}),
    ("bookmarks", "save", (), {"private_source": "s"}),
    ("bookmarks", "update", (1,), {}),
    ("bookmarks", "update", (1,), {"progress": 1.5}),
    ("bookmarks", "update", (1,), {"progress_timestamp": 5}),
    ("bookmarks", "update_tags", (1,), {}),
    ("bookmarks", "update_tags", (1,), {"add": [True]}),
    ("bookmarks", "update_tags", (1,), {"remove": ["name"]}),
    ("folders", "reorder", ({},), {}),
    ("folders", "reorder", ({1: 0},), {}),
    ("highlights", "create", (1, "  "), {}),
    ("bookmarks", "upload", (b"x",), {}),
    ("bookmarks", "upload", (b"x",), {"filename": "a.pdf"}),
    ("bookmarks", "upload", (b"x",), {"filename": "a.txt", "content_type": "text/html"}),
]

# Error responses both clients must turn into the same exception.
ERROR_RESPONSES = [
    (400, {"error": {"code": 400, "message": "Bookmark not found"}}),
    (401, {"error": {"code": 401, "message": "Authentication failed"}}),
    (401, None),
    (402, {"error": {"code": 402, "message": "Instaparser free credit limit exceeded"}}),
    (403, {"error": {"code": 403, "message": "Application is suspended"}}),
    (404, "<html>not found</html>"),
    (429, {"error": {"code": 429, "message": "Rate limit exceeded"}}),
    (500, None),
    (503, "upstream down"),
    (302, None),
    (418, {"unexpected": True}),
    (200, "not json at all"),
    (200, [1, 2, 3]),
]


def _encode(body: Any) -> bytes:
    if body is None:
        return b""
    if isinstance(body, str):
        return body.encode()
    return json.dumps(body).encode()


@pytest.fixture(autouse=True)
def fixed_multipart_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Both clients draw the boundary from uuid.uuid4(); pin it so bodies compare byte for byte."""
    monkeypatch.setattr(uuid, "uuid4", lambda: uuid.UUID(int=0xB0B))


def _body(raw: bytes | None) -> Any:
    """JSON bodies compare as data, anything else (multipart) as raw bytes."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


@dataclass(frozen=True)
class Sent:
    """The parts of a request that must match between clients."""

    method: str
    url: str
    authorization: str
    content_type: str | None
    body: Any


def _run_sync(case_resource: str | None, method: str, args: tuple, kwargs: dict, responses: list):
    queue = list(responses)
    sent: list[Sent] = []

    def transport(request: HTTPRequest) -> HTTPResponse:
        sent.append(
            Sent(
                method=request.method,
                url=request.url,
                authorization=request.headers.get("Authorization", ""),
                content_type=request.headers.get("Content-Type"),
                body=_body(request.body),
            )
        )
        status, body = queue.pop(0)
        return HTTPResponse(status=status, body=_encode(body))

    client = instapaper.Instapaper(TOKEN, transport=transport)
    target = client if case_resource is None else getattr(client, case_resource)
    try:
        result: Any = getattr(target, method)(*args, **kwargs)
        if inspect.isgenerator(result):
            result = list(result)
        outcome: Any = ("ok", result)
    except Exception as error:  # noqa: BLE001 - comparing whatever was raised
        outcome = ("error", _describe(error))
    return sent, outcome


async def _run_async(
    httpx_mock: HTTPXMock,
    case_resource: str | None,
    method: str,
    args: tuple,
    kwargs: dict,
    responses: list,
):
    queue = list(responses)
    sent: list[Sent] = []

    def callback(request: httpx.Request) -> httpx.Response:
        sent.append(
            Sent(
                method=request.method,
                url=str(request.url),
                authorization=request.headers.get("Authorization", ""),
                content_type=request.headers.get("Content-Type"),
                body=_body(request.content),
            )
        )
        status, body = queue.pop(0)
        return httpx.Response(status, content=_encode(body))

    httpx_mock.add_callback(callback, is_reusable=True, is_optional=True)
    async with AsyncInstapaper(TOKEN) as client:
        target = client if case_resource is None else getattr(client, case_resource)
        try:
            result: Any = getattr(target, method)(*args, **kwargs)
            if inspect.isasyncgen(result):
                result = [item async for item in result]
            else:
                result = await result
            outcome: Any = ("ok", result)
        except Exception as error:  # noqa: BLE001 - comparing whatever was raised
            outcome = ("error", _describe(error))
    return sent, outcome


def _describe(error: Exception) -> tuple:
    return (
        type(error),
        str(error),
        getattr(error, "status", None),
        getattr(error, "body", None),
    )


@pytest.mark.parametrize("case", CASES, ids=[c.id for c in CASES])
async def test_request_and_result_parity(case: Case, httpx_mock: HTTPXMock) -> None:
    sync_sent, sync_outcome = _run_sync(
        case.resource, case.method, case.args, case.kwargs, case.responses
    )
    async_sent, async_outcome = await _run_async(
        httpx_mock, case.resource, case.method, case.args, case.kwargs, case.responses
    )

    assert sync_outcome[0] == "ok", sync_outcome
    assert async_sent == sync_sent
    assert async_outcome == sync_outcome
    assert len(sync_sent) == len(case.responses), "every canned response should be used"
    assert all(s.authorization == f"Bearer {TOKEN}" for s in async_sent)


@pytest.mark.parametrize(
    ("resource", "method", "args", "kwargs"),
    INVALID_CALLS,
    ids=[f"{r}.{m}{a}{k}" for r, m, a, k in INVALID_CALLS],
)
async def test_validation_parity(
    resource: str, method: str, args: tuple, kwargs: dict, httpx_mock: HTTPXMock
) -> None:
    sync_sent, sync_outcome = _run_sync(resource, method, args, kwargs, [])
    async_sent, async_outcome = await _run_async(httpx_mock, resource, method, args, kwargs, [])

    assert sync_outcome[0] == "error"
    assert sync_outcome[1][0] in (ValueError, TypeError)
    assert async_outcome == sync_outcome
    assert sync_sent == async_sent == []


@pytest.mark.parametrize(
    ("status", "body"), ERROR_RESPONSES, ids=[f"{s}-{type(b).__name__}" for s, b in ERROR_RESPONSES]
)
@pytest.mark.parametrize(
    ("resource", "method", "args"),
    [
        (None, "me", ()),
        ("bookmarks", "like", (1,)),
        ("folders", "list", ()),
        ("bookmarks", "delete", (1,)),  # uses request(), not request_object()
    ],
)
async def test_error_parity(
    resource: str | None,
    method: str,
    args: tuple,
    status: int,
    body: Any,
    httpx_mock: HTTPXMock,
) -> None:
    responses = [(status, body)]
    sync_sent, sync_outcome = _run_sync(resource, method, args, {}, responses)
    async_sent, async_outcome = await _run_async(httpx_mock, resource, method, args, {}, responses)

    assert async_outcome == sync_outcome
    assert async_sent == sync_sent


PAIRS = [
    (sdk_resources.Bookmarks, AsyncBookmarks),
    (sdk_resources.Folders, AsyncFolders),
    (sdk_resources.Tags, AsyncTags),
    (sdk_resources.Highlights, AsyncHighlights),
    (instapaper.Instapaper, AsyncInstapaper),
]


def _public_methods(cls: type) -> dict[str, Callable]:
    return {
        name: member
        for name, member in inspect.getmembers(cls, inspect.isfunction)
        if not name.startswith("_")
    }


@pytest.mark.parametrize(("sdk_cls", "async_cls"), PAIRS, ids=[p[0].__name__ for p in PAIRS])
def test_surface_parity(sdk_cls: type, async_cls: type) -> None:
    sdk_methods = _public_methods(sdk_cls)
    async_methods = _public_methods(async_cls)
    if async_cls is AsyncInstapaper:
        async_methods.pop("close")  # async-only lifecycle method

    assert sorted(async_methods) == sorted(sdk_methods), (
        "AsyncInstapaper is missing or adds methods compared with the installed SDK"
    )
    for name, sdk_method in sdk_methods.items():
        sdk_params = [
            (p.name, p.kind, p.default) for p in inspect.signature(sdk_method).parameters.values()
        ]
        async_params = [
            (p.name, p.kind, p.default)
            for p in inspect.signature(async_methods[name]).parameters.values()
        ]
        assert async_params == sdk_params, f"{async_cls.__name__}.{name} signature differs"


async def test_connection_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_exception(httpx.ConnectError("boom"))
    async with AsyncInstapaper(TOKEN) as client:
        with pytest.raises(InstapaperConnectionError, match="Could not reach Instapaper"):
            await client.me()


async def test_timeout_is_connection_error(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_exception(httpx.ReadTimeout("slow"))
    async with AsyncInstapaper(TOKEN) as client:
        with pytest.raises(InstapaperConnectionError):
            await client.me()


async def test_other_request_errors_are_connection_errors(httpx_mock: HTTPXMock) -> None:
    # DecodingError (a corrupt gzip body, say) is an httpx.RequestError but not a TransportError.
    assert not issubclass(httpx.DecodingError, httpx.TransportError)
    httpx_mock.add_exception(httpx.DecodingError("bad gzip"))
    async with AsyncInstapaper(TOKEN) as client:
        with pytest.raises(InstapaperConnectionError, match="bad gzip"):
            await client.me()


def test_empty_token_rejected() -> None:
    with pytest.raises(ValueError, match="access_token is required"):
        AsyncInstapaper("")


async def test_borrowed_http_client_is_not_closed(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(json={"id": 1, "username": "u", "premium": False})
    async with httpx.AsyncClient() as http_client:
        async with AsyncInstapaper(TOKEN, http_client=http_client) as client:
            await client.me()
        assert not http_client.is_closed


async def test_owned_http_client_is_closed() -> None:
    client = AsyncInstapaper(TOKEN)
    await client.close()
    assert client._http_client.is_closed


async def test_base_url_override(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        url="http://localhost:9999/api/2/me", json={"id": 1, "username": "u", "premium": False}
    )
    async with AsyncInstapaper(TOKEN, base_url="http://localhost:9999/") as client:
        assert (await client.me()).id == 1


class _TextFile(io.StringIO):
    name = "text.md"


def _named_file(_: Path) -> io.BytesIO:
    f = io.BytesIO(b"named")
    f.name = "/some/dir/named.txt"
    return f


class _BytesPath:
    """A PathLike whose __fspath__ returns bytes."""

    def __init__(self, path: Path) -> None:
        self.path = bytes(path)

    def __fspath__(self) -> bytes:
        return self.path


def _on_disk(tmp_path: Path) -> Path:
    path = tmp_path / "From Disk.markdown"
    path.write_bytes(b"# from disk")
    return path


# Inputs that are consumed when read, so each client gets a fresh one from the factory.
UPLOAD_INPUTS: list[tuple[str, Callable[[Path], Any], dict[str, Any]]] = [
    ("path as str", lambda tmp: str(_on_disk(tmp)), {}),
    ("PathLike", _on_disk, {}),
    ("path with filename override", _on_disk, {"filename": "renamed.txt"}),
    ("file object with a name", _named_file, {}),
    ("file object without a name", lambda _: io.BytesIO(b"anon"), {}),
    ("unnamed file object, filename given", lambda _: io.BytesIO(b"anon"), {"filename": "f.md"}),
    ("text-mode file object", lambda _: _TextFile("héllo"), {}),
    ("missing path", lambda tmp: tmp / "nope.txt", {}),
    ("bytes PathLike", lambda tmp: _BytesPath(_on_disk(tmp)), {}),
    (
        "bytes PathLike, content_type given",
        lambda tmp: _BytesPath(_on_disk(tmp)),
        {"content_type": "text/markdown"},
    ),
]


@pytest.mark.parametrize(
    ("make", "kwargs"), [i[1:] for i in UPLOAD_INPUTS], ids=[i[0] for i in UPLOAD_INPUTS]
)
async def test_upload_input_parity(
    make: Callable[[Path], Any], kwargs: dict[str, Any], tmp_path: Path, httpx_mock: HTTPXMock
) -> None:
    responses = [(200, BOOKMARK)]
    sync_sent, sync_outcome = _run_sync("bookmarks", "upload", (make(tmp_path),), kwargs, responses)
    async_sent, async_outcome = await _run_async(
        httpx_mock, "bookmarks", "upload", (make(tmp_path),), kwargs, responses
    )
    assert async_outcome == sync_outcome
    assert async_sent == sync_sent


async def test_upload_reads_files_off_the_event_loop(
    tmp_path: Path, httpx_mock: HTTPXMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from instapyper import async_client

    loop_thread = threading.get_ident()
    seen: list[int] = []
    real = async_client._read_upload

    def spy(*args: Any) -> Any:
        seen.append(threading.get_ident())
        return real(*args)

    monkeypatch.setattr(async_client, "_read_upload", spy)
    path = tmp_path / "a.txt"
    path.write_bytes(b"x")
    httpx_mock.add_response(json=BOOKMARK)
    async with AsyncInstapaper(TOKEN) as client:
        await client.bookmarks.upload(path)
    assert seen and seen[0] != loop_thread


def test_reexports_everything_the_sdk_exports() -> None:
    import instapyper

    shared = set(instapaper.__all__) - {"__version__"}  # instapyper has its own version
    missing = shared - set(instapyper.__all__)
    assert not missing, f"instapyper doesn't re-export {sorted(missing)}"
    for name in shared:
        assert getattr(instapyper, name) is getattr(instapaper, name)

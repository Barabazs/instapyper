"""Async client and CLI for the Instapaper API v2, built on the official ``instapaper-api`` SDK.

The sync client, models, errors, and OAuth helper are the SDK's, re-exported here so one import
covers both sides.

Usage (sync):
    from instapyper import Instapaper

    client = Instapaper(access_token)
    for bookmark in client.bookmarks.iterate():
        print(bookmark.title)

Usage (async):
    from instapyper import AsyncInstapaper

    async with AsyncInstapaper(access_token) as client:
        async for bookmark in client.bookmarks.iterate():
            print(bookmark.title)
"""

__version__ = "0.0.9"

from instapaper import (  # noqa: E402
    AccessToken,
    APIError,
    ArticleAuthor,
    ArticleContent,
    ArticleMetadata,
    AuthenticationError,
    BadRequestError,
    Bookmark,
    BookmarkCategory,
    BookmarkChanges,
    BookmarkList,
    Folder,
    Highlight,
    HTTPRequest,
    HTTPResponse,
    Instapaper,
    InstapaperConnectionError,
    InstapaperError,
    NotFoundError,
    OAuth,
    OAuthError,
    ParsedArticle,
    PermissionDeniedError,
    Progress,
    QuotaExceededError,
    RateLimitError,
    ServerError,
    Tag,
    TagChanges,
    Transport,
    User,
)

from .async_client import (  # noqa: E402
    AsyncBookmarks,
    AsyncFolders,
    AsyncHighlights,
    AsyncInstapaper,
    AsyncTags,
)
from .text import html_to_text  # noqa: E402
from .xauth import xauth_access_token  # noqa: E402

__all__ = [
    "__version__",
    # Clients
    "Instapaper",
    "AsyncInstapaper",
    "AsyncBookmarks",
    "AsyncFolders",
    "AsyncHighlights",
    "AsyncTags",
    # Auth
    "OAuth",
    "AccessToken",
    "xauth_access_token",
    # Models
    "ArticleAuthor",
    "ArticleContent",
    "ArticleMetadata",
    "Bookmark",
    "BookmarkCategory",
    "BookmarkChanges",
    "BookmarkList",
    "Folder",
    "Highlight",
    "ParsedArticle",
    "Progress",
    "Tag",
    "TagChanges",
    "User",
    # Errors
    "InstapaperError",
    "InstapaperConnectionError",
    "APIError",
    "BadRequestError",
    "AuthenticationError",
    "QuotaExceededError",
    "PermissionDeniedError",
    "NotFoundError",
    "RateLimitError",
    "ServerError",
    "OAuthError",
    # Custom transports for the sync client
    "Transport",
    "HTTPRequest",
    "HTTPResponse",
    # Utilities
    "html_to_text",
]

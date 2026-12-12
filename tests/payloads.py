"""Canned API v2 payloads shared by the tests."""

TOKEN = "test-access-token"

TAG = {"id": 7, "name": "Python", "slug": "python", "count": 3}
BOOKMARK = {
    "id": 101,
    "url": "https://example.com/a",
    "title": "A",
    "description": "first",
    "image": None,
    "progress": {"percentage": 0.25, "timestamp": 1700000000},
    "liked": True,
    "archived": False,
    "time": 1690000000,
    "pubtime": None,
    "author": "Ann",
    "folder_id": None,
    "tags": [TAG],
    "private_source": None,
    "category": 0,
}
BOOKMARK_2 = {**BOOKMARK, "id": 102, "title": "B", "liked": False, "tags": []}
FOLDER = {
    "id": 5,
    "title": "Reading",
    "slug": "reading",
    "position": 1,
    "public": False,
    "count": 2,
}
HIGHLIGHT = {
    "id": 9,
    "bookmark_id": 101,
    "text": "quote",
    "note": None,
    "position": 0,
    "time": 1700000001,
    "drawable": None,
}
PARSED = {
    "metadata": {
        "title": "A",
        "author": {"name": "Ann", "url": None},
        "pubtime": None,
        "thumbnail": None,
        "description": None,
        "private_source": None,
        "category": 0,
    },
    "content": {
        "body": "<p>Hi</p>",
        "images": [],
        "words": 1,
        "paywalled": False,
        "direction": "ltr",
    },
}

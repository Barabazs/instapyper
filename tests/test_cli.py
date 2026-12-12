"""Tests for the CLI.

Commands run against the official SDK's real client, wired to an in-memory fake of the v2 API
through the SDK's Transport hook, so request building and model parsing are exercised too.
Every test gets its own config directory and an empty fake keyring.
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, urlsplit

import instapaper
import pytest
from instapaper import HTTPRequest, HTTPResponse, InstapaperConnectionError
from typer.testing import CliRunner

from instapyper import AuthenticationError, cli
from instapyper.cli import app

from .payloads import BOOKMARK, BOOKMARK_2, FOLDER, HIGHLIGHT, PARSED, TAG, TOKEN

if TYPE_CHECKING:
    from pathlib import Path

runner = CliRunner()

ME = {"id": 42, "username": "reader@example.com", "premium": True}
FOLDER_2 = {**FOLDER, "id": 6, "title": "Tech Stuff", "slug": "tech-stuff", "position": 2}
TAG_2 = {"id": 8, "name": "inbox", "slug": "inbox", "count": 1}


def _body(raw: bytes | None) -> Any:
    """JSON bodies as data; anything else (multipart uploads) as raw bytes."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return raw


@dataclass
class Call:
    method: str
    path: str
    query: dict[str, str]
    body: Any


Responder = Callable[[Call], tuple[int, Any]]


class FakeAPI:
    """An in-memory /api/2: routes (method, path) to canned responses and records calls."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[tuple[int, Any]] | Responder] = {}
        self.calls: list[Call] = []

    def on(self, method: str, path: str, *responses: Any, status: int = 200) -> None:
        """Answer with these bodies in order (the last one repeats)."""
        self.routes[(method, path)] = [(status, body) for body in responses] or [(status, None)]

    def on_call(self, method: str, path: str, responder: Responder) -> None:
        self.routes[(method, path)] = responder

    def __call__(self, request: HTTPRequest) -> HTTPResponse:
        url = urlsplit(request.url)
        path = url.path.removeprefix("/api/2")
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        call = Call(request.method, path, query, _body(request.body))
        self.calls.append(call)
        route = self.routes.get((request.method, path))
        if route is None:
            status, body = 404, {"error": {"code": 404, "message": f"No route {path}"}}
        elif callable(route):
            status, body = route(call)
        else:
            status, body = route.pop(0) if len(route) > 1 else route[0]
        payload = b"" if body is None else json.dumps(body).encode()
        return HTTPResponse(status=status, body=payload)

    def find(self, method: str, path: str) -> list[Call]:
        return [c for c in self.calls if c.method == method and c.path == path]


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Own config dir, no credential env vars, and an in-memory keyring."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    for var in (
        "INSTAPAPER_ACCESS_TOKEN",
        "INSTAPAPER_INSTAPARSER_KEY",
        "INSTAPAPER_CONSUMER_KEY",
        "INSTAPAPER_CONSUMER_SECRET",
    ):
        monkeypatch.delenv(var, raising=False)

    keyring: dict[str, str] = {}
    monkeypatch.setattr(cli, "_keyring_available", lambda: True)
    monkeypatch.setattr(cli, "_get_from_keyring", keyring.get)
    monkeypatch.setattr(
        cli, "_set_in_keyring", lambda key, value: keyring.__setitem__(key, value) or True
    )
    monkeypatch.setattr(cli, "_delete_from_keyring", lambda key: keyring.pop(key, None))

    # No test reaches the real API: a test that needs responses uses the api fixture.
    def offline(request: HTTPRequest) -> HTTPResponse:
        raise AssertionError(f"Unexpected real request: {request.method} {request.url}")

    monkeypatch.setattr(
        cli,
        "Instapaper",
        lambda token, timeout=30: instapaper.Instapaper(token, transport=offline, timeout=timeout),
    )
    return keyring


@pytest.fixture
def config_path(tmp_path: Path) -> Path:
    return tmp_path / "xdg" / "instapyper" / "config.json"


def write_config(path: Path, data: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


@pytest.fixture
def api(monkeypatch: pytest.MonkeyPatch) -> FakeAPI:
    """A logged-in CLI talking to a FakeAPI. Records the token each client was built with."""
    fake = FakeAPI()
    fake.tokens = []  # type: ignore[attr-defined]

    def make_client(token: str, timeout: float = 30) -> instapaper.Instapaper:
        fake.tokens.append(token)  # type: ignore[attr-defined]
        return instapaper.Instapaper(token, transport=fake, timeout=timeout)

    monkeypatch.setattr(cli, "Instapaper", make_client)
    monkeypatch.setenv("INSTAPAPER_ACCESS_TOKEN", TOKEN)
    return fake


def invoke(*args: str, input: str | None = None):
    return runner.invoke(app, list(args), input=input)


def page(*bookmarks: dict, total: int | None = None) -> dict:
    return {"bookmarks": list(bookmarks), "total": len(bookmarks) if total is None else total}


class TestVersionAndHelp:
    def test_version_flag(self) -> None:
        result = invoke("--version")
        assert result.exit_code == 0
        assert "instapyper" in result.stdout

    def test_help_lists_groups(self) -> None:
        result = invoke("--help")
        assert result.exit_code == 0
        for group in ("bookmarks", "folders", "highlights", "tags"):
            assert group in result.stdout

    @pytest.mark.parametrize(
        ("group", "commands"),
        [
            (
                "bookmarks",
                ["list", "add", "upload", "delete", "like", "unlike", "tag", "edit", "sync"],
            ),
            ("folders", ["list", "create", "delete", "order"]),
            ("highlights", ["list", "create", "delete"]),
            ("tags", ["list", "create", "rename"]),
        ],
    )
    def test_group_help(self, group: str, commands: list[str]) -> None:
        result = invoke(group, "--help")
        assert result.exit_code == 0
        for command in commands:
            assert command in result.stdout

    def test_star_aliases_are_hidden(self) -> None:
        result = invoke("bookmarks", "--help")
        assert "star" not in result.stdout

    def test_cheatsheet(self) -> None:
        result = invoke("cheatsheet")
        assert result.exit_code == 0
        assert "Getting Started" in result.stdout
        assert "Folders and Tags" in result.stdout

    def test_completion_invalid_shell(self) -> None:
        result = invoke("completion", "invalid")
        assert result.exit_code == 2
        assert "Unknown shell" in result.stderr
        assert result.stdout == ""  # nothing that `>> ~/.bashrc` would append

    @pytest.mark.parametrize(
        ("shell", "marker"),
        [
            ("bash", "complete -o default -F _instapyper_completion instapyper"),
            ("zsh", "compdef _instapyper_completion instapyper"),
            ("fish", "complete --command instapyper"),
            ("powershell", "Register-ArgumentCompleter -Native -CommandName instapyper"),
            ("pwsh", "Register-ArgumentCompleter -Native -CommandName instapyper"),
            ("Bash", "complete -o default -F _instapyper_completion instapyper"),
        ],
    )
    def test_completion_script(self, shell: str, marker: str) -> None:
        result = invoke("completion", shell)
        assert result.exit_code == 0, result.output
        assert marker in result.stdout
        assert "_INSTAPYPER_COMPLETE=complete_" in result.stdout or (
            "$Env:_INSTAPYPER_COMPLETE" in result.stdout
        )
        assert "Could not" not in result.output

    def test_completion_script_drives_the_cli(self) -> None:
        """The variable the script sets is the one the CLI answers completions on."""
        script = invoke("completion", "bash").stdout
        assert "_INSTAPYPER_COMPLETE=complete_bash" in script
        result = runner.invoke(
            app,
            [],
            prog_name="instapyper",
            env={
                "_INSTAPYPER_COMPLETE": "complete_bash",
                "COMP_WORDS": "instapyper bookmarks up",
                "COMP_CWORD": "2",
            },
        )
        assert result.stdout.split() == ["upload"]

    @pytest.mark.parametrize("flag", ["--no-color", "--quiet", "--debug"])
    def test_global_flags(self, flag: str) -> None:
        assert invoke(flag, "--help").exit_code == 0


class TestTokenResolution:
    """Env var, then config access_token, then legacy oauth_token, then keyring."""

    def test_not_logged_in(self) -> None:
        result = invoke("user")
        assert result.exit_code == 1
        assert "Not logged in" in result.stderr

    @pytest.mark.parametrize(
        ("env", "config", "keyring", "expected"),
        [
            ("env-tok", {"access_token": "cfg"}, {"access_token": "kr"}, "env-tok"),
            (None, {"access_token": "cfg", "oauth_token": "old"}, {}, "cfg"),
            (None, {"oauth_token": "old", "oauth_token_secret": "s"}, {}, "old"),
            (None, {"consumer_key": "ck"}, {"access_token": "kr", "oauth_token": "o"}, "kr"),
            (None, {}, {"oauth_token": "kr-old"}, "kr-old"),
        ],
    )
    def test_lookup_order(
        self,
        env: str | None,
        config: dict,
        keyring: dict,
        expected: str,
        isolated: dict,
        config_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        if env:
            monkeypatch.setenv("INSTAPAPER_ACCESS_TOKEN", env)
        if config:
            write_config(config_path, config)
        isolated.update(keyring)
        assert cli.get_access_token() == expected

    def test_legacy_v1_config_works_end_to_end(
        self, api: FakeAPI, config_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("INSTAPAPER_ACCESS_TOKEN")
        write_config(
            config_path,
            {
                "consumer_key": "ck",
                "consumer_secret": "cs",
                "oauth_token": "v1-token",
                "oauth_token_secret": "v1-secret",
            },
        )
        api.on("GET", "/me", ME)
        result = invoke("user")
        assert result.exit_code == 0, result.output
        assert api.tokens == ["v1-token"]  # type: ignore[attr-defined]


class TestLogin:
    def test_token_from_stdin(self, api: FakeAPI, config_path: Path) -> None:
        write_config(
            config_path,
            {"consumer_key": "ck", "oauth_token": "old", "oauth_token_secret": "old-s"},
        )
        api.on("GET", "/me", ME)

        result = invoke("login", "--token-stdin", input="new-token\n")

        assert result.exit_code == 0, result.output
        assert "Logged in as reader@example.com" in result.stdout
        assert api.tokens == ["new-token"]  # type: ignore[attr-defined]
        saved = json.loads(config_path.read_text())
        assert saved == {"consumer_key": "ck", "access_token": "new-token"}
        assert stat.S_IMODE(os.stat(config_path).st_mode) == 0o600

    def test_existing_readable_config_never_holds_the_token(
        self, api: FakeAPI, config_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A 0644 config from 0.0.7 is replaced by a 0600 file, not written into."""
        write_config(config_path, {"consumer_key": "ck"})
        config_path.chmod(0o644)
        api.on("GET", "/me", ME)
        real_replace = os.replace
        seen: list[tuple[int, str]] = []

        def spy(src: str, dst: Path) -> None:
            # At the moment of the swap: the new file is private and the old one is untouched.
            seen.append((stat.S_IMODE(os.stat(src).st_mode), config_path.read_text()))
            real_replace(src, dst)

        monkeypatch.setattr(cli.os, "replace", spy)
        result = invoke("login", "--token-stdin", input="new-token\n")

        assert result.exit_code == 0, result.output
        assert seen == [(0o600, json.dumps({"consumer_key": "ck"}))]
        assert stat.S_IMODE(os.stat(config_path).st_mode) == 0o600
        assert json.loads(config_path.read_text())["access_token"] == "new-token"
        assert [p.name for p in config_path.parent.iterdir()] == ["config.json"]

    def test_failed_config_write_keeps_the_old_file(
        self, config_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        write_config(config_path, {"access_token": "old"})

        def fail(src: str, dst: Path) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(cli.os, "replace", fail)
        with pytest.raises(OSError, match="disk full"):
            cli.save_config({"access_token": "new"})
        assert json.loads(config_path.read_text()) == {"access_token": "old"}
        assert [p.name for p in config_path.parent.iterdir()] == ["config.json"]

    def test_token_prompt(self, api: FakeAPI, config_path: Path) -> None:
        api.on("GET", "/me", ME)
        result = invoke("login", input="typed-token\n")
        assert result.exit_code == 0, result.output
        assert json.loads(config_path.read_text())["access_token"] == "typed-token"

    def test_token_file(self, api: FakeAPI, config_path: Path, tmp_path: Path) -> None:
        api.on("GET", "/me", ME)
        token_file = tmp_path / "token.txt"
        token_file.write_text("file-token\n")
        result = invoke("login", "--token-file", str(token_file))
        assert result.exit_code == 0, result.output
        assert json.loads(config_path.read_text())["access_token"] == "file-token"

    @pytest.mark.parametrize("content", ["", "  \n"])
    def test_empty_token_file(self, api: FakeAPI, tmp_path: Path, content: str) -> None:
        token_file = tmp_path / "token.txt"
        token_file.write_text(content)
        result = invoke("login", "--token-file", str(token_file))
        assert result.exit_code == 1
        assert "Token file is empty" in result.stderr
        assert isinstance(result.exception, SystemExit)  # no traceback
        assert api.calls == []

    def test_unreadable_token_file(self, tmp_path: Path) -> None:
        result = invoke("login", "--token-file", str(tmp_path))  # a directory
        assert result.exit_code == 1
        assert "Can't read token file" in result.stderr

    def test_empty_prompt(self, api: FakeAPI) -> None:
        result = invoke("login", input="  \n")
        assert result.exit_code == 1
        assert "No access token given" in result.stderr
        assert api.calls == []

    def test_missing_token_file(self, tmp_path: Path) -> None:
        result = invoke("login", "--token-file", str(tmp_path / "nope.txt"))
        assert result.exit_code == 1
        assert "Token file not found" in result.stderr

    def test_no_input_without_token(self) -> None:
        result = invoke("--no-input", "login")
        assert result.exit_code == 1
        assert "Cannot prompt for an access token" in result.stderr

    def test_rejected_token_is_not_saved(self, api: FakeAPI, config_path: Path) -> None:
        api.on(
            "GET", "/me", {"error": {"code": 401, "message": "Authentication failed"}}, status=401
        )
        result = invoke("login", "--token-stdin", input="bad\n")
        assert result.exit_code == 1
        assert "Access token rejected" in result.stderr
        assert not config_path.exists()

    def test_token_and_password_options_conflict(self) -> None:
        result = invoke("login", "--token-stdin", "--password")
        assert result.exit_code == 2

    def test_keyring(
        self, api: FakeAPI, config_path: Path, isolated: dict, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("INSTAPAPER_ACCESS_TOKEN")  # set by the api fixture; it would win
        write_config(config_path, {"consumer_key": "ck", "oauth_token": "old"})
        isolated["oauth_token"] = "old-kr"
        api.on("GET", "/me", ME)

        result = invoke("login", "--keyring", "--token-stdin", input="kr-token\n")

        assert result.exit_code == 0, result.output
        assert isolated == {"access_token": "kr-token"}
        # The config file no longer shadows the keyring, and keeps everything else.
        assert json.loads(config_path.read_text()) == {"consumer_key": "ck"}
        assert cli.get_access_token() == "kr-token"

    def test_keyring_unavailable(self, api: FakeAPI, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(cli, "_keyring_available", lambda: False)
        api.on("GET", "/me", ME)
        result = invoke("login", "--keyring", "--token-stdin", input="t\n")
        assert result.exit_code == 1
        assert "Keyring not available" in result.stderr


class TestLoginPassword:
    @pytest.fixture
    def xauth(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
        calls: list[tuple] = []

        def fake(ck: str, cs: str, user: str, pw: str, *, timeout: float) -> str:
            calls.append((ck, cs, user, pw))
            return "xauth-token"

        monkeypatch.setattr(cli, "xauth_access_token", fake)
        return calls

    def test_username_and_password_stdin(
        self,
        api: FakeAPI,
        xauth: list,
        config_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("INSTAPAPER_CONSUMER_KEY", "ck")
        monkeypatch.setenv("INSTAPAPER_CONSUMER_SECRET", "cs")
        api.on("GET", "/me", ME)

        result = invoke("login", "--username", "me@x.com", "--password-stdin", input="pw\n")

        assert result.exit_code == 0, result.output
        assert xauth == [("ck", "cs", "me@x.com", "pw")]
        assert "2027-09-30" in result.stderr
        assert json.loads(config_path.read_text()) == {
            "consumer_key": "ck",
            "consumer_secret": "cs",
            "access_token": "xauth-token",
        }

    def test_password_prompts(self, api: FakeAPI, xauth: list) -> None:
        api.on("GET", "/me", ME)
        result = invoke("login", "--password", input="me@x.com\npw\nck\ncs\n")
        assert result.exit_code == 0, result.output
        assert xauth == [("ck", "cs", "me@x.com", "pw")]

    def test_bad_password(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*args: Any, **kwargs: Any) -> str:
            raise AuthenticationError(401, "Invalid username or password")

        monkeypatch.setattr(cli, "xauth_access_token", fail)
        monkeypatch.setenv("INSTAPAPER_CONSUMER_KEY", "ck")
        monkeypatch.setenv("INSTAPAPER_CONSUMER_SECRET", "cs")
        result = invoke("login", "-u", "me", "--password-stdin", input="wrong\n")
        assert result.exit_code == 1
        assert "Authentication failed" in result.stderr

    def test_forbidden_hints_at_the_consumer_key(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*args: Any, **kwargs: Any) -> str:
            raise AuthenticationError(403, "Login refused")

        monkeypatch.setattr(cli, "xauth_access_token", fail)
        monkeypatch.setenv("INSTAPAPER_CONSUMER_KEY", "ck")
        monkeypatch.setenv("INSTAPAPER_CONSUMER_SECRET", "cs")
        result = invoke("login", "-u", "me", "--password-stdin", input="pw\n")
        assert result.exit_code == 1
        assert "consumer key is enabled for xAuth" in " ".join(result.stderr.split())

    def test_no_input_without_consumer_credentials(self) -> None:
        result = invoke("--no-input", "login", "--password")
        assert result.exit_code == 1
        assert "Cannot prompt for credentials" in result.stderr


class TestLogout:
    def test_nothing_stored(self) -> None:
        result = invoke("logout")
        assert result.exit_code == 0
        assert "No credentials stored" in result.stdout

    def test_removes_all_tokens_keeps_consumer_keys(
        self, config_path: Path, isolated: dict
    ) -> None:
        write_config(
            config_path,
            {
                "consumer_key": "ck",
                "access_token": "a",
                "oauth_token": "o",
                "oauth_token_secret": "s",
            },
        )
        isolated.update({"access_token": "a", "oauth_token": "o", "consumer_key": "ck"})

        result = invoke("logout", "--force")

        assert result.exit_code == 0
        assert json.loads(config_path.read_text()) == {"consumer_key": "ck"}
        assert isolated == {"consumer_key": "ck"}

    def test_keyring_only(self, isolated: dict) -> None:
        isolated["access_token"] = "a"
        result = invoke("logout", "--force")
        assert result.exit_code == 0
        assert isolated == {}

    def test_no_input_needs_force(self, config_path: Path) -> None:
        write_config(config_path, {"access_token": "a"})
        result = invoke("--no-input", "logout")
        assert result.exit_code == 1

    def test_mentions_env_var(self, config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        write_config(config_path, {"access_token": "a"})
        monkeypatch.setenv("INSTAPAPER_ACCESS_TOKEN", "x")
        result = invoke("logout", "--force")
        assert "still set" in result.stderr


class TestUser:
    def test_shows_user(self, api: FakeAPI) -> None:
        api.on("GET", "/me", ME)
        result = invoke("user")
        assert result.exit_code == 0
        assert "User ID: 42" in result.stdout
        assert "Premium: Yes" in result.stdout

    def test_auth_error(self, api: FakeAPI) -> None:
        api.on(
            "GET", "/me", {"error": {"code": 401, "message": "Authentication failed"}}, status=401
        )
        result = invoke("user")
        assert result.exit_code == 1
        assert "Authentication failed" in result.stderr

    def test_connection_error(self, api: FakeAPI) -> None:
        def down(call: Call) -> tuple[int, Any]:
            raise InstapaperConnectionError("Could not reach Instapaper: down")

        api.on_call("GET", "/me", down)
        result = invoke("user")
        assert result.exit_code == 1
        assert "Could not reach Instapaper" in result.stderr


class TestBookmarksList:
    def test_default_is_home(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page(BOOKMARK))
        result = invoke("bookmarks", "list")
        assert result.exit_code == 0, result.output
        assert api.calls[0].query == {"section": "home", "limit": "25", "offset": "0"}
        assert "101" in result.stdout
        assert "Python" in result.stdout

    def test_json_is_full_model(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page(BOOKMARK, BOOKMARK_2))
        result = invoke("bookmarks", "list", "--json")
        data = json.loads(result.stdout)
        assert [b["id"] for b in data] == [101, 102]
        assert data[0]["liked"] is True
        assert data[0]["progress"] == {"percentage": 0.25, "timestamp": 1700000000}
        assert data[0]["tags"][0]["name"] == "Python"
        assert data[0]["category"] == 0

    def test_plain(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page({**BOOKMARK, "title": "Tab\there"}))
        result = invoke("bookmarks", "list", "--plain")
        assert result.stdout == "101\tTab here\thttps://example.com/a\t1\t0.25\tPython\n"

    def test_empty(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page())
        result = invoke("bookmarks", "list")
        assert "No bookmarks found" in result.stdout

    @pytest.mark.parametrize(
        ("folder", "section", "warns"),
        [
            ("archive", "archive", False),
            ("liked", "liked", False),
            ("HOME", "home", False),
            ("unread", "home", True),
            ("starred", "liked", True),
        ],
    )
    def test_sections(self, api: FakeAPI, folder: str, section: str, warns: bool) -> None:
        api.on("GET", "/bookmarks", page())
        result = invoke("bookmarks", "list", "-F", folder)
        assert result.exit_code == 0
        assert api.calls[0].query["section"] == section
        assert ("now called" in result.stderr) is warns

    def test_folder_by_name(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [FOLDER, FOLDER_2]})
        api.on("GET", "/bookmarks", page(BOOKMARK))
        result = invoke("bookmarks", "list", "-F", "tech-stuff")
        assert result.exit_code == 0, result.output
        assert api.find("GET", "/bookmarks")[0].query["folder_id"] == "6"

    def test_folder_by_id_skips_lookup(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page())
        invoke("bookmarks", "list", "-F", "5")
        assert api.find("GET", "/folders") == []
        assert api.calls[0].query["folder_id"] == "5"

    def test_unknown_folder(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [FOLDER]})
        result = invoke("bookmarks", "list", "-F", "nope")
        assert result.exit_code == 1
        assert "Folder 'nope' not found" in result.stderr

    def test_tag(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page(BOOKMARK))
        result = invoke("bookmarks", "list", "--tag", "deep work")
        assert result.exit_code == 0
        assert api.calls[0].query == {"tag": "deep work", "limit": "25", "offset": "0"}

    @pytest.mark.parametrize("extra", [["-F", "archive"], ["--all"]])
    def test_tag_conflicts(self, api: FakeAPI, extra: list[str]) -> None:
        result = invoke("bookmarks", "list", "--tag", "x", *extra)
        assert result.exit_code == 2
        assert api.calls == []

    def test_folder_and_all_conflict(self, api: FakeAPI) -> None:
        assert invoke("bookmarks", "list", "-F", "archive", "--all").exit_code == 2

    def test_limit_above_page_size_pages(self, api: FakeAPI) -> None:
        many = [{**BOOKMARK, "id": i} for i in range(600)]
        api.on("GET", "/bookmarks", page(*many[:500], total=600), page(*many[500:], total=600))
        result = invoke("bookmarks", "list", "--limit", "550", "--json")
        assert result.exit_code == 0
        assert len(json.loads(result.stdout)) == 550
        assert [c.query["offset"] for c in api.calls] == ["0", "500"]
        assert api.calls[0].query["limit"] == "500"

    def test_limit_zero_means_everything(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", page(BOOKMARK, BOOKMARK_2))
        result = invoke("bookmarks", "list", "--limit", "0", "--json")
        assert len(json.loads(result.stdout)) == 2
        assert api.calls[0].query["limit"] == "500"

    def test_all_folders_dedupes_and_stops_at_limit(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [FOLDER, FOLDER_2]})

        def by_target(call: Call) -> tuple[int, Any]:
            q = call.query
            if q.get("section") == "home":
                return 200, page(BOOKMARK)
            if q.get("section") == "archive":
                return 200, page(BOOKMARK_2, BOOKMARK)  # 101 again: skipped
            if q.get("folder_id") == "5":
                return 200, page({**BOOKMARK, "id": 103})
            return 200, page({**BOOKMARK, "id": 104})

        api.on_call("GET", "/bookmarks", by_target)
        result = invoke("bookmarks", "list", "--all", "--limit", "3", "--json")
        assert result.exit_code == 0, result.output
        assert [b["id"] for b in json.loads(result.stdout)] == [101, 102, 103]
        targets = [
            c.query.get("section") or c.query["folder_id"] for c in api.find("GET", "/bookmarks")
        ]
        assert targets == ["home", "archive", "5"]  # folder 6 never needed


class TestBookmarksAdd:
    def test_minimal(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks", BOOKMARK)
        result = invoke("bookmarks", "add", "https://example.com/a")
        assert result.exit_code == 0, result.output
        assert api.calls[0].body == {"url": "https://example.com/a"}
        assert "ID: 101" in result.stdout

    def test_all_options(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [FOLDER]})
        api.on("POST", "/bookmarks", BOOKMARK)
        result = invoke(
            "bookmarks", "add", "https://example.com/a",
            "--title", "T", "--description", "D", "-F", "Reading",
            "--tags", "a, b,", "--archive", "--no-canonicalize",
        )  # fmt: skip
        assert result.exit_code == 0, result.output
        assert api.find("POST", "/bookmarks")[0].body == {
            "url": "https://example.com/a",
            "title": "T",
            "description": "D",
            "folder_id": 5,
            "archived": True,
            "canonicalize": False,
            "tags": [{"name": "a"}, {"name": "b"}],
        }

    def test_from_stdin(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks", BOOKMARK)
        result = invoke("bookmarks", "add", "-", input="https://example.com/a\n")
        assert result.exit_code == 0
        assert api.calls[0].body["url"] == "https://example.com/a"

    @pytest.mark.parametrize("url", ["", "   "])
    def test_empty_url(self, api: FakeAPI, url: str) -> None:
        result = invoke("bookmarks", "add", url)
        assert result.exit_code == 2
        assert "No URL given" in result.stderr
        assert api.calls == []

    def test_json(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks", BOOKMARK)
        result = invoke("bookmarks", "add", "https://example.com/a", "--json")
        assert json.loads(result.stdout)["id"] == 101

    def test_error(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks", {"error": {"code": 400, "message": "Invalid URL"}}, status=400)
        result = invoke("bookmarks", "add", "nope")
        assert result.exit_code == 1
        assert "Invalid URL" in result.stderr


class TestBookmarksUpload:
    @staticmethod
    def part(name: str, value: str) -> bytes:
        return f'name="{name}"\r\n\r\n{value}\r\n'.encode()

    def test_markdown_file(self, api: FakeAPI, tmp_path: Path) -> None:
        f = tmp_path / "notes.md"
        f.write_bytes(b"# Notes\n\nbody")
        api.on("POST", "/bookmarks/upload", BOOKMARK)
        result = invoke("bookmarks", "upload", str(f))
        assert result.exit_code == 0, result.output
        body = api.calls[0].body
        assert b'name="file"; filename="notes.md"\r\nContent-Type: text/markdown' in body
        assert b"# Notes\n\nbody" in body
        assert b'name="folder_id"' not in body
        assert b'name="archived"' not in body
        assert "ID: 101" in result.stdout

    def test_folder_tags_and_json(self, api: FakeAPI, tmp_path: Path) -> None:
        f = tmp_path / "essay.TXT"
        f.write_bytes(b"text")
        api.on("GET", "/folders", {"folders": [FOLDER]})
        api.on("POST", "/bookmarks/upload", BOOKMARK)
        result = invoke("bookmarks", "upload", str(f), "-F", "Reading", "--tags", "a, b", "--json")
        assert result.exit_code == 0, result.output
        body = api.find("POST", "/bookmarks/upload")[0].body
        assert b"Content-Type: text/plain" in body
        assert self.part("folder_id", "5") in body
        assert self.part("tags", '[{"name": "a"}, {"name": "b"}]') in body
        assert json.loads(result.stdout)["id"] == 101

    def test_archive(self, api: FakeAPI, tmp_path: Path) -> None:
        f = tmp_path / "a.txt"
        f.write_bytes(b"x")
        api.on("POST", "/bookmarks/upload", BOOKMARK)
        assert invoke("bookmarks", "upload", str(f), "--archive").exit_code == 0
        assert self.part("archived", "1") in api.calls[0].body

    def test_stdin_with_filename(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks/upload", BOOKMARK)
        result = invoke("bookmarks", "upload", "-", "--filename", "clip.md", input="hello")
        assert result.exit_code == 0, result.output
        assert b'filename="clip.md"' in api.calls[0].body
        assert b"\r\n\r\nhello\r\n" in api.calls[0].body

    def test_content_type_overrides_extension(self, api: FakeAPI, tmp_path: Path) -> None:
        f = tmp_path / "README"
        f.write_bytes(b"x")
        api.on("POST", "/bookmarks/upload", BOOKMARK)
        result = invoke("bookmarks", "upload", str(f), "--content-type", "text/markdown")
        assert result.exit_code == 0, result.output
        assert b"Content-Type: text/markdown" in api.calls[0].body

    @pytest.mark.parametrize(
        ("args", "message"),
        [
            (["-"], "needs a name"),
            (["{missing}"], "Can't read"),
            (["{pdf}"], "Can't tell the type"),
            (["{txt}", "--content-type", "text/html"], "Unsupported content type"),
            (["{txt}", "--archive", "-F", "Reading"], "can't be combined"),
        ],
    )
    def test_bad_input_exits_2_before_any_request(
        self, args: list[str], message: str, tmp_path: Path
    ) -> None:
        # No api fixture: not logged in, so reaching the network would exit 1 instead.
        (tmp_path / "a.pdf").write_bytes(b"x")
        (tmp_path / "a.txt").write_bytes(b"x")
        paths = {
            "missing": tmp_path / "nope.md",
            "pdf": tmp_path / "a.pdf",
            "txt": tmp_path / "a.txt",
        }
        result = invoke("bookmarks", "upload", *[a.format(**paths) for a in args])
        assert result.exit_code == 2
        assert message in result.stderr

    def test_premium_hint(self, api: FakeAPI, tmp_path: Path) -> None:
        f = tmp_path / "a.txt"
        f.write_bytes(b"x")
        api.on(
            "POST",
            "/bookmarks/upload",
            {"error": {"code": 403, "message": "Premium required"}},
            status=403,
        )
        result = invoke("bookmarks", "upload", str(f))
        assert result.exit_code == 1
        assert "Premium" in result.stderr


class TestBookmarkActions:
    @pytest.mark.parametrize(
        ("command", "method", "path", "body", "done"),
        [
            ("archive", "POST", "/move", {"section": "archive"}, "Archived"),
            ("unarchive", "POST", "/move", {"section": "home"}, "Unarchived"),
            ("like", "POST", "/like", None, "Liked"),
            ("unlike", "DELETE", "/like", None, "Unliked"),
        ],
    )
    def test_bulk(
        self, api: FakeAPI, command: str, method: str, path: str, body: Any, done: str
    ) -> None:
        for bookmark_id in (1, 2):
            api.on(method, f"/bookmarks/{bookmark_id}{path}", BOOKMARK)
        result = invoke("bookmarks", command, "1", "2")
        assert result.exit_code == 0, result.output
        assert [(c.method, c.path, c.body) for c in api.calls] == [
            (method, f"/bookmarks/1{path}", body),
            (method, f"/bookmarks/2{path}", body),
        ]
        assert f"{done} 2/2: 2" in result.stdout

    def test_bulk_stops_at_first_error(self, api: FakeAPI) -> None:
        api.on(
            "POST",
            "/bookmarks/1/like",
            {"error": {"code": 400, "message": "Bookmark not found"}},
            status=400,
        )
        result = invoke("bookmarks", "like", "1", "2")
        assert result.exit_code == 1
        assert "Bookmark not found" in result.stderr
        assert len(api.calls) == 1

    @pytest.mark.parametrize(("old", "method"), [("star", "POST"), ("unstar", "DELETE")])
    def test_star_aliases(self, api: FakeAPI, old: str, method: str) -> None:
        api.on(method, "/bookmarks/1/like", BOOKMARK)
        result = invoke("bookmarks", old, "1")
        assert result.exit_code == 0, result.output
        assert api.calls[0].method == method
        assert "is now" in result.stderr

    def test_delete(self, api: FakeAPI) -> None:
        api.on("DELETE", "/bookmarks/1")
        result = invoke("bookmarks", "delete", "1", "--force")
        assert result.exit_code == 0
        assert "Deleted bookmark 1" in result.stdout

    def test_delete_dry_run_and_no_input(self, api: FakeAPI) -> None:
        assert "Would delete" in invoke("bookmarks", "delete", "1", "--dry-run").stdout
        assert invoke("--no-input", "bookmarks", "delete", "1").exit_code == 1
        assert api.calls == []

    def test_move_by_name(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [FOLDER]})
        api.on("POST", "/bookmarks/1/move", BOOKMARK)
        result = invoke("bookmarks", "move", "1", "-F", "reading")
        assert result.exit_code == 0, result.output
        assert api.find("POST", "/bookmarks/1/move")[0].body == {"section": "5"}

    def test_progress(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks/1", BOOKMARK)
        result = invoke("bookmarks", "progress", "1", "0.5")
        assert result.exit_code == 0
        assert api.calls[0].body["progress"]["percentage"] == 0.5
        assert isinstance(api.calls[0].body["progress"]["timestamp"], int)

    def test_progress_out_of_range(self, api: FakeAPI) -> None:
        assert invoke("bookmarks", "progress", "1", "1.5").exit_code == 2
        assert api.calls == []

    def test_edit(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks/1", BOOKMARK)
        result = invoke("bookmarks", "edit", "1", "--title", "New", "--description", "D")
        assert result.exit_code == 0
        assert api.calls[0].body == {"title": "New", "description": "D"}

    def test_edit_needs_a_change(self, api: FakeAPI) -> None:
        assert invoke("bookmarks", "edit", "1").exit_code == 2


class TestBookmarksTag:
    def test_add_and_remove_by_name(self, api: FakeAPI) -> None:
        api.on("GET", "/tags", {"tags": [TAG, TAG_2]})
        api.on(
            "POST",
            "/bookmarks/1/tags",
            {"tags": [TAG], "created_tags": [{"id": 9, "name": "new", "slug": "new", "count": 1}]},
        )
        result = invoke("bookmarks", "tag", "1", "--add", "new,python", "--remove", "INBOX")
        assert result.exit_code == 0, result.output
        assert api.find("POST", "/bookmarks/1/tags")[0].body == {
            "add_tags": [{"name": "new"}, {"name": "python"}],
            "remove_tags": [{"id": 8}],
        }
        assert "Created tags: new" in result.stdout
        assert "Tags on 1: Python" in result.stdout

    def test_remove_by_id(self, api: FakeAPI) -> None:
        api.on("GET", "/tags", {"tags": [TAG, TAG_2]})
        api.on("POST", "/bookmarks/1/tags", {"tags": [], "created_tags": []})
        invoke("bookmarks", "tag", "1", "--remove", "7")
        assert api.find("POST", "/bookmarks/1/tags")[0].body == {"remove_tags": [{"id": 7}]}

    def test_add_only_skips_tag_lookup(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks/1/tags", {"tags": [TAG], "created_tags": []})
        invoke("bookmarks", "tag", "1", "--add", "x")
        assert api.find("GET", "/tags") == []

    def test_unknown_tag(self, api: FakeAPI) -> None:
        api.on("GET", "/tags", {"tags": [TAG]})
        result = invoke("bookmarks", "tag", "1", "--remove", "ghost")
        assert result.exit_code == 1
        assert "Tag 'ghost' not found" in result.stderr
        assert api.find("POST", "/bookmarks/1/tags") == []

    def test_needs_a_change(self, api: FakeAPI) -> None:
        assert invoke("bookmarks", "tag", "1").exit_code == 2


class TestBookmarksText:
    def test_text(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks/1/parse", PARSED)
        result = invoke("bookmarks", "text", "1")
        assert result.exit_code == 0
        assert result.stdout == "Hi\n"
        assert api.calls[0].query == {}

    def test_html_keeps_brackets(self, api: FakeAPI) -> None:
        body = '<p>[bold]not markup[/bold] <a href="x">link</a></p>'
        api.on(
            "GET", "/bookmarks/1/parse", {**PARSED, "content": {**PARSED["content"], "body": body}}
        )
        result = invoke("bookmarks", "text", "1", "--html")
        assert result.stdout == body + "\n"

    def test_instaparser_key_from_env(self, api: FakeAPI, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("INSTAPAPER_INSTAPARSER_KEY", "ipk")
        api.on("GET", "/bookmarks/1/parse", PARSED)
        invoke("bookmarks", "text", "1")
        assert api.calls[0].query == {"instaparser_api_key": "ipk"}

    @pytest.mark.parametrize(("status", "hint"), [(402, "quota"), (403, "Instaparser key")])
    def test_parse_errors(self, api: FakeAPI, status: int, hint: str) -> None:
        api.on(
            "GET", "/bookmarks/1/parse", {"error": {"code": status, "message": "no"}}, status=status
        )
        result = invoke("bookmarks", "text", "1")
        assert result.exit_code == 1
        assert hint in result.stderr

    def test_no_body(self, api: FakeAPI) -> None:
        api.on(
            "GET", "/bookmarks/1/parse", {**PARSED, "content": {**PARSED["content"], "body": None}}
        )
        result = invoke("bookmarks", "text", "1")
        assert result.exit_code == 1
        assert "No text available" in result.stderr


class TestBookmarksSync:
    def test_json(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", {"bookmarks": [BOOKMARK], "total": 2, "deleted_ids": [55]})
        result = invoke("bookmarks", "sync", "--since", "1700000000", "--json")
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["since"] == 1700000000
        assert [b["id"] for b in data["bookmarks"]] == [101]
        assert data["deleted_ids"] == [55]
        assert isinstance(data["synced_at"], int)
        assert api.calls[0].query == {"since": "1700000000", "limit": "500", "offset": "0"}

    def test_iso_date_utc(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", {"bookmarks": [], "total": 0, "deleted_ids": []})
        invoke("bookmarks", "sync", "--since", "2023-11-14T22:13:20Z", "--json")
        assert api.calls[0].query["since"] == "1700000000"

    def test_plain(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks", {"bookmarks": [BOOKMARK], "total": 2, "deleted_ids": [55]})
        result = invoke("bookmarks", "sync", "--since", "1700000000", "--plain")
        assert result.stdout == "changed\t101\tA\thttps://example.com/a\ndeleted\t55\n"

    @pytest.mark.parametrize("since", ["yesterday", "0", "²", "٣"])
    def test_bad_since(self, api: FakeAPI, since: str) -> None:
        assert invoke("bookmarks", "sync", "--since", since).exit_code == 2
        assert api.calls == []


class TestFolders:
    def test_list_json_and_plain(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [FOLDER, FOLDER_2]})
        data = json.loads(invoke("folders", "list", "--json").stdout)
        assert [f["id"] for f in data] == [5, 6]
        plain = invoke("folders", "list", "--plain").stdout
        assert plain.splitlines()[0] == "5\tReading\treading\t1\t2\t0"

    def test_create(self, api: FakeAPI) -> None:
        api.on("POST", "/folders", FOLDER)
        result = invoke("folders", "create", "Reading")
        assert result.exit_code == 0
        assert api.calls[0].body == {"title": "Reading"}
        assert "ID: 5" in result.stdout

    def test_delete(self, api: FakeAPI) -> None:
        api.on("DELETE", "/folders/5")
        assert invoke("folders", "delete", "5", "--force").exit_code == 0
        assert api.calls[0].path == "/folders/5"

    def test_order(self, api: FakeAPI) -> None:
        api.on("POST", "/folders/reorder", {"folders": [FOLDER_2, FOLDER]})
        result = invoke("folders", "order", "6:1, 5:2")
        assert result.exit_code == 0, result.output
        assert api.calls[0].body == {
            "order": [{"folder_id": 6, "position": 1}, {"folder_id": 5, "position": 2}]
        }
        assert "Tech Stuff (6)" in result.stdout

    @pytest.mark.parametrize("order", ["5:0", "5", "a:b", ","])
    def test_order_invalid(self, api: FakeAPI, order: str) -> None:
        assert invoke("folders", "order", order).exit_code == 2
        assert api.calls == []


class TestTags:
    def test_list(self, api: FakeAPI) -> None:
        api.on("GET", "/tags", {"tags": [TAG, TAG_2]})
        data = json.loads(invoke("tags", "list", "--json").stdout)
        assert data == [TAG, TAG_2]
        assert invoke("tags", "list", "--plain").stdout.splitlines()[1] == "8\tinbox\tinbox\t1"

    def test_create(self, api: FakeAPI) -> None:
        api.on("POST", "/tags", TAG)
        result = invoke("tags", "create", "Python")
        assert result.exit_code == 0
        assert api.calls[0].body == {"name": "Python"}

    def test_rename_by_name(self, api: FakeAPI) -> None:
        api.on("GET", "/tags", {"tags": [TAG, TAG_2]})
        api.on("POST", "/tags/8", {**TAG_2, "name": "later"})
        result = invoke("tags", "rename", "inbox", "later")
        assert result.exit_code == 0, result.output
        assert api.find("POST", "/tags/8")[0].body == {"name": "later"}
        assert "Renamed tag 8 to later" in result.stdout


class TestHighlights:
    def test_list(self, api: FakeAPI) -> None:
        api.on("GET", "/bookmarks/101/highlights", {"highlights": [HIGHLIGHT]})
        result = invoke("highlights", "list", "101", "--plain")
        assert result.stdout == "9\tquote\t0\t\n"
        data = json.loads(invoke("highlights", "list", "101", "--json").stdout)
        assert data[0]["id"] == 9
        assert data[0]["note"] is None

    def test_create_with_note(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks/101/highlights", HIGHLIGHT)
        result = invoke("highlights", "create", "101", "quote", "--note", "why", "-p", "2")
        assert result.exit_code == 0, result.output
        assert api.calls[0].body == {"text": "quote", "position": 2, "note": "why"}

    def test_create_empty_text(self, api: FakeAPI) -> None:
        assert invoke("highlights", "create", "101", "  ").exit_code == 2
        assert api.calls == []

    def test_delete(self, api: FakeAPI) -> None:
        api.on("DELETE", "/highlights/9")
        result = invoke("highlights", "delete", "101", "9", "--force")
        assert result.exit_code == 0
        assert api.calls[0].path == "/highlights/9"


class TestBracketsArePrintedLiterally:
    """Titles, tags, filenames and server messages print as-is, never as Rich markup."""

    CLOSING = "Why [/b] matters"  # Rich raises MarkupError on a stray closing tag
    TAGLIKE = "[pdf] Report"  # Rich would drop "[pdf]" as an unknown style

    @pytest.fixture(autouse=True)
    def wide(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("COLUMNS", "200")  # keep table cells on one line

    def test_add(self, api: FakeAPI) -> None:
        api.on("POST", "/bookmarks", {**BOOKMARK, "title": self.CLOSING})
        result = invoke("bookmarks", "add", "https://example.com/a")
        assert result.exit_code == 0, result.output
        assert f"Added: {self.CLOSING}" in result.stdout

    def test_upload(self, api: FakeAPI, tmp_path: Path) -> None:
        api.on("POST", "/bookmarks/upload", {**BOOKMARK, "title": self.TAGLIKE})
        path = tmp_path / "notes.md"
        path.write_text("# hi")
        result = invoke("bookmarks", "upload", str(path))
        assert result.exit_code == 0, result.output
        assert f"Uploaded: {self.TAGLIKE}" in result.stdout

    def test_list_table(self, api: FakeAPI) -> None:
        tagged = {**BOOKMARK, "title": self.TAGLIKE, "tags": [{**TAG, "name": "[/x]"}]}
        api.on("GET", "/bookmarks", page(tagged, {**BOOKMARK_2, "title": self.CLOSING}))
        result = invoke("bookmarks", "list")
        assert result.exit_code == 0, result.output
        for text in (self.TAGLIKE, self.CLOSING, "[/x]"):
            assert text in result.stdout

    def test_bookmark_tags(self, api: FakeAPI) -> None:
        bracketed = {**TAG, "name": "[/x]"}
        api.on("POST", "/bookmarks/1/tags", {"tags": [bracketed], "created_tags": [bracketed]})
        result = invoke("bookmarks", "tag", "1", "--add", "[/x]")
        assert result.exit_code == 0, result.output
        assert "Created tags: [/x]" in result.stdout
        assert "Tags on 1: [/x]" in result.stdout

    def test_folders_table(self, api: FakeAPI) -> None:
        api.on("GET", "/folders", {"folders": [{**FOLDER, "title": self.TAGLIKE}]})
        result = invoke("folders", "list")
        assert result.exit_code == 0, result.output
        assert self.TAGLIKE in result.stdout

    def test_tags(self, api: FakeAPI) -> None:
        bracketed = {**TAG, "name": "[/x]", "slug": "[/x]"}
        api.on("POST", "/tags", bracketed)
        api.on("GET", "/tags", {"tags": [bracketed]})
        api.on("POST", "/tags/7", {**bracketed, "name": self.CLOSING})

        created = invoke("tags", "create", "[/x]")
        assert created.exit_code == 0, created.output
        assert "Created tag: [/x]" in created.stdout
        listed = invoke("tags", "list")
        assert listed.exit_code == 0, listed.output
        assert "[/x]" in listed.stdout
        renamed = invoke("tags", "rename", "7", self.CLOSING)
        assert renamed.exit_code == 0, renamed.output
        assert f"Renamed tag 7 to {self.CLOSING}" in renamed.stdout

    def test_highlights_table(self, api: FakeAPI) -> None:
        api.on(
            "GET",
            "/bookmarks/101/highlights",
            {"highlights": [{**HIGHLIGHT, "text": self.CLOSING, "note": self.TAGLIKE}]},
        )
        result = invoke("highlights", "list", "101")
        assert result.exit_code == 0, result.output
        assert self.CLOSING in result.stdout
        assert self.TAGLIKE in result.stdout

    def test_server_error_message(self, api: FakeAPI) -> None:
        message = "Bad [/x] request [red]"
        api.on("POST", "/bookmarks", {"error": {"code": 400, "message": message}}, status=400)
        result = invoke("bookmarks", "add", "https://example.com/a")
        assert result.exit_code == 1
        assert message in result.stderr

    def test_install_hint_keeps_extra_name(
        self, api: FakeAPI, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        api.on("GET", "/me", ME)
        monkeypatch.setattr(cli, "_keyring_available", lambda: False)
        result = invoke("login", "--keyring", "--token-stdin", input="t\n")
        assert "instapyper[keyring]" in result.stderr

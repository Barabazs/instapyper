"""CLI for Instapaper using typer."""

from __future__ import annotations

import json
import os
import signal
import sys
import tempfile
from pathlib import Path
from typing import Annotated

try:
    import typer
    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table
except ImportError:
    print(
        "CLI dependencies not installed. Install with:\n  pip install instapyper[cli]",
        file=sys.stderr,
    )
    sys.exit(1)


import time
import warnings
from dataclasses import asdict
from datetime import datetime
from typing import TYPE_CHECKING, Any

from instapaper import (
    AuthenticationError,
    Instapaper,
    InstapaperError,
    PermissionDeniedError,
    QuotaExceededError,
)

from . import __version__
from .text import html_to_text
from .xauth import XAUTH_SHUTDOWN, xauth_access_token

if TYPE_CHECKING:
    from collections.abc import Callable

    from instapaper import Bookmark, Folder, Highlight, Tag


def _handle_sigint(signum: int, frame: object) -> None:
    """Handle Ctrl-C gracefully."""
    # Print newline to avoid clobbering spinner output
    print()
    raise SystemExit(130)  # Standard exit code for SIGINT


# Register signal handler for clean Ctrl-C handling
signal.signal(signal.SIGINT, _handle_sigint)

# Global state for flags
_no_input: bool = False
_verbose: bool = False
_debug: bool = False
_quiet: bool = False
_no_color: bool = False
_pager: bool = True
_timeout: int = 30
_config_path: Path | None = None


def make_console(stderr: bool = False) -> Console:
    """Create a Console with NO_COLOR/TERM/--no-color detection.

    Disables color when:
    - NO_COLOR env var is set
    - TERM=dumb
    - --no-color flag is set
    - Output is not a TTY
    """
    force_terminal = None
    no_color = os.environ.get("NO_COLOR") is not None or _no_color
    dumb_term = os.environ.get("TERM") == "dumb"
    if no_color or dumb_term:
        force_terminal = False
    return Console(stderr=stderr, force_terminal=force_terminal, no_color=no_color)


def version_callback(value: bool) -> None:
    """Print version and exit."""
    if value:
        console.print(f"instapyper {__version__}")
        raise typer.Exit()


def get_no_input() -> bool:
    """Check if --no-input mode is active."""
    return _no_input


app = typer.Typer(
    name="instapyper",
    help="CLI for Instapaper - manage your bookmarks from the command line.",
    no_args_is_help=True,
)
bookmarks_app = typer.Typer(help="Manage bookmarks")
folders_app = typer.Typer(help="Manage folders")
highlights_app = typer.Typer(help="Manage highlights")
tags_app = typer.Typer(help="Manage tags")

app.add_typer(bookmarks_app, name="bookmarks")
app.add_typer(folders_app, name="folders")
app.add_typer(highlights_app, name="highlights")
app.add_typer(tags_app, name="tags")


@app.command(
    "completion",
    help="""Generate shell completion script.

Prints a shell completion script to stdout. Redirect to a file or eval directly.

Examples:
  # Bash (add to ~/.bashrc)
  instapyper completion bash >> ~/.bashrc

  # Zsh (add to ~/.zshrc)
  instapyper completion zsh >> ~/.zshrc

  # Fish
  instapyper completion fish > ~/.config/fish/completions/instapyper.fish

  # PowerShell
  instapyper completion powershell >> $PROFILE
""",
)
def completion(
    shell: Annotated[
        str,
        typer.Argument(help="Shell type: bash, zsh, fish, or powershell"),
    ],
) -> None:
    """Generate shell completion script."""
    import subprocess

    shell_lower = shell.lower()
    valid_shells = ["bash", "zsh", "fish", "powershell"]

    if shell_lower not in valid_shells:
        error_with_hint(
            f"Unknown shell: {shell}",
            f"Supported shells: {', '.join(valid_shells)}",
        )
        raise typer.Exit(2) from None

    # Use typer's built-in completion generation
    try:
        result = subprocess.run(
            [sys.executable, "-m", "typer", "instapyper.cli", "utils", "complete", shell_lower],
            capture_output=True,
            text=True,
            check=True,
        )
        print(result.stdout)
    except subprocess.CalledProcessError:
        # Fallback: provide manual instructions
        console.print(f"[yellow]Could not auto-generate completion for {escape(shell)}.[/yellow]")
        console.print("\nTo enable completion, run:")
        if shell_lower == "bash":
            console.print('  eval "$(instapyper --install-completion bash)"')
        elif shell_lower == "zsh":
            console.print('  eval "$(instapyper --install-completion zsh)"')
        elif shell_lower == "fish":
            console.print("  instapyper --install-completion fish")
        elif shell_lower == "powershell":
            console.print("  instapyper --install-completion powershell")


console = make_console()


@app.callback()
def main(
    version: Annotated[
        bool | None,
        typer.Option("--version", callback=version_callback, is_eager=True, help="Show version"),
    ] = None,
    config: Annotated[
        Path | None,
        typer.Option("--config", "-c", help="Config file path"),
    ] = None,
    no_input: Annotated[
        bool,
        typer.Option("--no-input", help="Disable interactive prompts, fail if input needed"),
    ] = False,
    verbose: Annotated[
        bool,
        typer.Option("--verbose", help="Show verbose output"),
    ] = False,
    debug: Annotated[
        bool,
        typer.Option("--debug", "-d", help="Show stack traces on errors"),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress non-essential output"),
    ] = False,
    no_color: Annotated[
        bool,
        typer.Option("--no-color", help="Disable colored output"),
    ] = False,
    no_pager: Annotated[
        bool,
        typer.Option("--no-pager", help="Disable pager for long output"),
    ] = False,
    timeout: Annotated[
        int,
        typer.Option("--timeout", help="Network timeout in seconds"),
    ] = 30,
) -> None:
    """Instapyper - CLI for Instapaper.

    Manage your Instapaper bookmarks from the command line.

    \b
    Environment variables:
      INSTAPAPER_ACCESS_TOKEN     Access token (overrides the stored one)
      INSTAPAPER_INSTAPARSER_KEY  Instaparser key, for 'bookmarks text' on others' accounts
      INSTAPAPER_CONSUMER_KEY     Consumer key, only for 'login --password'
      INSTAPAPER_CONSUMER_SECRET  Consumer secret, only for 'login --password'

    \b
    Shell completion: Run 'instapyper completion <shell>' to generate.
    Documentation: https://github.com/Barabazs/instapyper
    Report issues: https://github.com/Barabazs/instapyper/issues
    """
    global \
        _no_input, \
        _verbose, \
        _debug, \
        _quiet, \
        _no_color, \
        _pager, \
        _timeout, \
        _config_path, \
        console, \
        err_console
    _no_input = no_input
    _verbose = verbose
    _debug = debug
    _quiet = quiet
    _no_color = no_color
    _pager = not no_pager
    _timeout = timeout
    _config_path = config
    # Recreate consoles with updated color settings
    if no_color:
        console = make_console()
        err_console = make_console(stderr=True)


err_console = make_console(stderr=True)


def get_verbose() -> bool:
    """Check if --verbose mode is active."""
    return _verbose


def get_debug() -> bool:
    """Check if --debug mode is active."""
    return _debug


def get_quiet() -> bool:
    """Check if --quiet mode is active."""
    return _quiet


def get_timeout() -> int:
    """Get network timeout in seconds."""
    return _timeout


def get_pager() -> bool:
    """Check if pager is enabled."""
    return _pager


def print_with_pager(renderable: object, item_count: int, threshold: int = 25) -> None:
    """Print output, using pager if item count exceeds threshold and output is a TTY.

    Args:
        renderable: Rich renderable object (table, text, etc.)
        item_count: Number of items being displayed (for threshold comparison)
        threshold: Number of items that triggers pager
    """
    if _pager and sys.stdout.isatty() and item_count > threshold:
        with console.pager(styles=True):
            console.print(renderable)
    else:
        console.print(renderable)


# These helpers print their text literally, never as Rich markup: titles, tags, filenames and
# server messages can contain square brackets ("[pdf] Report", "Why [/b] matters"), which Rich
# would otherwise swallow or fail on with a MarkupError.


def verbose_print(message: str) -> None:
    """Print message only in verbose mode."""
    if _verbose:
        console.print(message, style="dim", markup=False)


def debug_print(message: str) -> None:
    """Print message only in debug mode."""
    if _debug:
        err_console.print(f"DEBUG: {message}", markup=False)


def quiet_print(message: str, style: str | None = None) -> None:
    """Print message unless in quiet mode."""
    if not _quiet:
        console.print(message, style=style, markup=False)


def error_with_hint(error: str, hint: str | None = None) -> None:
    """Print an error message with an optional hint."""
    err_console.print(error, style="red", markup=False)
    if hint:
        err_console.print(f"Hint: {hint}", markup=False)


def handle_error(e: InstapaperError, hint: str | None = None) -> None:
    """Handle an InstapaperError, showing stack trace in debug mode."""
    if _debug:
        import traceback

        err_console.print("DEBUG: Stack trace:")
        err_console.print(traceback.format_exc(), markup=False)
    error_with_hint(str(e), hint)


def get_config_path() -> Path:
    """Get the config file path, respecting --config flag and XDG_CONFIG_HOME."""
    if _config_path is not None:
        return _config_path
    config_home = os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))
    return Path(config_home) / "instapyper" / "config.json"


def load_config() -> dict:
    """Load config from file."""
    config_path = get_config_path()
    if config_path.exists():
        return json.loads(config_path.read_text())
    return {}


def save_config(config: dict) -> None:
    """Save config to file."""
    config_path = get_config_path()
    config_path.parent.mkdir(parents=True, exist_ok=True)
    # The file holds a bearer token that doesn't expire, so it must never be readable by others,
    # not even briefly. mkstemp creates the temp file 0600 before anything is written, and the
    # rename swaps it in atomically: an existing 0644 file from an older version is replaced,
    # not written into, and a crash can't leave a truncated config behind.
    fd, tmp_name = tempfile.mkstemp(dir=config_path.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(config, indent=2))
        os.replace(tmp_name, config_path)
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise


# Keyring support
KEYRING_SERVICE = "instapyper"


def _keyring_available() -> bool:
    """Check if keyring is installed."""
    try:
        import keyring  # noqa: F401

        return True
    except ImportError:
        return False


def _get_from_keyring(key: str) -> str | None:
    """Get a value from system keyring."""
    if not _keyring_available():
        return None
    import keyring

    return keyring.get_password(KEYRING_SERVICE, key)


def _set_in_keyring(key: str, value: str) -> bool:
    """Store a value in system keyring. Returns True on success."""
    if not _keyring_available():
        return False
    import keyring

    keyring.set_password(KEYRING_SERVICE, key, value)
    return True


def _delete_from_keyring(key: str) -> None:
    """Delete a value from system keyring."""
    if not _keyring_available():
        return
    import contextlib

    import keyring
    import keyring.errors

    with contextlib.suppress(keyring.errors.PasswordDeleteError):
        keyring.delete_password(KEYRING_SERVICE, key)


# Credentials. An access token is all the API needs. "oauth_token" is what a v1 login stored;
# Instapaper accepts it as a v2 bearer token, so it is still read, but never written.
TOKEN_KEY = "access_token"
LEGACY_TOKEN_KEYS = ("oauth_token", "oauth_token_secret")
TOKEN_ENV = "INSTAPAPER_ACCESS_TOKEN"
INSTAPARSER_ENV = "INSTAPAPER_INSTAPARSER_KEY"
TOKEN_PAGE = "https://www.instapaper.com/developers/applications"


def get_access_token() -> str | None:
    """Find the access token.

    Lookup order:
    1. INSTAPAPER_ACCESS_TOKEN environment variable
    2. Config file: access_token, then the legacy oauth_token
    3. System keyring (if available): access_token, then the legacy oauth_token
    """
    token = os.environ.get(TOKEN_ENV)
    if token:
        return token
    config = load_config()
    return (
        config.get(TOKEN_KEY)
        or config.get("oauth_token")
        or _get_from_keyring(TOKEN_KEY)
        or _get_from_keyring("oauth_token")
    )


def get_client() -> Instapaper:
    """Get an authenticated Instapaper client."""
    token = get_access_token()
    if not token:
        error_with_hint(
            "Not logged in.",
            f"Run 'instapyper login', or set {TOKEN_ENV}.",
        )
        raise typer.Exit(1) from None
    return Instapaper(token, timeout=_timeout)


def _store_token(token: str, use_keyring: bool, extra: dict[str, str]) -> str:
    """Save the token (and any extra keys) and drop legacy tokens. Returns where it went."""
    if use_keyring:
        if not _keyring_available():
            error_with_hint(
                "Keyring not available.",
                "Install with: pip install instapyper[keyring]",
            )
            raise typer.Exit(1) from None
        for key, value in extra.items():
            _set_in_keyring(key, value)
        _set_in_keyring(TOKEN_KEY, token)
        for key in LEGACY_TOKEN_KEYS:
            _delete_from_keyring(key)
        # A token left in the config file would shadow the keyring one.
        if get_config_path().exists():
            config = load_config()
            if any(key in config for key in (TOKEN_KEY, *LEGACY_TOKEN_KEYS)):
                for key in (TOKEN_KEY, *LEGACY_TOKEN_KEYS):
                    config.pop(key, None)
                save_config(config)
        return "system keyring"

    config = load_config()
    config.update(extra)
    config[TOKEN_KEY] = token
    for key in LEGACY_TOKEN_KEYS:
        config.pop(key, None)
    save_config(config)
    return str(get_config_path())


def _read_secret_file(path: Path, what: str) -> str:
    if not path.exists():
        error_with_hint(f"{what} file not found: {path}", "Check the file path is correct.")
        raise typer.Exit(1) from None
    try:
        value = path.read_text().strip()
    except (OSError, UnicodeDecodeError) as e:
        error_with_hint(f"Can't read {what.lower()} file {path}: {e}")
        raise typer.Exit(1) from None
    if not value:
        error_with_hint(f"{what} file is empty: {path}")
        raise typer.Exit(1) from None
    return value


def _resolve_folder(client: Instapaper, folder_str: str) -> int:
    """Resolve a folder ID, name, or slug to its ID.

    Raises:
        typer.Exit: If the folder is not found by name/slug
    """
    if folder_str.isdigit():
        return int(folder_str)

    with err_console.status("Looking up folder..."):
        folders = client.folders.list()

    folder_lower = folder_str.lower()
    for f in folders:
        if f.title.lower() == folder_lower or f.slug.lower() == folder_lower:
            return f.id

    error_with_hint(
        f"Folder '{folder_str}' not found",
        "Check folder names with 'instapyper folders list'",
    )
    raise typer.Exit(1) from None


def _resolve_tag_ids(client: Instapaper, refs: list[str]) -> list[int]:
    """Resolve tag IDs, names, or slugs to tag IDs."""
    tags = client.tags.list()
    ids: list[int] = []
    for ref in refs:
        ref_lower = ref.lower()
        match = next(
            (
                t
                for t in tags
                if str(t.id) == ref or t.name.lower() == ref_lower or t.slug.lower() == ref_lower
            ),
            None,
        )
        if match is None:
            error_with_hint(f"Tag '{ref}' not found", "Check tag names with 'instapyper tags list'")
            raise typer.Exit(1) from None
        ids.append(match.id)
    return ids


def _split_csv(value: str | None) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()] if value else []


def _print_json(data: Any) -> None:
    print(json.dumps(data))


def _bookmark_json(b: Bookmark) -> dict:
    return asdict(b)


def _tsv(value: object) -> str:
    """Make a value safe for one tab-separated field."""
    return ("" if value is None else str(value)).replace("\t", " ").replace("\n", " ")


def _truncate(text: str | None, width: int) -> str:
    text = text or ""
    return text[:width] + "..." if len(text) > width else text


def _bulk(
    bookmark_ids: list[int],
    action: Callable[[int], object],
    done: str,
    hint: str | None = None,
    suffix: str = "",
) -> None:
    """Apply an action to each bookmark, reporting progress. Stops at the first error."""
    total = len(bookmark_ids)
    for i, bookmark_id in enumerate(bookmark_ids, 1):
        try:
            action(bookmark_id)
        except InstapaperError as e:
            handle_error(e, hint)
            raise typer.Exit(1) from None
        if total > 1:
            quiet_print(f"{done} {i}/{total}: {bookmark_id}{suffix}")
        else:
            quiet_print(f"{done} bookmark {bookmark_id}{suffix}")


@app.command(
    help=f"""Authenticate with Instapaper and store the access token.

Generate a personal access token on your application's page:
{TOKEN_PAGE}

Examples:
  instapyper login                          # paste a personal access token
  instapyper login --token-stdin < token.txt
  instapyper login --keyring                # store in system keyring instead of config file

Username and password (xAuth) still work until {XAUTH_SHUTDOWN}:
  instapyper login --password
  instapyper login --username user@example.com --password-stdin < password.txt
""",
)
def login(
    token_file: Annotated[
        Path | None,
        typer.Option("--token-file", help="Read the access token from a file"),
    ] = None,
    token_stdin: Annotated[
        bool,
        typer.Option("--token-stdin", help="Read the access token from stdin"),
    ] = False,
    password_mode: Annotated[
        bool,
        typer.Option(
            "--password", help=f"Log in with username and password (until {XAUTH_SHUTDOWN})"
        ),
    ] = False,
    username_opt: Annotated[
        str | None,
        typer.Option("--username", "-u", help="Instapaper username/email (implies --password)"),
    ] = None,
    password_file: Annotated[
        Path | None,
        typer.Option("--password-file", help="Read password from file (implies --password)"),
    ] = None,
    password_stdin: Annotated[
        bool,
        typer.Option("--password-stdin", help="Read password from stdin (implies --password)"),
    ] = False,
    consumer_key_file: Annotated[
        Path | None,
        typer.Option("--consumer-key-file", help="Read consumer key from file (with --password)"),
    ] = None,
    consumer_secret_file: Annotated[
        Path | None,
        typer.Option(
            "--consumer-secret-file", help="Read consumer secret from file (with --password)"
        ),
    ] = None,
    use_keyring: Annotated[
        bool,
        typer.Option("--keyring", help="Store the token in system keyring instead of config file"),
    ] = False,
) -> None:
    """Authenticate with Instapaper and store the access token."""
    use_xauth = bool(
        password_mode
        or username_opt
        or password_file
        or password_stdin
        or consumer_key_file
        or consumer_secret_file
    )
    if use_xauth and (token_file or token_stdin):
        error_with_hint(
            "Choose either an access token or a username and password, not both.",
            "Drop --token-file/--token-stdin, or the --password options.",
        )
        raise typer.Exit(2) from None

    extra: dict[str, str] = {}
    if use_xauth:
        token, extra = _xauth_login(
            username_opt, password_file, password_stdin, consumer_key_file, consumer_secret_file
        )
    else:
        token = _read_token(token_file, token_stdin)
    if not token:
        error_with_hint("No access token given.", f"Generate one at {TOKEN_PAGE}")
        raise typer.Exit(1) from None

    client = Instapaper(token, timeout=_timeout)
    try:
        with err_console.status("Checking access token..."):
            user = client.me()
    except AuthenticationError:
        error_with_hint(
            "Access token rejected.",
            f"Generate a new one at {TOKEN_PAGE}",
        )
        raise typer.Exit(1) from None
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    where = _store_token(token, use_keyring, extra)
    quiet_print(f"Logged in as {user.username}")
    quiet_print(f"Credentials saved to {where}")


def _read_token(token_file: Path | None, token_stdin: bool) -> str:
    if token_stdin:
        token = sys.stdin.read().strip()
        if not token:
            error_with_hint("No access token provided on stdin.")
            raise typer.Exit(1) from None
        return token
    if token_file:
        return _read_secret_file(token_file, "Token")
    if get_no_input():
        error_with_hint(
            "Cannot prompt for an access token with --no-input.",
            f"Use --token-file or --token-stdin, or set {TOKEN_ENV}.",
        )
        raise typer.Exit(1) from None
    err_console.print(f"Generate a personal access token at {TOKEN_PAGE}")
    return typer.prompt("Access token", hide_input=True).strip()


def _xauth_login(
    username_opt: str | None,
    password_file: Path | None,
    password_stdin: bool,
    consumer_key_file: Path | None,
    consumer_secret_file: Path | None,
) -> tuple[str, dict[str, str]]:
    """Exchange username and password for a token. Returns the token and keys to store."""
    config = load_config()
    consumer_key = os.environ.get("INSTAPAPER_CONSUMER_KEY") or config.get("consumer_key")
    consumer_secret = os.environ.get("INSTAPAPER_CONSUMER_SECRET") or config.get("consumer_secret")
    consumer_key = consumer_key or _get_from_keyring("consumer_key")
    consumer_secret = consumer_secret or _get_from_keyring("consumer_secret")
    if consumer_key_file:
        consumer_key = _read_secret_file(consumer_key_file, "Consumer key")
    if consumer_secret_file:
        consumer_secret = _read_secret_file(consumer_secret_file, "Consumer secret")

    if (not consumer_key or not consumer_secret) and get_no_input():
        error_with_hint(
            "Cannot prompt for credentials with --no-input.",
            "Set INSTAPAPER_CONSUMER_KEY/INSTAPAPER_CONSUMER_SECRET env vars, "
            "or use --consumer-key-file/--consumer-secret-file.",
        )
        raise typer.Exit(1) from None

    username = username_opt
    if not username:
        if get_no_input():
            error_with_hint(
                "Cannot prompt for username with --no-input.",
                "Use --username to specify the username.",
            )
            raise typer.Exit(1) from None
        username = typer.prompt("Instapaper username/email")

    if password_stdin:
        password = sys.stdin.read().strip()
        if not password:
            error_with_hint("No password provided on stdin.")
            raise typer.Exit(1) from None
    elif password_file:
        password = _read_secret_file(password_file, "Password")
    else:
        if get_no_input():
            error_with_hint(
                "Cannot prompt for password with --no-input.",
                "Use --password-file or --password-stdin.",
            )
            raise typer.Exit(1) from None
        password = typer.prompt("Instapaper password", hide_input=True)

    if not consumer_key:
        consumer_key = typer.prompt("Consumer key")
    if not consumer_secret:
        consumer_secret = typer.prompt("Consumer secret", hide_input=True)

    try:
        with err_console.status("Authenticating..."), warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            token = xauth_access_token(
                consumer_key, consumer_secret, username, password, timeout=_timeout
            )
    except AuthenticationError as e:
        hint = "Check your username/email and password."
        if e.status == 403:
            hint = (
                "Check your username/email and password, and that your consumer key "
                "is enabled for xAuth."
            )
        error_with_hint(f"Authentication failed: {e}", hint)
        raise typer.Exit(1) from None
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    err_console.print(
        f"[yellow]Username and password login stops working on {XAUTH_SHUTDOWN}. "
        f"Your token keeps working after that.[/yellow]"
    )
    return token, {"consumer_key": consumer_key, "consumer_secret": consumer_secret}


@app.command(
    help="""Remove stored credentials.

Clears the access token from both the config file and system keyring (if available).

Examples:
  instapyper logout
  instapyper logout --force
""",
)
def logout(
    force: Annotated[
        bool, typer.Option("--force", "-f", "--yes", "-y", help="Skip confirmation prompt")
    ] = False,
) -> None:
    """Remove stored credentials."""
    token_keys = (TOKEN_KEY, *LEGACY_TOKEN_KEYS)
    config_path = get_config_path()
    has_config = config_path.exists()
    has_keyring = any(_get_from_keyring(key) is not None for key in (TOKEN_KEY, "oauth_token"))

    if not has_config and not has_keyring:
        quiet_print("No credentials stored.")
        return

    if not force:
        if get_no_input():
            error_with_hint(
                "Cannot confirm logout with --no-input.",
                "Use --force to skip confirmation.",
            )
            raise typer.Exit(1) from None
        if not typer.confirm("Remove stored credentials?"):
            console.print("Cancelled")
            raise typer.Exit(0) from None

    # Remove tokens from the config file (keep consumer keys)
    if has_config:
        config = load_config()
        for key in token_keys:
            config.pop(key, None)
        save_config(config)

    for key in token_keys:
        _delete_from_keyring(key)

    quiet_print("Logged out successfully")
    if os.environ.get(TOKEN_ENV):
        err_console.print(f"Note: {TOKEN_ENV} is still set in your environment.")


@app.command(
    help="""Show current user info.

Examples:
  instapyper user
""",
)
def user() -> None:
    """Show current user info."""
    client = get_client()
    try:
        with err_console.status("Fetching user info..."):
            me = client.me()
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None
    console.print(f"User ID: {me.id}")
    console.print(f"Username: {me.username}", markup=False)
    if me.premium is None:
        premium = "[dim]Unknown[/dim]"
    else:
        premium = "[green]Yes[/green]" if me.premium else "[yellow]No[/yellow]"
    console.print(f"Premium: {premium}")


# Bookmark commands

_SECTIONS = ("home", "archive", "liked")
_LEGACY_SECTIONS = {"unread": "home", "starred": "liked"}


def _resolve_list_target(client: Instapaper, folder: str) -> tuple[dict[str, Any], str]:
    """Map --folder to list() arguments and a label for the table title."""
    key = folder.lower()
    if key in _LEGACY_SECTIONS:
        new = _LEGACY_SECTIONS[key]
        err_console.print(
            f"[yellow]'{folder}' is now called '{new}'. "
            f"The old name stops working in a future release.[/yellow]"
        )
        key = new
    if key in _SECTIONS:
        return {"section": key}, key
    return {"folder_id": _resolve_folder(client, folder)}, folder


def _collect(
    client: Instapaper, limit: int, seen: set[int] | None = None, **target: Any
) -> list[Bookmark]:
    """Fetch up to `limit` bookmarks (0 = all) from one section, skipping IDs in `seen`."""
    page_size = 500 if limit == 0 else min(limit, 500)
    found: list[Bookmark] = []
    for b in client.bookmarks.iterate(page_size=page_size, **target):
        if seen is not None:
            if b.id in seen:
                continue
            seen.add(b.id)
        found.append(b)
        if limit and len(found) >= limit:
            break
    return found


def _print_bookmarks(
    bookmarks: list[Bookmark], title: str, json_output: bool, plain_output: bool
) -> None:
    if json_output:
        _print_json([_bookmark_json(b) for b in bookmarks])
        return

    if plain_output:
        # Tab-separated: ID, title, url, liked, progress, tags
        for b in bookmarks:
            liked = "1" if b.liked else "0"
            tags = ",".join(t.name for t in b.tags)
            print(
                f"{b.id}\t{_tsv(b.title)}\t{_tsv(b.url)}\t{liked}\t"
                f"{b.progress.percentage}\t{_tsv(tags)}"
            )
        return

    if not bookmarks:
        console.print("[dim]No bookmarks found.[/dim]")
        return

    table = Table(title=escape(title))
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Title", style="white", max_width=50)
    table.add_column("♥", style="red", justify="center")
    table.add_column("Progress", justify="right")
    table.add_column("Tags", style="dim", max_width=30)

    for b in bookmarks:
        liked = "♥" if b.liked else ""
        progress = f"{b.progress.percentage:.0%}" if b.progress.percentage > 0 else ""
        tags = _truncate(",".join(t.name for t in b.tags), 30)
        title_cell = escape(_truncate(b.title or b.url, 50))
        table.add_row(str(b.id), title_cell, liked, progress, escape(tags))

    print_with_pager(table, len(bookmarks))


@bookmarks_app.command(
    "list",
    help="""List bookmarks.

--folder takes home (the default), archive, liked, or a folder name or ID.

Examples:
  instapyper bookmarks list
  instapyper bookmarks list -F archive
  instapyper bookmarks list -F liked --limit 100
  instapyper bookmarks list --tag tech
  instapyper bookmarks list --all --limit 0 --json  # every bookmark in the account
  instapyper bookmarks list --json | jq '.[].title'
""",
)
def bookmarks_list(
    folder: Annotated[
        str | None,
        typer.Option("--folder", "-F", help="home, archive, liked, or a folder name or ID"),
    ] = None,
    all_folders: Annotated[
        bool, typer.Option("--all", "-a", help="List from home, archive and every folder")
    ] = False,
    limit: Annotated[
        int, typer.Option("--limit", "-l", min=0, help="Max bookmarks to show (0 = no limit)")
    ] = 25,
    tag: Annotated[str | None, typer.Option("--tag", help="List bookmarks with this tag")] = None,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
    plain_output: Annotated[
        bool, typer.Option("--plain", "-p", help="Plain tab-separated output")
    ] = False,
) -> None:
    if tag and (folder or all_folders):
        error_with_hint(
            "--tag can't be combined with --folder or --all.",
            "A tag lists matching bookmarks from every folder already.",
        )
        raise typer.Exit(2) from None
    if folder and all_folders:
        error_with_hint("--folder can't be combined with --all.")
        raise typer.Exit(2) from None

    client = get_client()
    try:
        if all_folders:
            with err_console.status("Fetching bookmarks from all folders..."):
                seen: set[int] = set()
                bookmarks: list[Bookmark] = []
                targets: list[dict[str, Any]] = [{"section": "home"}, {"section": "archive"}]
                targets += [{"folder_id": f.id} for f in client.folders.list()]
                for target in targets:
                    remaining = 0 if limit == 0 else limit - len(bookmarks)
                    if limit and remaining <= 0:
                        break
                    bookmarks += _collect(client, remaining, seen, **target)
            label = "all folders"
        elif tag:
            with err_console.status("Fetching bookmarks..."):
                bookmarks = _collect(client, limit, tag=tag)
            label = f"tag: {tag}"
        else:
            target, label = _resolve_list_target(client, folder or "home")
            with err_console.status("Fetching bookmarks..."):
                bookmarks = _collect(client, limit, **target)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    _print_bookmarks(bookmarks, f"Bookmarks ({label})", json_output, plain_output)


@bookmarks_app.command(
    "add",
    help="""Add a new bookmark.

Examples:
  instapyper bookmarks add https://example.com
  instapyper bookmarks add https://example.com --title "My Article"
  instapyper bookmarks add https://example.com --tags "tech,ai" -F Reading
  instapyper bookmarks add https://example.com --archive
  echo "https://example.com" | instapyper bookmarks add -
  instapyper bookmarks add -- -weird-url.com  # use -- for URLs starting with -
""",
)
def bookmarks_add(
    url: Annotated[str, typer.Argument(help="URL to bookmark (use '-' to read from stdin)")],
    title: Annotated[str | None, typer.Option("--title", "-t", help="Bookmark title")] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="Short description")
    ] = None,
    folder: Annotated[str | None, typer.Option("--folder", "-F", help="Folder ID or name")] = None,
    tags: Annotated[str | None, typer.Option("--tags", help="Comma-separated tags")] = None,
    archive: Annotated[
        bool, typer.Option("--archive", help="Save straight to the archive")
    ] = False,
    no_canonicalize: Annotated[
        bool,
        typer.Option("--no-canonicalize", help="Keep the URL as given (don't follow redirects)"),
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    # Support reading URL from stdin
    if url == "-":
        if sys.stdin.isatty():
            error_with_hint(
                "No URL provided on stdin",
                "Pipe a URL: echo 'https://...' | instapyper bookmarks add -",
            )
            raise typer.Exit(2) from None  # Exit 2 for bad arguments
        url = sys.stdin.read().strip()
        if not url:
            error_with_hint(
                "Empty input on stdin",
                "Pipe a URL: echo 'https://...' | instapyper bookmarks add -",
            )
            raise typer.Exit(2) from None  # Exit 2 for bad arguments
    url = url.strip()
    if not url:
        error_with_hint("No URL given.", "Usage: instapyper bookmarks add URL")
        raise typer.Exit(2) from None

    client = get_client()
    try:
        folder_id = _resolve_folder(client, folder) if folder else None
        tag_list = _split_csv(tags)
        bookmark = client.bookmarks.save(
            url,
            title=title,
            description=description,
            folder_id=folder_id,
            archived=True if archive else None,
            canonicalize=False if no_canonicalize else None,
            tags=tag_list or None,
        )
    except InstapaperError as e:
        handle_error(e, "Check that the URL is valid and accessible.")
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_bookmark_json(bookmark))
        return

    quiet_print(f"Added: {bookmark.title or bookmark.url}")
    quiet_print(f"ID: {bookmark.id}")


_UPLOAD_TYPES = {".txt": "text/plain", ".md": "text/markdown", ".markdown": "text/markdown"}


@bookmarks_app.command(
    "upload",
    help="""Save a plain text or Markdown file as a bookmark (Instapaper Premium).

The type comes from the extension (.txt, .md, .markdown) unless --content-type is given.
Uploading a file you already have returns the existing bookmark.

Examples:
  instapyper bookmarks upload notes.md
  instapyper bookmarks upload essay.txt -F Reading --tags "drafts,mine"
  pbpaste | instapyper bookmarks upload - --filename clip.md
""",
)
def bookmarks_upload(
    file: Annotated[str, typer.Argument(help="File to upload (use '-' to read from stdin)")],
    filename: Annotated[
        str | None,
        typer.Option("--filename", help="Name to save it under (required with '-')"),
    ] = None,
    content_type: Annotated[
        str | None,
        typer.Option(
            "--content-type", help="text/plain or text/markdown (default: from the extension)"
        ),
    ] = None,
    folder: Annotated[str | None, typer.Option("--folder", "-F", help="Folder ID or name")] = None,
    tags: Annotated[str | None, typer.Option("--tags", help="Comma-separated tags")] = None,
    archive: Annotated[
        bool, typer.Option("--archive", help="Save straight to the archive")
    ] = False,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    # Validate everything before reading the token or touching the network.
    if archive and folder:
        error_with_hint("--archive and --folder can't be combined.", "Pick one destination.")
        raise typer.Exit(2) from None
    if content_type is not None and content_type not in ("text/plain", "text/markdown"):
        error_with_hint(
            f"Unsupported content type: {content_type}", "Use text/plain or text/markdown."
        )
        raise typer.Exit(2) from None

    if file == "-":
        if not filename:
            error_with_hint(
                "Reading from stdin needs a name.",
                "Add --filename, for example: --filename notes.md",
            )
            raise typer.Exit(2) from None
        if sys.stdin.isatty():
            error_with_hint(
                "No file on stdin.", "Pipe one in: cat notes.md | instapyper bookmarks upload -"
            )
            raise typer.Exit(2) from None
        content = sys.stdin.buffer.read()
        name = filename
    else:
        path = Path(file)
        try:
            content = path.read_bytes()
        except OSError as e:
            error_with_hint(f"Can't read {file}: {e.strerror or e}", "Check the path.")
            raise typer.Exit(2) from None
        name = filename or path.name

    if content_type is None and Path(name).suffix.lower() not in _UPLOAD_TYPES:
        error_with_hint(
            f"Can't tell the type of '{name}'.",
            "Only .txt, .md and .markdown files can be uploaded, or pass --content-type.",
        )
        raise typer.Exit(2) from None

    client = get_client()
    try:
        folder_id = _resolve_folder(client, folder) if folder else None
        bookmark = client.bookmarks.upload(
            content,
            filename=name,
            content_type=content_type,
            folder_id=folder_id,
            archived=True if archive else None,
            tags=_split_csv(tags) or None,
        )
    except PermissionDeniedError as e:
        handle_error(e, "Uploading files needs an Instapaper Premium account.")
        raise typer.Exit(1) from None
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_bookmark_json(bookmark))
        return

    quiet_print(f"Uploaded: {bookmark.title or name}")
    quiet_print(f"ID: {bookmark.id}")


@bookmarks_app.command(
    "delete",
    help="""Delete one or more bookmarks.

Examples:
  instapyper bookmarks delete 12345
  instapyper bookmarks delete 12345 67890 11111  # delete multiple
  instapyper bookmarks delete 12345 --force
  instapyper bookmarks delete 12345 --dry-run
""",
)
def bookmarks_delete(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to delete")],
    force: Annotated[
        bool, typer.Option("--force", "-f", "--yes", "-y", help="Skip confirmation prompt")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Preview what would be deleted")
    ] = False,
) -> None:
    if dry_run:
        ids_str = ", ".join(str(id) for id in bookmark_ids)
        console.print(f"Dry run: Would delete bookmark(s) {ids_str}")
        return

    if not force:
        if get_no_input():
            error_with_hint(
                "Cannot confirm deletion with --no-input.",
                "Use --force to skip confirmation, or --dry-run to preview.",
            )
            raise typer.Exit(1) from None
        count = len(bookmark_ids)
        msg = f"Delete {count} bookmark(s)?" if count > 1 else f"Delete bookmark {bookmark_ids[0]}?"
        if not typer.confirm(msg):
            console.print("Cancelled")
            raise typer.Exit(0) from None

    client = get_client()
    _bulk(
        bookmark_ids,
        client.bookmarks.delete,
        "Deleted",
        "Check bookmark ID with 'instapyper bookmarks list'",
    )


@bookmarks_app.command(
    "archive",
    help="""Archive one or more bookmarks.

Examples:
  instapyper bookmarks archive 12345
  instapyper bookmarks archive 12345 67890 11111  # archive multiple
""",
)
def bookmarks_archive(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to archive")],
) -> None:
    """Archive one or more bookmarks."""
    client = get_client()
    _bulk(bookmark_ids, client.bookmarks.archive, "Archived")


@bookmarks_app.command(
    "unarchive",
    help="""Unarchive one or more bookmarks (move back to home).

Examples:
  instapyper bookmarks unarchive 12345
  instapyper bookmarks unarchive 12345 67890 11111  # unarchive multiple
""",
)
def bookmarks_unarchive(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to unarchive")],
) -> None:
    """Unarchive one or more bookmarks (move back to home)."""
    client = get_client()
    _bulk(bookmark_ids, client.bookmarks.unarchive, "Unarchived")


@bookmarks_app.command(
    "like",
    help="""Like one or more bookmarks.

Examples:
  instapyper bookmarks like 12345
  instapyper bookmarks like 12345 67890 11111  # like multiple
""",
)
def bookmarks_like(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to like")],
) -> None:
    """Like one or more bookmarks."""
    client = get_client()
    _bulk(bookmark_ids, client.bookmarks.like, "Liked", suffix=" ♥")


@bookmarks_app.command(
    "unlike",
    help="""Unlike one or more bookmarks.

Examples:
  instapyper bookmarks unlike 12345
  instapyper bookmarks unlike 12345 67890 11111  # unlike multiple
""",
)
def bookmarks_unlike(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to unlike")],
) -> None:
    """Unlike one or more bookmarks."""
    client = get_client()
    _bulk(bookmark_ids, client.bookmarks.unlike, "Unliked")


def _renamed(old: str, new: str) -> None:
    err_console.print(
        f"[yellow]'bookmarks {old}' is now 'bookmarks {new}'. "
        f"The old name stops working in a future release.[/yellow]"
    )


@bookmarks_app.command("star", hidden=True)
def bookmarks_star(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to like")],
) -> None:
    """Deprecated alias for 'bookmarks like'."""
    _renamed("star", "like")
    bookmarks_like(bookmark_ids)


@bookmarks_app.command("unstar", hidden=True)
def bookmarks_unstar(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to unlike")],
) -> None:
    """Deprecated alias for 'bookmarks unlike'."""
    _renamed("unstar", "unlike")
    bookmarks_unlike(bookmark_ids)


@bookmarks_app.command(
    "move",
    help="""Move one or more bookmarks to a folder.

Examples:
  instapyper bookmarks move 12345 -F 456
  instapyper bookmarks move 12345 -F "Read Later"  # by folder name
  instapyper bookmarks move 12345 67890 -F 456  # move multiple
  instapyper folders list  # to see folder IDs/names
""",
)
def bookmarks_move(
    bookmark_ids: Annotated[list[int], typer.Argument(help="Bookmark ID(s) to move")],
    folder: Annotated[str, typer.Option("--folder", "-F", help="Target folder ID or name")],
) -> None:
    """Move one or more bookmarks to a folder."""
    client = get_client()
    folder_id = _resolve_folder(client, folder)
    _bulk(
        bookmark_ids,
        lambda bookmark_id: client.bookmarks.move_to_folder(bookmark_id, folder_id),
        "Moved",
        "Check folder ID with 'instapyper folders list'",
        suffix=f" to folder {folder}",
    )


@bookmarks_app.command(
    "progress",
    help="""Update reading progress for a bookmark.

Examples:
  instapyper bookmarks progress 12345 0.5   # Mark as 50% read
  instapyper bookmarks progress 12345 1.0   # Mark as fully read
""",
)
def bookmarks_progress(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    progress: Annotated[float, typer.Argument(help="Reading progress (0.0 to 1.0)")],
) -> None:
    """Update reading progress for a bookmark."""
    if not 0.0 <= progress <= 1.0:
        error_with_hint("Progress must be between 0.0 and 1.0", "Example: 0.5 for 50%")
        raise typer.Exit(2) from None  # Exit 2 for bad arguments

    client = get_client()
    try:
        client.bookmarks.update(bookmark_id, progress=progress)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None
    quiet_print(f"Updated progress to {progress:.0%}")


@bookmarks_app.command(
    "edit",
    help="""Change a bookmark's title or description.

Examples:
  instapyper bookmarks edit 12345 --title "Better title"
  instapyper bookmarks edit 12345 --description "Why I saved this"
""",
)
def bookmarks_edit(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    title: Annotated[str | None, typer.Option("--title", "-t", help="New title")] = None,
    description: Annotated[
        str | None, typer.Option("--description", help="New description")
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    """Change a bookmark's title or description."""
    if title is None and description is None:
        error_with_hint("Nothing to change.", "Pass --title and/or --description.")
        raise typer.Exit(2) from None

    client = get_client()
    try:
        bookmark = client.bookmarks.update(bookmark_id, title=title, description=description)
    except InstapaperError as e:
        handle_error(e, "Check bookmark ID with 'instapyper bookmarks list'")
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_bookmark_json(bookmark))
        return
    quiet_print(f"Updated bookmark {bookmark.id}")


@bookmarks_app.command(
    "tag",
    help="""Add or remove tags on a bookmark.

--add takes tag names (new ones are created). --remove takes tag names or IDs.

Examples:
  instapyper bookmarks tag 12345 --add "tech,ai"
  instapyper bookmarks tag 12345 --remove tech
  instapyper bookmarks tag 12345 --add reading --remove inbox
""",
)
def bookmarks_tag(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    add: Annotated[str | None, typer.Option("--add", help="Comma-separated tags to add")] = None,
    remove: Annotated[
        str | None, typer.Option("--remove", help="Comma-separated tag names or IDs to remove")
    ] = None,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    """Add or remove tags on a bookmark."""
    add_names = _split_csv(add)
    remove_refs = _split_csv(remove)
    if not add_names and not remove_refs:
        error_with_hint("Nothing to change.", "Pass --add and/or --remove.")
        raise typer.Exit(2) from None

    client = get_client()
    try:
        remove_ids = _resolve_tag_ids(client, remove_refs) if remove_refs else []
        changes = client.bookmarks.update_tags(bookmark_id, add=add_names, remove=remove_ids)
    except InstapaperError as e:
        handle_error(e, "Check bookmark ID with 'instapyper bookmarks list'")
        raise typer.Exit(1) from None

    if json_output:
        _print_json(asdict(changes))
        return
    if changes.created_tags:
        quiet_print("Created tags: " + ", ".join(t.name for t in changes.created_tags))
    names = ", ".join(t.name for t in changes.tags) or "(none)"
    quiet_print(f"Tags on {bookmark_id}: {names}")


@bookmarks_app.command(
    "text",
    help=f"""Get the text content of a bookmark.

Reading an account other than your application owner's needs an Instaparser key
in {INSTAPARSER_ENV}.

Examples:
  instapyper bookmarks text 12345
  instapyper bookmarks text 12345 --html
  instapyper bookmarks text 12345 | less
""",
)
def bookmarks_text(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    html: Annotated[bool, typer.Option("--html", help="Output raw HTML instead of text")] = False,
) -> None:
    """Get the text content of a bookmark."""
    client = get_client()
    try:
        with err_console.status("Fetching text..."):
            parsed = client.bookmarks.parse(
                bookmark_id, instaparser_api_key=os.environ.get(INSTAPARSER_ENV) or None
            )
    except QuotaExceededError as e:
        handle_error(e, "The Instaparser quota is used up. Try again later.")
        raise typer.Exit(1) from None
    except PermissionDeniedError as e:
        handle_error(e, f"Reading this account may need an Instaparser key in {INSTAPARSER_ENV}.")
        raise typer.Exit(1) from None
    except InstapaperError as e:
        handle_error(e, "Check bookmark ID with 'instapyper bookmarks list'")
        raise typer.Exit(1) from None

    body = parsed.content.body
    if not body:
        error_with_hint(f"No text available for bookmark {bookmark_id}.")
        raise typer.Exit(1) from None
    # Plain print: rich markup would eat square brackets in the article.
    print(body if html else (html_to_text(body) or ""))


def _parse_since(value: str) -> int:
    """A Unix timestamp or an ISO 8601 date/time (naive values are local time)."""
    # isdigit() alone also accepts characters like "²", which int() rejects.
    if value.isascii() and value.isdigit():
        since = int(value)
    else:
        try:
            since = int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())
        except (ValueError, OverflowError, OSError):
            error_with_hint(
                f"Invalid --since value: {value}",
                "Use a Unix timestamp or an ISO date, e.g. 2026-12-01 or 2026-12-01T09:00:00Z.",
            )
            raise typer.Exit(2) from None
    if since < 1:
        error_with_hint("--since must be after 1970-01-01.")
        raise typer.Exit(2) from None
    return since


@bookmarks_app.command(
    "sync",
    help="""Show everything that changed since a point in time, across the whole account.

Prints changed bookmarks and the IDs of deleted ones. Save the 'synced_at' value
from --json output and pass it as --since next time.

Examples:
  instapyper bookmarks sync --since 2026-12-01
  instapyper bookmarks sync --since 1764547200 --json
""",
)
def bookmarks_sync(
    since: Annotated[str, typer.Option("--since", "-s", help="Unix timestamp or ISO date/time")],
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
    plain_output: Annotated[
        bool, typer.Option("--plain", "-p", help="Plain tab-separated output")
    ] = False,
) -> None:
    """Show everything that changed since a point in time."""
    since_ts = _parse_since(since)
    client = get_client()
    synced_at = int(time.time())
    try:
        with err_console.status("Fetching changes..."):
            changes = client.bookmarks.sync(since_ts)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json(
            {
                "since": since_ts,
                "synced_at": synced_at,
                "bookmarks": [_bookmark_json(b) for b in changes.bookmarks],
                "deleted_ids": changes.deleted_ids,
            }
        )
        return

    if plain_output:
        # Tab-separated: change type, ID, then title and url for changed bookmarks
        for b in changes.bookmarks:
            print(f"changed\t{b.id}\t{_tsv(b.title)}\t{_tsv(b.url)}")
        for bookmark_id in changes.deleted_ids:
            print(f"deleted\t{bookmark_id}")
        return

    _print_bookmarks(changes.bookmarks, "Changed bookmarks", False, False)
    if changes.deleted_ids:
        console.print("Deleted: " + ", ".join(str(i) for i in changes.deleted_ids))
    quiet_print(f"Next time: --since {synced_at}", style="dim")


# Folder commands


def _folder_json(f: Folder) -> dict:
    return asdict(f)


@folders_app.command(
    "list",
    help="""List all folders.

Examples:
  instapyper folders list
  instapyper folders list --json
  instapyper folders list --plain | cut -f1  # just IDs
""",
)
def folders_list(
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
    plain_output: Annotated[
        bool, typer.Option("--plain", "-p", help="Plain tab-separated output")
    ] = False,
) -> None:
    """List all folders."""
    client = get_client()
    try:
        with err_console.status("Fetching folders..."):
            folders = client.folders.list()
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json([_folder_json(f) for f in folders])
        return

    if plain_output:
        # Tab-separated: ID, title, slug, position, count, public
        for f in folders:
            public = "1" if f.public else "0"
            print(f"{f.id}\t{_tsv(f.title)}\t{f.slug}\t{f.position}\t{f.count}\t{public}")
        return

    if not folders:
        console.print("[dim]No folders found.[/dim]")
        return

    table = Table(title="Folders")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Title", style="white")
    table.add_column("Slug", style="dim")
    table.add_column("Count", justify="right")
    table.add_column("Public", justify="center")

    for f in folders:
        public = "✓" if f.public else ""
        table.add_row(str(f.id), escape(f.title), escape(f.slug), str(f.count), public)

    console.print(table)


@folders_app.command(
    "create",
    help="""Create a new folder.

Examples:
  instapyper folders create "Read Later"
  instapyper folders create "Tech Articles" --json
""",
)
def folders_create(
    name: Annotated[str, typer.Argument(help="Folder name")],
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    """Create a new folder."""
    client = get_client()
    try:
        with err_console.status("Creating folder..."):
            folder = client.folders.create(name)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_folder_json(folder))
        return

    quiet_print(f"Created folder: {folder.title}")
    quiet_print(f"ID: {folder.id}")


@folders_app.command(
    "delete",
    help="""Delete a folder. Its bookmarks move back to home.

Examples:
  instapyper folders delete 12345
  instapyper folders delete 12345 --force
  instapyper folders delete 12345 --dry-run
""",
)
def folders_delete(
    folder_id: Annotated[int, typer.Argument(help="Folder ID to delete")],
    force: Annotated[
        bool, typer.Option("--force", "-f", "--yes", "-y", help="Skip confirmation prompt")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Preview what would be deleted")
    ] = False,
) -> None:
    """Delete a folder."""
    if dry_run:
        console.print(f"Dry run: Would delete folder {folder_id}")
        return

    if not force:
        if get_no_input():
            error_with_hint(
                "Cannot confirm deletion with --no-input.",
                "Use --force to skip confirmation, or --dry-run to preview.",
            )
            raise typer.Exit(1) from None
        if not typer.confirm(f"Delete folder {folder_id}?"):
            console.print("Cancelled")
            raise typer.Exit(0) from None

    client = get_client()
    try:
        with err_console.status("Deleting folder..."):
            client.folders.delete(folder_id)
    except InstapaperError as e:
        handle_error(e, "Check folder ID with 'instapyper folders list'")
        raise typer.Exit(1) from None
    quiet_print(f"Deleted folder {folder_id}")


@folders_app.command(
    "order",
    help="""Set the display order of folders. Positions start at 1.

Folders you leave out keep their positions.

Examples:
  instapyper folders order "123:1,456:2"
  instapyper folders order "123:1,456:2,789:3"
""",
)
def folders_order(
    order: Annotated[str, typer.Argument(help="Order as 'id:pos,...' (e.g., '123:1,456:2')")],
) -> None:
    """Set the display order of folders."""
    usage = "Use format 'id:pos,...' with positions from 1 (e.g., '123:1,456:2')"
    try:
        order_dict: dict[int, int] = {}
        for pair in _split_csv(order):
            folder_id_str, position_str = pair.split(":")
            order_dict[int(folder_id_str)] = int(position_str)
        if not order_dict:
            error_with_hint("No valid order pairs provided", usage)
            raise typer.Exit(2) from None  # Exit 2 for bad arguments
        if any(position < 1 for position in order_dict.values()):
            raise ValueError("folder positions must be 1 or greater")
    except ValueError as e:
        error_with_hint(f"Invalid format: {e}", usage)
        raise typer.Exit(2) from None  # Exit 2 for bad arguments

    client = get_client()
    try:
        with err_console.status("Updating folder order..."):
            folders = client.folders.reorder(order_dict)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    quiet_print("Folder order updated")
    for f in folders:
        quiet_print(f"  {f.position}. {f.title} ({f.id})")


# Tag commands


def _tag_json(t: Tag) -> dict:
    return {"id": t.id, "name": t.name, "slug": t.slug, "count": t.count}


@tags_app.command(
    "list",
    help="""List all tags.

Examples:
  instapyper tags list
  instapyper tags list --json
  instapyper tags list --plain | cut -f2  # just names
""",
)
def tags_list(
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
    plain_output: Annotated[
        bool, typer.Option("--plain", "-p", help="Plain tab-separated output")
    ] = False,
) -> None:
    """List all tags."""
    client = get_client()
    try:
        with err_console.status("Fetching tags..."):
            tags = client.tags.list()
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json([_tag_json(t) for t in tags])
        return

    if plain_output:
        # Tab-separated: ID, name, slug, count
        for t in tags:
            print(f"{t.id}\t{_tsv(t.name)}\t{t.slug}\t{t.count}")
        return

    if not tags:
        console.print("[dim]No tags found.[/dim]")
        return

    table = Table(title="Tags")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Name", style="white")
    table.add_column("Slug", style="dim")
    table.add_column("Count", justify="right")
    for t in tags:
        table.add_row(str(t.id), escape(t.name), escape(t.slug), str(t.count))
    print_with_pager(table, len(tags))


@tags_app.command(
    "create",
    help="""Create a tag.

Examples:
  instapyper tags create "deep work"
""",
)
def tags_create(
    name: Annotated[str, typer.Argument(help="Tag name")],
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    """Create a tag."""
    client = get_client()
    try:
        tag = client.tags.create(name)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_tag_json(tag))
        return
    quiet_print(f"Created tag: {tag.name}")
    quiet_print(f"ID: {tag.id}")


@tags_app.command(
    "rename",
    help="""Rename a tag.

Examples:
  instapyper tags rename 123 "new name"
  instapyper tags rename "old name" "new name"
""",
)
def tags_rename(
    tag: Annotated[str, typer.Argument(help="Tag ID, name, or slug")],
    new_name: Annotated[str, typer.Argument(help="New name")],
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    """Rename a tag."""
    client = get_client()
    try:
        (tag_id,) = _resolve_tag_ids(client, [tag])
        renamed = client.tags.rename(tag_id, new_name)
    except InstapaperError as e:
        handle_error(e)
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_tag_json(renamed))
        return
    quiet_print(f"Renamed tag {tag_id} to {renamed.name}")


# Highlight commands


def _highlight_json(h: Highlight) -> dict:
    return asdict(h)


@highlights_app.command(
    "list",
    help="""List highlights for a bookmark.

Examples:
  instapyper highlights list 12345
  instapyper highlights list 12345 --json
  instapyper highlights list 12345 --plain | cut -f2  # just text
""",
)
def highlights_list(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
    plain_output: Annotated[
        bool, typer.Option("--plain", "-p", help="Plain tab-separated output")
    ] = False,
) -> None:
    """List highlights for a bookmark."""
    client = get_client()
    try:
        with err_console.status("Fetching highlights..."):
            highlights = client.highlights.list(bookmark_id)
    except InstapaperError as e:
        handle_error(e, "Check bookmark ID with 'instapyper bookmarks list'")
        raise typer.Exit(1) from None

    if json_output:
        _print_json([_highlight_json(h) for h in highlights])
        return

    if plain_output:
        # Tab-separated: ID, text, position, note
        for h in highlights:
            print(f"{h.id}\t{_tsv(h.text)}\t{h.position}\t{_tsv(h.note)}")
        return

    if not highlights:
        console.print("[dim]No highlights found.[/dim]")
        return

    table = Table(title=f"Highlights for bookmark {bookmark_id}")
    table.add_column("ID", style="cyan", no_wrap=True)
    table.add_column("Text", style="white", max_width=60)
    table.add_column("Position", justify="right")
    table.add_column("Note", style="dim", max_width=40)

    for h in highlights:
        table.add_row(
            str(h.id),
            escape(_truncate(h.text, 60)),
            str(h.position),
            escape(_truncate(h.note, 40)),
        )

    print_with_pager(table, len(highlights))


@highlights_app.command(
    "create",
    help="""Create a highlight in a bookmark.

--position picks which occurrence of the text to highlight, counting from 0.
Accounts without Premium can create five highlights a month.

Examples:
  instapyper highlights create 12345 "Important quote"
  instapyper highlights create 12345 "Key insight" --note "Use in the talk"
  instapyper highlights create 12345 "the" --position 2  # third occurrence
""",
)
def highlights_create(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    text: Annotated[str, typer.Argument(help="Text to highlight")],
    note: Annotated[str | None, typer.Option("--note", help="Note to attach")] = None,
    position: Annotated[
        int, typer.Option("--position", "-p", min=0, help="Which occurrence (from 0)")
    ] = 0,
    json_output: Annotated[bool, typer.Option("--json", "-j", help="Output as JSON")] = False,
) -> None:
    """Create a highlight in a bookmark."""
    if not text.strip():
        error_with_hint("Highlight text can't be empty.")
        raise typer.Exit(2) from None

    client = get_client()
    try:
        highlight = client.highlights.create(bookmark_id, text, note=note, position=position)
    except InstapaperError as e:
        handle_error(e, "Check bookmark ID with 'instapyper bookmarks list'")
        raise typer.Exit(1) from None

    if json_output:
        _print_json(_highlight_json(highlight))
        return

    quiet_print("Created highlight")
    quiet_print(f"ID: {highlight.id}")


@highlights_app.command(
    "delete",
    help="""Delete a highlight.

Examples:
  instapyper highlights delete 12345 67890
  instapyper highlights delete 12345 67890 --force
  instapyper highlights delete 12345 67890 --dry-run
""",
)
def highlights_delete(
    bookmark_id: Annotated[int, typer.Argument(help="Bookmark ID")],
    highlight_id: Annotated[int, typer.Argument(help="Highlight ID to delete")],
    force: Annotated[
        bool, typer.Option("--force", "-f", "--yes", "-y", help="Skip confirmation prompt")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", "-n", help="Preview what would be deleted")
    ] = False,
) -> None:
    """Delete a highlight."""
    if dry_run:
        console.print(f"Dry run: Would delete highlight {highlight_id} from bookmark {bookmark_id}")
        return

    if not force:
        if get_no_input():
            error_with_hint(
                "Cannot confirm deletion with --no-input.",
                "Use --force to skip confirmation, or --dry-run to preview.",
            )
            raise typer.Exit(1) from None
        if not typer.confirm(f"Delete highlight {highlight_id}?"):
            console.print("Cancelled")
            raise typer.Exit(0) from None

    client = get_client()
    try:
        client.highlights.delete(highlight_id)
    except InstapaperError as e:
        handle_error(e, f"Check highlight IDs with 'instapyper highlights list {bookmark_id}'")
        raise typer.Exit(1) from None
    quiet_print(f"Deleted highlight {highlight_id}")


@app.command("cheatsheet", help="Show common workflows and quick reference.")
def cheatsheet() -> None:
    """Print a quick reference of common commands and workflows."""
    cheat = """\
[bold]instapyper cheatsheet[/bold]

[bold cyan]Getting Started[/bold cyan]
  instapyper login                    # paste a personal access token
  instapyper user                     # show current user info

[bold cyan]Bookmarks[/bold cyan]
  instapyper bookmarks list           # list bookmarks in home
  instapyper bookmarks list -F archive  # list archived bookmarks
  instapyper bookmarks list --tag tech  # list bookmarks with a tag
  instapyper bookmarks list --all     # list from all folders
  instapyper bookmarks add URL        # add a new bookmark
  instapyper bookmarks upload FILE    # save a .txt/.md file (Premium)
  instapyper bookmarks archive ID     # archive a bookmark
  instapyper bookmarks like ID        # like a bookmark
  instapyper bookmarks tag ID --add x # tag a bookmark
  instapyper bookmarks text ID        # get article text
  instapyper bookmarks delete ID -f   # delete (skip confirm)
  instapyper bookmarks sync --since 2026-12-01  # what changed

[bold cyan]Bulk Operations[/bold cyan]
  instapyper bookmarks delete 1 2 3   # delete multiple bookmarks
  instapyper bookmarks archive 1 2 3  # archive multiple
  instapyper bookmarks like 1 2 3     # like multiple
  instapyper bookmarks unarchive 1 2 3  # unarchive multiple
  instapyper bookmarks move 1 2 3 -F Tech  # move multiple to folder

[bold cyan]Folders and Tags[/bold cyan]
  instapyper folders list             # list all folders
  instapyper folders create "Name"    # create a folder
  instapyper bookmarks move ID -F 123 # move by folder ID
  instapyper bookmarks move ID -F Tech  # move by folder name
  instapyper tags list                # list all tags

[bold cyan]Highlights[/bold cyan]
  instapyper highlights list ID       # list highlights for bookmark
  instapyper highlights create ID "text" --note "why"  # create highlight

[bold cyan]Output Formats[/bold cyan]
  --json                              # JSON output for scripting
  --plain                             # tab-separated for grep/cut

[bold cyan]Scripting Examples[/bold cyan]
  # Archive all liked bookmarks
  instapyper bookmarks list -F liked --limit 0 --plain | cut -f1 | \\
    xargs instapyper bookmarks archive

  # Export all bookmarks as JSON
  instapyper bookmarks list --all --limit 0 --json > bookmarks.json

  # Delete old archived items (requires jq)
  instapyper bookmarks list -F archive --json | jq -r '.[].id' | \\
    xargs instapyper bookmarks delete -f

[bold cyan]Global Options[/bold cyan]
  --debug                             # show stack traces on errors
  --quiet                             # suppress non-essential output
  --no-pager                          # disable pager for long output
  --timeout N                         # network timeout in seconds
"""
    console.print(cheat)


if __name__ == "__main__":
    app()

"""Authentication and URL validation for TheRomDepot."""
import json
import logging
import os
import tempfile
from urllib.parse import unquote, urlsplit

import requests

import config

logger = logging.getLogger(__name__)

BASE_URL = "https://theromdepot.com"
LOGIN_URL = f"{BASE_URL}/api/login"
CHECK_LOGIN_URL = f"{BASE_URL}/api/checkLoginStatus"
SITE_HOST = "theromdepot.com"


class TheRomDepotError(Exception):
    """Authentication/storage failure categorized for safe user-facing messages."""

    def __init__(self, kind):
        super().__init__(kind)
        self.kind = kind


def is_theromdepot_url(url):
    try:
        host = (urlsplit(str(url or "")).hostname or "").lower()
        return host == SITE_HOST or host.endswith(f".{SITE_HOST}")
    except ValueError:
        return False



def download_filename(game_name, url):
    """Keep the catalog title while retaining the source file's extension."""
    source_name = unquote(urlsplit(url).path.rsplit("/", 1)[-1])
    extension = os.path.splitext(source_name)[1]
    from utils import sanitize_filename

    filename = sanitize_filename(str(game_name or "").strip())
    if not filename:
        filename = sanitize_filename(source_name)
    if extension and not filename.lower().endswith(extension.lower()):
        filename += extension
    return filename


def _cookie_records(cookie_jar):
    records = []
    for cookie in cookie_jar:
        domain = str(cookie.domain or "").lower().lstrip(".")
        if domain not in {SITE_HOST, f"www.{SITE_HOST}"}:
            continue
        records.append({
            "name": str(cookie.name),
            "value": str(cookie.value),
            "domain": str(cookie.domain),
            "path": str(cookie.path or "/"),
            "secure": bool(cookie.secure),
            "expires": cookie.expires,
        })
    return records


def _save_session(cookie_jar):
    path = config.THEROMDEPOT_SESSION_PATH
    directory = os.path.dirname(path) or "."
    records = _cookie_records(cookie_jar)
    if not records:
        raise TheRomDepotError("invalid_response")

    temporary_path = ""
    try:
        os.makedirs(directory, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            prefix=".theromdepot-session-",
            delete=False,
        ) as handle:
            temporary_path = handle.name
            json.dump({"version": 1, "cookies": records}, handle)
            handle.write("\n")
        if os.name == "posix":
            os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
        temporary_path = ""
    except OSError as exc:
        logger.error("Could not save TheRomDepot session (%s)", type(exc).__name__)
        raise TheRomDepotError("storage") from exc
    finally:
        if temporary_path:
            try:
                os.remove(temporary_path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("Could not clean temporary TheRomDepot session (%s)", type(exc).__name__)


def _read_saved_session():
    path = config.THEROMDEPOT_SESSION_PATH
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except FileNotFoundError:
        return []
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("Could not read TheRomDepot session (%s)", type(exc).__name__)
        raise TheRomDepotError("storage") from exc

    if not isinstance(payload, dict) or payload.get("version") != 1:
        raise TheRomDepotError("invalid_response")
    records = payload.get("cookies")
    if not isinstance(records, list):
        raise TheRomDepotError("invalid_response")
    return [
        record for record in records
        if isinstance(record, dict)
        and isinstance(record.get("name"), str)
        and record["name"]
        and isinstance(record.get("value"), str)
        and isinstance(record.get("domain"), str)
        and record["domain"].lower().lstrip(".") in {SITE_HOST, f"www.{SITE_HOST}"}
    ]


def has_saved_session():
    return bool(_read_saved_session())


def load_saved_cookies(cookie_jar):
    """Load only TheRomDepot cookies into a requests cookie jar."""
    records = _read_saved_session()
    for record in records:
        cookie_jar.set(
            record["name"],
            record["value"],
            domain=record["domain"],
            path=record.get("path") or "/",
            secure=bool(record.get("secure")),
            expires=record.get("expires"),
        )
    return bool(records)


def configure_download_session(session, url):
    if not load_saved_cookies(session.cookies):
        raise TheRomDepotError("authentication_required")


def _check_session(session):
    try:
        response = session.get(
            CHECK_LOGIN_URL,
            headers={"Accept": "application/json"},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise TheRomDepotError("network") from exc

    if response.status_code in (401, 403):
        raise TheRomDepotError("authentication_rejected")
    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        raise TheRomDepotError("http") from exc
    try:
        payload = response.json()
    except ValueError as exc:
        raise TheRomDepotError("invalid_response") from exc
    if not isinstance(payload, dict) or not str(payload.get("username") or "").strip():
        raise TheRomDepotError("authentication_rejected")
    return str(payload["username"]).strip()


def authenticate_account(username, password):
    """Log in locally and persist only the returned session cookies."""
    normalized_username = str(username or "").strip()
    if not normalized_username or not password:
        raise TheRomDepotError("missing_credentials")

    session = requests.Session()
    try:
        response = session.post(
            LOGIN_URL,
            json={"username": normalized_username, "password": password},
            headers={"Accept": "application/json"},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise TheRomDepotError("network") from exc

    if response.status_code in (401, 403):
        raise TheRomDepotError("invalid_credentials")
    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        raise TheRomDepotError("http") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise TheRomDepotError("invalid_response") from exc
    if not isinstance(payload, dict):
        raise TheRomDepotError("invalid_response")

    _check_session(session)
    _save_session(session.cookies)


def validate_saved_session():
    """Check that the locally saved session is still accepted by TheRomDepot."""
    session = requests.Session()
    if not load_saved_cookies(session.cookies):
        raise TheRomDepotError("authentication_required")
    return _check_session(session)

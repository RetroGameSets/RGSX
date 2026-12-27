"""Archive.org account authentication and cookie storage."""
import logging
import os
import tempfile
import threading

import requests

import config

logger = logging.getLogger(__name__)
AUTH_URL = "https://archive.org/services/xauthn/"

_cookie_cache_lock = threading.Lock()
_cookie_cache = {"path": None, "mtime_ns": None, "value": ""}


class ArchiveOrgAuthenticationError(Exception):
    """Authentication failure categorized for safe user-facing messages."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def _normalize_cookie_header(cookie: str) -> str:
    value = str(cookie or "").strip()
    if value.lower().startswith("cookie:"):
        value = value.split(":", 1)[1].strip()
    return "; ".join(part.strip().rstrip(";") for part in value.splitlines() if part.strip())


def has_archive_org_auth_cookies(cookie: str) -> bool:
    value = _normalize_cookie_header(cookie)
    names = {
        pair.split("=", 1)[0].strip()
        for pair in value.split(";")
        if "=" in pair
    }
    return {"logged-in-user", "logged-in-sig"}.issubset(names)


def _write_cookie_file(path: str, cookie: str) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    temporary_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=directory,
            prefix=".ArchiveOrgCookie-",
            delete=False,
        ) as handle:
            temporary_path = handle.name
            handle.write(cookie + "\n")
        if os.name == "posix":
            os.chmod(temporary_path, 0o600)
        os.replace(temporary_path, path)
        temporary_path = ""
    except OSError as exc:
        logger.error("Could not write Archive.org cookie file (%s)", type(exc).__name__)
        raise
    finally:
        if temporary_path:
            try:
                os.remove(temporary_path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                logger.warning("Could not clean temporary Archive.org cookie file (%s)", type(exc).__name__)


def save_archive_org_cookie(cookie: str) -> None:
    value = _normalize_cookie_header(cookie)
    if not value:
        raise ValueError("Archive.org cookie cannot be empty")

    _write_cookie_file(config.ARCHIVE_ORG_COOKIE_PATH, value)
    with _cookie_cache_lock:
        _cookie_cache.update({"path": None, "mtime_ns": None, "value": ""})


def _ensure_cookie_file() -> None:
    path = config.ARCHIVE_ORG_COOKIE_PATH
    if not os.path.exists(path):
        _write_cookie_file(path, "")


def load_archive_org_cookie(force: bool = False) -> str:
    """Load a manual Cookie header or the cookies saved after Archive.org login."""
    path = config.ARCHIVE_ORG_COOKIE_PATH
    if not path:
        return ""

    try:
        _ensure_cookie_file()
        stat = os.stat(path)
        with _cookie_cache_lock:
            if (
                force
                or _cookie_cache["path"] != path
                or _cookie_cache["mtime_ns"] != stat.st_mtime_ns
            ):
                with open(path, "r", encoding="utf-8") as handle:
                    value = _normalize_cookie_header(handle.read())
                _cookie_cache.update({"path": path, "mtime_ns": stat.st_mtime_ns, "value": value})
            return str(_cookie_cache["value"] or "")
    except OSError as exc:
        logger.error("Could not load Archive.org cookie file (%s)", type(exc).__name__)
        return ""


def authenticate_archive_org_account(email: str, password: str) -> None:
    """Authenticate through Internet Archive's xauthn API and persist only its cookies."""
    normalized_email = str(email or "").strip()
    if not normalized_email or not password:
        raise ArchiveOrgAuthenticationError("missing_credentials")

    try:
        response = requests.post(
            AUTH_URL,
            params={"op": "login"},
            data={"email": normalized_email, "password": password},
            headers={"Accept": "application/json"},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise ArchiveOrgAuthenticationError("network") from exc

    try:
        payload = response.json()
    except ValueError as exc:
        raise ArchiveOrgAuthenticationError("invalid_response") from exc

    if not isinstance(payload, dict):
        raise ArchiveOrgAuthenticationError("invalid_response")
    if payload.get("success") is not True:
        values = payload.get("values")
        reason = values.get("reason") if isinstance(values, dict) else payload.get("error")
        if isinstance(reason, str) and reason in {"account_not_found", "account_bad_password"}:
            raise ArchiveOrgAuthenticationError("invalid_credentials")
        raise ArchiveOrgAuthenticationError("authentication_rejected")

    try:
        response.raise_for_status()
    except requests.RequestException as exc:
        raise ArchiveOrgAuthenticationError("network") from exc

    values = payload.get("values")
    cookies = values.get("cookies") if isinstance(values, dict) else None
    if not isinstance(cookies, dict):
        raise ArchiveOrgAuthenticationError("invalid_response")

    logged_in_user = str(cookies.get("logged-in-user") or "").strip()
    logged_in_sig = str(cookies.get("logged-in-sig") or "").strip()
    if not logged_in_user or not logged_in_sig:
        raise ArchiveOrgAuthenticationError("invalid_response")

    cookie_header = f"logged-in-user={logged_in_user}; logged-in-sig={logged_in_sig}"
    try:
        save_archive_org_cookie(cookie_header)
    except OSError as exc:
        raise ArchiveOrgAuthenticationError("storage") from exc

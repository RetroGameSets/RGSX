"""Read-only validation requests for the configured download-provider API keys."""
from dataclasses import dataclass

import requests


API_KEY_PROVIDERS = (
    ("1fichier", "1fichier"),
    ("alldebrid", "AllDebrid"),
    ("debridlink", "Debrid-Link"),
    ("realdebrid", "RealDebrid"),
    ("premiumize", "Premiumize"),
    ("torbox", "TorBox"),
)

_REQUESTS = {
    "1fichier": ("POST", "https://api.1fichier.com/v1/user/info.cgi"),
    "alldebrid": ("GET", "https://api.alldebrid.com/v4/user"),
    "debridlink": ("GET", "https://debrid-link.com/api/v2/account/infos"),
    "realdebrid": ("GET", "https://api.real-debrid.com/rest/1.0/user"),
    "premiumize": ("GET", "https://www.premiumize.me/api/account/info"),
    "torbox": ("GET", "https://api.torbox.app/v1/api/user/me"),
}


@dataclass(frozen=True)
class APIKeyValidationResult:
    valid: bool
    code: str


def _sanitize_detail(value, api_key: str) -> str:
    detail = str(value or "").strip()
    if api_key:
        detail = detail.replace(api_key, "[redacted]")
    detail = " ".join(detail.split())
    return detail[:100]


def _response_error_code(payload, api_key: str) -> str:
    if not isinstance(payload, dict):
        return ""

    error = payload.get("error")
    nested_code = ""
    nested_message = ""
    if isinstance(error, dict):
        nested_code = (
            error.get("code")
            or error.get("error_code")
            or error.get("type")
            or ""
        )
        nested_message = error.get("message") or error.get("detail") or ""

    code = (
        nested_code
        or payload.get("error_code")
        or payload.get("errorCode")
        or payload.get("code")
        or ""
    )
    string_error = error.strip() if isinstance(error, str) else ""
    message = (
        nested_message
        or payload.get("detail")
        or payload.get("message")
        or payload.get("error_description")
        or (string_error if code else "")
        or ""
    )

    if not code and string_error and message:
        code = string_error
    if code and message:
        return _sanitize_detail(f"{code}: {message}", api_key)
    if code:
        return _sanitize_detail(code, api_key)
    if string_error:
        return _sanitize_detail(string_error, api_key)
    if message:
        return _sanitize_detail(message, api_key)

    status = str(payload.get("status") or "").strip()
    if status.upper() in {"KO", "ERROR", "FAILED"}:
        return _sanitize_detail(status, api_key)
    if payload.get("success") is False:
        return "API_ERROR"
    return ""


def _is_success(provider: str, payload: dict) -> bool:
    if provider == "1fichier":
        status = str(payload.get("status") or "").strip().upper()
        return status == "OK" or (
            status != "KO" and ("email" in payload or "offer" in payload)
        )
    if provider == "alldebrid":
        return str(payload.get("status") or "").lower() == "success"
    if provider == "debridlink":
        return payload.get("success") is True and isinstance(payload.get("value"), dict)
    if provider == "realdebrid":
        return bool(payload.get("id")) and bool(payload.get("username") or payload.get("email"))
    if provider == "premiumize":
        return str(payload.get("status") or "").lower() == "success"
    if provider == "torbox":
        return payload.get("success") is True and isinstance(payload.get("data"), dict)
    return False


def validate_api_key(provider: str, api_key: str) -> APIKeyValidationResult:
    """Make one read-only request to the provider's account endpoint.

    The API key is sent only in the Authorization header and is never logged or
    included in the returned detail.
    """
    provider = str(provider or "").strip().lower()
    key = str(api_key or "").strip()
    if provider not in _REQUESTS:
        return APIKeyValidationResult(False, "UNKNOWN_PROVIDER")
    if not key:
        return APIKeyValidationResult(False, "MISSING_KEY")

    method, url = _REQUESTS[provider]
    headers = {"Authorization": f"Bearer {key}"}
    request_options = {
        "headers": headers,
        "timeout": 12,
        "allow_redirects": False,
    }
    if provider == "1fichier":
        request_options.update({
            "headers": {**headers, "Content-Type": "application/json"},
            "json": {},
        })
    elif provider == "alldebrid":
        request_options["params"] = {"agent": "RGSX"}

    try:
        response = requests.request(method, url, **request_options)
    except requests.Timeout:
        return APIKeyValidationResult(False, "TIMEOUT")
    except requests.RequestException:
        return APIKeyValidationResult(False, "NETWORK_ERROR")

    try:
        payload = response.json()
    except ValueError:
        payload = None

    status_code = int(response.status_code)
    if not 200 <= status_code < 300:
        detail = _response_error_code(payload, key)
        code = f"HTTP {status_code}"
        if detail and detail != code:
            code = f"{code}: {detail}"
        return APIKeyValidationResult(False, code)

    if not isinstance(payload, dict):
        return APIKeyValidationResult(False, "INVALID_RESPONSE")
    if not _is_success(provider, payload):
        return APIKeyValidationResult(
            False,
            _response_error_code(payload, key) or "INVALID_RESPONSE",
        )
    return APIKeyValidationResult(True, "OK")

"""Cloud subscription access; credentials stay in the local application process."""

from __future__ import annotations

import ctypes
import hashlib
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import platform
import re
import threading
import time
from functools import lru_cache
from http.client import HTTPException
from itertools import count
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid
import webbrowser


ROOT = Path(__file__).resolve().parents[1]
ENTITLEMENT_CACHE = ROOT / "data/controller/subscription-entitlement.json"

DEFAULT_CLOUD_URL = "https://api.karahime.space"
FRESH_SECONDS = 10 * 60
OFFLINE_GRACE_SECONDS = 7 * 24 * 3600
PERIOD_GRACE_SECONDS = 3 * 24 * 3600
UNREACHABLE = {"cloud_unavailable", "cloud_timeout", "cloud_server_error", "cloud_response_invalid", "cloud_rate_limited"}


class SubscriptionError(Exception):
    """A safe error code, never an upstream response or a credential."""

    def __init__(self, code: str, status: int = 503):
        self.code = code
        self.status = status
        super().__init__(code)


def _packaged_configuration(root: Path | None = None) -> dict:
    try:
        data = json.loads(((ROOT if root is None else root) / "edition.json").read_text())
        if not isinstance(data, dict):
            raise ValueError
        return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ValueError("Invalid packaged edition configuration") from None


def _loopback(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def validate_cloud_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme == "https" or parsed.scheme == "http" and _loopback(parsed.hostname))
        if (not valid or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in {"", "/"}):
            raise ValueError
        parsed.port
    except ValueError:
        raise SubscriptionError("cloud_url_invalid") from None
    return value.rstrip("/")


def cloud_url(*, root: Path | None = None) -> str:
    packaged = (ROOT if root is None else root) / "edition.json"
    value = (os.environ["KAROKI_CLOUD_URL"] if "KAROKI_CLOUD_URL" in os.environ
             else _packaged_configuration(root).get("cloud_url", "" if packaged.exists() else DEFAULT_CLOUD_URL))
    if not isinstance(value, str):
        raise SubscriptionError("cloud_url_invalid")
    value = value.strip()
    if not value:
        raise SubscriptionError("cloud_unconfigured")
    return validate_cloud_url(value)


class CredentialStore(Protocol):
    def load(self) -> str | None: ...
    def save(self, credential: str) -> None: ...
    def delete(self) -> None: ...


class KeychainCredentialStore:
    """Use Keychain directly so credentials never become command line arguments."""

    def __init__(self, account: str):
        self.service = b"app.karahime.subscription"
        self.account = account.encode()
        self.security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        self.security.SecKeychainFindGenericPassword.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
            ctypes.c_uint32, ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p)]
        self.security.SecKeychainItemFreeContent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.security.SecKeychainAddGenericPassword.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_char_p,
            ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_void_p]
        self.security.SecKeychainItemModifyAttributesAndData.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_uint32, ctypes.c_char_p]
        self.security.SecKeychainItemDelete.argtypes = [ctypes.c_void_p]
        self.cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        self.cf.CFRelease.argtypes = [ctypes.c_void_p]

    def _find(self):
        length, data, item = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_void_p()
        result = self.security.SecKeychainFindGenericPassword(None, len(self.service), self.service,
            len(self.account), self.account, ctypes.byref(length), ctypes.byref(data), ctypes.byref(item))
        if result == -25300:  # errSecItemNotFound
            return None, None
        if result != 0:
            raise SubscriptionError("credential_store_unavailable")
        try:
            value = ctypes.string_at(data, length.value).decode()
        except UnicodeError:
            self.cf.CFRelease(item)
            raise SubscriptionError("credential_store_unavailable") from None
        finally:
            self.security.SecKeychainItemFreeContent(None, data)
        return value, item

    def load(self) -> str | None:
        credential, item = self._find()
        if item:
            self.cf.CFRelease(item)
        return credential

    def save(self, credential: str) -> None:
        _, item = self._find()
        data = credential.encode()
        if item:
            try:
                result = self.security.SecKeychainItemModifyAttributesAndData(item, None, len(data), data)
            finally:
                self.cf.CFRelease(item)
        else:
            result = self.security.SecKeychainAddGenericPassword(None, len(self.service), self.service,
                len(self.account), self.account, len(data), data, None)
        if result != 0:
            raise SubscriptionError("credential_store_unavailable")


    def delete(self) -> None:
        _, item = self._find()
        if item:
            try:
                result = self.security.SecKeychainItemDelete(item)
            finally:
                self.cf.CFRelease(item)
            if result not in (0, -25300):
                raise SubscriptionError("credential_store_unavailable")


class WindowsCredentialStore:
    """Keep each API origin's token local to this Windows user and machine."""

    def __init__(self, account: str):
        self.target = "app.karahime.subscription:" + hashlib.sha256(account.encode()).hexdigest()

    def load(self) -> str | None:
        import pywintypes
        import win32cred

        try:
            entry = win32cred.CredRead(self.target, win32cred.CRED_TYPE_GENERIC)
            return entry["CredentialBlob"].decode("utf-16-le")
        except pywintypes.error as error:
            if error.winerror == 1168:  # ERROR_NOT_FOUND
                return None
            raise SubscriptionError("credential_store_unavailable") from None
        except UnicodeError:
            raise SubscriptionError("credential_store_unavailable") from None

    def save(self, credential: str) -> None:
        import pywintypes
        import win32cred

        try:
            win32cred.CredWrite({"Type": win32cred.CRED_TYPE_GENERIC, "TargetName": self.target,
                                 "CredentialBlob": credential,
                                 "Persist": win32cred.CRED_PERSIST_LOCAL_MACHINE})
        except (pywintypes.error, ValueError):
            raise SubscriptionError("credential_store_unavailable") from None

    def delete(self) -> None:
        import pywintypes
        import win32cred

        try:
            win32cred.CredDelete(self.target, win32cred.CRED_TYPE_GENERIC)
        except pywintypes.error as error:
            if error.winerror != 1168:
                raise SubscriptionError("credential_store_unavailable") from None


class FileCredentialStore:
    """Development fallback outside macOS and Windows; the containing directory and file are private."""

    def __init__(self, account: str, path: Path | None = None):
        self.account = account
        self.path = path or Path.home() / ".config" / "karoki" / "subscription-credentials.json"

    def load(self) -> str | None:
        try:
            if self.path.is_symlink() or self.path.stat().st_mode & 0o077:
                raise SubscriptionError("credential_store_permissions")
            records = json.loads(self.path.read_text())
            if not isinstance(records, dict):
                raise ValueError
            value = records.get(self.account)
            return value if isinstance(value, str) and value else None
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise SubscriptionError("credential_store_unavailable") from None

    def save(self, credential: str) -> None:
        self.load()  # Refuse to overwrite an existing insecure credential file.
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            records = json.loads(self.path.read_text()) if self.path.exists() else {}
            records[self.account] = credential
            self._write(records)
        except (OSError, ValueError):
            raise SubscriptionError("credential_store_unavailable") from None

    def delete(self) -> None:
        self.load()
        try:
            if not self.path.exists():
                return
            records = json.loads(self.path.read_text())
            records.pop(self.account, None)
            self._write(records)
        except (OSError, ValueError):
            raise SubscriptionError("credential_store_unavailable") from None

    def _write(self, records: dict) -> None:
        temporary = self.path.with_name(self.path.name + "." + uuid.uuid4().hex)
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "w") as output:
                json.dump(records, output)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)


class _NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _request(base_url: str, path: str, *, method="GET", body=None, token=None) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    request = Request(base_url + path, data=data, headers=headers, method=method)
    started = time.monotonic()

    def log_failure(reason):
        logging.getLogger(__name__).warning(
            "Subscription %s %s failed after %.2fs (%s)", method, path.partition("?")[0],
            time.monotonic() - started, reason,
        )

    try:
        with build_opener(_NoRedirects()).open(request, timeout=20) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError("Response exceeds size limit")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError
            return result
    except HTTPError as error:
        # Do not propagate arbitrary server text or user-controlled upstream errors.
        safe_codes = {401: "invalid_credential", 402: "subscription_required", 429: "cloud_rate_limited"}
        code = "cloud_server_error" if 500 <= error.code < 600 else safe_codes.get(error.code, "cloud_unavailable")
        if error.code in {400, 401, 409, 410, 429, 503}:
            try:
                upstream = json.loads(error.read(8192)).get("error")
                if upstream in {"billing_unconfigured", "checkout_expired", "checkout_completed", "already_subscribed", "invalid_promotion_code",
                                "invalid_billing_plan", "yearly_plan_unavailable", "invalid_yearly_price",
                                "email_login_required", "trial_already_used", "email_login_unavailable", "email_auth_unavailable",
                                "email_delivery_failed", "invalid_email", "invalid_email_code",
                                "turnstile_required", "turnstile_failed", "turnstile_unavailable",
                                "invalid_code", "challenge_expired", "challenge_used", "resend_too_soon",
                                "email_rate_limited", "too_many_attempts"}:
                    code = upstream
            except (ValueError, AttributeError, OSError, HTTPException):
                pass
        if code in UNREACHABLE:
            log_failure(f"HTTP {error.code}")
        raise SubscriptionError(code, error.code if error.code in {400, 401, 402, 409, 410, 429, 503} else 503) from None
    except (OSError, HTTPException) as error:
        reason = error.reason if isinstance(error, URLError) else error
        log_failure(type(reason).__name__)
        raise SubscriptionError("cloud_timeout" if isinstance(reason, TimeoutError) else "cloud_unavailable") from None
    except (ValueError, UnicodeError):
        log_failure("invalid response")
        raise SubscriptionError("cloud_response_invalid") from None


def _valid_credential(value: object) -> str:
    if (not isinstance(value, str) or not 20 <= len(value) <= 512
            or not value.isascii() or any(not (character.isalnum() or character in "_-") for character in value)):
        raise SubscriptionError("invalid_credential", 400)
    return value


def _public_account(document: dict) -> dict:
    account = document.get("account")
    subscription = document.get("subscription")
    public_subscription = ({key: subscription[key] for key in ("status", "entitled", "current_period_end", "cancel_at_period_end")
                            if key in subscription} if isinstance(subscription, dict) else None)
    if isinstance(subscription, dict) and isinstance(subscription.get("billing_status"), str):
        public_subscription["billing_status"] = subscription["billing_status"]
    if isinstance(subscription, dict) and type(subscription.get("checkout_trial_eligible")) is bool:
        public_subscription["checkout_trial_eligible"] = subscription["checkout_trial_eligible"]
    for key in ("wechat_available", "alipay_available", "reward_extended"):
        if isinstance(subscription, dict) and subscription.get(key) is True:
            public_subscription[key] = True
    trial = subscription.get("cardless_trial") if isinstance(subscription, dict) else None
    if isinstance(trial, dict):
        public_trial = {"eligible": trial.get("eligible") is True}
        for key in ("started_at", "expires_at"):
            value = trial.get(key)
            public_trial[key] = value if type(value) in (int, float) and math.isfinite(value) and value > 0 else None
        public_subscription["cardless_trial"] = public_trial
    referral = subscription.get("referral") if isinstance(subscription, dict) else None
    if (isinstance(referral, dict) and isinstance(referral.get("code"), str)
            and re.fullmatch(r"[A-Z0-9]{4,32}", referral["code"])
            and type(referral.get("rewarded")) is int and type(referral.get("limit")) is int):
        public_subscription["referral"] = {key: referral[key] for key in ("code", "rewarded", "limit")}
    return {
        "account": {key: account[key] for key in ("id", "created_at", "email") if key in account} if isinstance(account, dict) else None,
        "subscription": public_subscription,
    }


class SubscriptionClient:
    def __init__(self, base_url: str, *, store: CredentialStore | None = None, request=None,
                 browser_open=None, cache_path: Path | None = None, clock=time.time):
        self.base_url = validate_cloud_url(base_url)
        default_store = {"Darwin": KeychainCredentialStore, "Windows": WindowsCredentialStore}
        self.store = store or default_store.get(platform.system(), FileCredentialStore)(self.base_url)
        self.request = request or _request
        self.browser_open = browser_open or webbrowser.open
        self.lock = threading.RLock()
        self.checkout_request_id = None
        self.checkout_promotion_code = None
        self.checkout_plan = None
        self.checkout_method = None
        # The last successful entitlement read; None cache_path keeps it in memory only.
        self.cache_path, self.clock = cache_path, clock
        self.cache_lock = threading.Lock()
        self._entitlement = self._load_entitlement()
        self._read_ids = count(1)
        self._last_saved_read = 0
        self._rejected_session = None

    def _load_entitlement(self) -> dict | None:
        try:
            record = json.loads(self.cache_path.read_text()) if self.cache_path else None
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) and record.get("cloud") == self.base_url else None

    def _write_entitlement(self, record: dict | None) -> None:
        with self.cache_lock:
            self._entitlement = record
            if not self.cache_path:
                return
            try:
                if record is None:
                    self.cache_path.unlink(missing_ok=True)
                    return
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.cache_path.with_name(self.cache_path.name + "." + uuid.uuid4().hex)
                try:
                    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as output:
                        json.dump(record, output)
                    os.replace(temporary, self.cache_path)
                finally:
                    temporary.unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _digest(credential: str) -> str:
        return hashlib.sha256(credential.encode()).hexdigest()

    def reject_session(self, credential: str) -> None:
        # A worker can receive the 401 while the controller still has a fresh
        # positive entitlement. Bind the rejection to that exact device session.
        digest = self._digest(credential)
        self._rejected_session = digest
        if self.cache_path:
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                self.cache_path.with_suffix(f".{digest}.expired").touch(mode=0o600)
            except OSError:
                logging.getLogger(__name__).warning("Could not persist the device session expiry", exc_info=True)

    def _session_rejected(self, credential: str) -> bool:
        digest = self._digest(credential)
        return self._rejected_session == digest or bool(
            self.cache_path and self.cache_path.with_suffix(f".{digest}.expired").is_file())

    def _remember(self, credential: str, subscription, *, read_id: int, checkout_id=None) -> None:
        subscription = subscription if isinstance(subscription, dict) else {}
        period_end = subscription.get("current_period_end")
        with self.lock:
            # Network reads overlap. A late response must not replace a newer successful read.
            if read_id < self._last_saved_read or self.store.load() != credential or self._session_rejected(credential):
                return
            self._last_saved_read = read_id
            if checkout_id and checkout_id == self.checkout_request_id and subscription.get("entitled"):
                self.checkout_request_id = None
            self._write_entitlement({
                "cloud": self.base_url, "credential": self._digest(credential),
                "entitled": subscription.get("entitled") is True,
                "current_period_end": period_end if type(period_end) in (int, float) and math.isfinite(period_end) else None,
                "checked_at": self.clock()})

    def _cached_entitlement(self, credential: str, *, offline: bool) -> bool:
        with self.cache_lock:
            record = self._entitlement
        if (not record or record.get("credential") != self._digest(credential) or record.get("entitled") is not True
                or type(record.get("checked_at")) not in (int, float)
                or type(record.get("current_period_end")) not in (int, float)):
            return False
        now = self.clock()
        # A check dated after now (a clock set back, or an edited file) cannot extend access.
        if not record["checked_at"] <= now:
            return False
        if offline:
            return (now < record["checked_at"] + OFFLINE_GRACE_SECONDS
                    and now < record["current_period_end"] + PERIOD_GRACE_SECONDS)
        return now < record["checked_at"] + FRESH_SECONDS and now < record["current_period_end"]

    def token(self) -> str | None:
        with self.lock:
            value = self.store.load()
            return _valid_credential(value) if value else None

    def _call(self, path: str, *, method="GET", body=None, authenticated=False) -> dict:
        credential = self.token() if authenticated else None
        if authenticated and not credential:
            raise SubscriptionError("account_required", 401)
        return self.request(self.base_url, path, method=method, body=body, token=credential)

    def state(self) -> dict:
        state = {"edition": "commercial", "cloud_configured": True,
                 "billing_configured": None, "account_ready": False,
                 "email_login_configured": False, "turnstile_site_key": None, "billing_portal_available": False,
                 "credential_present": False, "account": None, "subscription": None, "plans": []}
        malformed = False
        try:
            credential = self.token()
        except SubscriptionError as error:
            if error.code != "invalid_credential":
                raise
            # Email login replaces a malformed saved value, so still load the login config.
            credential, malformed = None, True
        state["credential_present"] = bool(credential) or malformed
        checkout_id = self.checkout_request_id
        try:
            config = self._call("/v1/config")
            state["billing_configured"] = config.get("billing_configured") is True
            site_key = config.get("turnstile_site_key")
            if (isinstance(site_key, str) and 1 <= len(site_key) <= 32 and site_key.isascii()
                    and all(character.isalnum() or character in "_-" for character in site_key)):
                state["turnstile_site_key"] = site_key
            state["email_login_configured"] = config.get("email_login_configured") is True and bool(state["turnstile_site_key"])
            state["billing_portal_available"] = bool(config.get("billing_portal_url"))
            plans = config.get("plans")
            if isinstance(plans, list):
                state["plans"] = [{key: plan[key] for key in ("id", "label") if isinstance(plan.get(key), str)}
                                  for plan in plans if isinstance(plan, dict) and plan.get("id") in ("monthly", "yearly")]
            document = {}
            if credential:
                # Keep both responses and any rejection tied to the credential read for this state check.
                document = self.request(self.base_url, "/v1/account", method="GET", body=None, token=credential)
                read_id = next(self._read_ids)
                document.update(self.request(self.base_url, "/v1/subscription?refresh=1",
                                             method="GET", body=None, token=credential))
                self._remember(credential, document.get("subscription"), read_id=read_id, checkout_id=checkout_id)
        except SubscriptionError as error:
            if credential and error.code in {"invalid_credential", "account_required"}:
                self.reject_session(credential)
            # Local sign-out remains available when the cloud is unavailable.
            return {**state, "error": "invalid_credential" if malformed else error.code}
        if malformed:
            return {**state, "error": "invalid_credential"}
        return {**state, "account_ready": bool(credential), **_public_account(document)}

    def access(self) -> dict:
        """Read only the current entitlement; no account data crosses this boundary."""
        signed_out = {"edition": "commercial", "entitled": False, "reason": "signed_out"}
        try:
            credential = self.token()
        except SubscriptionError as error:
            if error.code == "invalid_credential":
                return signed_out
            raise
        if not credential or self._session_rejected(credential):
            return signed_out
        if self._cached_entitlement(credential, offline=False):
            return {"edition": "commercial", "entitled": True}
        read_id = next(self._read_ids)
        try:
            document = self.request(self.base_url, "/v1/subscription", method="GET", body=None, token=credential)
        except SubscriptionError as error:
            if error.code in {"invalid_credential", "account_required"}:
                self.reject_session(credential)
                return signed_out
            if error.code in UNREACHABLE and self._cached_entitlement(credential, offline=True):
                return {"edition": "commercial", "entitled": True}
            raise
        subscription = document.get("subscription")
        self._remember(credential, subscription, read_id=read_id)
        if isinstance(subscription, dict) and subscription.get("entitled") is True:
            return {"edition": "commercial", "entitled": True}
        return {"edition": "commercial", "entitled": False, "reason": "not_entitled"}

    def logout(self) -> dict:
        """Revoke this device where possible, then forget its local sign-in."""
        with self.lock:
            revoked = False
            try:
                if self.token():
                    self._call("/v1/auth/logout", method="POST", body={}, authenticated=True)
                revoked = True
            except SubscriptionError as error:
                revoked = error.code in {"invalid_credential", "account_required"}
            self.store.delete()
            self._write_entitlement(None)
            self.checkout_request_id = None
            return {"logged_out": True, "session_revoked": revoked}

    def start_email_login(self, email: str, turnstile_token: str | None = None, language: str = "zh") -> dict:
        if not isinstance(email, str) or not 3 <= len(email.strip()) <= 254:
            raise SubscriptionError("invalid_email", 400)
        if not isinstance(turnstile_token, str) or not turnstile_token.strip():
            raise SubscriptionError("turnstile_required", 400)
        if len(turnstile_token) > 2048:
            raise SubscriptionError("turnstile_failed", 400)
        document = self._call("/v1/auth/email/start", method="POST",
                              body={"email": email.strip(), "turnstile_token": turnstile_token,
                                    "language": language if language in ("zh", "en") else "zh"})
        challenge = document.get("challenge_id")
        if (not isinstance(challenge, str) or not 16 <= len(challenge) <= 200
                or not challenge.isascii() or any(not (c.isalnum() or c in "_-") for c in challenge)):
            raise SubscriptionError("cloud_response_invalid")
        return {"challenge_id": challenge, "expires_in": 600, "resend_after": 60}

    def start_trial(self) -> dict:
        with self.lock:
            self._call("/v1/trial/start", method="POST", body={}, authenticated=True)
            return self.state()

    def complete_email_login(self, challenge_id: str, code: str) -> dict:
        if (not isinstance(challenge_id, str) or not 16 <= len(challenge_id) <= 200
                or not challenge_id.isascii()
                or any(not (c.isalnum() or c in "_-") for c in challenge_id)
                or not isinstance(code, str) or len(code.strip()) != 6
                or not code.strip().isascii() or not code.strip().isdigit()):
            raise SubscriptionError("invalid_email_code", 400)
        with self.lock:
            try:
                previous = self.token()
            except SubscriptionError as error:
                if error.code != "invalid_credential":
                    raise
                previous = None
            document = self._call("/v1/auth/email/verify", method="POST",
                                  body={"challenge_id": challenge_id, "code": code.strip()})
            credential = _valid_credential(document.get("credential"))
            self.store.save(credential)
            if previous and previous != credential:
                try:
                    self.request(self.base_url, "/v1/auth/logout", method="POST", body={}, token=previous)
                except SubscriptionError:
                    pass
            self.checkout_request_id = None
            return self.state()

    def open_billing_login(self) -> dict:
        url = self._call("/v1/config").get("billing_portal_url")
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            if (not parsed or parsed.scheme != "https" or parsed.hostname != "billing.stripe.com"
                    or parsed.username or parsed.password or parsed.port not in {None, 443}
                    or not parsed.path.startswith("/p/login/")):
                raise ValueError
        except ValueError:
            raise SubscriptionError("billing_unconfigured") from None
        if not self.browser_open(url):
            raise SubscriptionError("browser_unavailable")
        return {"opened": True}

    def preview_promotion(self, code: str, plan: str) -> dict:
        with self.lock:
            offer = self._call("/v1/billing/promotion", method="POST", authenticated=True,
                               body={"promotion_code": code, "plan": plan})
            if offer.get("kind") not in ("free", "referral", "discount"):
                raise SubscriptionError("cloud_response_invalid")
            if offer["kind"] != "referral":
                prices = offer.get("prices")
                if (not isinstance(prices, dict) or not prices or not prices.keys() <= {"monthly", "yearly"}
                        or any(type(value) is not int or value < 0 for value in prices.values())
                        or (offer["kind"] == "free" and any(prices.values()))):
                    raise SubscriptionError("cloud_response_invalid")
            return {key: offer[key] for key in ("kind", "trial_days", "prices", "duration", "months")
                    if key in offer}

    def open_billing(self, action: str, promotion_code: str | None = None, plan: str = "monthly",
                     method: str = "card") -> dict:
        if method not in ("card", "wechat_pay", "alipay") or (method != "card" and action != "checkout"):
            raise SubscriptionError("invalid_billing_action", 400)
        if action not in {"checkout", "portal"}:
            raise SubscriptionError("invalid_billing_action", 400)
        if not isinstance(plan, str) or plan not in {"monthly", "yearly"}:
            raise SubscriptionError("invalid_billing_plan", 400)
        if promotion_code is not None:
            if not isinstance(promotion_code, str) or not 1 <= len(promotion_code.strip()) <= 200:
                raise SubscriptionError("invalid_promotion_code", 400)
            promotion_code = promotion_code.strip()
            if action != "checkout":
                raise SubscriptionError("invalid_billing_action", 400)
        with self.lock:
            if action == "checkout":
                if (not self.checkout_request_id or promotion_code != self.checkout_promotion_code
                        or plan != self.checkout_plan or method != self.checkout_method):
                    self.checkout_request_id = str(uuid.uuid4())
                self.checkout_promotion_code = promotion_code
                self.checkout_plan = plan
                self.checkout_method = method
                body = {"request_id": self.checkout_request_id}
                if method != "card":
                    body["method"] = method
                if plan != "monthly":
                    body["plan"] = plan
                if promotion_code:
                    body["promotion_code"] = promotion_code
            else:
                body = {}
            try:
                document = self._call("/v1/billing/" + action, method="POST", body=body, authenticated=True)
            except SubscriptionError as error:
                if error.code in {"checkout_expired", "checkout_completed"}:
                    self.checkout_request_id = None
                raise
            url = document.get("url")
            try:
                parsed = urlsplit(url) if isinstance(url, str) else None
                allowed = "checkout.stripe.com" if action == "checkout" else "billing.stripe.com"
                if (not parsed or parsed.scheme != "https" or parsed.hostname != allowed
                        or parsed.username or parsed.password or parsed.port not in {None, 443}):
                    raise ValueError
            except ValueError:
                raise SubscriptionError("billing_url_invalid") from None
            if not self.browser_open(url):
                raise SubscriptionError("browser_unavailable")
            return {"opened": True}


@lru_cache(maxsize=4)
def _client(base_url: str) -> SubscriptionClient:
    return SubscriptionClient(base_url, cache_path=ENTITLEMENT_CACHE)


def get_subscription_client() -> SubscriptionClient:
    return _client(cloud_url())


def subscription_access() -> dict:
    try:
        return get_subscription_client().access()
    except SubscriptionError as error:
        if error.code == "cloud_unconfigured":
            return {"edition": "commercial", "entitled": False}
        raise


def subscription_state() -> dict:
    try:
        return get_subscription_client().state()
    except SubscriptionError as error:
        if error.code == "cloud_unconfigured":
            return {"edition": "commercial", "cloud_configured": False, "billing_configured": False,
                    "account_ready": False, "account": None, "subscription": None, "error": error.code}
        raise

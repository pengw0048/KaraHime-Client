"""Authenticated lyric search and local search query planning."""
from __future__ import annotations

import gzip
import json
import re
import threading

from karoki.policy_protocol import MAX_REQUEST_BYTES, PROTOCOL_VERSION, validate_payload


class PolicyServiceError(RuntimeError):
    """A cloud decision could not be obtained; local fallback is forbidden."""


def _base_url(value: str) -> str:
    from karoki.subscription_client import SubscriptionError, validate_cloud_url
    try:
        return validate_cloud_url(value)
    except SubscriptionError:
        raise ValueError("KAROKI_CLOUD_URL must be an HTTPS origin (HTTP is only allowed on loopback)") from None


_SESSION = None
_SESSION_LOCK = threading.Lock()


def _session():
    """One keep-alive session, so each policy call skips a new TLS handshake."""
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            import requests
            _SESSION = requests.Session()
        return _SESSION


def _request(url: str, body: dict, headers: dict) -> dict:
    import requests
    data = gzip.compress(json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8"), 6)
    # The service owns the hedged attempts and fifteen-second deadline.
    timeout = 18
    try:
        with _session().post(url, data=data, headers=headers | {"Content-Encoding": "gzip"}, timeout=timeout,
                             allow_redirects=False, stream=True) as response:
            if response.status_code >= 300:
                message = {401: "Sign in to use the cloud policy service",
                           402: "An active subscription is required for cloud processing",
                           403: "An active subscription is required for cloud processing",
                           429: "The policy service is busy; please retry shortly"}.get(
                               response.status_code, f"Policy service request failed (HTTP {response.status_code})")
                failure = PolicyServiceError(message)
                failure.status = response.status_code
                failure.retry_after = response.headers.get("Retry-After")
                failure.retryable = (
                    response.status_code >= 500
                    or response.status_code == 429 and failure.retry_after is not None
                )
                raise failure
            data = b""
            for chunk in response.iter_content(65536):
                data += chunk
                if len(data) > MAX_REQUEST_BYTES:
                    raise PolicyServiceError("Policy service response exceeds the 2 MiB limit")
    except requests.RequestException:
        failure = PolicyServiceError("The policy service could not be reached; please retry")
        failure.retryable = True
        raise failure from None
    try:
        return json.loads(data)
    except (ValueError, UnicodeError):
        raise PolicyServiceError("The policy service returned invalid JSON") from None


class RemotePolicy:
    """Run decisions remotely while keeping download identities on the Mac.

    ``request`` is an optional synchronous transport taking (url, body, headers)
    and returning a decoded JSON object. Tokens are resolved at request time so
    login and logout take effect without restarting the pipeline.
    """

    mode = "commercial_remote"

    def __init__(self, base_url: str, token_provider, *, request=None):
        self.base_url = _base_url(base_url) if base_url else None
        self.token_provider = token_provider
        self.request = request or _request

    def _call(self, operation: str, payload: dict) -> dict:
        validate_payload(operation, payload)
        if self.base_url is None:
            from karoki.subscription_client import SubscriptionError
            raise SubscriptionError("cloud_unconfigured")
        token = self.token_provider()
        if (not isinstance(token, str) or not token.strip() or len(token) > 4096
                or any(ord(char) < 32 or ord(char) == 127 for char in token)):
            failure = PolicyServiceError("Sign in to use the cloud policy service")
            failure.status = 401  # the same as the service refusing the account
            raise failure
        body = {"protocol_version": PROTOCOL_VERSION, "payload": payload}
        url = self.base_url + "/v1/policy/" + operation
        headers = {"Authorization": "Bearer " + token,
                   "Content-Type": "application/json", "Accept": "application/json"}
        try:
            response = self.request(url, body, headers)
        except PolicyServiceError as error:
            if getattr(error, "status", None) == 401 and self.token_provider is _stored_token:
                from karoki.subscription_client import get_subscription_client
                get_subscription_client().reject_session(token)
            raise
        if (not isinstance(response, dict) or type(response.get("protocol_version")) is not int
                or response["protocol_version"] != PROTOCOL_VERSION
                or not isinstance(response.get("policy_version"), str)
                or not isinstance(response.get("result"), dict)):
            raise PolicyServiceError("The policy service returned an incompatible response")
        return response["result"]

    def query_plan(self, query: str, providers: list[str], kind: str = "song") -> dict:
        # Ordinary platform search is public; recording and lyric decisions stay remote.
        validate_payload("query_plan", {"query": query, "providers": providers, "kind": kind})
        suffix = " カラオケ" if re.search(r"[\u3040-\u30ff]", query) else (
            " 伴奏" if re.search(r"[\u3400-\u9fff]", query) else " instrumental")
        return {"query": query, "extra_query": query + suffix, "providers": list(providers), "limit": 5}

    def lyric_search_plan(self, sources: dict) -> dict:
        """Request optional search hypotheses without granting them song identity."""
        from karoki.lyric_search_contract import validate_plan
        result = self._call("lyric_search_plan", {"sources": sources})
        try:
            return validate_plan(result)
        except ValueError:
            raise PolicyServiceError("The policy service returned an invalid lyric search plan") from None


def _stored_token():
    from karoki.subscription_client import get_subscription_client
    return get_subscription_client().token()


def policy_from_environment(*, environ=None, token_provider=None, request=None):
    """Every decision goes to the cloud service; the app never decides lyrics locally."""
    if environ is None:
        from karoki.subscription_client import SubscriptionError, cloud_url
        try:
            base_url = cloud_url()
        except SubscriptionError as error:
            if error.code != "cloud_unconfigured":
                raise
            base_url = ""
    else:
        base_url = environ.get("KAROKI_CLOUD_URL", "")
    return RemotePolicy(base_url, token_provider or _stored_token, request=request)

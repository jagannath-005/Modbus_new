import json
import threading
from typing import Any

import httpx

from app.config import get_settings

# Snapshot original httpx.post so test suites that monkeypatch httpx.post keep intercepting calls.
_ORIG_HTTPX_POST = httpx.post
_CLIENT_LOCK = threading.Lock()
_SHARED_IPV4_CLIENT: httpx.Client | None = None
_SHARED_DEFAULT_CLIENT: httpx.Client | None = None

_DEFAULT_TIMEOUT = httpx.Timeout(connect=3.0, read=12.0, write=5.0, pool=3.0)


def _get_ipv4_client() -> httpx.Client:
    global _SHARED_IPV4_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_IPV4_CLIENT is None:
            _SHARED_IPV4_CLIENT = httpx.Client(
                transport=httpx.HTTPTransport(local_address="0.0.0.0"),
                timeout=_DEFAULT_TIMEOUT,
            )
        return _SHARED_IPV4_CLIENT


def _get_default_client() -> httpx.Client:
    global _SHARED_DEFAULT_CLIENT
    with _CLIENT_LOCK:
        if _SHARED_DEFAULT_CLIENT is None:
            _SHARED_DEFAULT_CLIENT = httpx.Client(timeout=_DEFAULT_TIMEOUT)
        return _SHARED_DEFAULT_CLIENT


def post_llm_json(
    system_prompt: str,
    user_content: str,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """
    Call the configured OpenAI-compatible /chat/completions endpoint and parse JSON.

    Uses a shared IPv4-bound persistent httpx.Client to avoid multi-second IPv6
    Happy-Eyeballs connection stalls and repeated TLS CA-bundle reloads, while remaining
    compatible with tests that monkeypatch httpx.post.
    """
    settings = get_settings()
    url = f"{settings.llm_api_base.rstrip('/')}/chat/completions"
    headers = {"Authorization": f"Bearer {settings.llm_api_key}"}
    payload = {
        "model": settings.llm_model,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0,
    }

    if httpx.post is not _ORIG_HTTPX_POST:
        resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        resp.raise_for_status()
        return json.loads(resp.json()["choices"][0]["message"]["content"])

    req_timeout = httpx.Timeout(connect=3.0, read=timeout, write=5.0, pool=3.0)
    try:
        resp = _get_ipv4_client().post(url, headers=headers, json=payload, timeout=req_timeout)
    except OSError:
        # Fallback to default dual-stack client only if host lacks IPv4 connectivity.
        resp = _get_default_client().post(url, headers=headers, json=payload, timeout=req_timeout)

    resp.raise_for_status()
    return json.loads(resp.json()["choices"][0]["message"]["content"])

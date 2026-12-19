"""Provider-specific OpenAI-compatible client construction and request dispatch."""

import hashlib
import hmac
import logging
import secrets
import threading

logger = logging.getLogger(__name__)


class ProviderGateway:
    """Cache provider clients and dispatch chat completion requests.

    Routing, quotas, retries, cooldowns, and response policy deliberately remain
    with the caller so extracting this adapter does not change agent behavior.
    """

    def __init__(self, client_factory=None):
        if client_factory is None:
            from openai import OpenAI

            client_factory = OpenAI
        self._client_factory = client_factory
        self._clients = {}
        self._dynamic_key_fingerprints = {}
        self._fingerprint_key = secrets.token_bytes(32)
        self._lock = threading.RLock()

    def _fingerprint(self, api_key):
        return hmac.new(
            self._fingerprint_key,
            str(api_key or "").encode("utf-8"),
            hashlib.sha256,
        ).digest()

    def client(self, name, api_key, base_url, timeout, dynamic_key=False):
        """Return a cached client; refresh dynamically supplied credentials."""
        with self._lock:
            client = self._clients.get(name)
            fingerprint = self._fingerprint(api_key) if dynamic_key else None
            previous = self._dynamic_key_fingerprints.get(name)
            if client is not None and dynamic_key and (
                previous is None or not hmac.compare_digest(previous, fingerprint)
            ):
                logger.info("Provider %s API credential changed; recreating cached client", name)
                client = None
            if client is None:
                client = self._client_factory(
                    base_url=base_url,
                    api_key=api_key,
                    timeout=timeout,
                    max_retries=0,
                )
                self._clients[name] = client
                if dynamic_key:
                    self._dynamic_key_fingerprints[name] = fingerprint
            return client

    def complete(
        self,
        name,
        api_key,
        base_url,
        client_timeout,
        model,
        messages,
        max_tokens,
        temperature,
        request_timeout,
        dynamic_key=False,
    ):
        """Send exactly one completion request; never retry or log request data."""
        client = self.client(
            name,
            api_key=api_key,
            base_url=base_url,
            timeout=client_timeout,
            dynamic_key=dynamic_key,
        )
        return client.chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=request_timeout,
        )

"""Provider-specific authentication; orchestration/validation stay in provider.py."""

from __future__ import annotations

import base64
import os
import ssl
import threading
import time
import uuid

import httpx


def is_basic_credential(value):
    try:
        return ":" in base64.b64decode(value, validate=True).decode()
    except (ValueError, UnicodeDecodeError):
        return False


class RequestPacer:
    """Space free-tier HTTP requests, including validation retries."""

    def __init__(self, interval, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self._next = 0.0
        self._lock = threading.Lock()

    def __call__(self, request):
        with self._lock:
            delay = self._next - self.clock()
            if delay > 0:
                self.sleep(delay)
            self._next = self.clock() + self.interval


class GigaOAuth(httpx.Auth):
    """Refresh access tokens in memory, without logging credentials/token bodies."""

    def __init__(self, credentials, scope, client, url, clock=time.time):
        self._credentials = credentials.removeprefix("Basic ").strip()
        self.scope, self._client, self.url, self.clock = scope, client, url, clock
        self._token = None
        self._expires = 0
        self._lock = threading.Lock()

    def token(self, force=False):
        with self._lock:
            if not force and self._token and self.clock() + 60 < self._expires:
                return self._token
            response = self._client.post(
                self.url,
                headers={
                    "Authorization": "Basic " + self._credentials,
                    "RqUID": str(uuid.uuid4()),
                    "Accept": "application/json",
                },
                data={"scope": self.scope},
            )
            response.raise_for_status()
            body = response.json()
            expires = float(body["expires_at"])
            self._expires = expires / 1000 if expires > 100_000_000_000 else expires
            self._token = body["access_token"]
            return self._token

    def auth_flow(self, request):
        request.headers["Authorization"] = "Bearer " + self.token()
        response = yield request
        if response.status_code == 401:
            response.read()
            request.headers["Authorization"] = "Bearer " + self.token(force=True)
            yield request


def giga_client(credentials, timeout):
    from openai import OpenAI

    context = ssl.create_default_context()
    from pathlib import Path

    context.load_verify_locations(
        str(Path(__file__).parent / "resources/russian_trusted_root_ca.pem")
    )
    if os.getenv("GIGACHAT_CA_BUNDLE"):
        context.load_verify_locations(os.environ["GIGACHAT_CA_BUNDLE"])
    auth_client = httpx.Client(verify=context, timeout=timeout)
    auth = GigaOAuth(
        credentials,
        os.getenv("GIGACHAT_SCOPE", "GIGACHAT_API_PERS"),
        auth_client,
        os.getenv("GIGACHAT_AUTH_URL", "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"),
    )
    http_client = httpx.Client(verify=context, timeout=timeout, auth=auth)
    return OpenAI(
        api_key="managed-oauth",
        base_url=os.getenv("GIGACHAT_BASE_URL", "https://api.giga.chat/v1"),
        timeout=timeout,
        max_retries=0,
        http_client=http_client,
    ), auth_client


def configure(provider, mode=None):
    from openai import OpenAI

    cloud_key = os.getenv("GIGACHAT_CLOUD_KEY", "")
    credentials = (
        os.getenv("GIGACHAT_AUTH_KEY")
        or os.getenv("GIGACHAT_CREDENTIALS")
        or (cloud_key if is_basic_credential(cloud_key) else "")
    )
    provider.mode = (
        mode or os.getenv("LLM_MODE") or ("gigachat" if credentials else "cloudru")
    ).lower()
    provider.client = None
    provider._aux_clients = []
    timeout = float(os.getenv("LLM_TIMEOUT", "60"))
    if provider.mode == "openrouter":
        key = os.getenv("OPENROUTER_API_KEY") or os.getenv("LLM_API_KEY")
        provider.model = os.getenv("OPENROUTER_MODEL") or os.getenv("LLM_MODEL", "")
        if key and not provider.model:
            raise ValueError("Задайте OPENROUTER_MODEL или LLM_MODEL")
        if key:
            provider.client = OpenAI(
                api_key=key,
                base_url=os.getenv("OPENROUTER_BASE_URL")
                or os.getenv("LLM_BASE_URL", "https://openrouter.ai/api/v1"),
                timeout=timeout,
                max_retries=0,
                http_client=httpx.Client(
                    timeout=timeout,
                    event_hooks={
                        "request": [
                            RequestPacer(
                                float(
                                    os.getenv(
                                        "OPENROUTER_MIN_INTERVAL",
                                        "3.2" if provider.model.endswith(":free") else "0",
                                    )
                                )
                            )
                        ]
                    },
                ),
            )
    elif provider.mode == "gigachat":
        provider.model = os.getenv("GIGACHAT_MODEL", "GigaChat-2-Max").removeprefix("GigaChat/")
        if credentials:
            provider.client, auth_client = giga_client(credentials, timeout)
            provider._aux_clients.append(auth_client)
    elif provider.mode == "cloudru":
        provider.model = os.getenv("GIGACHAT_MODEL", "GigaChat/GigaChat-2-Max")
        if "/" not in provider.model:
            provider.model = "GigaChat/" + provider.model
        if cloud_key and not is_basic_credential(cloud_key):
            provider.client = OpenAI(
                api_key=cloud_key,
                base_url=os.getenv("CLOUDRU_BASE_URL", "https://foundation-models.api.cloud.ru/v1"),
                timeout=timeout,
                max_retries=0,
            )
    else:
        raise ValueError("LLM_MODE: openrouter | gigachat | cloudru")
    provider.embedding_backend = os.getenv("EMBEDDING_BACKEND") or (
        "cloudru" if provider.mode == "cloudru" and cloud_key else "local"
    )
    if provider.embedding_backend not in {"local", "cloudru", "gigachat"}:
        raise ValueError("EMBEDDING_BACKEND: local | gigachat | cloudru")
    provider.embedding_model = (
        os.getenv(
            "LOCAL_EMBEDDING_MODEL", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        )
        if provider.embedding_backend == "local"
        else os.getenv("GIGACHAT_EMBEDDING_MODEL", "Embeddings")
        if provider.embedding_backend == "gigachat"
        else os.getenv("GIGACHAT_CLOUD_EMBEDDING_MODEL", "ai-sage/Giga-Embeddings-instruct-3B")
    )
    provider._embedding_client = provider.client
    if provider.embedding_backend == "gigachat" and provider.mode != "gigachat":
        if not credentials:
            raise ValueError("Для GigaChat embeddings нужен OAuth ключ")
        provider._embedding_client, auth_client = giga_client(credentials, timeout)
        provider._aux_clients.extend([provider._embedding_client, auth_client])
    elif provider.embedding_backend == "cloudru" and provider.mode != "cloudru":
        if not cloud_key or is_basic_credential(cloud_key):
            raise ValueError("Для Cloud.ru embeddings нужен Cloud.ru API key")
        provider._embedding_client = OpenAI(
            api_key=cloud_key,
            base_url=os.getenv("CLOUDRU_BASE_URL", "https://foundation-models.api.cloud.ru/v1"),
            timeout=timeout,
            max_retries=0,
        )
        provider._aux_clients.append(provider._embedding_client)

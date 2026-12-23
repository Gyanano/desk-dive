"""OpenAI-compatible multimodal cloud brain client."""
import asyncio
import json
import os
import time
from urllib.parse import urlsplit

import httpx

from inference.protocol import build_agent_step_request, parse_ptc, ptc_payload
from paths import app_root
from telemetry import elapsed_ms, log


def _load_env_key(env_name: str) -> str:
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    env_file = app_root() / ".env"
    if not env_file.is_file():
        return ""
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            k, v = stripped.split("=", 1)
            if k.strip() == env_name:
                return v.strip().strip('"').strip("'")
    except OSError:
        return ""
    return ""


def _validate_endpoint_url(url_str: str) -> None:
    url = urlsplit(url_str)
    is_local = url.hostname in ("127.0.0.1", "::1", "localhost")
    if url.scheme not in ("https", "http") or (url.scheme == "http" and not is_local):
        raise ValueError("Cloud brain requires https (http allowed only for localhost mocks)")
    if not url.hostname or url.username is not None or url.password is not None:
        raise ValueError("Invalid cloud brain endpoint URL")


class CloudBrainClient:
    def __init__(self, config: dict, *, api_key: str | None = None):
        _validate_endpoint_url(config["url"])
        self.config = dict(config)
        self._explicit_api_key = api_key is not None
        self.api_key = api_key if api_key is not None else _load_env_key(
            self.config.get("api_key_env", "DEEPSEEK_API_KEY")
        )
        self.http = None
        self.task = None
        self._warm_task = None
        self.streaming = asyncio.Event()
        self.closed = asyncio.Event()
        self.cancelled = False

    def update_config(self, config: dict, *, api_key: str | None = None) -> None:
        """Hot-reload endpoint URL, model, thinking knob, and API key after saving settings."""
        merged = {**self.config, **(config or {})}
        _validate_endpoint_url(merged["url"])
        self.config = merged
        if api_key is not None:
            self.api_key = api_key
            self._explicit_api_key = True
        elif not self._explicit_api_key:
            self.api_key = _load_env_key(self.config.get("api_key_env", "DEEPSEEK_API_KEY"))

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    async def __aenter__(self):
        self.http = await asyncio.to_thread(
            httpx.AsyncClient, trust_env=False, follow_redirects=False,
            timeout=httpx.Timeout(self.config.get("timeout_s", 30), connect=5),
        )
        self._warm_task = None
        if self.configured:
            self._warm_task = asyncio.create_task(self.warm_connection(), name="cloud-tls-warm")
        return self

    async def warm_connection(self):
        """Pre-warm TLS/HTTP keep-alive socket so Turn 1 skips handshake latency."""
        if not self.http:
            return
        parsed = urlsplit(self.config["url"])
        base = f"{parsed.scheme}://{parsed.netloc}/"
        try:
            await self.http.head(base, timeout=2.5)
        except Exception:
            pass

    async def __aexit__(self, *_):
        warm = getattr(self, "_warm_task", None)
        if warm and not warm.done():
            warm.cancel()
            await asyncio.gather(warm, return_exceptions=True)
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        if self.http:
            await self.http.aclose()

    async def infer_agent_turn(self, loop_messages, metrics):
        """Run one turn of the multi-turn closed-loop multimodal agent thread."""
        if not self.configured:
            raise RuntimeError("Cloud brain API key not configured")
        if self.task is not None:
            raise RuntimeError("Only one cloud inference at a time")
        body_obj = build_agent_step_request(self.config, loop_messages)
        return await self._dispatch(body_obj, parse_ptc, metrics, name="cloud-agent-loop")

    async def infer_ptc(self, instruction, temporal_images, metrics, *,
                        image_size=None, window_title="",
                        memory_text="", history_messages=(),
                        replan_note="", executed_log=(), open_windows=()):
        if not self.configured:
            raise RuntimeError("Cloud brain API key not configured")
        if self.task is not None:
            raise RuntimeError("Only one cloud inference at a time")
        body_obj = ptc_payload(
            self.config, instruction, temporal_images,
            image_size=image_size,
            window_title=window_title, memory_text=memory_text,
            history_messages=history_messages,
            replan_note=replan_note, executed_log=executed_log,
            open_windows=open_windows,
        )
        return await self._dispatch(body_obj, parse_ptc, metrics, name="cloud-ptc")

    async def _dispatch(self, body_obj, parser, metrics, *, name):
        self.streaming.clear()
        self.closed.clear()
        self.cancelled = False
        self.task = asyncio.create_task(self._stream(body_obj, parser, metrics), name=name)
        try:
            return await self.task
        except asyncio.CancelledError:
            self.cancelled = self.task.cancelled()
            log("cloud_http_cancelled", task_cancelled=self.cancelled, closed=self.closed.is_set())
            raise
        finally:
            self.task = None

    async def _stream(self, body_obj, parser, metrics):
        body = await asyncio.to_thread(
            lambda: json.dumps(body_obj, ensure_ascii=False, separators=(",", ":")).encode()
        )
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        response = None
        start = time.perf_counter()
        try:
            async with asyncio.timeout(self.config.get("timeout_s", 30)):
                async with self.http.stream("POST", self.config["url"], content=body, headers=headers) as response:
                    response.raise_for_status()
                    self.streaming.set()
                    log("cloud_http_stream", status=response.status_code, headers_ms=elapsed_ms(start))
                    text = await self._read_sse(response, start, metrics)
            return parser(text)
        finally:
            if response is None or response.is_closed:
                self.closed.set()
            self.streaming.clear()
            metrics["T_cloud_http"] = elapsed_ms(start)

    @staticmethod
    async def _read_sse(response, start, metrics):
        text = ""
        first = last = None
        count = None
        finish = None
        done = False
        async for line in response.aiter_lines():
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                raise ValueError("Expected SSE data")
            data = line[5:].strip()
            if data == "[DONE]":
                done = True
                continue
            if done:
                raise ValueError("Data after stream terminator")
            obj = json.loads(data)
            if "error" in obj:
                raise ValueError("Server error in cloud stream")
            usage = obj.get("usage") or {}
            if usage:
                count = usage.get("completion_tokens") or count
                if "prompt_cache_hit_tokens" in usage:
                    metrics["prompt_cache_hit_tokens"] = usage["prompt_cache_hit_tokens"]
                if "prompt_cache_miss_tokens" in usage:
                    metrics["prompt_cache_miss_tokens"] = usage["prompt_cache_miss_tokens"]
            choices = obj.get("choices") or []
            if not choices:
                continue
            choice = choices[0]
            finish = choice.get("finish_reason") or finish
            content = (choice.get("delta") or {}).get("content")
            if content:
                last = time.perf_counter()
                if first is None:
                    first = last
                    metrics["T_ttft"] = round((first - start) * 1000, 3)
                text += content
                if len(text) > 16384:
                    raise ValueError("Cloud plan too long")
        if not done or finish not in (None, "stop") or first is None:
            raise ValueError("Incomplete cloud generation")
        generation = last - first
        metrics["T_gen"] = round(generation * 1000, 3)
        if type(count) is int and count > 0:
            metrics["tokens"] = count
            if count > 1 and generation > 0:
                metrics["tokens_per_sec"] = round((count - 1) / generation, 2)
        return text

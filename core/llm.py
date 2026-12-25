"""OpenAI-compatible LLM client."""
from __future__ import annotations

import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .config import Settings, load_settings


def chat_json(messages: list[dict], settings: Settings | None = None) -> dict:
    settings = settings or load_settings()
    if not settings.api_key:
        raise ValueError("未配置大模型 API Key，请填写 config.json 或 AI_NEWS_API_KEY")
    endpoint = settings.base_url + "/chat/completions"
    payload = {
        "model": settings.model,
        "messages": messages,
        "temperature": 0.1,
        "response_format": {"type": "json_object"},
    }
    req = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + settings.api_key)
    try:
        with urlopen(req, timeout=settings.timeout) as response:
            raw = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        # Some OpenAI-compatible providers do not implement response_format.
        if exc.code == 400 and "response_format" in detail:
            payload.pop("response_format", None)
            retry = Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST")
            retry.add_header("Content-Type", "application/json")
            retry.add_header("Authorization", "Bearer " + settings.api_key)
            try:
                with urlopen(retry, timeout=settings.timeout) as response:
                    raw = response.read().decode("utf-8")
            except HTTPError as retry_exc:
                retry_detail = retry_exc.read().decode("utf-8", errors="replace")[:500]
                raise RuntimeError(f"模型接口返回 HTTP {retry_exc.code}: {retry_detail}") from retry_exc
        else:
            raise RuntimeError(f"模型接口返回 HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"模型接口连接失败: {exc.reason}") from exc
    try:
        outer = json.loads(raw)
        content = outer["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return json.loads(content)
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
        raise RuntimeError("模型响应不是可解析的 JSON") from exc

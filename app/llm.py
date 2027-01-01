"""可配置的大模型调用（OpenAI 兼容接口）。

- 支持任何 OpenAI 兼容的 Chat Completions 服务（DeepSeek、通义千问、Kimi、智谱、OpenAI 等）；
- 要求模型输出 JSON，解析后用 Pydantic 校验，失败时带错误信息重试；
- 每次调用写入 llm_calls 表，便于追溯异常、统计耗时。
"""
from __future__ import annotations

import json
import re
import time
from typing import Callable, Type, TypeVar

from pydantic import BaseModel, ValidationError

from . import config, db

T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    pass


# 测试时可替换为假的实现：fn(messages, purpose) -> str
_override: Callable[[list[dict], str], str] | None = None


def set_override(fn: Callable[[list[dict], str], str] | None) -> None:
    global _override
    _override = fn


def _chat(messages: list[dict], purpose: str, json_mode: bool) -> str:
    if _override is not None:
        return _override(messages, purpose)
    cfg = config.load_config()
    if not cfg.get("api_key"):
        raise LLMError("尚未配置 API Key，请先在“设置”页填写大模型接口信息。")
    from openai import OpenAI

    client = OpenAI(base_url=cfg["base_url"], api_key=cfg["api_key"], timeout=cfg["timeout"])
    kwargs = dict(model=cfg["model"], messages=messages, temperature=cfg["temperature"])
    if cfg.get("max_tokens"):
        kwargs["max_tokens"] = int(cfg["max_tokens"])
    if json_mode and cfg.get("json_mode", True):
        kwargs["response_format"] = {"type": "json_object"}
    resp = client.chat.completions.create(**kwargs)
    content = resp.choices[0].message.content or ""
    if resp.choices[0].finish_reason == "length":
        raise LLMError("模型输出被截断（达到 max_tokens），请在设置中调大 max_tokens 后重试。")
    return content


def extract_json(text: str) -> dict:
    text = text.strip()
    # 去掉部分推理模型输出的思考过程
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        return json.loads(text[start : end + 1])
    raise json.JSONDecodeError("未找到 JSON 对象", text, 0)


def call_json(system: str, user: str, schema: Type[T], purpose: str, retries: int = 1,
              extra_check: Callable[[T], list[str]] | None = None) -> T:
    """调用模型并返回经过 schema 校验的对象。

    extra_check 返回问题列表时，会把问题反馈给模型重试一次（如核心检查点未覆盖）。
    若重试后仍有 extra_check 问题，则返回最后一次结果（由调用方记录覆盖缺口）。
    """
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    last_err = ""
    last_obj: T | None = None
    for attempt in range(retries + 1):
        t0 = time.time()
        raw = ""
        try:
            raw = _chat(messages, purpose, json_mode=True)
            data = extract_json(raw)
            obj = schema.model_validate(data)
            problems = extra_check(obj) if extra_check else []
            _log(purpose, user, raw, time.time() - t0, ok=True,
                 error=("; ".join(problems) if problems else None))
            if not problems:
                return obj
            last_obj = obj
            last_err = "；".join(problems)
        except (json.JSONDecodeError, ValidationError) as e:
            last_err = f"输出格式不符合要求：{str(e)[:1500]}"
            _log(purpose, user, raw, time.time() - t0, ok=False, error=last_err)
        except LLMError as e:
            _log(purpose, user, raw, time.time() - t0, ok=False, error=str(e))
            raise
        except Exception as e:  # 网络/鉴权等错误
            _log(purpose, user, raw, time.time() - t0, ok=False, error=repr(e))
            raise LLMError(f"调用大模型失败：{e}") from e
        if attempt < retries:
            messages = messages + [
                {"role": "assistant", "content": raw[:6000]},
                {"role": "user", "content": f"上一次输出存在问题：{last_err}\n请修正后重新输出完整的 JSON，不要输出其他内容。"},
            ]
    if last_obj is not None:
        return last_obj
    raise LLMError(f"模型输出多次校验失败：{last_err}")


def _log(purpose: str, prompt: str, response: str, duration: float, ok: bool, error: str | None) -> None:
    cfg = config.load_config()
    try:
        db.insert("llm_calls", {
            "purpose": purpose,
            "model": "override" if _override else cfg.get("model"),
            "prompt_chars": len(prompt),
            "response_text": response[:20000],
            "duration_sec": round(duration, 2),
            "ok": 1 if ok else 0,
            "error": error,
            "created_at": db.now(),
        })
    except Exception:
        pass


def test_connection() -> dict:
    t0 = time.time()
    raw = _chat(
        [{"role": "system", "content": "你是接口连通性测试助手。只输出 JSON。"},
         {"role": "user", "content": '请输出 {"ok": true, "msg": "你好"}'}],
        "connection_test", json_mode=True,
    )
    return {"ok": True, "duration_sec": round(time.time() - t0, 2), "raw": raw[:200]}

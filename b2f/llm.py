"""LLM API 抽象层 — OpenAI 兼容接口。

支持的环境变量：
  B2F_API_KEY       API Key（必填，也可用 OPENAI_API_KEY）
  B2F_API_URL       接口地址（默认 https://api.openai.com/v1/chat/completions）
  B2F_MODEL         模型名（默认 gpt-4o-mini）
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Optional

DEFAULT_API_URL = "https://api.openai.com/v1/chat/completions"
DEFAULT_MODEL = "gpt-4o-mini"


def call_llm(
    system_prompt: str,
    user_prompt: str,
    api_key: Optional[str] = None,
    api_url: Optional[str] = None,
    model: Optional[str] = None,
    expect_json: bool = True,
) -> str:
    """调用 OpenAI 兼容接口的 LLM。

    Parameters
    ----------
    system_prompt : str
        系统提示词。
    user_prompt : str
        用户提示词。
    api_key : str, optional
        API Key，默认从环境变量读取。
    api_url : str, optional
        接口地址，默认从环境变量或内置默认值读取。
    model : str, optional
        模型名，默认从环境变量或内置默认值读取。
    expect_json : bool
        是否期望 JSON 格式响应。

    Returns
    -------
    str
        LLM 返回的文本内容。
    """
    api_key = api_key or os.environ.get("B2F_API_KEY") or os.environ.get("OPENAI_API_KEY")
    api_url = api_url or os.environ.get("B2F_API_URL") or DEFAULT_API_URL
    model = model or os.environ.get("B2F_MODEL") or DEFAULT_MODEL

    if not api_key:
        raise ValueError(
            "需要设置 API Key。请设置环境变量 B2F_API_KEY 或 OPENAI_API_KEY。\n"
            "  export B2F_API_KEY=sk-xxx\n"
            "支持自定义接口: export B2F_API_URL=https://your-endpoint/v1/chat/completions"
        )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    payload_dict: dict = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 4096,
    }

    if expect_json:
        # 仅部分 API 支持 response_format，若不支持可降级
        try:
            payload_dict["response_format"] = {"type": "json_object"}
        except Exception:
            pass

    payload = json.dumps(payload_dict).encode("utf-8")

    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            # urllib's default UA is blocked by some OpenAI-compatible providers
            # (e.g. Cloudflare bot protection); a real UA avoids a false 403.
            "User-Agent": "business2financial/1.0",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            return result["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8")
        raise RuntimeError(f"LLM API 调用失败 (HTTP {e.code}): {body}")
    except (json.JSONDecodeError, KeyError) as e:
        raise RuntimeError(f"LLM 返回格式异常: {e}")
    except Exception as e:
        raise RuntimeError(f"LLM API 调用异常: {e}")


def call_llm_parse_json(
    system_prompt: str,
    user_prompt: str,
    **kwargs,
) -> dict:
    """调用 LLM 并解析返回的 JSON。"""
    content = call_llm(system_prompt, user_prompt, **kwargs)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        # 尝试从 markdown 代码块中提取
        import re
        m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", content, re.DOTALL)
        if m:
            return json.loads(m.group(1))
        raise ValueError(f"LLM 返回不是有效 JSON:\n{content[:500]}")

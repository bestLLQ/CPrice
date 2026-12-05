
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .constants import CAPTCHA_TYPES
from .errors import CaptchaError, ChallengeExpired


def as_type(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def unwrap_response(resp: dict | str) -> dict:
    if isinstance(resp, str):
        resp = json.loads(resp)
    if not isinstance(resp, dict):
        raise CaptchaError(f"response 不是对象: {type(resp).__name__}")
    data = resp.get("data", resp)
    if isinstance(data, str):
        text = data.strip()
        if text.startswith("{"):
            data = json.loads(text)
    if not isinstance(data, dict):
        raise CaptchaError("app_call data 不是 JSON 对象")
    return data


def is_blank_bg(value: Any) -> bool:
    return not value or (isinstance(value, str) and "https://davstatic" in value)


def split_bg_list(bg_list: Any) -> tuple[int | None, str | None, list[str], list[int]]:
    if isinstance(bg_list, str):
        text = bg_list.strip()
        items = None
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    items = list(parsed)
            except Exception:
                items = None
        if items is None:
            items = [bg_list]
    elif isinstance(bg_list, (list, tuple)):
        items = list(bg_list)
    else:
        items = []

    blank_index = next((i for i, item in enumerate(items) if is_blank_bg(item)), None)
    candidates: list[str] = []
    source_indices: list[int] = []
    for i, item in enumerate(items):
        if i == blank_index or not isinstance(item, str) or not item:
            continue
        candidates.append(item)
        source_indices.append(i)
    blank_image = None
    if blank_index is not None and isinstance(items[blank_index], str):
        blank_image = items[blank_index] or None
    return blank_index, blank_image, candidates, source_indices


@dataclass(slots=True)
class Challenge:
    raw: dict
    data: dict
    type: int
    session_id: str = ""
    no: str = ""
    bg_image: str | None = None
    piece_image: str | None = None
    prompt_image: str | None = None
    candidates: list[str] = field(default_factory=list)
    candidate_source_indices: list[int] = field(default_factory=list)
    bg_list: list[Any] = field(default_factory=list)
    blank_index: int | None = None
    blank_image: str | None = None
    feedback: Any = None

    @property
    def type_name(self) -> str:
        return CAPTCHA_TYPES.get(self.type, f"未知题型({self.type})")


def parse_challenge(resp: dict | str) -> Challenge:
    raw = json.loads(resp) if isinstance(resp, str) else resp
    if not isinstance(raw, dict):
        raise CaptchaError("响应不是对象")
    if raw.get("code") not in (None, 1):
        code = raw.get("code")
        msg = raw.get("msg") or raw.get("message") or ""
        if code == 0 and ("过期" in str(msg) or "expired" in str(msg).lower()):
            raise ChallengeExpired(str(msg))
        raise CaptchaError(f"app_call 失败: code={code} msg={msg}")

    data = unwrap_response(raw)
    raw_bg_list = data.get("bgList") or []
    if isinstance(raw_bg_list, str):
        text = raw_bg_list.strip()
        parsed = None
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except Exception:
                parsed = None
        raw_bg_list = parsed if isinstance(parsed, list) else [raw_bg_list]
    bg_list = list(raw_bg_list)
    blank_index, blank, candidates, source_indices = split_bg_list(bg_list)

    type_value = data.get("type")
    if type_value is None:
        type_value = 5 if candidates else 0

    return Challenge(
        raw=raw,
        data=data,
        type=as_type(type_value),
        session_id=str(data.get("sessionId") or data.get("sessionID") or ""),
        no=str(data.get("no") or ""),
        bg_image=data.get("bgImage") or data.get("bgImageUrl"),
        piece_image=data.get("image") or data.get("imageUrl"),
        prompt_image=data.get("image") if as_type(type_value) in (3, 5) else None,
        candidates=candidates,
        candidate_source_indices=source_indices,
        bg_list=bg_list,
        blank_index=blank_index,
        blank_image=blank,
        feedback=data.get("feedback"),
    )


def verify_succeeded(resp: dict) -> bool:
    return bool(resp and resp.get("code") == 1)


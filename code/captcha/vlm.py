
from __future__ import annotations

import base64
import io
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from PIL import Image

from .errors import VlmError
from .images import CandidateMatch, open_image

DEFAULT_TIMEOUT = 20.0
DEFAULT_MAX_SIDE = 512
DEFAULT_JPEG_QUALITY = 88
DEFAULT_CONFIDENCE = 0.75
DEFAULT_MIN_CONFIDENCE = 0.45
DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DEEPSEEK_MODEL = "deepseek-flash"
PROVIDERS = ("auto", "deepseek", "custom")
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "dewu-captcha" / "vlm.json"

Transport = Callable[[str, dict, dict, float], dict]


def local_config_path() -> Path:
    override = os.environ.get("DEWU_VLM_CONFIG", "").strip()
    return Path(override).expanduser() if override else DEFAULT_CONFIG_PATH


def _json_env(name: str) -> dict:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except Exception as exc:
        raise VlmError(f"{name} 不是合法 JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise VlmError(f"{name} 必须是 JSON 对象")
    return {str(k): str(v) for k, v in value.items()}


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    text = str(value).strip().lower()
    if text in ("1", "true", "yes", "on"):
        return True
    if text in ("0", "false", "no", "off"):
        return False
    return default


@dataclass(slots=True)
class VlmConfig:

    provider: str = "custom"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    timeout: float = DEFAULT_TIMEOUT
    auth_header: str = "Authorization"
    auth_scheme: str = "Bearer"
    max_side: int = DEFAULT_MAX_SIDE
    jpeg_quality: int = DEFAULT_JPEG_QUALITY
    image_detail: str = ""
    json_mode: bool = False
    thinking: str = ""
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def configured(self) -> bool:
        if not (self.base_url.strip() and self.model.strip()):
            return False
        if self.provider == "deepseek" and not self.api_key.strip():
            return False
        return True

    @property
    def setup_hint(self) -> str:
        if self.provider == "deepseek":
            return "DEEPSEEK_API_KEY（或 DEWU_VLM_API_KEY）"
        return "DEWU_VLM_BASE_URL 和 DEWU_VLM_MODEL"

    @property
    def endpoint(self) -> str:
        base = self.base_url.strip().rstrip("/")
        if not base:
            return ""
        if base.endswith("/chat/completions"):
            return base
        return base + "/chat/completions"

    @classmethod
    def from_env(cls, *, config_path: str | Path | None = None,
                 base_url: str | None = None, model: str | None = None,
                 timeout: float | None = None,
                 provider: str | None = None) -> "VlmConfig":
        data: dict[str, Any] = {}
        if config_path:
            path = Path(config_path)
            if not path.is_file():
                raise VlmError(f"多模态配置文件不存在: {path}")
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise VlmError(f"多模态配置文件不是合法 JSON: {exc}") from exc
            if not isinstance(raw, dict):
                raise VlmError("多模态配置文件必须是 JSON 对象")
            data = raw

        def pick(cli: Any, env_name: str, file_key: str, default: Any) -> Any:
            if cli is not None and cli != "":
                return cli
            env_value = os.environ.get(env_name)
            if env_value is not None and env_value != "":
                return env_value
            if file_key in data and data[file_key] not in (None, ""):
                return data[file_key]
            return default

        requested_provider = str(pick(provider, "DEWU_VLM_PROVIDER", "provider",
                                      "auto")).strip().lower()
        if requested_provider not in PROVIDERS:
            raise VlmError(
                f"未知多模态 provider: {requested_provider}（可选 auto/deepseek/custom）")
        custom_endpoint = bool(
            base_url or model
            or os.environ.get("DEWU_VLM_BASE_URL")
            or os.environ.get("DEWU_VLM_MODEL")
            or data.get("base_url") or data.get("model")
        )
        if requested_provider == "auto":
            requested_provider = "custom" if custom_endpoint else "deepseek"

        if requested_provider == "deepseek":
            default_base = (os.environ.get("DEEPSEEK_BASE_URL", "").strip()
                            or DEEPSEEK_BASE_URL)
            default_model = (os.environ.get("DEEPSEEK_MODEL", "").strip()
                             or DEEPSEEK_MODEL)
        else:
            default_base = ""
            default_model = ""

        api_key = str(pick(None, "DEWU_VLM_API_KEY", "api_key", ""))
        if requested_provider == "deepseek" and not api_key:
            api_key = os.environ.get("DEEPSEEK_API_KEY", "")

        default_json_mode = requested_provider == "deepseek"
        default_thinking = "disabled" if requested_provider == "deepseek" else ""
        image_detail = str(pick(None, "DEWU_VLM_IMAGE_DETAIL", "image_detail", ""))
        image_detail = image_detail.strip().lower()
        if image_detail and image_detail not in ("low", "high", "auto", "original"):
            raise VlmError(
                "DEWU_VLM_IMAGE_DETAIL 只能是 low/high/auto/original")
        thinking = str(pick(None, "DEWU_VLM_THINKING", "thinking",
                            default_thinking)).strip().lower()
        if thinking in ("off", "false", "0", "none"):
            thinking = "disabled"
        elif thinking in ("on", "true", "1"):
            thinking = "enabled"
        if thinking not in ("", "enabled", "disabled"):
            raise VlmError("DEWU_VLM_THINKING 只能是 enabled/disabled")

        extra: dict[str, str] = {}
        file_extra = data.get("extra_headers")
        if isinstance(file_extra, dict):
            extra.update({str(k): str(v) for k, v in file_extra.items()})
        extra.update(_json_env("DEWU_VLM_EXTRA_HEADERS"))



        if "DEWU_VLM_AUTH_SCHEME" in os.environ:
            auth_scheme = os.environ["DEWU_VLM_AUTH_SCHEME"]
        elif "auth_scheme" in data:
            auth_scheme = str(data["auth_scheme"])
        else:
            auth_scheme = "Bearer"

        return cls(
            provider=requested_provider,
            base_url=str(pick(base_url, "DEWU_VLM_BASE_URL", "base_url",
                              default_base)).strip(),
            model=str(pick(model, "DEWU_VLM_MODEL", "model",
                           default_model)).strip(),
            api_key=str(api_key),
            timeout=_float(pick(timeout, "DEWU_VLM_TIMEOUT", "timeout",
                                DEFAULT_TIMEOUT), DEFAULT_TIMEOUT),
            auth_header=str(pick(None, "DEWU_VLM_AUTH_HEADER", "auth_header",
                                 "Authorization")),
            auth_scheme=auth_scheme,
            max_side=_int(pick(None, "DEWU_VLM_MAX_SIDE", "max_side",
                               DEFAULT_MAX_SIDE), DEFAULT_MAX_SIDE),
            jpeg_quality=_int(pick(None, "DEWU_VLM_JPEG_QUALITY", "jpeg_quality",
                                   DEFAULT_JPEG_QUALITY), DEFAULT_JPEG_QUALITY),
            image_detail=image_detail,
            json_mode=_bool(pick(None, "DEWU_VLM_JSON_MODE", "json_mode",
                                 default_json_mode), default_json_mode),
            thinking=thinking,
            extra_headers=extra,
        )


def _headers(config: VlmConfig) -> dict[str, str]:
    headers: dict[str, str] = {"Content-Type": "application/json"}
    if config.api_key:
        value = f"{config.auth_scheme} {config.api_key}".strip() if config.auth_scheme else config.api_key
        headers[config.auth_header or "Authorization"] = value
    headers.update(config.extra_headers)
    headers["Content-Type"] = "application/json"
    return headers


def _image_data_url(value: Any, config: VlmConfig) -> str:
    image = open_image(value)
    if image.mode in ("RGBA", "LA") or "transparency" in image.info:
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        image = background
    else:
        image = image.convert("RGB")
    side = max(64, min(2048, int(config.max_side)))
    image.thumbnail((side, side), Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=max(40, min(95, int(config.jpeg_quality))),
               optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def _image_part(value: Any, config: VlmConfig) -> dict:
    image_url = {"url": _image_data_url(value, config)}
    if config.image_detail:
        image_url["detail"] = config.image_detail
    return {"type": "image_url", "image_url": image_url}


def _build_request(prompt: Any, candidates: Iterable[Any], config: VlmConfig) -> dict:
    cands = list(candidates)
    if not cands:
        raise VlmError("多模态兜底没有候选图")
    content: list[dict] = [
        {"type": "text", "text": "Target image (the object to find):"},
        _image_part(prompt, config),
    ]
    for i, candidate in enumerate(cands):
        content.append({"type": "text", "text": f"Candidate {i}:"})
        content.append(_image_part(candidate, config))
    content.append({
        "type": "text",
        "text": (
            "Choose the candidate that shows the same object or scene as the "
            f"target. Valid indices are 0..{len(cands) - 1}. Return ONLY a JSON "
            'object, no markdown: {"index": 0, "confidence": 0.0, "reason": ""}'
        ),
    })
    request = {
        "model": config.model,
        "temperature": 0,
        "max_tokens": 200,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are a precise captcha visual matching assistant. "
                    "Compare the target with every labeled candidate and pick "
                    "the single best match. Output strict JSON only."
                ),
            },
            {"role": "user", "content": content},
        ],
    }
    if config.json_mode:
        request["response_format"] = {"type": "json_object"}
    if config.thinking:
        request["thinking"] = {"type": config.thinking}
    return request


def _post_json(url: str, payload: dict, headers: dict, timeout: float) -> dict:
    body = json.dumps(payload, separators=(",", ":")).encode()
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(2_000_000)
    except urllib.error.HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", errors="replace")
        raise VlmError(f"多模态接口 HTTP {exc.code}: {detail[:300]}") from exc
    except urllib.error.URLError as exc:
        raise VlmError(f"多模态接口连接失败: {exc.reason}") from exc
    except TimeoutError as exc:
        raise VlmError(f"多模态接口超时（{timeout}s）") from exc
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise VlmError(f"多模态接口响应不是 JSON: {raw[:200]!r}") from exc
    if not isinstance(data, dict):
        raise VlmError("多模态接口响应不是对象")
    return data


def _extract_text(response: dict) -> str:
    choices = response.get("choices")
    if not isinstance(choices, list) or not choices:
        error = response.get("error")
        if error:
            raise VlmError(f"多模态接口返回错误: {str(error)[:300]}")
        raise VlmError("多模态接口响应缺少 choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise VlmError("多模态接口 choices[0] 不是对象")
    message = first.get("message") or {}
    content = message.get("content") if isinstance(message, dict) else None
    if content is None:
        content = first.get("text")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                text = item.get("text") or item.get("content")
                if isinstance(text, str):
                    parts.append(text)
        if parts:
            return "\n".join(parts)
    raise VlmError("多模态接口没有返回文本内容")


def _find_index(value: Any, count: int | None = None) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        index = int(value)
        return index if count is None or 0 <= index < count else None
    if isinstance(value, dict):
        for key in ("index", "candidate_index", "choice", "candidate",
                    "selected", "answer", "result"):
            if key in value:
                found = _find_index(value[key], count)
                if found is not None:
                    return found
        return None
    if isinstance(value, str):
        text = value.strip()
        match = re.search(
            r"(?i)(?:index|choice|candidate|选项|候选|答案)[^0-9]{0,12}(\d+)",
            text)
        if match:
            index = int(match.group(1))
            return index if count is None or 0 <= index < count else None
        if text.isdigit():
            index = int(text)
            return index if count is None or 0 <= index < count else None
    return None


def _parse_choice(text: str, count: int) -> tuple[int, float, str]:
    raw = str(text or "").strip()
    if not raw:
        raise VlmError("多模态返回为空")
    cleaned = re.sub(r"^\s*```(?:json)?\s*", "", raw, flags=re.I)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned).strip()
    obj: Any = None
    for candidate in (cleaned,):
        try:
            obj = json.loads(candidate)
            break
        except Exception:
            pass
    if obj is None:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(cleaned[start:end + 1])
            except Exception:
                obj = None
    index = _find_index(obj, count) if obj is not None else None
    confidence = DEFAULT_CONFIDENCE
    reason = ""
    if isinstance(obj, dict):
        for key in ("confidence", "score", "probability"):
            if key in obj:
                value = _float(obj[key], DEFAULT_CONFIDENCE)
                if 1.0 < value <= 100.0:
                    value /= 100.0
                confidence = max(0.0, min(1.0, value))
                break
        for key in ("reason", "explanation", "note"):
            if isinstance(obj.get(key), str):
                reason = obj[key].strip()[:200]
                break
    if index is None:
        index = _find_index(cleaned, count)
    if index is None:
        match = re.search(rf"(?<!\d)([0-{count - 1}])(?!\d)", cleaned)
        if match:
            index = int(match.group(1))
    if index is None:
        raise VlmError(f"多模态没有给出有效候选序号: {raw[:200]!r}")
    return index, confidence, reason


def choose_candidate_vlm(prompt: Any, candidates: Iterable[Any], *,
                         config: VlmConfig | None = None,
                         transport: Transport | None = None) -> CandidateMatch:
    config = config or VlmConfig.from_env()
    if not config.configured:
        raise VlmError(f"多模态兜底未配置（需要 {config.setup_hint}）")
    cands = list(candidates)
    try:
        request = _build_request(prompt, cands, config)
        response = (transport or _post_json)(
            config.endpoint, request, _headers(config), float(config.timeout))
        text = _extract_text(response)
        index, confidence, reason = _parse_choice(text, len(cands))
    except VlmError:
        raise
    except Exception as exc:
        raise VlmError(f"多模态兜底异常: {type(exc).__name__}: {exc}") from exc
    return CandidateMatch(
        index=index,
        score=float(confidence),
        scores=[],
        confident=confidence >= DEFAULT_MIN_CONFIDENCE,
        source="vlm",
        reason=reason,
        model=config.model,
        provider=config.provider,
    )


def _type3_request(prompt_image: Any, bg_image: Any, config: VlmConfig) -> dict:
    """六宫格顺序点选：提示图 + 2x3 宫格图 -> words + click_order。"""
    content: list[dict] = [
        {"type": "text", "text": "Prompt image (read the required words in order):"},
        _image_part(prompt_image, config),
        {"type": "text", "text": "Grid image (2 rows x 3 columns, cells indexed 0..5, row-major):"},
        _image_part(bg_image, config),
        {"type": "text", "text": (
            "This is an ordered-click captcha. First read the Chinese words in "
            "the prompt image, in the exact order they must be clicked. Then "
            "look at the 2x3 grid: cell indices are 0,1,2 on the top row and "
            "3,4,5 on the bottom row. For each prompt word (in order), pick "
            "the grid cell that shows that object. Cells must not repeat. "
            'Return ONLY a JSON object, no markdown: '
            '{"words": ["word1", "word2"], "order": [0, 3], "confidence": 0.0, "reason": ""}'
        )},
    ]
    request = {
        "model": config.model,
        "temperature": 0,
        "max_tokens": 300,
        "messages": [
            {"role": "system", "content": (
                "You are a precise captcha visual assistant. Read the prompt "
                "words and match each to a grid cell. Output strict JSON only."
            )},
            {"role": "user", "content": content},
        ],
    }
    if config.json_mode:
        request["response_format"] = {"type": "json_object"}
    if config.thinking:
        request["thinking"] = {"type": config.thinking}
    return request


def _parse_type3(text: str, cells: int = 6) -> tuple[list[str], list[int], float, str]:
    raw = str(text or "").strip()
    if not raw:
        raise VlmError("多模态返回为空")
    cleaned = re.sub(r"^\s*```(?:json)?\s*", "", raw, flags=re.I)
    cleaned = re.sub(r"\s*```\s*$", "", cleaned).strip()
    obj: Any = None
    try:
        obj = json.loads(cleaned)
    except Exception:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                obj = json.loads(cleaned[start:end + 1])
            except Exception:
                obj = None
    if not isinstance(obj, dict):
        raise VlmError(f"顺序点选多模态返回不是 JSON 对象: {raw[:200]!r}")
    words_raw = obj.get("words") or obj.get("prompt_words") or []
    order_raw = obj.get("order") or obj.get("click_order") or []
    if not isinstance(words_raw, list) or not isinstance(order_raw, list):
        raise VlmError(f"顺序点选多模态缺少 words/order: {raw[:200]!r}")
    words = [str(w).strip() for w in words_raw if str(w).strip()]
    try:
        order = [int(i) for i in order_raw]
    except (TypeError, ValueError) as exc:
        raise VlmError(f"顺序点选多模态 order 不是整数列表: {raw[:200]!r}") from exc
    if not words or len(words) != len(order):
        raise VlmError(f"顺序点选多模态 words/order 长度不一致: {raw[:200]!r}")
    if len(order) > cells or any(i < 0 or i >= cells for i in order) or len(set(order)) != len(order):
        raise VlmError(f"顺序点选多模态 order 越界或重复: {order}")
    confidence = DEFAULT_CONFIDENCE
    for key in ("confidence", "score", "probability"):
        if key in obj:
            value = _float(obj[key], DEFAULT_CONFIDENCE)
            if 1.0 < value <= 100.0:
                value /= 100.0
            confidence = max(0.0, min(1.0, value))
            break
    reason = str(obj.get("reason") or "").strip()[:200]
    return words, order, confidence, reason


def solve_type3_vlm(prompt_image: Any, bg_image: Any, *,
                    config: VlmConfig | None = None,
                    transport: Transport | None = None
                    ) -> tuple[list[str], list[int], float, str]:
    """用多模态模型解顺序点选题，返回 (words, click_order, confidence, reason)。"""
    config = config or VlmConfig.from_env()
    if not config.configured:
        raise VlmError(f"多模态兜底未配置（需要 {config.setup_hint}）")
    try:
        request = _type3_request(prompt_image, bg_image, config)
        response = (transport or _post_json)(
            config.endpoint, request, _headers(config), float(config.timeout))
        text = _extract_text(response)
        return _parse_type3(text)
    except VlmError:
        raise
    except Exception as exc:
        raise VlmError(f"顺序点选多模态异常: {type(exc).__name__}: {exc}") from exc

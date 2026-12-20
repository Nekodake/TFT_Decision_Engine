"""OpenAI-compatible multimodal transport, with local Windows-protected credentials."""
import base64
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
import io
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

from . import diagnostics as debug
from .data import DATA, atomic_json


PRESETS = {
    "阿里云百炼 · 北京": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "阿里云百炼 · 新加坡": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
}


class ModelError(ValueError):
    pass


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]


def _protect(data: bytes, decrypt=False) -> bytes:
    buffer = ctypes.create_string_buffer(data)
    source = _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = _Blob()
    crypto = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    function = crypto.CryptUnprotectData if decrypt else crypto.CryptProtectData
    function.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    function.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ModelError("无法使用本机账号加密／解密密钥；可以取消记住密钥，仅在本次运行使用")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree(target.data)


@dataclass
class ModelSettings:
    base_url: str = PRESETS["阿里云百炼 · 北京"]
    model: str = "qwen3-vl-plus"
    api_key: str = field(default="", repr=False)
    consent: bool = False
    interval: int = 30
    timeout: int = 75
    monitor_interval: int = 5

    def validate(self, require_key=True):
        if not isinstance(self.base_url, str) or not isinstance(self.model, str) or not isinstance(self.api_key, str):
            raise ModelError("模型地址、名称和密钥必须为文本")
        if type(self.consent) is not bool:
            raise ModelError("发送截图的开关格式错误，请重新保存设置")
        parsed = urllib.parse.urlsplit(self.base_url)
        local = parsed.hostname in ("127.0.0.1", "localhost", "::1")
        if not parsed.hostname or (parsed.scheme != "https" and not (local and parsed.scheme == "http")):
            raise ModelError("API 地址须使用 HTTPS；仅本机测试接口可用 HTTP")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ModelError("API 地址不应包含账号、密钥、查询参数或片段")
        if not self.model.strip() or any(c in self.model for c in "\r\n"):
            raise ModelError("请填写模型名称")
        if type(self.interval) is not int or type(self.timeout) is not int or not 20 <= self.interval <= 300 or not 10 <= self.timeout <= 180:
            raise ModelError("自动分析间隔需为20–300秒，超时需为10–180秒")
        if type(self.monitor_interval) is not int or not 2 <= self.monitor_interval <= 30:
            raise ModelError("本地监测间隔需为2–30秒")
        if require_key and not self.api_key:
            raise ModelError("请先在“模型设置”中填写 API Key")
        if require_key and not self.consent:
            raise ModelError("请在模型设置中允许将选定截图发送到所填 API")
        if "\r" in self.api_key or "\n" in self.api_key:
            raise ModelError("密钥中不能包含换行")

    @classmethod
    def load(cls, directory=DATA / "config"):
        directory = Path(directory)
        result = cls()
        path = directory / "model.json"
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            result = cls(**{key: data[key] for key in ("base_url", "model", "consent", "interval", "timeout", "monitor_interval") if key in data})
        result.validate(require_key=False)
        secret = directory / "api-key.protected"
        if secret.exists():
            try:
                result.api_key = _protect(base64.b64decode(secret.read_bytes(), validate=True), decrypt=True).decode("utf-8")
            except (ValueError, OSError, AttributeError):
                debug.record("model.key_unavailable", reason="protected_key_cannot_be_read")
        if not result.api_key:
            host = urllib.parse.urlsplit(result.base_url).hostname or ""
            provider_key = os.environ.get("DASHSCOPE_API_KEY", "") if host == "dashscope.aliyuncs.com" or host == "dashscope-intl.aliyuncs.com" or host.endswith(".maas.aliyuncs.com") else ""
            result.api_key = os.environ.get("TFT_VISION_API_KEY") or provider_key
        debug.protect(result.api_key)
        return result

    def save(self, remember=True, directory=DATA / "config"):
        self.validate(require_key=False)
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        secret = directory / "api-key.protected"
        if remember and self.api_key:
            encoded = base64.b64encode(_protect(self.api_key.encode("utf-8")))
            temporary = secret.with_suffix(".tmp")
            temporary.write_bytes(encoded)
            temporary.replace(secret)
        elif secret.exists():
            secret.unlink()
        atomic_json(directory / "model.json", {key: getattr(self, key) for key in ("base_url", "model", "consent", "interval", "timeout", "monitor_interval")})
        debug.protect(self.api_key)


def image_data_url(image):
    copy = image.convert("RGB")
    copy.thumbnail((2304, 1536))
    output = io.BytesIO()
    copy.save(output, format="JPEG", quality=92)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def json_object(text):
    if not isinstance(text, str):
        raise ModelError("模型没有返回文字 JSON")
    text = text.strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
    try:
        result = json.loads(text)
    except (ValueError, RecursionError) as error:
        raise ModelError("模型返回格式不完整，未应用本次结果；可以手动重新分析") from error
    if not isinstance(result, dict):
        raise ModelError("模型返回的 JSON 顶层应是对象")
    return result


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, *args, **kwargs):
        return None


class VisionClient:
    def __init__(self, settings):
        self.settings = settings
        self.usage = []
        self.calls = 0

    def complete(self, system, prompt, image=None, purpose="analysis"):
        self.settings.validate()
        debug.protect(self.settings.api_key)
        endpoint = self.settings.base_url.rstrip("/")
        if not endpoint.endswith("/chat/completions"):
            endpoint += "/chat/completions"
        content = [{"type": "text", "text": prompt}]
        images = image if isinstance(image, (list, tuple)) else ([image] if image is not None else [])
        for frame in images:
            content.append({"type": "image_url", "image_url": {"url": image_data_url(frame)}})
        payload = {"model": self.settings.model, "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
                   "stream": False, "temperature": 0.2,
                   "max_tokens": {"observe": 2800, "identity_review": 2600, "decide": 1600, "supplement": 1000}.get(purpose, 5000)}
        if "qwen" in self.settings.model.casefold():
            payload["enable_thinking"] = False
        request = urllib.request.Request(endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                         headers={"Content-Type": "application/json", "Authorization": "Bearer " + self.settings.api_key})
        started = time.perf_counter()
        self.calls += 1
        debug.record("model.requested", purpose=purpose, model=self.settings.model,
                     host=urllib.parse.urlsplit(endpoint).hostname, image_sizes=[list(frame.size) for frame in images])
        try:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=self.settings.timeout) as response:
                body = response.read(3_000_001)
                if len(body) > 3_000_000:
                    raise ModelError("模型响应过大，未应用结果")
                result = json.loads(body)
        except urllib.error.HTTPError as error:
            reason = {401: "密钥无效或地域不匹配", 403: "没有该模型权限", 404: "接口地址或模型名称不存在", 429: "余额、额度或调用频率受限"}.get(error.code, "接口请求未成功")
            debug.record("model.failed", purpose=purpose, status=error.code, reason=reason)
            error.close()
            raise ModelError(f"API {error.code}：{reason}。本次未自动重试。") from None
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            debug.record("model.failed", purpose=purpose, reason=type(error).__name__)
            raise ModelError("模型连接失败或超时；保留上次结果，本次未自动重试") from None
        except ValueError:
            raise ModelError("API 返回了无法解析的响应") from None
        try:
            choice = result["choices"][0]
            if choice.get("finish_reason") in ("length", "content_filter"):
                raise ModelError("模型回答被截断或未完成，未应用结果")
            text = choice["message"]["content"]
            if isinstance(text, list):
                text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
            parsed = json_object(text)
        except (KeyError, IndexError, TypeError):
            raise ModelError("API 响应缺少完整的模型回答") from None
        reported_usage = result.get("usage")
        usage = {key: value for key, value in (reported_usage.items() if isinstance(reported_usage, dict) else []) if key in ("prompt_tokens", "completion_tokens", "total_tokens") and type(value) is int}
        self.usage.append(usage)
        debug.record("model.completed", purpose=purpose, model=result.get("model"), usage=usage,
                     elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
        return parsed

    def test(self):
        from PIL import Image, ImageDraw
        image = Image.new("RGB", (160, 100), "white")
        ImageDraw.Draw(image).text((50, 25), "7", fill="black", font_size=48)
        result = self.complete("Read the image. Return only JSON.", 'Return {"digit":integer} for the black digit.', image, "connection_test")
        if result.get("digit") != 7:
            raise ModelError("接口可连接，但图片读取测试未通过；请确认模型支持图片")
        return "连接与图片读取测试通过"

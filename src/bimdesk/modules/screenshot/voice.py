"""语音录音与识别模块（支持任意 OpenAI 兼容大模型语音接口 + 保留百度语音，自适应麦克风采样率重采样）."""

from __future__ import annotations

import base64
import ipaddress
import struct
import threading
import time
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import numpy as np
import requests
from PySide6.QtCore import QObject, QThread, Signal

from bimdesk.core.config import ConfigManager
from bimdesk.core.logger import log

TARGET_RATE = 16000

# 常用语音大模型快捷预设：(显示名, 协议, Base URL, 默认模型名)
VOICE_PRESETS: tuple[tuple[str, str, str, str], ...] = (
    ("硅基流动", "transcriptions", "https://api.siliconflow.cn/v1", "FunAudioLLM/SenseVoiceSmall"),
    ("小米 MiMo", "chat_audio", "https://api.xiaomimimo.com/v1", "mimo-v2.5-asr"),
    ("OpenAI", "transcriptions", "https://api.openai.com/v1", "gpt-4o-mini-transcribe"),
    ("Groq", "transcriptions", "https://api.groq.com/openai/v1", "whisper-large-v3-turbo"),
    ("阿里云百炼", "chat_audio", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-omni-turbo"),
)

_baidu_token_cache: dict[tuple[str, str], tuple[str, float]] = {}


def _is_private_host(url: str) -> bool:
    """判断目标 URL 是否为本机或局域网地址，用于绕过系统代理直连。"""
    host = (urlsplit(url).hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_private or ip.is_loopback or ip.is_link_local
    except ValueError:
        return False


def _http_post(url: str, **kwargs):
    """局域网/本机地址自动绕过系统代理直连，公网地址沿用默认环境代理。"""
    if _is_private_host(url):
        with requests.Session() as sess:
            sess.trust_env = False
            return sess.post(url, **kwargs)
    return requests.post(url, **kwargs)


def _refresh_audio_devices(sd) -> None:
    """重新初始化 PortAudio 以刷新蓝牙耳机热插拔/重连后的设备列表。"""
    try:
        sd._terminate()
        sd._initialize()
        log("已重新刷新音频输入设备列表")
    except Exception as exc:
        log(f"刷新音频设备列表失败: {exc}")


def resample_pcm_to_16k(samples: np.ndarray, src_rate: int) -> bytes:
    """将任意采样率的单声道 PCM 波形线性重采样为 16000Hz int16 字节流。"""
    if samples.size == 0:
        return b""
    flat = np.asarray(samples).reshape(-1).astype(np.float32)
    if src_rate == TARGET_RATE:
        return np.clip(np.round(flat), -32768, 32767).astype(np.int16).tobytes()
    out_len = max(1, int(round(flat.size * (TARGET_RATE / float(src_rate)))))
    src_x = np.linspace(0.0, 1.0, num=flat.size, endpoint=True)
    dst_x = np.linspace(0.0, 1.0, num=out_len, endpoint=True)
    resampled = np.interp(dst_x, src_x, flat)
    return np.clip(np.round(resampled), -32768, 32767).astype(np.int16).tobytes()


def pcm_to_wav(pcm: bytes, rate: int = TARGET_RATE) -> bytes:
    w = bytearray(b"RIFF")
    w += struct.pack("<I", 36 + len(pcm)) + b"WAVE"
    w += b"fmt " + struct.pack("<I", 16) + struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    w += b"data" + struct.pack("<I", len(pcm)) + pcm
    return bytes(w)


def resolve_voice_endpoint(base_url: str, protocol: str) -> str:
    """智能补全语音接口端点，兼容根域名、带 /v1 的 Base URL 或完整端点 URL。"""
    raw = (base_url or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = "https://" + raw
    parts = urlsplit(raw)
    path = parts.path.rstrip("/")
    lower = path.lower()

    if protocol == "chat_audio":
        if lower.endswith("/chat/completions"):
            new_path = path
        elif not path:
            new_path = "/v1/chat/completions"
        else:
            new_path = f"{path}/chat/completions"
    else:
        if lower.endswith("/audio/transcriptions"):
            new_path = path
        elif not path:
            new_path = "/v1/audio/transcriptions"
        else:
            new_path = f"{path}/audio/transcriptions"

    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, ""))


def extract_openai_voice_text(data: Any, protocol: str) -> str:
    """统一提取 /audio/transcriptions 与 /chat/completions 的转写文本。"""
    if isinstance(data, str):
        return data.strip()
    if not isinstance(data, dict):
        return ""
    if protocol == "chat_audio":
        choices = data.get("choices")
        if isinstance(choices, list) and choices:
            msg = choices[0].get("message") if isinstance(choices[0], dict) else None
            content = msg.get("content") if isinstance(msg, dict) else ""
            if isinstance(content, str):
                return content.strip()
            if isinstance(content, list):
                chunks = []
                for item in content:
                    if isinstance(item, dict) and item.get("text"):
                        chunks.append(str(item["text"]))
                    elif isinstance(item, str):
                        chunks.append(item)
                return "".join(chunks).strip()
        return ""
    text = data.get("text")
    return str(text).strip() if text is not None else ""


def format_http_error(status_code: int, body_text: str, data: dict | None = None) -> str:
    """提取可读错误原因并对常见 HTTP 状态码给出中文提示。"""
    detail = ""
    if isinstance(data, dict):
        err_obj = data.get("error")
        if isinstance(err_obj, dict):
            detail = str(err_obj.get("message") or err_obj.get("code") or "")
        elif err_obj:
            detail = str(err_obj)
        if not detail:
            detail = str(data.get("message") or data.get("detail") or "")
    if not detail:
        detail = (body_text or "").strip().replace("\n", " ")[:180]

    hints = {
        401: "密钥无效或已过期",
        402: "账户余额不足",
        403: "无权限访问该模型或接口",
        404: "接口地址或模型名称不存在",
        429: "请求过于频繁或额度已耗尽",
    }
    hint = hints.get(status_code, "")
    prefix = f"HTTP {status_code}" + (f"（{hint}）" if hint else "")
    return f"{prefix}: {detail}" if detail else prefix


def resolve_openai_voice_cfg(sc: dict) -> dict[str, str]:
    """读取通用大模型语音配置，并在缺省时自动兼容旧版 mimo_api_key。"""
    ov = sc.get("openai_voice") if isinstance(sc.get("openai_voice"), dict) else {}
    protocol = str(ov.get("protocol", "transcriptions") or "transcriptions").strip().lower()
    if protocol not in ("transcriptions", "chat_audio"):
        protocol = "transcriptions"
    base_url = str(ov.get("base_url", "") or "").strip()
    model = str(ov.get("model", "") or "").strip()
    api_key = str(ov.get("api_key", "") or "").strip()
    language = str(ov.get("language", "auto") or "auto").strip()

    mimo_legacy_key = str(sc.get("mimo_api_key", "") or "").strip()
    if not api_key and mimo_legacy_key:
        protocol = "chat_audio"
        base_url = "https://api.xiaomimimo.com/v1"
        model = "mimo-v2.5-asr"
        api_key = mimo_legacy_key
        language = str(sc.get("mimo_asr_language", "auto") or "auto").strip()

    return {
        "protocol": protocol,
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "language": language,
    }


def _get_baidu_token(api_key: str, secret_key: str) -> str:
    now = time.time()
    cache_key = (api_key, secret_key)
    cached = _baidu_token_cache.get(cache_key)
    if cached and cached[1] > now + 60:
        return cached[0]
    r = requests.post(
        "https://aip.baidubce.com/oauth/2.0/token",
        params={
            "grant_type": "client_credentials",
            "client_id": api_key,
            "client_secret": secret_key,
        },
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    token = data.get("access_token", "")
    if not token:
        raise RuntimeError(data.get("error_description") or "获取百度 access_token 失败")
    expires_in = float(data.get("expires_in", 2592000))
    _baidu_token_cache[cache_key] = (token, now + expires_in)
    return token


def _recognize_baidu(pcm: bytes, sc: dict, allow_empty: bool = False) -> tuple[bool, str]:
    bv = sc.get("baidu_voice") or {}
    api_key = str(bv.get("api_key", "")).strip()
    secret_key = str(bv.get("secret_key", "")).strip()
    if not api_key or not secret_key:
        return False, "百度语音密钥未配置，请在主面板「截图标注」中填写"
    try:
        token = _get_baidu_token(api_key, secret_key)
        payload: dict[str, Any] = {
            "format": "pcm",
            "rate": TARGET_RATE,
            "channel": 1,
            "cuid": "bimdesktools",
            "token": token,
            "dev_pid": 1537,
            "speech": base64.b64encode(pcm).decode("ascii"),
            "len": len(pcm),
        }
        lm_id = str(bv.get("lm_id", "")).strip()
        if lm_id:
            payload["lm_id"] = lm_id
        r = requests.post("https://vop.baidu.com/server_api", json=payload, timeout=30)
        data = r.json()
    except Exception as exc:
        return False, f"百度语音识别请求失败: {exc}"

    if data.get("err_no") == 0:
        results = data.get("result") or []
        text = str(results[0]).strip() if results else ""
        if text:
            if not allow_empty:
                log(f"语音识别成功(百度): {text}")
            return True, text
        if allow_empty:
            return True, "连接成功（百度语音接口正常）"
        return False, "百度语音识别结果为空"

    return False, f"百度语音识别失败: {data.get('err_msg', '')} (err_no={data.get('err_no')})"


def _recognize_openai(pcm: bytes, sc: dict, allow_empty: bool = False) -> tuple[bool, str]:
    cfg = resolve_openai_voice_cfg(sc)
    protocol = cfg["protocol"]
    base_url = cfg["base_url"]
    model = cfg["model"]
    api_key = cfg["api_key"]
    language = cfg["language"]

    if not base_url or not model or not api_key:
        return False, "请先填写语音大模型的接口地址、模型名称和 API Key"

    endpoint = resolve_voice_endpoint(base_url, protocol)
    if not endpoint:
        return False, "语音大模型接口地址格式无效"

    wav = pcm_to_wav(pcm, TARGET_RATE)
    timeout_sec = 20 if allow_empty else 60
    try:
        if protocol == "transcriptions":
            form_data: dict[str, str] = {"model": model}
            if language and language.lower() != "auto":
                form_data["language"] = language
            r = _http_post(
                endpoint,
                headers={"Authorization": f"Bearer {api_key}"},
                files={"file": ("audio.wav", wav, "audio/wav")},
                data=form_data,
                timeout=timeout_sec,
            )
        else:
            b64 = base64.b64encode(wav).decode("ascii")
            is_mimo = ("xiaomimimo.com" in endpoint.lower()) or ("mimo" in model.lower())
            if is_mimo:
                headers = {
                    "api-key": api_key,
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }
                payload: dict[str, Any] = {
                    "model": model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_audio",
                                    "input_audio": {"data": f"data:audio/wav;base64,{b64}"},
                                }
                            ],
                        }
                    ],
                    "asr_options": {"language": language or "auto"},
                }
            else:
                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                }
                payload = {
                    "model": model,
                    "messages": [
                        {
                            "role": "user",
                            "content": [
                                {
                                    "type": "input_audio",
                                    "input_audio": {"data": b64, "format": "wav"},
                                },
                                {
                                    "type": "text",
                                    "text": "请将这段语音准确转写为文字，只输出转写内容，不要添加任何解释。",
                                },
                            ],
                        }
                    ],
                }
            r = _http_post(endpoint, headers=headers, json=payload, timeout=timeout_sec)
    except Exception as exc:
        return False, f"请求失败: {exc}"

    data: dict | None = None
    try:
        parsed = r.json()
        if isinstance(parsed, dict):
            data = parsed
    except Exception:
        data = None

    if r.status_code == 200:
        text = extract_openai_voice_text(data if data is not None else r.text, protocol)
        if text:
            if not allow_empty:
                log(f"语音识别成功({model}): {text}")
            return True, text
        if allow_empty:
            return True, f"连接成功（{model} 接口与密钥有效）"
        return False, "模型返回的识别结果为空"

    return False, format_http_error(r.status_code, r.text, data)


def recognize_pcm(pcm: bytes, sc: dict, allow_empty: bool = False) -> tuple[bool, str]:
    """统一语音识别入口：根据配置调度百度语音或通用 OpenAI 兼容大模型接口。"""
    engine = str(sc.get("voice_engine", "openai")).strip().lower()
    if engine == "baidu":
        return _recognize_baidu(pcm, sc, allow_empty=allow_empty)
    return _recognize_openai(pcm, sc, allow_empty=allow_empty)


class VoiceTestWorker(QThread):
    """后台发送 0.5 秒静音测试当前语音接口连通性与密钥有效性。"""

    completed = Signal(bool, str)

    def __init__(self, sc_snapshot: dict, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._sc = sc_snapshot

    def run(self) -> None:
        # 0.5s 16kHz 16-bit mono silence
        ok, msg = recognize_pcm(bytes(16000), self._sc, allow_empty=True)
        self.completed.emit(ok, msg)


class VoiceWorker(QObject):
    """在独立 QThread 中执行录音（自适应麦克风采样率）与语音识别。"""

    finished = Signal(str)
    failed = Signal(str)
    cancelled = Signal()

    def __init__(self, config: ConfigManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._cfg = config
        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()

    def _try_open_default(self, sd, callback):
        try:
            stream = sd.InputStream(
                samplerate=TARGET_RATE,
                channels=1,
                blocksize=1024,
                dtype="int16",
                callback=callback,
            )
            return stream, TARGET_RATE
        except Exception as first_err:
            log(f"16kHz 默认设备录音失败，尝试设备默认采样率: {first_err}")
            dev_info = sd.query_devices(kind="input")
            dev_rate = int(round(float(dev_info.get("default_samplerate") or 44100)))
            stream = sd.InputStream(
                samplerate=dev_rate,
                channels=1,
                blocksize=max(512, int(dev_rate // 16)),
                dtype="int16",
                callback=callback,
            )
            return stream, dev_rate

    def _open_fallback_device(self, sd, callback):
        """默认输入设备无效时，按优先级挑选任意可用麦克风设备。"""
        devices = sd.query_devices()
        candidates: list[tuple[int, int, dict]] = []
        skip_keywords = ("立体声混音", "stereo mix", "wave")
        for idx, d in enumerate(devices):
            if d.get("max_input_channels", 0) <= 0:
                continue
            name = str(d.get("name", "")).lower()
            is_virtual = any(k in name for k in skip_keywords)
            # 优先真实麦克风 (0)，再考虑默认主机 API (MME=0, DirectSound=1, WASAPI=2)
            candidates.append((1 if is_virtual else 0, int(d.get("hostapi", 9)), idx, d))
        candidates.sort(key=lambda x: (x[0], x[1], x[2]))

        last_err: Exception | None = None
        for _, _, idx, info in candidates:
            dev_rate = int(round(float(info.get("default_samplerate") or 44100)))
            for rate in (TARGET_RATE, dev_rate):
                try:
                    stream = sd.InputStream(
                        device=idx,
                        samplerate=rate,
                        channels=1,
                        blocksize=max(512, int(rate // 16)),
                        dtype="int16",
                        callback=callback,
                    )
                    log(f"已回退使用输入设备 [{idx}] {info.get('name')} ({rate}Hz)")
                    return stream, rate
                except Exception as exc:
                    last_err = exc
        raise last_err or RuntimeError("未找到可用的麦克风输入设备")

    def _open_input_stream(self, sd, callback):
        """优先打开默认麦克风；若蓝牙耳机热切换导致设备索引失效(-1)，自动刷新并回退。"""
        try:
            return self._try_open_default(sd, callback)
        except Exception as err:
            log(f"打开默认麦克风失败，尝试刷新设备列表重试: {err}")
            _refresh_audio_devices(sd)
            try:
                return self._try_open_default(sd, callback)
            except Exception as err2:
                log(f"刷新后默认设备仍失败，尝试枚举可用麦克风: {err2}")
                return self._open_fallback_device(sd, callback)

    def run(self) -> None:
        try:
            import sounddevice as sd
        except ImportError:
            self.failed.emit("未安装录音组件 (sounddevice)")
            return

        try:
            devices = sd.query_devices()
            if not any(d.get("max_input_channels", 0) > 0 for d in devices):
                _refresh_audio_devices(sd)
                devices = sd.query_devices()
            if not any(d.get("max_input_channels", 0) > 0 for d in devices):
                self.failed.emit("未检测到麦克风设备，请使用文字输入 (T)")
                return
        except Exception:
            self.failed.emit("音频设备异常，请使用文字输入 (T)")
            return

        frames: list[np.ndarray] = []
        max_duration = 30.0
        start_time = time.time()

        def callback(indata, frames_count, time_info, status):
            frames.append(indata.copy())
            if (
                self.stop_event.is_set()
                or self.cancel_event.is_set()
                or (time.time() - start_time) > max_duration
            ):
                raise sd.CallbackStop

        try:
            stream, actual_rate = self._open_input_stream(sd, callback)
            with stream:
                while not (self.stop_event.is_set() or self.cancel_event.is_set()):
                    time.sleep(0.08)
                    if time.time() - start_time > max_duration:
                        break
        except Exception as exc:
            self.failed.emit(f"录音失败: {exc}")
            return

        if self.cancel_event.is_set():
            self.cancelled.emit()
            return

        if not frames:
            self.failed.emit("没有录到声音，请重试")
            return

        audio = np.concatenate(frames, axis=0)
        pcm_16k = resample_pcm_to_16k(audio, actual_rate)
        if actual_rate != TARGET_RATE:
            log(f"麦克风采样率 {actual_rate}Hz 已重采样至 {TARGET_RATE}Hz")

        sc = self._cfg.section("screenshot")
        ok, msg = recognize_pcm(pcm_16k, sc, allow_empty=False)
        if ok:
            self.finished.emit(msg)
        else:
            self.failed.emit(msg)

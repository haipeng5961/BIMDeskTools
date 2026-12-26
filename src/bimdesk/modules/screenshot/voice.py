"""语音录音与识别模块（保留 MiMo 与百度双引擎，移除 baidu-aip 改用 requests，支持任意采样率重采样）."""

from __future__ import annotations

import base64
import struct
import threading
import time

import numpy as np
import requests
from PySide6.QtCore import QObject, Signal

from bimdesk.core.config import ConfigManager
from bimdesk.core.logger import log

TARGET_RATE = 16000

_baidu_token_cache: dict[tuple[str, str], tuple[str, float]] = {}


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

    def _open_input_stream(self, sd, callback):
        """优先 16kHz 打开麦克风，不支持时自动回退设备默认采样率。"""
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
            log(f"16kHz 录音失败，尝试设备默认采样率: {first_err}")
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

    def run(self) -> None:
        try:
            import sounddevice as sd
        except ImportError:
            self.failed.emit("未安装录音组件 (sounddevice)")
            return

        try:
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
        engine = str(sc.get("voice_engine", "mimo")).lower()
        if engine == "baidu":
            self._recognize_baidu(pcm_16k, sc)
        else:
            self._recognize_mimo(pcm_16k, sc)

    def _recognize_mimo(self, pcm: bytes, sc: dict) -> None:
        api_key = str(sc.get("mimo_api_key", "")).strip()
        if not api_key:
            self.failed.emit("MiMo 语音密钥未配置，请在主面板「截图标注」中填写")
            return
        try:
            wav = pcm_to_wav(pcm, TARGET_RATE)
            b64 = base64.b64encode(wav).decode("ascii")
            payload = {
                "model": "mimo-v2.5-asr",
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
                "asr_options": {"language": str(sc.get("mimo_asr_language", "auto"))},
            }
            r = requests.post(
                "https://api.xiaomimimo.com/v1/chat/completions",
                json=payload,
                headers={"api-key": api_key, "Content-Type": "application/json"},
                timeout=60,
            )
        except Exception as exc:
            self.failed.emit(f"MiMo 识别请求失败: {exc}")
            return

        if r.status_code == 200:
            try:
                text = r.json()["choices"][0]["message"]["content"].strip()
            except Exception:
                self.failed.emit("MiMo 识别响应解析失败")
                return
            if text:
                log(f"语音识别成功(MiMo): {text}")
                self.finished.emit(text)
            else:
                self.failed.emit("MiMo 识别结果为空")
        else:
            try:
                err = r.json().get("error", {}).get("message", r.text[:200])
            except Exception:
                err = r.text[:200]
            self.failed.emit(f"MiMo 识别失败 ({r.status_code}): {err}")

    def _recognize_baidu(self, pcm: bytes, sc: dict) -> None:
        bv = sc.get("baidu_voice") or {}
        api_key = str(bv.get("api_key", "")).strip()
        secret_key = str(bv.get("secret_key", "")).strip()
        if not api_key or not secret_key:
            self.failed.emit("百度语音密钥未配置，请在主面板「截图标注」中填写")
            return
        try:
            token = _get_baidu_token(api_key, secret_key)
            payload: dict = {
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
            self.failed.emit(f"百度语音识别请求失败: {exc}")
            return

        if data.get("err_no") == 0 and data.get("result"):
            text = str(data["result"][0]).strip()
            if text:
                log(f"语音识别成功(百度): {text}")
                self.finished.emit(text)
            else:
                self.failed.emit("百度语音识别结果为空")
        else:
            self.failed.emit(
                f"百度语音识别失败: {data.get('err_msg', '')} (err_no={data.get('err_no')})"
            )

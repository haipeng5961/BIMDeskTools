"""异步百度翻译模块（后台线程不阻塞 UI，修复多行译文截断问题）."""

from __future__ import annotations

import hashlib
import time

import requests
from PySide6.QtCore import QThread, Signal

from bimdesk.core.logger import log


def parse_baidu_translate_response(data: dict) -> str | None:
    """合并 trans_result 全部段落，修复原版仅取 [0]['dst'] 丢失换行后内容的问题。"""
    results = data.get("trans_result")
    if not results or not isinstance(results, list):
        return None
    lines = [str(item.get("dst", "")) for item in results if isinstance(item, dict)]
    joined = "\n".join(lines).strip()
    return joined or None


class TranslateWorker(QThread):
    """后台执行百度翻译请求。"""

    succeeded = Signal(int, str)  # (text_idx, translated_text)
    failed = Signal(str)

    def __init__(
        self,
        idx: int,
        text: str,
        appid: str,
        secret: str,
        src_lang: str = "zh",
        dst_lang: str = "en",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._idx = idx
        self._text = text
        self._appid = appid.strip()
        self._secret = secret.strip()
        self._src_lang = src_lang
        self._dst_lang = dst_lang

    def run(self) -> None:
        if not self._appid or not self._secret:
            self.failed.emit("翻译密钥未配置，请在主面板「截图标注」中填写百度翻译 AppID 和密钥")
            return
        try:
            salt = str(int(time.time() * 1000))
            sign = hashlib.md5(
                f"{self._appid}{self._text}{salt}{self._secret}".encode("utf-8")
            ).hexdigest()
            r = requests.get(
                "https://fanyi-api.baidu.com/api/trans/vip/translate",
                params={
                    "q": self._text,
                    "from": self._src_lang,
                    "to": self._dst_lang,
                    "appid": self._appid,
                    "salt": salt,
                    "sign": sign,
                },
                timeout=12,
            )
            data = r.json()
        except Exception as exc:
            log(f"翻译请求异常: {exc}")
            self.failed.emit(f"翻译失败，请检查网络后重试: {exc}")
            return

        translated = parse_baidu_translate_response(data)
        if translated:
            self.succeeded.emit(self._idx, translated)
        else:
            err_msg = data.get("error_msg") or f"error_code={data.get('error_code', 'unknown')}"
            log(f"翻译接口返回错误: {data}")
            self.failed.emit(f"翻译失败: {err_msg}")

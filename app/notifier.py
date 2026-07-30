import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request


class NotifyError(RuntimeError):
    pass


def validate_webhook(value: str) -> str:
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme != "https" or parsed.hostname != "open.feishu.cn":
        raise ValueError("飞书 Webhook 地址无效")
    if not parsed.path.startswith("/open-apis/bot/v2/hook/"):
        raise ValueError("飞书 Webhook 路径无效")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError("飞书 Webhook 地址包含不支持的内容")
    return value.strip()


def sign(timestamp: int, secret: str) -> str:
    key = f"{timestamp}\n{secret}".encode()
    return base64.b64encode(hmac.new(key, b"", hashlib.sha256).digest()).decode()


def send(webhook: str, secret: str, keyword: str, title: str, level: str, message: str) -> None:
    webhook = validate_webhook(webhook)
    keyword = " ".join(keyword.split())[:80]
    if not keyword:
        raise ValueError("飞书关键词不能为空")
    timestamp = int(time.time())
    text = f"{keyword} [{level.upper()}] {title}\n{message}"
    if len(text.encode()) > 16 * 1024:
        raise NotifyError("通知内容过长")
    payload = {
        "timestamp": str(timestamp),
        "sign": sign(timestamp, secret),
        "msg_type": "text",
        "content": {"text": text},
    }
    request = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json", "User-Agent": "ThreeXUIMonitor/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            body = response.read(64 * 1024)
    except urllib.error.HTTPError as exc:
        raise NotifyError(f"飞书返回 HTTP {exc.code}") from exc
    except urllib.error.URLError as exc:
        raise NotifyError("无法连接飞书") from exc
    try:
        result = json.loads(body)
    except json.JSONDecodeError as exc:
        raise NotifyError("飞书返回无效数据") from exc
    if result.get("code", result.get("StatusCode")) != 0:
        raise NotifyError(f"飞书拒绝通知：{str(result.get('msg', '未知错误'))[:120]}")

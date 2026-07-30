import base64
import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken


class SecretBox:
    def __init__(self, key: str):
        try:
            self._fernet = Fernet(key.encode("ascii"))
            raw_key = base64.urlsafe_b64decode(key.encode("ascii"))
        except (ValueError, UnicodeError) as exc:
            raise ValueError("APP_ENCRYPTION_KEY must be a valid Fernet key") from exc
        self._fingerprint_key = hashlib.sha256(
            b"ThreeXUIMonitor/ip-fingerprint/v1\x00" + raw_key
        ).digest()

    def encrypt(self, value: str) -> str:
        if not value:
            raise ValueError("secret cannot be empty")
        return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str) -> str:
        try:
            return self._fernet.decrypt(value.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError) as exc:
            raise ValueError("stored secret cannot be decrypted") from exc

    def fingerprint(self, value: str) -> str:
        if not value:
            raise ValueError("fingerprint value cannot be empty")
        return hmac.new(self._fingerprint_key, value.encode("utf-8"), hashlib.sha256).hexdigest()

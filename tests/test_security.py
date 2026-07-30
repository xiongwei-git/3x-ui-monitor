import base64
import os

import pytest

from app.crypto import SecretBox
from app.xui import validate_base_url


def test_secret_box_encrypts_without_plaintext():
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    box = SecretBox(key)

    ciphertext = box.encrypt("full-admin-token")

    assert "full-admin-token" not in ciphertext
    assert box.decrypt(ciphertext) == "full-admin-token"


def test_secret_box_fingerprint_is_deterministic_without_revealing_value():
    key = base64.urlsafe_b64encode(os.urandom(32)).decode()
    box = SecretBox(key)

    first = box.fingerprint("203.0.113.9")
    second = box.fingerprint("203.0.113.9")

    assert first == second
    assert len(first) == 64
    assert "203.0.113.9" not in first


@pytest.mark.parametrize(
    "url",
    [
        "http://panel.example.com/path",
        "https://user:pass@panel.example.com/path",
        "https://panel.example.com/path?token=bad",
    ],
)
def test_panel_url_rejects_unsafe_forms(url):
    with pytest.raises(ValueError):
        validate_base_url(url)

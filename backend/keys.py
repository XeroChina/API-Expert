# -*- coding: utf-8 -*-
"""网关自身 API Key 的生成与鉴权（恒定时间比较，防时序侧信道）。"""
import hmac
import secrets

from . import store as store_mod


def generate_key() -> str:
    return "sk-zj-" + secrets.token_hex(16)


def check_api_key(auth_header: str | None, x_api_key: str | None = None) -> bool:
    st = store_mod.get_store()
    if not st.settings.get("auth_required", True):
        return True
    supplied = None
    if auth_header and auth_header.lower().startswith("bearer "):
        supplied = auth_header[7:].strip()
    if not supplied and x_api_key:
        supplied = x_api_key.strip()
    if not supplied:
        return False
    for k in st.config["api_keys"]:
        if k.get("enabled", True) and hmac.compare_digest(supplied, k["key"]):
            return True
    return False

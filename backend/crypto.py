# -*- coding: utf-8 -*-
"""渠道密钥静态加密：Windows DPAPI（按登录用户作用域，无需管理密码）。

存储格式: "dpapi:<base64>"；加密失败时原样返回（不阻断主流程）。
跨用户/跨机器不可解密 —— 备份导出走解密通道（仅本机可还原）。
"""
import base64
import ctypes
import ctypes.wintypes

ENC_PREFIX = "dpapi:"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> _DATA_BLOB:
    return _DATA_BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)),
                                             ctypes.POINTER(ctypes.c_char)))


def is_encrypted(value: str) -> bool:
    return bool(value) and value.startswith(ENC_PREFIX)


def protect(plain: str) -> str:
    """加密明文 Key。空值/已加密原样返回；DPAPI 不可用时返回原值（不阻断）。"""
    if not plain or is_encrypted(plain):
        return plain
    try:
        blob_in = _blob(plain.encode("utf-8"))
        blob_out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptProtectData(
            ctypes.byref(blob_in), "ZhuanJia", None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
        if not ok:
            return plain
        try:
            raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
            return ENC_PREFIX + base64.b64encode(raw).decode("ascii")
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return plain


def unprotect(value: str) -> str:
    """解密。非加密值原样返回（兼容明文）；解密失败返回空串（Key 失效视为不可用）。"""
    if not value:
        return ""
    if not is_encrypted(value):
        return value
    try:
        raw = base64.b64decode(value[len(ENC_PREFIX):])
        blob_in = _blob(raw)
        blob_out = _DATA_BLOB()
        ok = ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None,
            _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(blob_out))
        if not ok:
            return ""
        try:
            return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
        finally:
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    except Exception:
        return ""

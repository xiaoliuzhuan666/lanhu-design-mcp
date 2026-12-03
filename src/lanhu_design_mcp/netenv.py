"""代理环境规范化：修正 httpx 无法解析的 NO_PROXY 条目，避免误判登录状态。"""

from __future__ import annotations

import os

NO_PROXY_KEYS: tuple[str, ...] = ("NO_PROXY", "no_proxy")
PROXY_KEYS: tuple[str, ...] = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")


def _entry_is_parsable(entry: str) -> bool:
    """判断单条 no_proxy 值能否被 httpx 解析为地址或地址:端口。"""
    value = entry.strip()
    if not value:
        return False
    # 蓝湖：httpx 按 host:port 拆分，带中括号的 IPv6 与裸 ::1 都会被误读成非法端口
    if value.startswith("[") or value.count(":") > 1 and ":" in value.split("]")[-1]:
        return False
    host, _, port = value.partition(":")
    if port and not port.isdigit():
        return False
    return True


def _sanitize_no_proxy(raw: str) -> str:
    """丢弃不可解析的 no_proxy 条目，保留仍然有效的主机名。"""
    kept = [entry.strip() for entry in raw.split(",") if _entry_is_parsable(entry)]
    return ",".join(kept)


def sanitize_proxy_env(environ: dict[str, str] | None = None) -> list[str]:
    """就地清理代理环境变量，返回被改动的变量名列表。"""
    env = environ if environ is not None else os.environ
    changed: list[str] = []

    for key in NO_PROXY_KEYS:
        raw = env.get(key)
        if not raw:
            continue
        cleaned = _sanitize_no_proxy(raw)
        if cleaned == raw:
            continue
        changed.append(key)
        if cleaned:
            env[key] = cleaned
        else:
            env.pop(key, None)

    for key in PROXY_KEYS:
        raw = env.get(key)
        if not raw:
            continue
        host_port = raw.split("://", 1)[-1].split("/", 1)[0]
        port = host_port.rsplit(":", 1)[-1] if ":" in host_port else ""
        if port and not port.isdigit():
            changed.append(key)
            env.pop(key, None)

    return changed


def proxy_env_is_usable(environ: dict[str, str] | None = None) -> bool:
    """判断当前代理环境变量是否全部可被 httpx 解析。"""
    env = environ if environ is not None else os.environ
    for key in NO_PROXY_KEYS:
        raw = env.get(key) or ""
        if raw and _sanitize_no_proxy(raw) != raw:
            return False
    for key in PROXY_KEYS:
        raw = env.get(key) or ""
        if not raw:
            continue
        host_port = raw.split("://", 1)[-1].split("/", 1)[0]
        port = host_port.rsplit(":", 1)[-1] if ":" in host_port else ""
        if port and not port.isdigit():
            return False
    return True

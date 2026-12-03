"""netenv 的代理环境规范化测试：覆盖本机真实出现的 NO_PROXY 括号写法。"""

from __future__ import annotations

import os

from lanhu_design_mcp.netenv import (
    proxy_env_is_usable,
    sanitize_proxy_env,
)


def test_bracketed_ipv6_entry_is_dropped():
    env = {"no_proxy": "127.0.0.1,localhost,::1,[::1]", "NO_PROXY": "127.0.0.1,localhost,::1,[::1]"}
    changed = sanitize_proxy_env(env)
    assert "no_proxy" in changed and "NO_PROXY" in changed
    assert env["no_proxy"] == "127.0.0.1,localhost"
    assert env["NO_PROXY"] == "127.0.0.1,localhost"


def test_clean_entries_are_untouched():
    env = {"no_proxy": "127.0.0.1,localhost,*.internal"}
    assert sanitize_proxy_env(env) == []
    assert env["no_proxy"] == "127.0.0.1,localhost,*.internal"


def test_all_entries_dropped_removes_variable():
    env = {"NO_PROXY": "[::1]"}
    sanitize_proxy_env(env)
    assert "NO_PROXY" not in env


def test_invalid_proxy_port_variable_is_removed():
    env = {"HTTP_PROXY": "http://127.0.0.1:7897", "HTTPS_PROXY": "http://127.0.0.1:notaport"}
    changed = sanitize_proxy_env(env)
    assert "HTTPS_PROXY" in changed
    assert "HTTPS_PROXY" not in env
    assert env["HTTP_PROXY"] == "http://127.0.0.1:7897"


def test_usable_check_flags_bracketed_entry():
    assert proxy_env_is_usable({"no_proxy": "127.0.0.1,localhost,::1,[::1]"}) is False
    assert proxy_env_is_usable({"no_proxy": "127.0.0.1,localhost"}) is True


def test_sanitize_then_usable_roundtrip():
    env = {"no_proxy": "127.0.0.1,localhost,::1,[::1]", "HTTP_PROXY": "http://127.0.0.1:7897"}
    assert proxy_env_is_usable(env) is False
    sanitize_proxy_env(env)
    assert proxy_env_is_usable(env) is True


def test_real_process_env_is_handled_in_place():
    # 直接作用于 os.environ，验证不抛异常且结果可被 httpx 接受
    before = dict(os.environ)
    try:
        os.environ["no_proxy"] = "127.0.0.1,localhost,::1,[::1]"
        sanitize_proxy_env()
        assert proxy_env_is_usable() is True
    finally:
        os.environ.clear()
        os.environ.update(before)

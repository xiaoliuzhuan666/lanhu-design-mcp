"""auth.ego 的 EgoLite 会话来源测试：脚本生成、探测与错误分类均不启动真实浏览器。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lanhu_design_mcp.auth.ego import (
    DEFAULT_SPACE,
    EgoLiteCookieSource,
    EgoLiteError,
    build_script,
    resolve_binary,
)

LANHU_COOKIES = [
    {"name": "session", "value": "abc", "domain": ".lanhuapp.com"},
    {"name": "user_token", "value": "tok", "domain": ".lanhuapp.com"},
]


def _runner_from(payload: dict, writes: list[str] | None = None):
    """构造假执行器：把 payload 写进脚本里的输出路径并返回成功。"""

    def run(script: str):
        path = json.loads(script.split("const outPath = ", 1)[1].split(";", 1)[0])
        Path(path).write_text(json.dumps(payload), encoding="utf-8")
        if writes is not None:
            writes.append(script)
        return 0, "", ""

    return run


class TestBuildScript:
    def test_script_contains_quoted_placeholders(self):
        script = build_script("/tmp/out.json", "space-a", ["https://lanhuapp.com/"], None)
        assert '"/tmp/out.json"' in script
        assert '"space-a"' in script
        assert '["https://lanhuapp.com/"]' in script
        assert "const targetUrl = null;" in script
        assert "Network.getCookies" in script

    def test_script_inlines_target_url_as_json_literal(self):
        script = build_script("/tmp/out.json", DEFAULT_SPACE, [], "https://lanhuapp.com/dashboard/")
        assert 'const targetUrl = "https://lanhuapp.com/dashboard/";' in script
        assert "page.goto" in script

    def test_space_name_is_quoted_so_quotes_cannot_escape(self):
        script = build_script("/tmp/out.json", 'bad"name', [], None)
        assert 'taskSpace("bad\\"name")' in script


class TestResolveBinary:
    def test_explicit_executable_is_preferred(self, tmp_path):
        binary = tmp_path / "ego-browser"
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        binary.chmod(0o755)
        assert resolve_binary(str(binary)) == binary

    def test_missing_explicit_binary_falls_through_to_probe(self, tmp_path):
        # 显式路径不存在时继续探测 PATH 与常见安装位置，不会把无效路径当成结果
        resolved = resolve_binary(str(tmp_path / "nope"))
        assert resolved is None or resolved.is_file()

    def test_non_executable_path_is_rejected(self, tmp_path):
        binary = tmp_path / "ego-browser"
        binary.write_text("x", encoding="utf-8")
        binary.chmod(0o644)
        resolved = resolve_binary(str(binary))
        assert resolved != binary


class TestDetect:
    def test_detect_returns_none_without_binary(self, monkeypatch):
        monkeypatch.setattr("lanhu_design_mcp.auth.ego.resolve_binary", lambda *_a, **_k: None)
        assert EgoLiteCookieSource.detect() is None

    def test_detect_wraps_resolved_binary(self, tmp_path, monkeypatch):
        binary = tmp_path / "ego-browser"
        binary.write_text("#!/bin/sh\n", encoding="utf-8")
        binary.chmod(0o755)
        source = EgoLiteCookieSource.detect(str(binary))
        assert source is not None
        assert source.binary == binary
        assert source.describe()["backend"] == "ego_lite"


class TestReadCookies:
    def test_read_cookies_returns_payload_cookies(self):
        source = EgoLiteCookieSource(
            binary=Path("/bin/sh"),
            runner=_runner_from({"spaceId": 7, "url": "chrome://newtab/", "cookies": LANHU_COOKIES}),
        )
        assert [c["name"] for c in source.read_cookies()] == ["session", "user_token"]

    def test_read_cookies_drops_entries_without_name(self):
        payload = {"cookies": [{"name": "session", "value": "v"}, {"value": "orphan"}]}
        source = EgoLiteCookieSource(binary=Path("/bin/sh"), runner=_runner_from(payload))
        assert [c["name"] for c in source.read_cookies()] == ["session"]

    def test_missing_output_file_raises_with_exit_code(self):
        def runner(_script):
            return 3, "", "[error] EGO_TASK_SPACE_NAME_IN_USE [test-only-session-value]"

        source = EgoLiteCookieSource(binary=Path("/bin/sh"), runner=runner)
        with pytest.raises(EgoLiteError) as exc:
            source.read_cookies()
        assert "3" in str(exc.value)
        assert "EGO_TASK_SPACE_NAME_IN_USE" in str(exc.value)
        assert "test-only-session-value" not in str(exc.value)

    def test_unparsable_payload_raises(self):
        def runner(script):
            path = json.loads(script.split("const outPath = ", 1)[1].split(";", 1)[0])
            Path(path).write_text("not json", encoding="utf-8")
            return 0, "", ""

        source = EgoLiteCookieSource(binary=Path("/bin/sh"), runner=runner)
        with pytest.raises(EgoLiteError):
            source.read_cookies()

    def test_payload_without_cookie_list_raises(self):
        source = EgoLiteCookieSource(binary=Path("/bin/sh"), runner=_runner_from({"spaceId": 1}))
        with pytest.raises(EgoLiteError):
            source.read_cookies()

    def test_error_message_never_contains_cookie_values(self):
        payload = {"cookies": [{"name": "session", "value": "SECRETVALUE"}]}
        source = EgoLiteCookieSource(binary=Path("/bin/sh"), runner=_runner_from(payload))
        cookies = source.read_cookies()
        # 值只出现在返回值里，describe() 之类的诊断接口不携带任何 Cookie 文本
        assert json.dumps(source.describe()).count("SECRETVALUE") == 0
        assert cookies[0]["value"] == "SECRETVALUE"


class TestOpenLoginPage:
    def test_open_login_page_navigates_and_reports_space(self):
        writes: list[str] = []
        payload = {"spaceId": 9, "url": "https://lanhuapp.com/dashboard/#/item", "cookies": []}
        source = EgoLiteCookieSource(binary=Path("/bin/sh"), runner=_runner_from(payload, writes))
        result = source.open_login_page("https://lanhuapp.com/dashboard/")
        assert result == {
            "spaceId": 9,
            "url": "https://lanhuapp.com/dashboard/#/item",
            "opened": "https://lanhuapp.com/dashboard/",
        }
        assert "page.goto" in writes[0]

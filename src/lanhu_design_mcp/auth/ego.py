"""EgoLite 会话来源：通过 ego-browser 复用用户在 ego lite 里已登录的蓝湖账号。"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Sequence

# 蓝湖：默认任务空间名，同一台机器上所有 MCP 进程共用同一个空间
DEFAULT_SPACE = "lanhu-design-mcp"

# 蓝湖：主站与 DDS 都需要读取，DDS 走同一份 domain Cookie
COOKIE_URLS: tuple[str, ...] = ("https://lanhuapp.com/", "https://dds.lanhuapp.com/")

# 蓝湖：ego-browser 可能不在 MCP 进程的 PATH 里，按顺序回退探测
BINARY_CANDIDATES: tuple[str, ...] = (
    "~/.local/bin/ego-browser",
    "/Applications/ego lite.app/Contents/Frameworks/ego Framework.framework/Versions/Current/Helpers/ego-browser",
)

DEFAULT_TIMEOUT = 45.0

# 蓝湖：读取 Cookie 与打开页面的脚本模板，占位符在建脚本时替换为 JSON 字面量
_SCRIPT_TEMPLATE = """const fs = await import("node:fs/promises");
const outPath = __OUT__;
const urls = __URLS__;
const targetUrl = __TARGET__;
const task = await taskSpace(__SPACE__);
const page = task.page("p1");
if (targetUrl) {
  await page.goto(targetUrl, { waitUntil: "domcontentloaded", timeout: 45000 });
  await page.waitForTimeout(1500);
}
const res = await page.cdp("Network.getCookies", { urls });
const cookies = (res.cookies || []).map((c) => ({
  name: c.name,
  value: c.value,
  domain: c.domain,
  path: c.path || "/",
  httpOnly: !!c.httpOnly,
  secure: !!c.secure,
  expires: c.expires,
}));
await fs.writeFile(outPath, JSON.stringify({ spaceId: task.spaceId, url: await page.url(), cookies }), "utf8");
"""


class EgoLiteError(RuntimeError):
    """访问 EgoLite 会话失败时抛出的错误，消息中不包含任何 Cookie 值。"""


def _is_executable(path: Path) -> bool:
    """判断路径是否为可执行文件，用于回退探测 ego-browser。"""
    return path.is_file() and os.access(path, os.X_OK)


def resolve_binary(explicit: str | None = None) -> Path | None:
    """按显式配置、PATH、常见安装位置顺序解析 ego-browser 可执行文件。"""
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)

    env_bin = os.environ.get("EGO_BROWSER_BIN")
    if env_bin:
        candidates.append(env_bin)

    found = shutil.which("ego-browser")
    if found:
        candidates.append(found)

    candidates.extend(BINARY_CANDIDATES)

    for raw in candidates:
        path = Path(os.path.expanduser(raw))
        if _is_executable(path):
            return path

    # 蓝湖：应用版本目录带版本号，用通配匹配当前安装的 framework
    pattern = "/Applications/ego lite.app/Contents/Frameworks/ego Framework.framework/Versions/*/Helpers/ego-browser"
    for match in sorted(Path("/").glob(pattern.lstrip("/")), reverse=True):
        if _is_executable(match):
            return match

    return None


def build_script(out_path: str, space: str, urls: Sequence[str], target_url: str | None) -> str:
    """生成读取 Cookie 或跳转登录页的 ego-browser 脚本正文。"""
    return (
        _SCRIPT_TEMPLATE.replace("__OUT__", json.dumps(out_path))
        .replace("__URLS__", json.dumps(list(urls)))
        .replace("__TARGET__", json.dumps(target_url) if target_url else "null")
        .replace("__SPACE__", json.dumps(space))
    )


class EgoLiteCookieSource:
    """通过 ego-browser 子进程读取 EgoLite 浏览器当前蓝湖会话 Cookie。"""

    def __init__(
        self,
        binary: Path | None = None,
        space: str = DEFAULT_SPACE,
        timeout: float = DEFAULT_TIMEOUT,
        runner: Callable[[str], tuple[int, str, str]] | None = None,
    ) -> None:
        """保存可执行文件、任务空间名、超时与可注入的子进程执行器。"""
        self._binary = binary
        self._space = space
        self._timeout = timeout
        self._runner = runner

    @classmethod
    def detect(cls, binary: str | None = None) -> "EgoLiteCookieSource | None":
        """探测本机 ego-browser；不存在时返回 None 以便调用方回退到托管 Chrome。"""
        resolved = resolve_binary(binary)
        if resolved is None:
            return None
        return cls(binary=resolved)

    @property
    def space(self) -> str:
        """返回本来源使用的 ego lite 任务空间名。"""
        return self._space

    @property
    def binary(self) -> Path | None:
        """返回解析到的 ego-browser 可执行文件路径。"""
        return self._binary

    def describe(self) -> dict[str, Any]:
        """返回不含凭据的来源诊断信息，供健康检查与 CLI 展示。"""
        return {
            "backend": "ego_lite",
            "binary": str(self._binary) if self._binary else None,
            "space": self._space,
        }

    def _run(self, script: str) -> tuple[int, str, str]:
        """执行 ego-browser 脚本，返回退出码与输出；子进程沿用当前环境。"""
        if self._runner is not None:
            return self._runner(script)

        if self._binary is None:
            raise EgoLiteError("ego-browser 未安装")

        try:
            proc = subprocess.run(
                [str(self._binary), "nodejs"],
                input=script,
                text=True,
                capture_output=True,
                timeout=self._timeout,
            )
        except FileNotFoundError as exc:
            raise EgoLiteError("ego-browser 可执行文件不存在") from exc
        except subprocess.TimeoutExpired as exc:
            raise EgoLiteError("ego-browser 读取超时") from exc

        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _execute(self, target_url: str | None) -> dict[str, Any]:
        """跑一次脚本并从临时文件读回 Cookie 与页面地址。"""
        with tempfile.TemporaryDirectory(prefix="lanhu-ego-") as tmp:
            out_path = str(Path(tmp) / "cookies.json")
            script = build_script(out_path, self._space, COOKIE_URLS, target_url)
            code, _stdout, stderr = self._run(script)

            payload_path = Path(out_path)
            if not payload_path.is_file():
                # 只透出已知错误码，避免把子进程诊断中的会话信息带到客户端。
                detail = "：EGO_TASK_SPACE_NAME_IN_USE" if "EGO_TASK_SPACE_NAME_IN_USE" in stderr else ""
                raise EgoLiteError(f"ego-browser 未产出结果（退出码 {code}）{detail}")

            try:
                payload = json.loads(payload_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise EgoLiteError("ego-browser 返回内容无法解析") from exc

            if not isinstance(payload, dict) or not isinstance(payload.get("cookies"), list):
                raise EgoLiteError("ego-browser 返回结构缺少 cookies")

            return payload

    def read_cookies(self) -> list[dict[str, Any]]:
        """读取 EgoLite 中 lanhuapp.com 与 dds.lanhuapp.com 的当前 Cookie。"""
        payload = self._execute(None)
        cookies = [c for c in payload["cookies"] if isinstance(c, dict) and c.get("name")]
        return cookies

    def open_login_page(self, url: str = "https://lanhuapp.com/dashboard/") -> dict[str, Any]:
        """在 EgoLite 中打开蓝湖页面，让用户复用已有登录态或就地完成登录。"""
        payload = self._execute(url)
        return {"spaceId": payload.get("spaceId"), "url": payload.get("url"), "opened": url}

"""托管认证：优先复用 EgoLite 登录态，其次回退托管 Chrome Profile 状态机。"""

from __future__ import annotations

import asyncio
import platform
import uuid
from pathlib import Path
from typing import Any

from .browser import BrowserBackend, BrowserSession, PlaywrightBrowserBackend
from .ego import EgoLiteCookieSource, EgoLiteError
from .models import (
    AuthDependencyError,
    AuthProfileLockedError,
    AuthSnapshot,
    AuthStatus,
    CookieInfo,
    UnsafeProfileError,
)
from .profile import (
    PROFILE_MARKER,
    default_profile_dir,
    ensure_owned_profile,
    filter_lanhu_cookies,
    format_cookie_header,
    remove_owned_profile,
)
from .validator import HttpSessionValidator, SessionValidator

AUTH_COOKIE_NAMES = {"session", "user_token"}


class _EgoSession:
    """把 EgoLite Cookie 读取包装成与浏览器会话一致的协议，供登录轮询复用。"""

    def __init__(self, source: EgoLiteCookieSource) -> None:
        """保存 EgoLite 来源，读取动作在下一次 cookies() 时触发。"""
        self._source = source

    async def cookies(self) -> list[dict[str, Any]]:
        """在线程中调用 ego-browser 子进程，避免阻塞事件循环。"""
        return await asyncio.to_thread(self._source.read_cookies)

    def is_closed(self) -> bool:
        """EgoLite 会话不受本进程窗口生命周期影响，始终视为打开。"""
        return False

    async def close(self) -> None:
        """EgoLite 路径没有需要释放的浏览器上下文，保持空实现。"""
        return None


class ManagedBrowserAuth:
    """拥有认证状态机：EgoLite 复用优先，托管 Chrome Profile 作为回退。"""

    def __init__(
        self,
        *,
        backend: BrowserBackend | None = None,
        profile_dir: Path | None = None,
        timeout: float = 300,
        poll_interval: float = 1.0,
        session_validator: SessionValidator | None = None,
        system: str | None = None,
        ego_source: EgoLiteCookieSource | None = None,
    ):
        """注入后端、Profile路径、超时、轮询、验证器、系统标识与 EgoLite 来源。"""
        self._backend_impl = backend
        self._profile_path = profile_dir
        self._timeout = timeout
        self._poll_interval = poll_interval
        self._validator_impl = session_validator
        self._system = system
        self._ego_source = ego_source
        self._state_lock = asyncio.Lock()
        self._browser_lock = asyncio.Lock()
        self._session_id: str | None = None
        self._task: asyncio.Task[None] | None = None
        self._cached_header: str | None = None
        self._cached_names: list[str] = []
        self._cached_source: str | None = None
        self._state: AuthStatus = "missing"
        self._message: str | None = None

# ---- 认证状态机与内部方法 ----
# 内部辅助方法
# ---- 认证状态机与内部方法 ----

    def _is_supported_platform(self) -> bool:
        """判断当前进程是否运行在正式支持的macOS系统上。"""
        return (self._system or platform.system()) == "Darwin"

    @staticmethod
    def _safe_unsupported_platform_message() -> str:
        """返回不含本机细节的平台安全错误固定文本。"""
        return "Managed Lanhu login is supported on macOS only."

    def _reject_unsupported_platform(self) -> bool:
        """非Darwin设置固定失败状态并阻止后续浏览器操作。"""
        if self._is_supported_platform():
            return False
        self._state = "unsupported_platform"
        self._message = self._safe_unsupported_platform_message()
        return True

    def _resolve_profile(self) -> Path:
        """懒解析或返回已注入的托管Profile目录路径。"""
        if self._profile_path is None:
            self._profile_path = default_profile_dir()
        return self._profile_path

    def _resolve_backend(self) -> BrowserBackend:
        """懒解析或返回已注入的浏览器后端实例。"""
        if self._backend_impl is None:
            self._backend_impl = PlaywrightBrowserBackend()
        return self._backend_impl

    def _resolve_validator(self) -> SessionValidator:
        """懒解析或返回已注入的会话验证器实例。"""
        if self._validator_impl is None:
            self._validator_impl = HttpSessionValidator()
        return self._validator_impl

    def ego_available(self) -> bool:
        """判断当前进程是否配置了可用的 EgoLite 会话来源。"""
        return self._ego_source is not None and self._ego_source.binary is not None

    def describe(self) -> dict[str, Any]:
        """返回认证来源诊断信息，不包含任何 Cookie 值或路径细节。"""
        payload: dict[str, Any] = {
            "preferred": "ego_lite" if self.ego_available() else "managed_browser",
            "egoLite": self._ego_source.describe() if self._ego_source else None,
            "managedProfile": self._resolve_profile().name if self._platform_ok_for_profile() else None,
        }
        return payload

    def _platform_ok_for_profile(self) -> bool:
        """仅在 macOS 上指示存在托管 Profile 目录，避免非 Darwin 解析失败。"""
        return self._is_supported_platform()

    def _snapshot(self) -> AuthSnapshot:
        """构建当前状态的安全AuthSnapshot快照。"""
        source = self._cached_source or ("managed_browser" if self._state == "authenticated" else self._state)
        return AuthSnapshot(
            status=self._state,
            authenticated=self._state == "authenticated",
            source=source,
            cookie_names=list(self._cached_names),
            session_id=self._session_id,
            message=self._message,
        )

    def _has_auth_cookie(self, cookies: list[dict[str, Any]]) -> bool:
        """判断Cookie列表中是否包含有效session或user_token。"""
        allowed = filter_lanhu_cookies(cookies)
        return any(c["name"].lower() in AUTH_COOKIE_NAMES for c in allowed)

    @staticmethod
    def _safe_dependency_message() -> str:
        """依赖缺失时的固定安全提示文本。"""
        return "Automatic login dependencies are not available. Install with: pip install --upgrade lanhu-design-mcp"

    @staticmethod
    def _safe_profile_locked_message() -> str:
        """Profile被锁时的固定安全提示文本。"""
        return "The managed browser profile is locked by another process."

    @staticmethod
    def _safe_failure_message() -> str:
        """意外故障时的固定安全提示文本。"""
        return "An unexpected error occurred during login."

# ---- 认证状态机与内部方法 ----
# ---- 认证状态机与内部方法 ----
# ---- 认证状态机与内部方法 ----

    def status_now(self) -> dict[str, Any]:
        """返回当前认证状态的纯本地安全快照。"""
        return self._snapshot().to_dict()

    async def status(self, session_id: str | None = None, *, probe_profile: bool = False) -> dict[str, Any]:
        """报告状态；支持sessionId校验与来源探测。"""
        if session_id is not None and session_id != self._session_id:
            return AuthSnapshot("missing", False, "missing", [], session_id=session_id).to_dict()
        if probe_profile and self._state == "missing" and not self._cached_header:
            await self.resolve_cookie()
        return self._snapshot().to_dict()

    async def start_login(self) -> dict[str, Any]:
        """非阻塞启动登录：有 EgoLite 时在其中打开蓝湖页面，否则开托管 Chrome。"""
        # 蓝湖：EgoLite 登录不依赖 macOS 托管 Profile
        if not self.ego_available() and self._reject_unsupported_platform():
            return self._snapshot().to_dict()
        async with self._state_lock:
            if self._task and not self._task.done():
                return self._snapshot().to_dict()
            self._session_id = uuid.uuid4().hex
            self._state = "starting"
            self._message = None
            self._task = asyncio.create_task(self._login_worker())
            await asyncio.sleep(0)
            return self._snapshot().to_dict()

    async def _collect_from_ego(self) -> CookieInfo:
        """从 EgoLite 读取并验证 Cookie，失败时返回未配置结果而不抛错。"""
        if not self.ego_available():
            return CookieInfo(False, "", "missing", [])
        try:
            cookies = await asyncio.to_thread(self._ego_source.read_cookies)  # type: ignore[union-attr]
        except EgoLiteError:
            return CookieInfo(False, "", "missing", [])

        if not self._has_auth_cookie(cookies):
            return CookieInfo(False, "", "missing", [])

        allowed = filter_lanhu_cookies(cookies)
        header = format_cookie_header(allowed)
        try:
            if not await self._resolve_validator().validate(header):
                return CookieInfo(False, "", "missing", [])
        except Exception:
            return CookieInfo(False, "", "missing", [])

        return CookieInfo(True, header, "ego_lite", [c["name"] for c in allowed])

    async def _collect_from_profile(self) -> CookieInfo:
        """以无头方式打开托管 Profile 读取并验证 Cookie。"""
        async with self._browser_lock:
            profile = self._resolve_profile()
            if not (profile / PROFILE_MARKER).is_file():
                return CookieInfo(False, "", "missing", [])

            try:
                ensure_owned_profile(profile)
                session = await self._resolve_backend().open(profile, headless=True)
                try:
                    cookies = await session.cookies()
                finally:
                    await session.close()
            except AuthDependencyError:
                self._state = "dependency_missing"
                self._message = self._safe_dependency_message()
                return CookieInfo(False, "", "missing", [])
            except AuthProfileLockedError:
                self._state = "profile_locked"
                self._message = self._safe_profile_locked_message()
                return CookieInfo(False, "", "missing", [])
            except Exception:
                self._state = "failed"
                self._message = self._safe_failure_message()
                return CookieInfo(False, "", "missing", [])

            allowed = filter_lanhu_cookies(cookies)
            if not self._has_auth_cookie(cookies) or not allowed:
                return CookieInfo(False, "", "missing", [])

            header = format_cookie_header(allowed)
            try:
                if not await self._resolve_validator().validate(header):
                    return CookieInfo(False, "", "missing", [])
            except Exception:
                return CookieInfo(False, "", "missing", [])

            return CookieInfo(True, header, "managed_browser", [c["name"] for c in allowed])

    async def resolve_cookie(self) -> CookieInfo:
        """返回已验证CookieInfo：内存优先，其次 EgoLite，最后托管 Profile。"""
        # 蓝湖：EgoLite 来源跨平台可用，只有回退托管 Chrome 时才校验平台
        if not self.ego_available() and self._reject_unsupported_platform():
            return CookieInfo(False, "", "missing", [])
        if self._cached_header:
            source = self._cached_source or "managed_browser"
            return CookieInfo(True, self._cached_header, source, list(self._cached_names))  # type: ignore[arg-type]

        info = await self._collect_from_ego()
        if not info.configured:
            info = await self._collect_from_profile()

        if not info.configured:
            return info

        self._cached_header = info.cookie
        self._cached_names = list(info.cookie_names)
        self._cached_source = info.source
        self._state = "authenticated"
        self._message = None
        return info

    def invalidate(self) -> None:
        """仅清除内存缓存；不触碰磁盘Profile。"""
        self._cached_header = None
        self._cached_names = []
        self._cached_source = None
        if self._state == "authenticated":
            self._state = "expired"

    async def logout(self, confirm: bool = False) -> dict[str, Any]:
        """取消worker、清除内存；confirm=true时删除拥有标记的Profile。"""
        if not confirm:
            return {"status": "confirmation_required", "message": "Set confirm=true to delete the managed profile."}

        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

        self._cached_header = None
        self._cached_names = []
        self._cached_source = None

        async with self._browser_lock:
            profile = self._resolve_profile()
            try:
                remove_owned_profile(profile)
            except UnsafeProfileError:
                pass

        self._state = "missing"
        self._session_id = None
        self._message = None
        return {"status": "logged_out"}

    async def wait_for_terminal_state(self) -> None:
        """等待后台登录worker进入终态。"""
        if self._task and not self._task.done():
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def shutdown(self) -> None:
        """取消worker并将状态重置为missing。"""
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        self._state = "missing"

# ---- 认证状态机与内部方法 ----
# 内部登录worker
# ---- 认证状态机与内部方法 ----

    async def _open_login_surface(self) -> BrowserSession | None:
        """优先在 EgoLite 打开蓝湖页面复用登录态，否则开可见托管 Chrome。"""
        if self.ego_available():
            try:
                await asyncio.to_thread(self._ego_source.open_login_page, "https://lanhuapp.com/dashboard/")  # type: ignore[union-attr]
            except EgoLiteError:
                pass
            return _EgoSession(self._ego_source)  # type: ignore[arg-type]

        profile = self._resolve_profile()
        ensure_owned_profile(profile)
        return await self._resolve_backend().open(profile, headless=False)

    async def _login_worker(self) -> None:
        """轮询登录来源的 Cookie，通过蓝湖账号端点验证后缓存会话头。"""
        session: BrowserSession | None = None
        # 蓝湖：托管 Chrome 的可见会话全程持有浏览器锁，EgoLite 不占锁
        try:
            if self.ego_available():
                session = await self._open_login_surface()
                await self._poll_session(session)
            else:
                async with self._browser_lock:
                    session = await self._open_login_surface()
                    await self._poll_session(session)
        except AuthDependencyError:
            self._state = "dependency_missing"
            self._message = self._safe_dependency_message()
        except AuthProfileLockedError:
            self._state = "profile_locked"
            self._message = self._safe_profile_locked_message()
        except asyncio.CancelledError:
            self._state = "cancelled"
            self._message = "Login was cancelled."
        except Exception:
            self._state = "failed"
            self._message = self._safe_failure_message()
        finally:
            # 蓝湖：托管 Chrome 需要在持锁路径外关闭；EgoLite 会话为空实现
            if session is not None:
                try:
                    await session.close()
                except Exception:
                    pass

    async def _poll_session(self, session: BrowserSession) -> None:
        """在给定会话上轮询 Cookie，验证通过后缓存会话头并置为已认证。"""
        self._state = "waiting_for_user"
        deadline = asyncio.get_event_loop().time() + self._timeout

        while True:
            remaining = deadline - asyncio.get_event_loop().time()
            if remaining <= 0:
                self._state = "timed_out"
                self._message = "Login timed out."
                return

            try:
                cookies = await asyncio.wait_for(session.cookies(), min(self._poll_interval, remaining))
            except asyncio.TimeoutError:
                continue

            if session.is_closed():
                self._state = "cancelled"
                self._message = "Browser window was closed before login."
                return

            if self._has_auth_cookie(cookies):
                allowed = filter_lanhu_cookies(cookies)
                header = format_cookie_header(allowed)
                try:
                    if await self._resolve_validator().validate(header):
                        self._cached_header = header
                        self._cached_names = [c["name"] for c in allowed]
                        self._cached_source = "ego_lite" if isinstance(session, _EgoSession) else "managed_browser"
                        self._state = "authenticated"
                        self._message = None
                        return
                except Exception:
                    pass  # 蓝湖：验证器错误——继续轮询
                # 蓝湖：过期或否定——继续轮询

            await asyncio.sleep(self._poll_interval)


# ---- 认证状态机与内部方法 ----
# 进程级单例
# ---- 认证状态机与内部方法 ----

_managed_auth: ManagedBrowserAuth | None = None


def build_default_auth() -> ManagedBrowserAuth:
    """构建生产默认认证：探测 EgoLite，可用时优先复用其登录态。"""
    return ManagedBrowserAuth(ego_source=EgoLiteCookieSource.detect())


def get_managed_auth() -> ManagedBrowserAuth:
    """返回进程级ManagedBrowserAuth单例。"""
    global _managed_auth
    if _managed_auth is None:
        _managed_auth = build_default_auth()
    return _managed_auth

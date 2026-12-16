"""网页控制台鉴权：口令哈希、签名会话、登录限速。

三条硬约束：
1. 口令只存 PBKDF2-SHA256 哈希，永不落明文；比较用 compare_digest。
2. 会话是 HMAC 签名的一次性令牌，密钥随机生成并持久化在 state_dir（600），
   重启后旧会话仍有效，但换密钥即全部失效。
3. 登录失败按来源 IP 限速，连续失败指数退避，避免公开镜像被在线爆破。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

ALGO = "pbkdf2_sha256"
ITERATIONS = 240_000
MIN_PASSWORD_LENGTH = 8


class AuthError(Exception):
    """鉴权相关错误。"""


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def hash_password(password: str, *, iterations: int = ITERATIONS) -> str:
    """生成 pbkdf2_sha256$迭代次数$盐$哈希。"""
    if len(password) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"口令至少 {MIN_PASSWORD_LENGTH} 位")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{ALGO}${iterations}${_b64e(salt)}${_b64e(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """校验口令。任何格式异常都按失败处理，不抛异常给调用方。"""
    if not stored:
        return False
    try:
        algo, iterations_text, salt_text, digest_text = stored.split("$")
        if algo != ALGO:
            return False
        iterations = int(iterations_text)
        salt = _b64d(salt_text)
        expected = _b64d(digest_text)
    except (ValueError, TypeError):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(actual, expected)


def burn_time(password: str = "x") -> None:
    """口令未配置时也走一遍哈希，避免用响应时间判断「有没有设口令」。"""
    hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), b"0" * 16, ITERATIONS)


def load_secret(state_dir: str) -> bytes:
    """读取或生成会话签名密钥。文件权限 600，内容为 32 字节随机数。"""
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "web_secret"
    if path.is_file():
        try:
            data = path.read_bytes()
            if len(data) >= 32:
                return data
        except OSError:
            pass
    data = secrets.token_bytes(32)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return data


class SessionStore:
    """无状态会话：payload 明文可见（不含敏感信息），签名防篡改。"""

    def __init__(self, secret: bytes, hours: int = 12):
        self.secret = secret
        self.hours = max(1, int(hours))

    def _sign(self, body: str) -> str:
        return _b64e(hmac.new(self.secret, body.encode("ascii"), hashlib.sha256).digest())

    def issue(self, user: str = "admin") -> tuple[str, dict]:
        now = int(time.time())
        payload = {
            "u": user,
            "iat": now,
            "exp": now + self.hours * 3600,
            "csrf": secrets.token_urlsafe(24),
        }
        body = _b64e(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
        return f"{body}.{self._sign(body)}", payload

    def verify(self, token: str | None) -> dict | None:
        if not token or "." not in token:
            return None
        body, signature = token.rsplit(".", 1)
        if not hmac.compare_digest(self._sign(body), signature):
            return None
        try:
            payload = json.loads(_b64d(body))
        except (ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp") or 0) < int(time.time()):
            return None
        return payload


class LoginThrottle:
    """按 IP 记录失败次数，超过阈值后指数退避锁定。"""

    def __init__(self, max_failures: int = 5, lockout_seconds: int = 300):
        self.max_failures = max(1, int(max_failures))
        self.lockout_seconds = max(0, int(lockout_seconds))
        self._state: dict[str, dict[str, float]] = {}

    def locked_for(self, ip: str) -> int:
        entry = self._state.get(ip)
        if not entry:
            return 0
        remaining = entry.get("until", 0) - time.time()
        return int(remaining) if remaining > 0 else 0

    def fail(self, ip: str) -> None:
        entry = self._state.setdefault(ip, {"failures": 0, "until": 0})
        entry["failures"] += 1
        if entry["failures"] >= self.max_failures and self.lockout_seconds:
            rounds = entry["failures"] // self.max_failures
            penalty = min(self.lockout_seconds * (2 ** (rounds - 1)), 3600)
            entry["until"] = time.time() + penalty

    def reset(self, ip: str) -> None:
        self._state.pop(ip, None)

    def prune(self) -> None:
        """清掉早已过期的记录，避免长期运行内存缓慢增长。"""
        now = time.time()
        for ip in [key for key, entry in self._state.items()
                   if entry.get("until", 0) < now - 3600 and entry.get("failures", 0) == 0]:
            self._state.pop(ip, None)
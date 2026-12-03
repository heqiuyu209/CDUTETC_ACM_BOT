"""通用高危操作二次确认：一次性令牌 + 预览 + 过期/换人/重放拦截。

设计约束（第 2 轮命令体系整改）：

* 首次执行危险命令**不产生任何副作用**，只返回「操作预览」并登记一次性令牌；
* 令牌绑定「发送者 + 会话/群 + 命令 + 参数哈希」，默认 120 秒过期；
* 二次必须显式发送 `/确认 <令牌>`，令牌不匹配 / 过期 / 跨人 / 跨会话一律拒绝；
* 令牌用过即销毁，禁止重放。

令牌只存在进程内存里：重启后全部失效（宁可再生一次预览，也不冒重放风险）。
预览对象中只放「恢复执行所需的最小状态」，不放业务快照，执行时仍由被保护命令
自己按当前数据重新校验一次（数据在此期间变了就以执行时为准）。
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta

TOKEN_TTL_SECONDS = 120

# 预览里逐条列出的对象上限；超出时只显示前 N 条 + 总数。
PREVIEW_ITEM_LIMIT = 10

# 令牌状态
OK = "ok"
UNKNOWN = "unknown"
EXPIRED = "expired"
SENDER_MISMATCH = "sender_mismatch"
SCOPE_MISMATCH = "scope_mismatch"
KIND_MISMATCH = "kind_mismatch"
ARG_MISMATCH = "arg_mismatch"

_REJECT_TEXT = {
    UNKNOWN: "确认令牌无效或已使用。请重新执行原命令获取新的预览。",
    EXPIRED: "确认令牌已过期。请重新执行原命令获取新的预览。",
    SENDER_MISMATCH: "该确认令牌不是发给你的，无法使用。请自行执行原命令获取预览。",
    SCOPE_MISMATCH: "该确认令牌只能在生成它的会话里使用。请在原会话确认，或重新执行原命令。",
    KIND_MISMATCH: "确认令牌与当前入口不匹配。请重新执行原命令获取预览。",
    ARG_MISMATCH: "确认令牌与原始命令参数不一致。请重新执行原命令获取预览。",
}


@dataclass(frozen=True)
class ConfirmAction:
    """一条待确认的危险操作。"""

    token: str
    kind: str
    scope: str
    sender: str
    command: str
    args_hash: str
    args: str
    preview: str
    payload: dict = field(default_factory=dict)
    risk: str = "dangerous"
    created_at: datetime | None = None
    expires_at: datetime | None = None

    def expired(self, now: datetime | None = None) -> bool:
        if self.expires_at is None:
            return True
        return (now or datetime.now()) >= self.expires_at

    def same_args(self, args: str) -> bool:
        return _hash_args(args) == self.args_hash


_ACTIONS: dict[str, ConfirmAction] = {}


def reset() -> None:
    """清空所有待确认令牌（单测与热重载用）。"""
    _ACTIONS.clear()


def pending_count() -> int:
    return len(_ACTIONS)


def _hash_args(args: str) -> str:
    return hashlib.sha256((args or "").strip().encode("utf-8")).hexdigest()[:16]


def register(*, kind: str, scope: str, sender: str, command: str, args: str,
             preview: str, payload: dict | None = None, risk: str = "dangerous",
             ttl_seconds: int = TOKEN_TTL_SECONDS,
             now: datetime | None = None) -> ConfirmAction:
    """登记一次待确认操作，返回带令牌的令牌对象。"""
    base = now or datetime.now()
    token = secrets.token_hex(3).upper()
    while token in _ACTIONS:  # 极小概率撞号，换一个
        token = secrets.token_hex(3).upper()
    action = ConfirmAction(
        token=token, kind=kind, scope=(scope or ""), sender=(sender or ""),
        command=command, args_hash=_hash_args(args), args=(args or "").strip(),
        preview=preview.strip(), payload=payload or {}, risk=risk,
        created_at=base, expires_at=base + timedelta(seconds=max(1, int(ttl_seconds))),
    )
    _ACTIONS[token] = action
    return action


def render(action: ConfirmAction) -> str:
    """把预览包成最终回复文本（追加确认方式、有效期、令牌）。"""
    expires = action.expires_at.strftime("%H:%M:%S") if action.expires_at else "-"
    return "\n".join((
        action.preview.rstrip(),
        "---------------------------------",
        f"⚠️ 以上操作需要二次确认，确认有效期 {TOKEN_TTL_SECONDS} 秒（截至 {expires}）。",
        f"确认执行：/确认 {action.token}",
        "取消：直接忽略本条消息；超时后令牌自动失效。",
        "未确认前不会产生任何改动。",
    ))


def peek(token: str, *, sender: str = "", scope: str = "",
         now: datetime | None = None) -> ConfirmAction | None:
    """只读查看令牌对应的操作，不消费令牌。

    供多入口（命令路由 / 发布审批）判断某个 `/确认` 该由谁处理；
    sender / scope 传空串表示不校验该维度。
    """
    action = _ACTIONS.get((token or "").strip().upper())
    if action is None or action.expired(now):
        return None
    if sender and action.sender != sender:
        return None
    if scope and action.scope != scope:
        return None
    return action


def attempt(token: str, *, sender: str, scope: str, kinds: tuple[str, ...] | None = None,
            args: str | None = None, now: datetime | None = None
            ) -> tuple[str, ConfirmAction | None]:
    """消费令牌。成功时令牌立即销毁（不可重放）。"""
    key = (token or "").strip().upper()
    action = _ACTIONS.get(key)
    if action is None:
        return UNKNOWN, None
    if kinds is not None and action.kind not in kinds:
        return KIND_MISMATCH, None
    if action.sender != (sender or ""):
        return SENDER_MISMATCH, None
    if action.scope != (scope or ""):
        return SCOPE_MISMATCH, None
    if action.expired(now):
        _ACTIONS.pop(key, None)
        return EXPIRED, None
    if args is not None and not action.same_args(args):
        return ARG_MISMATCH, None
    _ACTIONS.pop(key, None)
    return OK, action


def reject_text(status: str) -> str:
    return _REJECT_TEXT.get(status, "确认失败，请重新执行原命令获取预览。")


# ---------------------------------------------------------------- 会话作用域


def scope_key(group_id: str, *, private: bool = False) -> str:
    """确认令牌的作用域：私聊与群聊互不通用。"""
    gid = (group_id or "").strip()
    return f"private:{gid}" if private else f"group:{gid}"

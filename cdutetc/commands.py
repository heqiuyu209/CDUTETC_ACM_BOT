"""命令模块（Facade + 路由层）：对外保持 cdutetc.commands 的全部原有符号与语义。

业务实现已按域拆分到 cdutetc.handlers（contest_cmd / training_cmd / faq_cmd /
collection_cmd / admin_cmd / _shared）。本模块保留命令解析与分派路由，并通过模块级
__getattr__/__setattr__ 把其余符号的读写转发到真实实现子模块，
保证既有 import 与 monkeypatch 语义不变。
"""

import logging
import sys
import types
import asyncio
from cdutetc import config
from cdutetc.errors import AppErrorCode
from cdutetc.utils import is_super_admin, parse_command

from cdutetc import command_confirmation as _confirmation
from cdutetc import command_specs as _specs
from cdutetc import confirmation_flow as _confirm_flow
from cdutetc.handlers import _shared as _shared
from cdutetc.handlers import admin_cmd as _admin_cmd
from cdutetc.handlers import cleanup_cmd as _cleanup_cmd
from cdutetc.handlers import collection_cmd as _collection
from cdutetc.handlers import contest_cmd as _contest
from cdutetc.handlers import faq_cmd as _faq_cmd
from cdutetc.handlers import training_cmd as _training


logger = logging.getLogger(__name__)

# 注册表 handler 定位串 -> 已导入模块；新增命令只改注册表，不动路由代码
_HANDLER_MODULES = {
    "contest_cmd": _contest,
    "training_cmd": _training,
    "faq_cmd": _faq_cmd,
    "collection_cmd": _collection,
    "admin_cmd": _admin_cmd,
    "cleanup_cmd": _cleanup_cmd,
}


def _build_handler(spec, *, private: bool, client=None):
    """按注册表登记项构造本次调用的可调用对象；无需本层派发时返回 None。"""
    if spec is None:
        return None
    if spec.dispatch == _specs.DISPATCH_GROUP_ADMIN:
        from cdutetc import group_admin as _group_admin

        def _group_admin_dispatch(gid, uid, value, _cmd=spec.name):
            return _group_admin.handle_command(_cmd, value, uid, gid, private=private)

        return _group_admin_dispatch
    if spec.dispatch != _specs.DISPATCH_COMMAND or not spec.handler:
        return None
    module_name, _, func_name = spec.handler.partition(":")
    module = _HANDLER_MODULES.get(module_name)
    func = getattr(module, func_name, None) if module is not None else None
    if func is None:
        logger.error("命令注册表指向的 handler 不存在：%s", spec.handler)
        return None
    if spec.wants_client:
        return lambda gid, uid, value: func(gid, uid, value, client=client)
    if spec.wants_private:
        return lambda gid, uid, value: func(gid, uid, value, private=private)
    return func


async def handle_command(text: str, group_id: str, sender: str,
                         client=None, *, private: bool = False,
                         active_group: str | None = None) -> list[dict] | None:
    """处理一条命令消息；超管私聊回执统一带工作区状态标牌（实现见 _handle_command_impl）。"""
    result = await _handle_command_impl(text, group_id, sender, client,
                                       private=private, active_group=active_group)
    cmd, _ = parse_command(text) if text.startswith("/") else (None, "")
    if private and cmd in _cleanup_cmd.CLEANUP_COMMANDS:
        return _cleanup_cmd.with_cleanup_header(result or [], sender)
    return _admin_cmd._with_private_header(result, sender, private)


def _scope_subject(group_id: str, sender: str, *, private: bool) -> str:
    """确认令牌的作用域主体：群聊取群，私聊取发送者本人。

    私聊里 group_id 的取值随入口变化（空串 / 目标群 / 发送者），若直接拿来算作用域，
    预览签发与 `/确认` 校验就会落到不同作用域，导致合法令牌被判「不属于当前会话」。
    """
    return str(sender) if private else str(group_id)


async def _resolve_confirm(args: str, group_id: str, sender: str,
                           client=None, *, private: bool = False) -> list[dict]:
    """校验 `/确认 <令牌>` 并重放被拦下的命令。

    令牌一次性：校验通过即销毁，重放失败也不会留下可再次使用的令牌。
    失败一律回固定文案，不泄露令牌是否存在、属于谁、什么命令。
    """
    tokens = (args or "").split()
    if not tokens:
        return [{"group_id": group_id,
                 "text": "用法：/确认 <确认令牌>；令牌在危险操作预览里给出，"
                         "有效期 120 秒且只能用一次。"}]
    token = tokens[0]
    status, action = _confirmation.attempt(
        token, sender=sender,
        scope=_confirm_flow.scope_for(_scope_subject(group_id, sender, private=private),
                                      private=private),
    )
    if action is None:
        return [{"group_id": group_id, "text": _confirmation.reject_text(status)}]
    replay = f"/{action.command} {(action.args or '').strip()}".rstrip()
    return await _handle_command_impl(replay, group_id, sender, client,
                                      private=private, _confirmed=True)


async def _handle_command_impl(text: str, group_id: str, sender: str,
                               client=None, *, private: bool = False,
                               active_group: str | None = None,
                               _confirmed: bool = False) -> list[dict] | None:
    """处理一条命令消息。

    - 非命令消息返回 None（由上层走 FAQ 匹配 / 模型问答 / 未答问题收集）。
    - 命令消息返回消息列表，每条含 group_id 与 text（text 为空表示无需发送）。
    - 命令名大小写不敏感：精确匹配失败时按 lower 兜底（兼容 /FAQ、/faq 等）。
    - 命令处理函数若为协程（如异步抓取）则在本循环内 await，避免嵌套 asyncio.run。
    - `private=True` 表示来自私聊：管理命令按全局作用域校验（仅超管），
      群聊按本群作用域校验；作用域为 None 时统一拦截，不进入任何管理逻辑。
    - `active_group` 仅对超管私聊生效：超管先 /选群 绑定了目标群后，
      私聊指令改按该群的单群视角执行（写库、查询、诊断都落到该群），
      回执仍由调用方走私聊，绝不发往真实群。
    """
    if not text.startswith("/"):
        return None
    was_private = private
    # 确认令牌的作用域永远取「用户实际发消息的会话」：私聊降维成单群视角后
    # group_id 会变成目标群，若用降维后的值，私聊里的 /确认 就再也对不上令牌。
    # 私聊的会话主体是发送者本人（私聊里 group_id 有时是空串、有时是降维后的群），
    # 因此私下统一按 sender 取作用域，签发与校验才不会因分支不同而错位。
    origin_group, origin_private = group_id, private
    origin_scope = _confirm_flow.scope_for(
        _scope_subject(origin_group, sender, private=origin_private), private=origin_private)
    cmd, args = parse_command(text)
    if cmd is None:
        return [{"group_id": group_id, "text": "请写上命令名，例如 /帮助。"}]
    # 命令名/别名统一归一到注册表主名（COMMAND_SPECS 是唯一数据源）
    cmd = _specs.canonical(cmd)
    # /确认 <令牌>：校验一次性令牌后原样重放被拦下的危险命令。
    # 令牌绑定发送者/会话/命令/参数，跨人跨群、过期、重复使用一律拒绝。
    if cmd == _confirm_flow.CONFIRM_COMMAND:
        return await _resolve_confirm(args, group_id, sender, client, private=was_private)
    spec = _specs.BY_NAME.get(cmd)
    # 只在私聊生效的会话指令、以及由上层（发布/通知测试）独立派发的入口，
    # 路由层不做业务处理，保持旧行为：当作「不认识的命令」。
    if spec is not None and (spec.dispatch == _specs.DISPATCH_EXTERNAL
                             or (spec.private_only and not was_private)):
        spec = None
    # 清理必须明确选群，不能经过工作区默认群降维或信任调用方传来的 active_group。
    if cmd in _specs.CLEANUP_NAMES:
        # 真正的删除动作（清理确认）先回显清理计划，用户确认后才执行。
        # 参数形态属于命令语法问题，必须在预览之前就按校验错误驳回，
        # 不能让「少写参数」变成一条看似可确认的危险操作预览。
        if cmd in _confirm_flow.GATED_CLEANUP_COMMANDS and not _confirmed:
            if len((args or "").split()) != 1:
                return _shared._error_reply(
                    group_id, AppErrorCode.VALIDATION,
                    f"用法：/{cmd} <预览确认码>。",
                )
            return [{"group_id": group_id, "text": _confirm_flow.start(
                command=cmd, args=args, sender=sender,
                scope=origin_scope,
                group_id=origin_group, private=origin_private)}]
        return await asyncio.to_thread(
            _cleanup_cmd.handle_cleanup_command, cmd, args, group_id, sender, private=was_private,
        )
    # 超管私聊 `/群配置 集训队`：先按名字/序号锁定工作区，再把参数清空，
    # 这样后续统一按「本群视角」展示，用户不必记 group_openid。
    if was_private and is_super_admin(sender) and cmd == "群配置":
        tokens = (args or "").split()
        if len(tokens) == 1 and tokens[0] != "全部":
            bound = _admin_cmd._bind_active_group(sender, tokens[0])
            if bound:
                active_group, args = bound, ""
    # 私聊绑定目标群（或默认工作区）时降维成「单群视角」：作用域按该群校验，展示范围也只到该群
    if (private and is_super_admin(sender) and cmd not in _specs.NO_DIM_NAMES
            and cmd != "修正"):
        target = active_group
        if not target and cmd in _specs.WORKSPACE_NAMES:
            # 省略群标识：直接落到超管工作区（重启后按库恢复，未选定回落正式群）
            from cdutetc import group_admin as _group_admin
            target = _group_admin.active_workspace(sender)
        if target and target in config.ALLOWED_GROUPS:
            group_id = target
            private = False
    if cmd == "帮助":
        return [{"group_id": group_id,
                 "text": _admin_cmd.build_help(sender, args, private=was_private)}]
    # 权限闸门：四档 permission 全部由注册表声明，拒绝文案同样来自登记项
    if spec is None:
        return [{"group_id": group_id, "text": "没有这个命令，发送 /帮助 查看用法。"}]
    denied = _specs.authorize(spec, sender, group_id, private=private)
    if denied is not None:
        return [{"group_id": group_id, "text": denied}]
    # 破坏性命令（含来源变更批准、删群等显式登记项）先回显完整操作信息，确认后才执行
    if not _confirmed and _confirm_flow.needs_confirm(spec):
        return [{"group_id": group_id, "text": _confirm_flow.start(
            command=cmd, args=args, sender=sender,
            scope=origin_scope,
            group_id=origin_group, private=origin_private)}]
    handler = _build_handler(spec, private=private, client=client)
    if handler is None:
        return [{"group_id": group_id, "text": "没有这个命令，发送 /帮助 查看用法。"}]
    try:
        result = handler(group_id, sender, args)
        if asyncio.iscoroutine(result):
            result = await result
        return result
    except ValueError:
        logger.warning("命令参数校验失败 [%s]", AppErrorCode.VALIDATION.value)
        return _shared._error_reply(group_id, AppErrorCode.VALIDATION)
    except Exception:
        logger.exception("命令处理异常 [%s]", AppErrorCode.INTERNAL.value)
        return _shared._error_reply(group_id, AppErrorCode.INTERNAL)


_CHILDREN = (_contest, _training, _faq_cmd, _collection, _admin_cmd, _cleanup_cmd, _shared)
_LOCAL = {
    "__name__", "__doc__", "__spec__", "__loader__", "__package__", "__path__",
    "__builtins__", "_CHILDREN", "_LOCAL", "_CommandsFacade",
}


class _CommandsFacade(types.ModuleType):
    """命令门面：未在本模块定义的符号转发到 handlers 子模块。"""

    def __getattr__(self, name):
        for mod in _CHILDREN:
            if name in mod.__dict__:
                return mod.__dict__[name]
        raise AttributeError(f"module {self.__name__!r} has no attribute {name!r}")

    def __setattr__(self, name, value):
        if name in _LOCAL or name in self.__dict__:
            self.__dict__[name] = value
            return
        for mod in _CHILDREN:
            if name in mod.__dict__:
                setattr(mod, name, value)
                return
        self.__dict__[name] = value

    def __dir__(self):
        names = set(self.__dict__)
        for mod in _CHILDREN:
            names |= set(mod.__dict__)
        return sorted(n for n in names if not n.startswith("__"))


sys.modules[__name__].__class__ = _CommandsFacade

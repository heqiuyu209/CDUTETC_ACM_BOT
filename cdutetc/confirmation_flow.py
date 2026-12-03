"""危险操作二次确认的编排层：构建操作预览 + 签发令牌 + 回放路由。

设计约束：

- **预览只读**：`preview_*` 系列函数只查询数据库/内存中的既有状态，绝不写业务表、
  不消费预览码，用户看到预览时系统状态没有任何改变。
- **回显完整**：预览必须写清「操作对象 → 将要改动/删除的内容 → 影响面 → 执行人」，
  用户不点开数据库也能判断这次操作该不该放行。
- **令牌权威在 `command_confirmation`**：一次性、绑定发送者/会话/命令/参数、
  120 秒过期、跨人跨群拒绝、成功即销毁防重放；本模块只负责登记与取材。
- **确认不豁免业务校验**：用户确认后由路由层重放原命令，被保护命令内部的权限
  与数据校验照旧按当下数据重新执行一遍。

本模块不 import `handlers` / `commands`（避免循环依赖），需要的模块全部在函数内
惰性导入。
"""

from __future__ import annotations

import json

from cdutetc import command_confirmation as _confirmation

# ------------------------------------------------------------------ 确认种类

KIND_PENDING_APPLY = "pending_apply"
KIND_GROUP_REMOVE = "group_remove"
KIND_CLEANUP_APPLY = "cleanup_apply"
KIND_PUBLISH_APPROVE = "publish_approve"
KIND_PUBLISH_REJECT = "publish_reject"
KIND_DESTRUCTIVE = "destructive"

# 私聊发布审批的两类确认（由 bot/publish.py 消费）
PUBLISH_KINDS: tuple[str, ...] = (KIND_PUBLISH_APPROVE, KIND_PUBLISH_REJECT)

# 命令主名 → 确认种类；未登记但 risk_level=destructive 的命令走通用预览
COMMAND_KINDS: dict[str, str] = {
    "来源变更批准": KIND_PENDING_APPLY,
    "删群": KIND_GROUP_REMOVE,
    "清理确认": KIND_CLEANUP_APPLY,
}

# 由路由层统一做二次确认的清理族命令（这类命令绕过注册表 authorize，单独拦截）
GATED_CLEANUP_COMMANDS = frozenset({"清理确认"})

# 二次确认命令本身：重放时不再拦截
CONFIRM_COMMAND = "确认"

# 字段中文名（预览里给人看）
_FIELD_LABELS = {
    "name": "比赛名称",
    "edition": "届次",
    "official_site": "官方网站",
    "official_reg_start": "报名开始",
    "official_reg_deadline": "报名截止",
    "official_time": "比赛时间",
    "tracks": "赛道",
    "official_rules": "赛制",
    "device_req": "设备要求",
    "summary": "简介",
    "status": "状态",
    "source_url": "来源链接",
}

_STATUS_LABELS = {
    "draft": "草稿",
    "confirmed": "已确认",
    "cancelled": "已取消",
}

_CLEANUP_MODE_LABELS = {
    "expired_contests": "过期比赛",
    "test_data": "测试数据",
}

_CLEANUP_TYPE_LABELS = {
    "competition": "比赛",
    "legacy_contest": "旧比赛",
    "collection": "征集",
    "training_session": "课程",
    "custom_reminder": "提醒",
    "question": "问题",
    "faq": "FAQ",
    "publication": "发布申请",
}

_PREVIEW_ITEM_LIMIT = 10


# ------------------------------------------------------------------ 小工具


def scope_for(group_id: str, *, private: bool = False) -> str:
    """确认令牌作用域：群聊按群、私聊按会话主体，二者互不通用。"""
    return _confirmation.scope_key(group_id, private=private)


def _show(value) -> str:
    """把字段值渲染成一行可读文本。"""
    if value is None:
        return "（空）"
    if isinstance(value, (list, tuple)):
        items = [str(item).strip() for item in value if str(item).strip()]
        return "、".join(items) if items else "（空）"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True) or "（空）"
    text = str(value).strip()
    return text or "（空）"


def _status_label(status: str) -> str:
    key = (status or "").strip()
    return _STATUS_LABELS.get(key, key or "未知")


def _field_diff_lines(fields: dict, current: dict) -> list[str]:
    """逐字段列出「现值 → 新值」，值未变的字段标注出来（仍然会被写入版本记录）。"""
    lines: list[str] = []
    for key, new_value in fields.items():
        label = _FIELD_LABELS.get(key, key)
        old_value = current.get(key) if isinstance(current, dict) else None
        if _show(old_value) == _show(new_value):
            lines.append(f"  · {label}：{_show(new_value)}（与现值相同）")
        else:
            lines.append(f"  · {label}：{_show(old_value)} → {_show(new_value)}")
    return lines


def _clip(text: str, limit: int = 80) -> str:
    flat = str(text or "").replace("\n", " ").strip()
    return flat[:limit] + ("…" if len(flat) > limit else "")


def _usage(text: str) -> tuple[str, None]:
    """参数不合法 / 目标不存在：只回文案，不签发令牌。"""
    return text, None


def _skipped_count(value) -> int:
    """后端返回的「跳过项」可能是计数、字典或明细列表，统一折成整数。"""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value
    if isinstance(value, dict):
        return sum(item for item in value.values() if isinstance(item, int))
    return len(value or ())


# ------------------------------------------------------------------ 各类预览


def _pending_apply_preview(*, args: str, sender: str, **_ignored) -> tuple[str, dict | None]:
    """来源变更批准：回显这条待审更新会覆盖哪些字段。"""
    from cdutetc import database as db
    from cdutetc import command_specs as _specs

    raw = (args or "").strip()
    if not raw.isdigit():
        return _usage(f"用法：{_specs.usage_of('来源变更批准')}，"
                      f"更新 id 来自 {_specs.usage_of('来源变更')}。")
    update_id = int(raw)
    item = next((row for row in db.list_pending_updates() if row.get("id") == update_id), None)
    if item is None:
        return _usage(f"没有待审的来源更新 #{update_id}，"
                      f"可先 {_specs.usage_of('来源变更')} 查看当前待审列表。")

    competition_id = item.get("competition_id") or 0
    competition = db.get_competition(competition_id) or {}
    fields = item.get("fields") or {}
    lines = [
        "【危险操作预览】来源变更批准",
        f"待审更新编号：#{update_id}",
        f"目标比赛：#{competition_id} "
        f"{_clip(competition.get('name') or item.get('name') or '（名称缺失）', 60)}"
        f"（当前状态：{_status_label(competition.get('status'))}）",
    ]
    if item.get("source_id"):
        lines.append(f"变更来源：来源 #{item.get('source_id')}")
    lines.append(f"变更说明：{_clip(item.get('change_note') or '（未填写）', 100)}")
    lines.append(f"提交人：{item.get('created_by') or '未知'}"
                 f"｜提交时间：{item.get('created_at') or '未知'}")
    if fields:
        lines.append(f"将覆盖以下 {len(fields)} 个字段：")
        lines.extend(_field_diff_lines(fields, competition))
    else:
        lines.append("该待审更新没有记录任何字段，批准后不会改动正式数据。")
    lines.append("影响：正式比赛数据被来源数据覆盖；已排期的提醒按新数据重新排期；"
                 "改动写入比赛版本历史可回溯。")
    lines.append(f"执行人：{sender}")
    return "\n".join(lines), {"update_id": update_id, "competition_id": competition_id}


def _group_remove_preview(*, args: str, sender: str, **_ignored) -> tuple[str, dict | None]:
    """删群：回显目标群、白名单来源与失去授权的后果。"""
    from cdutetc import config, database as db
    from cdutetc.handlers import admin_cmd as _admin_cmd

    try:
        gid, note = _admin_cmd._split_id_note(args)
    except ValueError as exc:
        return _usage(f"无法解析群号：{exc}")
    gid = (gid or "").strip()
    if not gid:
        return _usage("用法：/删群 <群号或群名>")
    if gid in config.ENV_ALLOWED_GROUPS:
        return _usage(f"群 {gid} 来自配置文件（ACM_ALLOWED_GROUPS），机器人不会移除它；"
                      "如需停用请改配置并重启。")
    record = next((row for row in db.list_runtime_groups()
                   if str(row.get("group_id")) == gid), None)
    if record is None:
        return _usage(f"群 {gid} 不在动态白名单中，无需移除。")
    lines = [
        "【危险操作预览】删群",
        f"目标群号：{gid}",
        f"白名单备注：{_clip(record.get('note') or '（无）', 60)}",
        f"加入人：{record.get('added_by') or '未知'}｜加入时间：{record.get('added_at') or '未知'}",
    ]
    if note:
        lines.append(f"本次命令备注：{_clip(note, 60)}")
    lines.append("影响：该群立即失去机器人全部功能（授权从动态白名单移除，群内命令一律拒绝）；"
                 "群内业务数据不会被删除，重新 /加群 可恢复。")
    lines.append(f"执行人：{sender}")
    return "\n".join(lines), {"group_id": gid}


def _cleanup_apply_preview(*, args: str, sender: str, group_id: str,
                           private: bool = False, **_ignored) -> tuple[str, dict | None]:
    """清理确认：回显预览码对应的清理计划（删什么、删多少、跳过多少）。"""
    from cdutetc import admin_session, config, group_cleanup, roles
    from cdutetc.utils import is_super_admin

    if private:
        if not is_super_admin(sender):
            return _usage("私聊清理仅对超级管理员开放，请在本群预览。")
        target = admin_session.get_active_group(sender)
        if not target:
            return _usage("请先 /选群 <序号|群名> 明确选择目标群，再执行清理命令。")
    else:
        target = group_id
    if target not in config.ALLOWED_GROUPS:
        return _usage("目标群未授权，清理命令未执行。")
    if roles.resolve_admin_scope(sender, target) is None:
        return _usage("清理预览仅对本群老师和超级管理员开放。")
    if not is_super_admin(sender):
        return _usage("清理写操作与规则管理仅对超级管理员开放；老师可用 /清理预览。")

    tokens = (args or "").split()
    if len(tokens) != 1:
        return _usage("用法：/清理确认 <预览确认码>。")
    token = tokens[0]
    # 预览码校验交给后端只读接口；后端未提供该接口时按「无法证明有效」处理，
    # 绝不因为拿不到明细就把未校验的令牌签出去。
    describe = getattr(group_cleanup, "describe_preview", None)
    plan = describe(target, token, operator=sender) if callable(describe) else None
    if plan is None:
        return _usage("预览码无效、已过期，或不属于当前操作者与群，请先 /清理预览 重新获取。")

    items = list(plan.get("items") or ())
    mode = plan.get("mode") or ""
    mode_label = _CLEANUP_MODE_LABELS.get(mode, mode or "未知模式")
    days = plan.get("days")
    if mode == "expired_contests" and days is not None:
        mode_label = f"{mode_label}（保留 {days} 天）"
    lines = [
        "【危险操作预览】清理确认",
        f"目标群：{target}",
        f"清理模式：{mode_label}",
        f"待清理 {len(items)} 项，计划内跳过 {_skipped_count(plan.get('skipped'))} 项。",
    ]
    for item in items[:_PREVIEW_ITEM_LIMIT]:
        label = _CLEANUP_TYPE_LABELS.get(item.get("type"), item.get("type"))
        lines.append(f"  · {label} #{item.get('id')}：{_clip(item.get('title'), 60)}")
    if len(items) > _PREVIEW_ITEM_LIMIT:
        lines.append(f"  · 另有 {len(items) - _PREVIEW_ITEM_LIMIT} 项未展开")
    lines.append("影响：比赛在本群归档（可用 /恢复比赛 找回），其余记录删除且不可恢复；"
                 "相关待发提醒被取消；执行前自动备份数据库。")
    expires_in = plan.get("expires_in")
    if expires_in is not None:
        lines.append(f"预览码剩余有效期约 {expires_in} 秒，执行人：{sender}")
    else:
        lines.append(f"执行人：{sender}")
    return "\n".join(lines), {"group_id": target, "cleanup_token": token}


def _generic_preview(*, command: str, args: str, sender: str, **_ignored
                     ) -> tuple[str, dict | None]:
    """未单独登记的破坏性命令：给出通用影响说明。"""
    lines = [
        f"【危险操作预览】{command}",
        f"即将执行：/{command} {(args or '').strip()}".rstrip(),
        "影响：该命令会修改或删除业务数据，执行后无法通过命令撤销。",
        f"执行人：{sender}",
    ]
    return "\n".join(lines), {"command": command}


_BUILDERS = {
    KIND_PENDING_APPLY: _pending_apply_preview,
    KIND_GROUP_REMOVE: _group_remove_preview,
    KIND_CLEANUP_APPLY: _cleanup_apply_preview,
}


# ------------------------------------------------------------------ 对外入口


def needs_confirm(spec) -> bool:
    """该注册表条目是否需要先走二次确认。"""
    from cdutetc import command_specs as _specs

    if spec is None or spec.name == CONFIRM_COMMAND:
        return False
    if spec.name in COMMAND_KINDS:
        return True
    return spec.risk_level == _specs.RISK_DESTRUCTIVE


def start(*, command: str, args: str, sender: str, scope: str,
          group_id: str = "", private: bool = False) -> str:
    """登记一次待确认的危险操作，返回回显给用户的预览文本。

    参数非法或目标不存在时只返回说明文案，不签发令牌。
    """
    kind = COMMAND_KINDS.get(command, KIND_DESTRUCTIVE)
    builder = _BUILDERS.get(kind, _generic_preview)
    preview, payload = builder(args=args, sender=sender, group_id=group_id,
                               private=private, command=command)
    if payload is None:
        return preview
    action = _confirmation.register(
        kind=kind, scope=scope, sender=sender, command=command, args=args,
        preview=preview, payload=payload, risk="critical",
    )
    return _confirmation.render(action)


def _publish_preview(*, approve: bool, pid: int, sender: str, note: str = "") -> tuple[str, dict | None]:
    from cdutetc import database as db

    pending = db.get_pending_publication(pid)
    if pending is None:
        return _usage(f"没有找到待确认的发布申请 #{pid}，可先 /发布待批 查看列表。")
    if (pending.get("status") or "").strip() != "pending":
        return _usage(f"发布申请 #{pid} 当前状态为 {pending.get('status') or '未知'}，"
                      "已处理过，不能重复审批。")

    decision = "同意" if approve else "拒绝"
    lines = [
        f"【危险操作预览】发布审批：{decision}",
        f"申请编号：#{pid}",
        f"比赛名称：{_clip(pending.get('name') or '（名称缺失）', 60)}",
        f"届次：{_show(pending.get('edition'))}｜官方时间：{_show(pending.get('official_time'))}",
        f"提交群：{pending.get('group_id') or '未知'}",
        f"提交人：{pending.get('submitted_by') or '未知'}"
        f"｜提交时间：{pending.get('submitted_at') or '未知'}",
    ]
    try:
        extra = json.loads(pending.get("fields_json") or "{}")
    except (TypeError, ValueError):
        extra = {}
    if isinstance(extra, dict):
        for key, value in extra.items():
            if key in {"name", "edition", "official_time"}:
                continue
            label = _FIELD_LABELS.get(key, key)
            lines.append(f"  · {label}：{_show(value)}")
    if pending.get("source_url"):
        lines.append(f"来源链接：{_clip(pending.get('source_url'), 100)}")
    if pending.get("duplicate_id"):
        lines.append(f"疑似重复：#{pending.get('duplicate_id')} "
                     f"{_clip(pending.get('duplicate_note') or '', 60)}")
    if approve:
        lines.append("影响：该比赛正式入库（状态 confirmed），对可见群开放报名与提醒排期。")
    else:
        lines.append("影响：申请标记为已拒绝、不进入比赛库；提交群会收到拒绝通知"
                     + (f"，原因：{_clip(note, 60)}" if note else "。"))
    lines.append(f"执行人：{sender}")
    return "\n".join(lines), {"pid": pid, "approve": approve, "note": note}


def start_publish(*, approve: bool, pid: int, sender: str, note: str = "") -> str:
    """发布审批的确认入口：先回显申请内容，确认后才入库/驳回。"""
    scope = scope_for(sender, private=True)
    preview, payload = _publish_preview(approve=approve, pid=pid, sender=sender, note=note)
    if payload is None:
        return preview
    kind = KIND_PUBLISH_APPROVE if approve else KIND_PUBLISH_REJECT
    command = "发布审批同意" if approve else "发布审批拒绝"
    action = _confirmation.register(
        kind=kind, scope=scope, sender=sender, command=command,
        args=f"{pid} {note}".strip(), preview=preview, payload=payload, risk="critical",
    )
    return _confirmation.render(action)


def pending_publish_ids() -> list[int]:
    """当前待超管确认的发布申请编号（发布审批提示用）。"""
    from cdutetc import database as db

    return [int(row.get("id") or 0) for row in db.list_pending_publications()]

"""COMMAND_SPECS 单一数据源：一致性、别名路由、帮助派生与旧名检索。

这些用例锁定第 2 轮命令体系重构的验收口径：
- 主表内部自洽（主名唯一、别名不冲突、permission/risk_level 合规）；
- 别名与主名走同一条路由（路由层只认注册表，不再有第二份 handlers 字典）；
- /帮助 全部由注册表派生，旧名不进主列表但可作为检索入口。
"""

import asyncio
import re

import pytest

from cdutetc import command_specs as specs
from cdutetc import commands, config


@pytest.fixture
def admin_env(monkeypatch):
    """模拟真实身份表：teacher 为全局老师，admin 为超管。"""
    monkeypatch.setattr(config, "TEACHER_WHITELIST", {"teacher"})
    monkeypatch.setattr(config, "SUPER_ADMIN", {"admin"})
    return config

# 命名整改对照：(旧名, 新主名)。旧名一律保留为别名。
RENAMES = (
    ("通知列表", "近期安排"),
    ("通知", "近期安排"),
    ("比赛状态", "推送诊断"),
    ("群状态", "推送诊断"),
    ("提醒状态", "提醒排期"),
    ("群提醒", "提醒排期"),
    ("待审列表", "来源变更"),
    ("待审批准", "来源变更批准"),
    ("待审拒绝", "来源变更拒绝"),
    ("待确认列表", "发布待批"),
    ("待确认", "发布待批"),
)


def test_consistency_errors_is_empty():
    """注册表自检必须零错误，否则说明主表本身写坏了。"""
    assert specs.consistency_errors() == []


def test_main_names_unique_and_aliases_never_shadow_main_names():
    names = [spec.name for spec in specs.COMMAND_SPECS]
    assert len(names) == len(set(names)), "主名必须唯一"

    aliases = []
    for spec in specs.COMMAND_SPECS:
        aliases.extend(spec.aliases)
    assert len(aliases) == len(set(aliases)), "别名不得被两条命令重复占用"
    assert not set(aliases) & set(names), "别名不得与任何主名重合"


def test_every_spec_declares_valid_permission_risk_and_help_metadata():
    for spec in specs.COMMAND_SPECS:
        assert spec.permission in specs.PERMISSIONS, spec.name
        assert spec.risk_level in specs.RISK_LEVELS, spec.name
        assert spec.dispatch in specs.DISPATCHES, spec.name
        assert spec.usage.startswith("/"), spec.name
        assert spec.summary, spec.name
        if spec.show_in_help:
            assert spec.category in specs.CATEGORIES, spec.name
        # 不接入危险操作确认流程时，所有登记项都必须声明可执行的权限模型
        assert spec.permission in specs.PERMISSIONS

    # 破坏性操作只允许出现在超管命令上
    for spec in specs.COMMAND_SPECS:
        if spec.risk_level == specs.RISK_DESTRUCTIVE:
            assert spec.permission == specs.PERM_SUPER, spec.name


DESTRUCTIVE_COMMANDS = ("来源变更批准", "删群", "清理确认")


def test_destructive_commands_are_declared_destructive():
    """破坏性命令必须显式标 destructive，否则路由层不会给它们加二次确认。"""
    for name in DESTRUCTIVE_COMMANDS:
        assert specs.BY_NAME[name].risk_level == specs.RISK_DESTRUCTIVE, name


def test_confirmation_flow_is_wired_into_router_and_specs():
    """危险操作确认已接入：注册表声明接入方式，路由层负责拦截与重放。"""
    from cdutetc import command_confirmation, confirmation_flow

    assert isinstance(command_confirmation, object)
    assert set(DESTRUCTIVE_COMMANDS) <= set(confirmation_flow.COMMAND_KINDS)
    for spec in specs.COMMAND_SPECS:
        if spec.risk_level == specs.RISK_DESTRUCTIVE or spec.name in confirmation_flow.COMMAND_KINDS:
            assert confirmation_flow.needs_confirm(spec) is True, spec.name
    assert confirmation_flow.needs_confirm(specs.BY_NAME["帮助"]) is False

    router = open(commands.__file__, encoding="utf-8").read()
    assert "_confirm_flow.needs_confirm" in router
    assert "_resolve_confirm" in router
    assert confirmation_flow.CONFIRM_COMMAND in router


def test_confirm_entry_is_hidden_but_routable():
    """`/确认` 是内部确认入口：必须可路由，但不进帮助主列表。"""
    from cdutetc import confirmation_flow

    spec = specs.BY_NAME[confirmation_flow.CONFIRM_COMMAND]
    assert spec.show_in_help is False
    assert specs.canonical("确认") == confirmation_flow.CONFIRM_COMMAND


def test_draft_commands_are_registered_and_help_visible():
    """公开赛程抓取落 draft 后的转正入口：列表只读、转正写操作，均仅超管。"""
    listing = specs.BY_NAME["草稿比赛"]
    approve = specs.BY_NAME["草稿转正"]
    assert (listing.permission, listing.risk_level) == (specs.PERM_SUPER, specs.RISK_READ)
    assert (approve.permission, approve.risk_level) == (specs.PERM_SUPER, specs.RISK_WRITE)
    assert listing.handler == "contest_cmd:cmd_draft_list"
    assert approve.handler == "contest_cmd:cmd_draft_confirm"
    assert listing.show_in_help and approve.show_in_help
    assert listing.category == approve.category == "比赛"
    for legacy, main in (("草稿列表", "草稿比赛"), ("草稿批准", "草稿转正"),
                         ("转正草稿", "草稿转正")):
        assert legacy in specs.BY_NAME[main].aliases
        assert specs.canonical(legacy) == main


def test_dangerous_command_preview_then_confirm_executes(monkeypatch):
    """危险命令先回显操作信息并签发令牌，`/确认` 之后才真正执行。"""
    from cdutetc import command_confirmation

    from cdutetc import database

    command_confirmation.reset()
    calls = []
    # /删群 的预览要求目标群在动态白名单里，这里造一条白名单记录
    monkeypatch.setattr(database, "list_runtime_groups", lambda: [
        {"group_id": "123", "note": "测试群", "added_by": "admin", "added_at": "2026-12-01"}])

    def fake_build_handler(spec, **kwargs):
        return lambda gid, uid, value: calls.append(spec.name) or []

    monkeypatch.setattr(specs, "authorize", lambda *a, **k: None)
    monkeypatch.setattr(commands, "_build_handler", fake_build_handler)

    first = asyncio.run(commands.handle_command("/删群 123", "g1", "u1"))
    text = "\n".join(item.get("text", "") for item in first)
    assert "【危险操作预览】" in text
    assert "确认执行：/确认 " in text
    assert calls == [], "确认前不得执行任何业务动作"

    token = re.search(r"确认执行：/确认 ([0-9A-F]+)", text).group(1)
    asyncio.run(commands.handle_command(f"/确认 {token}", "g1", "u1"))
    assert calls == ["删群"], "确认后必须原样重放被拦下的命令"

    # 令牌一次性：同一令牌不能再次执行
    again = asyncio.run(commands.handle_command(f"/确认 {token}", "g1", "u1"))
    again_text = "\n".join(item.get("text", "") for item in again)
    assert "确认令牌" in again_text
    assert calls == ["删群"]


def test_confirm_token_cannot_be_used_by_another_sender(monkeypatch):
    """令牌绑定发送者：换个人拿同一个令牌必须被拒。"""
    from cdutetc import command_confirmation

    from cdutetc import database

    command_confirmation.reset()
    monkeypatch.setattr(database, "list_runtime_groups", lambda: [
        {"group_id": "123", "note": "测试群", "added_by": "admin", "added_at": "2026-12-01"}])
    monkeypatch.setattr(specs, "authorize", lambda *a, **k: None)
    monkeypatch.setattr(commands, "_build_handler",
                        lambda spec, **k: (lambda gid, uid, value: []))

    first = asyncio.run(commands.handle_command("/删群 123", "g1", "u1"))
    text = "\n".join(item.get("text", "") for item in first)
    token = re.search(r"确认执行：/确认 ([0-9A-F]+)", text).group(1)

    stolen = asyncio.run(commands.handle_command(f"/确认 {token}", "g1", "u2"))
    stolen_text = "\n".join(item.get("text", "") for item in stolen)
    assert "不是发给你的" in stolen_text


@pytest.mark.parametrize("old_name,main_name", RENAMES)
def test_old_name_is_alias_of_new_main_name(old_name, main_name):
    assert specs.canonical(old_name) == main_name
    assert specs.canonical(main_name) == main_name
    assert old_name in specs.BY_NAME[main_name].aliases


def test_unchanged_main_names_stay_untouched():
    for name in ("群配置", "帮助"):
        assert specs.BY_NAME[name].name == name
        assert specs.canonical(name) == name


@pytest.mark.parametrize("command", [old for old, _ in RENAMES] +
                         [main for _, main in RENAMES])
def test_alias_and_main_name_route_to_the_same_spec(monkeypatch, command):
    """路由层只看注册表：别名与主名必须落到同一个 spec，不允许各走一套分支。"""
    captured = {}

    def fake_authorize(spec, *args, **kwargs):
        captured["spec"] = spec
        return None  # 与真实 authorize 一致：None 表示放行

    def fake_build_handler(spec, **kwargs):
        captured["handler_spec"] = spec
        return lambda uid, group_id, args, **kw: [{"group_id": group_id, "text": "ok"}]

    monkeypatch.setattr(specs, "authorize", fake_authorize)
    monkeypatch.setattr(commands, "_build_handler", fake_build_handler)
    # 本用例只关心「别名和主名落到同一个 spec」；破坏性命令的确认闸门由别的用例覆盖
    monkeypatch.setattr(commands._confirm_flow, "needs_confirm", lambda spec: False)

    import asyncio

    asyncio.run(commands.handle_command(f"/{command}", "g1", "u1"))
    expected = specs.canonical(command)
    assert captured["spec"].name == expected
    assert captured["handler_spec"].name == expected


def test_help_lists_main_names_only(admin_env):
    text = commands.build_help("admin", "全部")
    # 只取每行行首的斜杠命令，避免 /通知 命中 /通知测试 这类子串误判
    heads = set(re.findall(r"(?m)^(/[^\s｜（(：:]+)", text))
    for _, main_name in RENAMES:
        if specs.BY_NAME[main_name].show_in_help:
            assert f"/{main_name}" in heads
    for old_name, _ in RENAMES:
        assert f"/{old_name}" not in heads


def test_help_detail_lookup_accepts_old_alias(admin_env):
    """旧名不进主列表，但 /帮助 <旧名> 必须仍能查到主名用法。"""
    text = commands.build_help("admin", "通知列表")
    assert "/近期安排" in text
    assert "用法" in text or "→" in text


@pytest.mark.parametrize("old_name,main_name", RENAMES)
def test_help_detail_of_alias_matches_main_name_detail(admin_env, old_name, main_name):
    assert commands.build_help("admin", old_name) == commands.build_help("admin", main_name)


def test_help_category_index_is_derived_and_covers_all_topics():
    member_help = commands.build_help("student")
    assert len(member_help.splitlines()) <= 9 and len(member_help) <= 300
    for topic in specs.TOPICS:
        assert specs.topic_categories(topic) is not None
    # 主题别名与主主题等价
    for alias, topic in specs.TOPIC_ALIASES.items():
        assert specs.topic_categories(alias) == specs.topic_categories(topic)


def test_help_contrast_line_distinguishes_source_change_and_publish_pending(admin_env):
    """易混淆两条线必须并排说明：来源变更=审改动，发布待批=审新增。"""
    text = commands.build_help("admin", "全部")
    assert "/来源变更" in text and "/发布待批" in text
    assert any(line in text for line in specs.CONTRAST_LINES)


def test_help_categories_only_show_commands_within_identity_level(admin_env):
    super_text = commands.build_help("admin", "清理")
    member_text = commands.build_help("student", "清理")
    assert "/清理预览" in super_text
    assert "/清理预览" not in member_text


def test_piggyback_and_status_sets_cover_renamed_commands():
    for name in ("近期安排", "推送诊断", "提醒排期", "帮助"):
        assert name in specs.PIGGYBACK_NAMES
    for legacy in ("通知列表", "比赛状态", "群状态", "提醒状态"):
        assert legacy in specs.PIGGYBACK_NAMES
    assert "推送诊断" in specs.STATUS_NAMES
    # 旧名仍由 _shared 的兼容集合兜住，避免搭车/状态判断漏走别名
    from cdutetc.handlers import _shared
    assert {"推送诊断", "比赛状态", "群状态"} <= set(_shared._STATUS_COMMANDS)


# ---------------------------------------------------------------- 用法错误提示

LEGACY_NAMES = tuple(old for old, _ in RENAMES)


def test_usage_hint_resolves_alias_to_main_name():
    assert specs.usage_error("通知列表") == "用法：/近期安排"
    assert specs.usage_error("待审批准") == "用法：/来源变更批准 <更新id>"
    assert specs.usage_error("待确认") == "用法：/发布待批"
    assert specs.usage_error("提醒排期", "补充说明") == "用法：/提醒排期 [页码]\n补充说明"


def test_no_spec_usage_text_still_mentions_legacy_names():
    """改名后用法提示不得残留旧命令名，否则用户会照着敲已降级的名字。"""
    for spec in specs.COMMAND_SPECS:
        usages = [spec.usage] + [line for line, _ in spec.alt_usages]
        for text in usages:
            head = text.split()[0].lstrip("/")
            for legacy in LEGACY_NAMES:
                assert legacy != head, f"{spec.name} 的用法仍在用旧名 {legacy}"


def test_runtime_usage_error_uses_new_main_name(monkeypatch):
    """/推送诊断 参数写错时提示的必须是新主名，不是 /比赛状态。"""
    from cdutetc.handlers import contest_cmd

    monkeypatch.setattr(contest_cmd._admin_cmd, "admin_scope", lambda *a, **k: True)
    replies = contest_cmd.cmd_contest_status("g1", "teacher", "乱写")
    text = "\n".join(item.get("text", "") for item in replies)
    assert "/推送诊断" in text
    assert "/比赛状态" not in text

"""命令注册表（单一数据源）：路由、权限、用法提示、帮助全部从这里派生。

设计约束：
- 每条命令在主表 `COMMAND_SPECS` 中只登记一次；旧命令名一律进 `aliases`，
  由 `canonical()` 归一到主名，保证旧使用习惯不被破坏。
- 本模块**不 import handlers / commands**（会形成循环依赖），handler 只以
  `"模块短名:函数名"` 的定位串登记，由 `cdutetc.commands` 解析成可调用对象。
- 权限只声明四档：all / group_admin_scope / global_teacher / super_admin，
  与 `roles.resolve_admin_scope`、`utils.can_manage_group`、`utils.is_super_admin`
  三层语义一一对应。
- 危险操作确认流程已接入：`risk_level == RISK_DESTRUCTIVE` 的命令（以及
  `confirmation_flow.COMMAND_KINDS` 显式登记的命令）由 `cdutetc.commands`
  在调用 handler 之前先交给 `cdutetc.confirmation_flow` 生成操作预览并签发
  一次性令牌，用户回 `/确认 <令牌>` 后才真正执行。`authorize()` 仍只负责
  身份权限判定，二次确认由路由层编排，避免注册表反向依赖 handlers。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# --------------------------------------------------------------- 枚举与文案

PERM_ALL = "all"
PERM_GROUP_ADMIN = "group_admin_scope"
PERM_GLOBAL_TEACHER = "global_teacher"
PERM_SUPER = "super_admin"
PERMISSIONS = (PERM_ALL, PERM_GROUP_ADMIN, PERM_GLOBAL_TEACHER, PERM_SUPER)

PERMISSION_LABELS = {
    PERM_ALL: "所有人",
    PERM_GROUP_ADMIN: "本群老师/超管",
    PERM_GLOBAL_TEACHER: "老师/超管",
    PERM_SUPER: "仅超管",
}

# 帮助身份等级：与 handlers/_shared 的 _HELP_LEVEL_* 一致（1=成员 2=老师 3=超管）
LEVEL_MEMBER, LEVEL_TEACHER, LEVEL_SUPER = 1, 2, 3
LEVEL_BY_PERMISSION = {
    PERM_ALL: LEVEL_MEMBER,
    PERM_GROUP_ADMIN: LEVEL_TEACHER,
    PERM_GLOBAL_TEACHER: LEVEL_TEACHER,
    PERM_SUPER: LEVEL_SUPER,
}

RISK_READ = "read"
RISK_WRITE = "write"
RISK_DESTRUCTIVE = "destructive"
RISK_LEVELS = (RISK_READ, RISK_WRITE, RISK_DESTRUCTIVE)
RISK_LABELS = {RISK_READ: "只读", RISK_WRITE: "写入", RISK_DESTRUCTIVE: "破坏性"}

SCOPE_DENIED_GROUP = "⚠️ 该命令仅限本群老师或超级管理员执行"
SCOPE_DENIED_PRIVATE = "⛔ 私聊管理仅对超级管理员开放，请在已授权群内使用命令"

# 派发方式：command=业务 handler；group_admin=group_admin.handle_command；
# cleanup=cleanup_cmd.handle_cleanup_command；session=私聊会话指令；external=不进路由层
DISPATCH_COMMAND = "command"
DISPATCH_GROUP_ADMIN = "group_admin"
DISPATCH_CLEANUP = "cleanup"
DISPATCH_SESSION = "session"
DISPATCH_EXTERNAL = "external"
DISPATCHES = (DISPATCH_COMMAND, DISPATCH_GROUP_ADMIN, DISPATCH_CLEANUP,
              DISPATCH_SESSION, DISPATCH_EXTERNAL)


@dataclass(frozen=True)
class CommandSpec:
    """一条命令的完整登记信息。"""

    name: str
    category: str
    permission: str
    risk_level: str
    usage: str
    summary: str
    handler: str = ""
    aliases: tuple[str, ...] = ()
    dispatch: str = DISPATCH_COMMAND
    alt_usages: tuple[tuple[str, str], ...] = ()
    examples: tuple[str, ...] = ()
    wants_private: bool = False
    wants_client: bool = False
    workspace: bool = False
    enforce: bool = True
    private_only: bool = False
    show_in_help: bool = True
    deny_group: str = ""
    deny_private: str = ""

    @property
    def level(self) -> int:
        return LEVEL_BY_PERMISSION[self.permission]

    @property
    def wire_name(self) -> str:
        """派发给 group_admin / cleanup 时使用的原始命令名。"""
        return self.name


# --------------------------------------------------------------- 帮助分类

CATEGORIES = (
    "比赛",
    "学校安排",
    "课程与训练",
    "征集登记",
    "提问",
    "常见问题",
    "群开关",
    "本群清理",
    "提醒与来源",
    "私聊会话（超管）",
    "身份信息",
    "比赛修正（超管）",
    "群与老师管理（超管）",
)

# 分类里的非命令行（@机器人 自然语言入口等），格式 (所需身份, 展示文本, 说明)
EXTRA_ROWS: dict[str, tuple[tuple[int, str, str], ...]] = {
    "比赛": ((LEVEL_TEACHER, "@机器人 发布 名称和时间", "也可以直接发布官网链接"),),
    "提问": ((LEVEL_MEMBER, "@机器人 提问", "直接问，机器人会尽力回答"),),
    "常见问题": ((LEVEL_MEMBER, "@机器人 <问题>", "命中已有 FAQ 直接答，答不了自动记成未答问题"),),
}


# --------------------------------------------------------------- 主表

COMMAND_SPECS: tuple[CommandSpec, ...] = (
    # ------------------------------------------------------------- 比赛
    CommandSpec(
        name="发布待批", category="比赛",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/发布待批", summary="查看老师提交、等待超管确认的发布申请（老师看自己，超管看全部）",
        aliases=("待确认列表", "待确认"),
        handler="contest_cmd:cmd_pub_pending_list",
        deny_group="仅老师/超管可查看待确认申请",
        deny_private="仅老师/超管可查看待确认申请",
    ),
    CommandSpec(
        name="来源变更", category="比赛",
        permission=PERM_SUPER, risk_level=RISK_READ,
        usage="/来源变更", summary="查看外部来源抓取发现已确认比赛内容变化后的待审改动",
        aliases=("待审列表",),
        handler="contest_cmd:cmd_pending_list",
        deny_group="仅超管可查看来源待审更新", deny_private="仅超管可查看来源待审更新",
    ),
    CommandSpec(
        name="来源变更批准", category="比赛",
        permission=PERM_SUPER, risk_level=RISK_DESTRUCTIVE,
        usage="/来源变更批准 <更新id>",
        summary="采纳来源更新，写回正式比赛数据（执行前先返回改动预览，需 /确认 令牌）",
        aliases=("待审批准",),
        handler="contest_cmd:cmd_pending_apply",
        deny_group="仅超管可批准来源待审更新", deny_private="仅超管可批准来源待审更新",
    ),
    CommandSpec(
        name="来源变更拒绝", category="比赛",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/来源变更拒绝 <更新id> [原因]", summary="忽略来源更新，正式数据不动",
        aliases=("待审拒绝",),
        handler="contest_cmd:cmd_pending_reject",
        deny_group="仅超管可拒绝来源待审更新", deny_private="仅超管可拒绝来源待审更新",
    ),
    CommandSpec(
        name="草稿比赛", category="比赛",
        permission=PERM_SUPER, risk_level=RISK_READ,
        usage="/草稿比赛", summary="查看自动抓取后停在草稿状态、尚未转正的公开赛程比赛",
        aliases=("草稿列表",),
        handler="contest_cmd:cmd_draft_list",
        deny_group="仅超管可查看草稿比赛", deny_private="仅超管可查看草稿比赛",
    ),
    CommandSpec(
        name="草稿转正", category="比赛",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/草稿转正 <比赛编号> [备注]",
        summary="把抓取到的草稿比赛转为正式确认状态，转入公开赛程与提醒排期",
        aliases=("草稿批准", "转正草稿"),
        handler="contest_cmd:cmd_draft_confirm",
        deny_group="仅超管可转正草稿比赛", deny_private="仅超管可转正草稿比赛",
    ),
    CommandSpec(
        name="认领此群", category="比赛",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/认领此群 <QQ群号> <群备注名>", summary="在群里把本群与真实群号对上号",
        handler="contest_cmd:cmd_claim_group",
        deny_group="仅超管可认领本群", deny_private="仅超管可认领本群",
    ),
    # --------------------------------------------------------- 学校安排
    CommandSpec(
        name="校安排", category="学校安排",
        permission=PERM_ALL, risk_level=RISK_READ,
        usage="/校安排", summary="查看学校统一安排",
        handler="training_cmd:cmd_org_events",
    ),
    CommandSpec(
        name="近期安排", category="学校安排",
        permission=PERM_ALL, risk_level=RISK_READ,
        usage="/近期安排", summary="汇总本群近期的比赛、学校安排、课程和报名中的征集",
        aliases=("通知列表", "通知"),
        handler="contest_cmd:cmd_notice_list",
    ),
    # ------------------------------------------------------- 课程与训练
    CommandSpec(
        name="课程列表", category="课程与训练",
        permission=PERM_ALL, risk_level=RISK_READ,
        usage="/课程列表", summary="查看本群课程安排（带序号，可直接用于 /课程修改）",
        handler="training_cmd:cmd_training_list",
    ),
    CommandSpec(
        name="课程添加", category="课程与训练",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/课程添加 <标题> [星期几] [开始-结束] [地点]", summary="添加课程",
        alt_usages=(("/课程添加 <标题> 时间=周四 19点半-21点 地点=... 电脑=需要",
                     "添加课程（命名参数写法）"),),
        examples=("例：/课程添加 算法训练 周三 19:00-21:00 机房",),
        handler="training_cmd:cmd_training_add",
        deny_group="仅本群老师/超管可添加课程", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="课程取消", category="课程与训练",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/课程取消 <id>", summary="取消课程",
        handler="training_cmd:cmd_training_cancel",
        deny_group="仅本群老师/超管可取消课程", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="课程修改", category="课程与训练",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/课程修改 <序号或课程名> [时间=...] [内容=...] [地点=...]",
        summary="修改课程（序号取自 /课程列表）",
        handler="training_cmd:cmd_training_modify",
        deny_group="仅本群老师/超管可修改课程", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    # --------------------------------------------------------- 征集登记
    CommandSpec(
        name="报名", category="征集登记",
        permission=PERM_ALL, risk_level=RISK_WRITE,
        usage="/报名 <征集id> [字段=值 ...]", summary="报名或更新我的登记",
        alt_usages=(("/报名 取消 <征集id>", "取消我的报名"),),
        examples=("例：/报名 3；编号看老师发出的征集通知，需要资料时再追加 姓名=张三。",),
        handler="collection_cmd:cmd_collection_register",
    ),
    CommandSpec(
        name="征集汇总", category="征集登记",
        permission=PERM_ALL, risk_level=RISK_READ,
        usage="/征集汇总 <征集id>", summary="查看报名人数和剩余名额",
        handler="collection_cmd:cmd_collection_summary",
    ),
    CommandSpec(
        name="征集", category="征集登记",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/征集 <标题> [截止时间] [名额] [字段1,字段2]", summary="发起征集",
        examples=("发起报名例：/征集 周末训练",),
        handler="collection_cmd:cmd_collection_create",
        deny_group="仅本群老师/超管可发起征集", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="征集关闭", category="征集登记",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/征集关闭 <征集id>", summary="停止报名",
        handler="collection_cmd:cmd_collection_close",
        deny_group="仅本群老师/超管可关闭征集", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    # ------------------------------------------------------------- 提问
    CommandSpec(
        name="提问", category="提问",
        permission=PERM_ALL, risk_level=RISK_WRITE,
        usage="/提问 <问题>", summary="记下问题，等老师回复",
        handler="faq_cmd:cmd_ask",
    ),
    CommandSpec(
        name="问题列表", category="提问",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/问题列表", summary="查看待回答的问题",
        handler="faq_cmd:cmd_question_list",
        deny_group="仅老师/超管可查看未答问题", deny_private="仅老师/超管可查看未答问题",
    ),
    CommandSpec(
        name="回答", category="提问",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_WRITE,
        usage="/回答 <编号> = <答案>", summary="回答指定编号的问题",
        handler="faq_cmd:cmd_answer_question",
        deny_group="仅老师/超管可回答问题", deny_private="仅老师/超管可回答问题",
    ),
    # --------------------------------------------------------- 常见问题
    CommandSpec(
        name="FAQ列表", category="常见问题",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/FAQ列表 [关键词]", summary="查看本群常见问题",
        handler="faq_cmd:cmd_faq_list",
        deny_group="仅本群老师/超管可查看 FAQ 列表", deny_private="仅本群老师/超管可查看 FAQ 列表",
    ),
    CommandSpec(
        name="FAQ添加", category="常见问题",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_WRITE,
        usage="/FAQ添加 <问题> = <答案>", summary="添加一条常见问题",
        examples=("维护例：/FAQ添加 校赛在哪报名 = 在教务系统报名",),
        handler="faq_cmd:cmd_faq_add",
        deny_group="仅本群老师/超管可添加 FAQ", deny_private="仅本群老师/超管可添加 FAQ",
    ),
    CommandSpec(
        name="FAQ删除", category="常见问题",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_WRITE,
        usage="/FAQ删除 <id>", summary="删除一条常见问题",
        handler="faq_cmd:cmd_faq_delete",
        deny_group="仅本群老师/超管可删除 FAQ", deny_private="仅本群老师/超管可删除 FAQ",
    ),
    CommandSpec(
        name="FAQ待确认", category="常见问题",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/FAQ待确认", summary="查看老师发队规后自动提炼的问答草稿",
        handler="faq_cmd:cmd_faq_pending_list",
        deny_group="仅老师/超管可查看待确认问答", deny_private="仅老师/超管可查看待确认问答",
    ),
    CommandSpec(
        name="FAQ确认", category="常见问题",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_WRITE,
        usage="/FAQ确认 <id|全部>", summary="确认草稿生效，之后同类提问直接回答",
        handler="faq_cmd:cmd_faq_confirm",
        deny_group="仅老师/超管可确认问答草稿", deny_private="仅老师/超管可确认问答草稿",
    ),
    CommandSpec(
        name="FAQ驳回", category="常见问题",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_WRITE,
        usage="/FAQ驳回 <id|全部>", summary="丢弃草稿，不再参与回答",
        handler="faq_cmd:cmd_faq_reject",
        deny_group="仅老师/超管可驳回问答草稿", deny_private="仅老师/超管可驳回问答草稿",
    ),
    # ----------------------------------------------------------- 群开关
    CommandSpec(
        name="群开关", category="群开关",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/群开关", summary="查看本群问答/比赛提醒/课程提醒/晨报开关状态",
        alt_usages=(("/群开关 <名称> 开启|关闭", "调整本群单项主动能力，例如 /群开关 课程提醒 关闭"),),
        workspace=True,
        handler="admin_cmd:cmd_group_switch",
        deny_group="⚠️ 群开关仅限本群老师或超级管理员调整。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    # --------------------------------------------------------- 本群清理
    CommandSpec(
        name="清理预览", category="本群清理",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_READ,
        usage="/清理预览 过期比赛 [30天]", summary="预览本群已过期比赛归档，不影响其他群",
        alt_usages=(("/清理预览 测试数据", "预览本群明确标记的测试数据"),),
        dispatch=DISPATCH_CLEANUP, enforce=False,
        handler="cleanup_cmd:handle_cleanup_command",
    ),
    CommandSpec(
        name="清理确认", category="本群清理",
        permission=PERM_SUPER, risk_level=RISK_DESTRUCTIVE,
        usage="/清理确认 <确认码>", summary="执行本次预览；私聊必须先 /选群",
        dispatch=DISPATCH_CLEANUP, enforce=False,
        handler="cleanup_cmd:handle_cleanup_command",
    ),
    CommandSpec(
        name="标记测试", category="本群清理",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/标记测试 <类型> <编号>", summary="标记本群测试记录，例如 /标记测试 比赛 12",
        dispatch=DISPATCH_CLEANUP, enforce=False,
        handler="cleanup_cmd:handle_cleanup_command",
    ),
    CommandSpec(
        name="取消测试标记", category="本群清理",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/取消测试标记 <类型> <编号>", summary="移除测试标记",
        dispatch=DISPATCH_CLEANUP, enforce=False,
        handler="cleanup_cmd:handle_cleanup_command",
    ),
    CommandSpec(
        name="恢复比赛", category="本群清理",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/恢复比赛 <编号>", summary="恢复本群已归档比赛",
        dispatch=DISPATCH_CLEANUP, enforce=False,
        handler="cleanup_cmd:handle_cleanup_command",
    ),
    CommandSpec(
        name="清理规则", category="本群清理",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/清理规则 [过期比赛|测试数据 <天数> 开启|关闭]", summary="查看或设置本群每日静默清理规则",
        dispatch=DISPATCH_CLEANUP, enforce=False,
        handler="cleanup_cmd:handle_cleanup_command",
    ),
    # ------------------------------------------------------ 提醒与来源
    CommandSpec(
        name="提醒列表", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_READ,
        usage="/提醒列表 [天数]", summary="统一查看未来提醒（[比赛]/[课程]/[自定义]）与投递状态",
        handler="training_cmd:cmd_reminder_list",
        deny_group="⚠️ 提醒中心仅限本群老师或超级管理员使用。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="提醒添加", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/提醒添加 <时间> <内容>", summary="添加自定义提醒，时间支持 2026-11-20 18:00 或 每周四 19:00",
        handler="training_cmd:cmd_reminder_add",
        deny_group="⚠️ 提醒中心仅限本群老师或超级管理员使用。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="提醒修改", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/提醒修改 <序号> <新时间或新内容>", summary="修改自定义提醒，序号取自 /提醒列表",
        handler="training_cmd:cmd_reminder_modify",
        deny_group="⚠️ 提醒中心仅限本群老师或超级管理员使用。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="提醒删除", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/提醒删除 <序号>", summary="删除自定义提醒，序号取自 /提醒列表",
        handler="training_cmd:cmd_reminder_delete",
        deny_group="⚠️ 提醒中心仅限本群老师或超级管理员使用。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="提醒排期", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_READ,
        usage="/提醒排期 [页码]", summary="查看本群未来 7 天排了哪些提醒、各是什么投递状态",
        aliases=("提醒状态", "群提醒"),
        dispatch=DISPATCH_GROUP_ADMIN, workspace=True,
        handler="training_cmd:cmd_reminder_status",
        deny_group="仅本群老师/超管可查看提醒状态", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="推送诊断", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_READ,
        usage="/推送诊断", summary="诊断本群比赛到点是否真会推送（就绪/阻断分列）",
        aliases=("比赛状态", "群状态"),
        alt_usages=(("/推送诊断 全部", "私聊查看全部已授权群的提醒就绪情况"),),
        wants_private=True,
        handler="contest_cmd:cmd_contest_status",
        deny_group=SCOPE_DENIED_GROUP, deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="抓取状态", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_READ,
        usage="/抓取状态", summary="查看比赛来源更新情况",
        handler="contest_cmd:cmd_fetch_status",
        deny_group="仅本群老师/超管可查看抓取状态", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="抓取一次", category="提醒与来源",
        permission=PERM_GROUP_ADMIN, risk_level=RISK_WRITE,
        usage="/抓取一次", summary="立即检查一次比赛来源",
        handler="contest_cmd:cmd_trigger_fetch",
        deny_group="仅本群老师/超管可触发抓取", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="通知测试", category="提醒与来源",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/通知测试 [群|私聊] [目标标识]", summary="主动测试；官方群可在末尾加 Markdown 或 文本",
        examples=("群通知测试例：/通知测试 群 Markdown",),
        dispatch=DISPATCH_EXTERNAL,
        handler="bot.publish:_handle_publish_notify_test",
    ),
    # ------------------------------------------------- 私聊会话（超管）
    CommandSpec(
        name="选群", category="私聊会话（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/选群 [序号|群名]", summary="不带参数列可选群；带参数绑定操作群",
        aliases=("切群",),
        dispatch=DISPATCH_SESSION, private_only=True, workspace=True,
        handler="admin_cmd:cmd_active_group",
    ),
    CommandSpec(
        name="切换", category="私聊会话（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/切换 <序号|群名>", summary="切换并记住工作区，重启后自动恢复，如 /切换 集训队",
        dispatch=DISPATCH_SESSION, private_only=True, workspace=True,
        handler="admin_cmd:cmd_switch_workspace",
    ),
    CommandSpec(
        name="当前群", category="私聊会话（超管）",
        permission=PERM_SUPER, risk_level=RISK_READ,
        usage="/当前群", summary="查看私聊当前工作区",
        dispatch=DISPATCH_SESSION, private_only=True,
        handler="admin_cmd:cmd_active_group_show",
    ),
    CommandSpec(
        name="重置群", category="私聊会话（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/重置群", summary="解除工作区锁定，恢复全局管理模式",
        dispatch=DISPATCH_SESSION, private_only=True,
        handler="admin_cmd:cmd_active_group_reset",
    ),
    CommandSpec(
        name="管理", category="私聊会话（超管）",
        permission=PERM_SUPER, risk_level=RISK_READ,
        usage="/管理", summary="一屏总览：工作区、待批发布、24小时内提醒、短命令速查",
        aliases=("面板",),
        deny_group="仅超管可查看管理面板", deny_private="仅超管可查看管理面板",
        handler="admin_cmd:cmd_admin_panel",
    ),
    CommandSpec(
        name="晨报预览", category="私聊会话（超管）",
        permission=PERM_SUPER, risk_level=RISK_READ,
        usage="/晨报预览", summary="只在私聊回显该群晨报，不发送到群",
        wants_private=True, workspace=True,
        handler="training_cmd:cmd_digest_preview",
        deny_group="仅超管可预览晨报", deny_private="仅超管可预览晨报",
    ),
    # --------------------------------------------------------- 身份信息
    CommandSpec(
        name="群列表", category="身份信息",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/群列表", summary="查看已授权的群和老师",
        handler="admin_cmd:cmd_group_list",
        deny_group="仅老师/超管可查看", deny_private="仅老师/超管可查看",
    ),
    CommandSpec(
        name="老师列表", category="身份信息",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/老师列表", summary="查看已授权的群和老师",
        handler="admin_cmd:cmd_teacher_list",
        deny_group="仅老师/超管可查看", deny_private="仅老师/超管可查看",
    ),
    CommandSpec(
        name="命名列表", category="身份信息",
        permission=PERM_GLOBAL_TEACHER, risk_level=RISK_READ,
        usage="/命名列表", summary="查看已命名的群和人",
        handler="admin_cmd:cmd_label_list",
        deny_group="仅老师/超管可查看", deny_private="仅老师/超管可查看",
    ),
    # -------------------------------------------------- 比赛修正（超管）
    CommandSpec(
        name="修正", category="比赛修正（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/修正 <比赛id> <字段=值 ...>", summary="按字段精确修正比赛信息",
        aliases=("改",),
        alt_usages=(("/修正 <比赛id> 重新提取 <链接>", "重新读取官网信息"),),
        examples=("例：/改 3 11-29 09:00；/改 3 官网链接；按字段：/修正 3 name=新的比赛名",),
        enforce=False,
        handler="contest_cmd:cmd_amend",
    ),
    # --------------------------------------------- 群与老师管理（超管）
    CommandSpec(
        name="群配置", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/群配置 [群名或序号]", summary="查看该群比赛、负责老师和提醒；省略则看当前工作区",
        alt_usages=(("/群配置 全部", "私聊查看全部已授权群"),),
        dispatch=DISPATCH_GROUP_ADMIN, workspace=True, enforce=False,
        handler="group_admin:handle_command",
    ),
    CommandSpec(
        name="周赛设置", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/周赛设置 开启|关闭", summary="只修改当前工作区的周赛开关",
        dispatch=DISPATCH_GROUP_ADMIN, workspace=True, enforce=False,
        handler="group_admin:handle_command",
    ),
    CommandSpec(
        name="群老师", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/绑老师 老师姓名", summary="在当前工作区登记负责老师，如 /绑老师 孔老师",
        aliases=("绑老师",),
        dispatch=DISPATCH_GROUP_ADMIN, workspace=True, enforce=False,
        handler="group_admin:handle_command",
    ),
    CommandSpec(
        name="加群", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/加群 <群号或群名> [备注]", summary="让机器人在该群工作",
        wants_client=True,
        handler="admin_cmd:cmd_group_add",
        deny_group="仅超管可添加群", deny_private="仅超管可添加群",
    ),
    CommandSpec(
        name="删群", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_DESTRUCTIVE,
        usage="/删群 <群号或群名>",
        summary="取消该群授权（执行前先返回影响预览，需 /确认 令牌）",
        handler="admin_cmd:cmd_group_remove",
        deny_group="仅超管可移除群", deny_private="仅超管可移除群",
    ),
    CommandSpec(
        name="加老师", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/加老师 <openid> [QQ号 姓名]", summary="设置老师身份；QQ号/姓名仅作备注，不进白名单",
        handler="admin_cmd:cmd_teacher_add",
        deny_group="仅超管可添加老师", deny_private="仅超管可添加老师",
    ),
    CommandSpec(
        name="删老师", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/删老师 <QQ号>", summary="取消老师身份",
        handler="admin_cmd:cmd_teacher_remove",
        deny_group="仅超管可移除老师", deny_private="仅超管可移除老师",
    ),
    CommandSpec(
        name="命名群", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/命名群 <群号或群名> <名称>", summary="给群起名字，提示里显示名字",
        handler="admin_cmd:cmd_label_group",
        deny_group="仅超管可命名群", deny_private="仅超管可命名群",
    ),
    CommandSpec(
        name="命名人", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/命名人 <QQ号> <名称>", summary="给人起名字",
        handler="admin_cmd:cmd_label_user",
        deny_group="仅超管可命名人", deny_private="仅超管可命名人",
    ),
    CommandSpec(
        name="通知群", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/通知群 <比赛id> <群号,群号>", summary="设置该比赛通知哪些群",
        handler="admin_cmd:cmd_notify_groups",
        deny_group="仅超管可设置通知群", deny_private="仅超管可设置通知群",
    ),
    CommandSpec(
        name="偷图", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/偷图 开|关", summary="按群开关零审核自动收图（自动过滤截图、去重、按上下文分类）",
        wants_private=True, workspace=True,
        handler="admin_cmd:cmd_meme_collect",
        deny_group="⚠️ 自动收图开关仅限本群老师或超级管理员调整。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    CommandSpec(
        name="删图", category="群与老师管理（超管）",
        permission=PERM_SUPER, risk_level=RISK_WRITE,
        usage="/删图", summary="删掉本群最近一次机器人发的表情包，并拉黑该图不再收录",
        wants_private=True, workspace=True,
        handler="admin_cmd:cmd_meme_delete",
        deny_group="⚠️ 删图仅限本群老师或超级管理员执行。", deny_private=SCOPE_DENIED_PRIVATE,
    ),
    # ------------------------------------------------------- 帮助本身
    CommandSpec(
        name="帮助", category="",
        permission=PERM_ALL, risk_level=RISK_READ,
        usage="/帮助", summary="查看帮助；/帮助 <分类> 看分类用法，/帮助 <命令名> 看单条用法",
        aliases=("help",),
        alt_usages=(("/帮助 <分类>", "按分类查看用法，如 /帮助 比赛"),
                    ("/帮助 <命令名或别名>", "查看单条命令的用法、权限和别名"),
                    ("/帮助 全部", "展开全部可用命令")),
        show_in_help=False,
        handler="admin_cmd:build_help",
    ),
    # ------------------------------------------------- 危险操作二次确认
    # 不是业务命令：危险操作预览里给出 /确认 <令牌>，这里登记只是为了让路由层
    # 认识它（权限给 all，真正的守卫是令牌本身：绑定发送者/会话/命令/参数）。
    CommandSpec(
        name="确认", category="",
        permission=PERM_ALL, risk_level=RISK_READ,
        usage="/确认 <确认令牌>",
        summary="对危险操作预览做二次确认（令牌一次性、120 秒内有效、仅本人本会话可用）",
        alt_usages=(("/确认 1A2B3C", "执行刚才预览过的危险操作"),),
        show_in_help=False,
        handler="",
    ),
)


# --------------------------------------------------------------- 派生索引

BY_NAME: dict[str, CommandSpec] = {}
ALIAS_TO_NAME: dict[str, str] = {}


def _build_index() -> None:
    BY_NAME.clear()
    ALIAS_TO_NAME.clear()
    for spec in COMMAND_SPECS:
        if spec.name in BY_NAME:
            raise ValueError(f"命令主名重复登记：{spec.name}")
        BY_NAME[spec.name] = spec
        for alias in spec.aliases:
            if alias in BY_NAME or alias in ALIAS_TO_NAME:
                raise ValueError(f"命令别名冲突：{alias}")
            ALIAS_TO_NAME[alias] = spec.name


_build_index()


def canonical(name: str) -> str:
    """把命令名/别名归一到主名；大小写不敏感兜底。"""
    if not name:
        return name
    if name in BY_NAME:
        return name
    if name in ALIAS_TO_NAME:
        return ALIAS_TO_NAME[name]
    lowered = name.lower()
    for key in BY_NAME:
        if key.lower() == lowered:
            return key
    for alias, target in ALIAS_TO_NAME.items():
        if alias.lower() == lowered:
            return target
    return name


def resolve(name: str) -> CommandSpec | None:
    """按主名/别名取登记项。"""
    return BY_NAME.get(canonical(name))


def usage_of(name: str) -> str:
    """/帮助 <命令名> 之外的用法提示：主名或别名都能取到标准用法。"""
    spec = resolve(name)
    return spec.usage if spec else ""


def usage_error(name: str, extra: str = "") -> str:
    """用法错误提示统一出口：文案取自注册表的 usage，不在 handler 里手写命令名。

    参数写错时用 `tip` 补一句例子或补充说明，主用法永远来自单一数据源，
    这样改名后不会残留旧命令名的提示。
    """
    usage = usage_of(name) or f"/{canonical(name)}"
    text = f"用法：{usage}"
    return f"{text}\n{extra}" if extra else text


def specs_in(category: str) -> tuple[CommandSpec, ...]:
    return tuple(s for s in COMMAND_SPECS if s.category == category)


def names(dispatch: str = "", *, permission: str = "") -> frozenset[str]:
    """按派发方式/权限导出命令主名集合（供路由层派生常量）。"""
    return frozenset(
        s.name for s in COMMAND_SPECS
        if (not dispatch or s.dispatch == dispatch)
        and (not permission or s.permission == permission)
        and s.dispatch != DISPATCH_EXTERNAL
    )


# 路由层派生集合：全部由主表计算，不再手工维护
CLEANUP_NAMES = names(DISPATCH_CLEANUP)
GROUP_ADMIN_NAMES = names(DISPATCH_GROUP_ADMIN)
SESSION_NAMES = names(DISPATCH_SESSION)
WORKSPACE_NAMES = frozenset(s.name for s in COMMAND_SPECS if s.workspace)
PRIVATE_ONLY_NAMES = frozenset(s.name for s in COMMAND_SPECS if s.private_only)
# 私聊省略群标识时不做「工作区降维」的命令（自己会解析工作区）
NO_DIM_NAMES = GROUP_ADMIN_NAMES | SESSION_NAMES

# 只读查询才搭车（尾部追加一行截止提示）；旧名与新主名同时纳入，保持既有行为
PIGGYBACK_NAMES = frozenset({
    "帮助", "help", "课程列表", "FAQ列表", "校安排", "近期安排", "推送诊断", "提醒排期",
    "通知列表", "通知", "比赛状态", "群状态", "提醒状态", "群提醒",
})

# 旧版「群状态」专用权限闸门由注册表统一接管，这里保留符号给门面兼容
STATUS_NAMES = frozenset({"推送诊断"})


# --------------------------------------------------------------- 权限校验

def _deny_text(spec: CommandSpec, private: bool) -> str:
    if private:
        return spec.deny_private or SCOPE_DENIED_PRIVATE
    return spec.deny_group or SCOPE_DENIED_GROUP


def permit(spec: CommandSpec, sender: str | None, group_id: str | None, *,
           private: bool = False) -> bool:
    """判断身份是否满足登记权限（纯判定，不产生文案）。"""
    if spec.permission == PERM_ALL:
        return True
    uid = (sender or "").strip()
    if not uid:
        return False
    if spec.permission == PERM_SUPER:
        from cdutetc.utils import is_super_admin
        return is_super_admin(uid)
    if spec.permission == PERM_GLOBAL_TEACHER:
        from cdutetc.utils import can_manage_group
        return can_manage_group(uid)
    from cdutetc import roles
    scope_group = None if private else ((group_id or "").strip() or None)
    return roles.resolve_admin_scope(uid, scope_group) is not None


def authorize(spec: CommandSpec, sender: str | None, group_id: str | None, *,
              private: bool = False) -> str | None:
    """路由层统一的权限闸门：返回 None 表示放行，否则返回拒绝文案。

    `spec.enforce=False` 的命令（清理族、group_admin 适配族、/修正）在 handler 内
    有自己的多级判定与专属文案，这里不重复拦截，但仍登记 permission 供帮助展示。
    """
    if not spec.enforce:
        return None
    if permit(spec, sender, group_id, private=private):
        return None
    return _deny_text(spec, private)


# --------------------------------------------------------------- 帮助派生

HELP_HEADER = "【使用帮助】"

# 超管私聊 /帮助 顶部速查区：只列改版后的短命令，避免旧长命令干扰
SUPER_QUICK = (
    "【超管快捷命令】",
    "总览：/管理（也可 /面板）",
    "换群：/切换 集训队（或 /切换 序号），重启后自动恢复",
    "老师：/绑老师 老师姓名",
    "改赛程：/改 编号 11-29 09:00，或 /改 编号 官网链接",
    "发布审批：私聊发比赛通知（或 /发布待批），回复 同意 编号 / 拒绝 编号",
)

SUPER_FOOTER = ("超管速查：/管理 总览｜/切换 集训队 锁定工作区｜/绑老师 老师姓名｜/改 编号 11-29 09:00\n"
                "发布审批：私聊发比赛通知（或 /发布待批），回复 同意 编号 / 拒绝 编号。")

# 帮助主题 → 分类集合；由 help_topics() 从分类表派生
TOPICS: dict[str, tuple[str, ...]] = {
    "比赛": ("比赛",),
    "课程": ("课程与训练", "学校安排"),
    "报名": ("征集登记",),
    "问答": ("提问", "常见问题"),
    "提醒": ("提醒与来源",),
    "管理": ("身份信息", "群与老师管理（超管）", "私聊会话（超管）"),
    "清理": ("本群清理",),
    "修正": ("比赛修正（超管）",),
}

TOPIC_ALIASES = {"征集": "报名", "训练": "课程", "FAQ": "问答", "faq": "问答",
                 "常见问题": "问答", "老师": "管理", "超管": "管理", "管理员": "管理",
                 "面板": "管理", "工作区": "管理"}

# 主题级的补充示例（沿用原帮助尾部提示）
TOPIC_EXAMPLES: dict[str, tuple[tuple[int, str], ...]] = {
    "比赛": ((LEVEL_TEACHER, "例：@机器人 发布 ACM校赛，明天下午3点开始"),
             (LEVEL_SUPER, "发布审批：私聊发比赛通知（或 /发布待批），回复 同意 编号 / 拒绝 编号。")),
    "课程": ((LEVEL_TEACHER, "例：/课程添加 算法训练 周三 19:00-21:00 机房"),),
    "报名": ((LEVEL_MEMBER, "例：/报名 3；编号看老师发出的征集通知，需要资料时再追加 姓名=张三。"),
             (LEVEL_TEACHER, "发起报名例：/征集 周末训练")),
    "问答": ((LEVEL_MEMBER, "例：@机器人 蓝桥杯什么时候报名？"),
             (LEVEL_TEACHER, "维护例：/FAQ添加 校赛在哪报名 = 在教务系统报名")),
    "提醒": ((LEVEL_SUPER, "群通知测试例：/通知测试 群 Markdown"),),
    "修正": ((LEVEL_SUPER, "例：/改 3 11-29 09:00；/改 3 官网链接；按字段：/修正 3 name=新的比赛名"),),
    "管理": ((LEVEL_SUPER, "例：/切换 集训队 锁定工作区；/绑老师 孔老师；/改 3 11-29 09:00；/管理 看总览。"),
             (LEVEL_SUPER, "解除锁定：/重置群（之后恢复全局管理模式）")),
}

# 两条极易混淆的「审批」命令的对比说明，/帮助 里固定展示
CONTRAST_LINES = (
    "易混淆：/来源变更＝已确认比赛被外部来源改了内容（超管审改动）；"
    "/发布待批＝老师发布的比赛等超管确认（超管审新增）。",
)


def help_rows(category: str, level: int) -> list[tuple[str, str]]:
    """某一分类下当前身份可见的 (用法, 说明) 行；只列主名，不列旧别名。"""
    rows: list[tuple[str, str]] = []
    for need, text, desc in EXTRA_ROWS.get(category, ()):
        if need <= level:
            rows.append((text, desc))
    for spec in specs_in(category):
        if not spec.show_in_help or spec.level > level:
            continue
        rows.append((spec.usage, spec.summary))
        for usage, desc in spec.alt_usages:
            rows.append((usage, desc))
    return rows


def help_categories(level: int) -> list[tuple[str, list[tuple[str, str]]]]:
    """帮助分类渲染数据：[(分类名, 行)]，空分类自动省略。"""
    result: list[tuple[str, list[tuple[str, str]]]] = []
    for category in CATEGORIES:
        rows = help_rows(category, level)
        if rows:
            result.append((category, rows))
    return result


def detail_lines(spec: CommandSpec) -> list[str]:
    """/帮助 <命令名> 的单条详情。"""
    alias_text = "、".join(f"/{alias}" for alias in spec.aliases)
    lines = [f"【/{spec.name}】",
             f"用法：{spec.usage}",
             f"权限：{PERMISSION_LABELS[spec.permission]}",
             f"说明：{spec.summary}"]
    for usage, desc in spec.alt_usages:
        lines.append(f"   {usage} → {desc}")
    if alias_text:
        lines.append(f"旧名/别名：{alias_text}（仍可正常使用）")
    lines.extend(f"提示：{example}" for example in spec.examples)
    if spec.name == "来源变更" or spec.name == "发布待批":
        lines.extend(CONTRAST_LINES)
    return lines


def help_topics() -> dict[str, tuple[str, ...]]:
    return dict(TOPICS)


def topic_categories(topic: str) -> tuple[str, ...] | None:
    """主题（含主题别名）→ 分类集合；未知主题返回 None。"""
    normalized = TOPIC_ALIASES.get(topic, topic)
    return TOPICS.get(normalized)


def consistency_errors() -> list[str]:
    """注册表自检：返回问题清单，空列表代表通过（供 pytest 与启动断言使用）。"""
    errors: list[str] = []
    seen_names: set[str] = set()
    seen_aliases: set[str] = set()
    seen_handlers: dict[str, str] = {}
    for spec in COMMAND_SPECS:
        if not spec.name or "/" in spec.name or " " in spec.name:
            errors.append(f"命令主名不合法：{spec.name!r}")
        if spec.name in seen_names:
            errors.append(f"命令主名重复：{spec.name}")
        seen_names.add(spec.name)
        if spec.permission not in PERMISSIONS:
            errors.append(f"{spec.name} 的 permission 非法：{spec.permission}")
        if spec.risk_level not in RISK_LEVELS:
            errors.append(f"{spec.name} 的 risk_level 非法：{spec.risk_level}")
        if spec.dispatch not in DISPATCHES:
            errors.append(f"{spec.name} 的 dispatch 非法：{spec.dispatch}")
        if spec.show_in_help and spec.category not in CATEGORIES:
            errors.append(f"{spec.name} 的帮助分类未登记：{spec.category!r}")
        if not spec.usage.startswith("/"):
            errors.append(f"{spec.name} 的用法未以 / 开头：{spec.usage!r}")
        for alias in spec.aliases:
            if alias in seen_names:
                errors.append(f"别名与已有主名冲突：{alias} → {spec.name}")
            if alias in seen_aliases:
                errors.append(f"别名重复：{alias}")
            seen_aliases.add(alias)
        # 同一业务 handler 只允许登记一次（别名必须走 aliases，不得复制登记项）
        if spec.handler and spec.dispatch == DISPATCH_COMMAND:
            if spec.handler in seen_handlers:
                errors.append(f"handler 重复登记：{spec.handler} "
                              f"（{seen_handlers[spec.handler]} 与 {spec.name}）")
            seen_handlers[spec.handler] = spec.name
    for alias in seen_aliases & seen_names:
        errors.append(f"别名侵占了主名：{alias}")
    return errors

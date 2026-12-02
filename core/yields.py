# -*- coding: utf-8 -*-
"""让路表（统一做法一.6）：装了这些插件、开了 AstrBot 的这些选项时，本插件哪部分让路、为什么、去对方哪项关。纯数据 + 几个小函数，
不依赖 AstrBot。B8 体检（core/checkup.py r_yields：每检测到一行就是一项，WARN_IDS 里的标黄；v0.3.0 起只列装了的，
「认得 N 个、装了 M 个」用 KNOWN）、docs/详细说明.md「和别的插件一起装」、单测用同一份。main.py 在 on_plugin_loaded / on_plugin_unloaded 时用 installed_names + match 重算（装了 / 卸了别的插件不用重启）。

规矩：只认「装了并启用」的插件；让路 = 我们重叠的那部分不做（或者先放进延后队列），账照记；绝不去关、去改别的插件和 AstrBot 的设置，
只告诉用户去哪儿改。兄弟插件之间只用公开方法（duck typing），对方没装 / 改了接口：我们这边什么都不做，不报错。

每一行：
  id     这一行的名字（体检、单测用）
  name   给人看的插件名 / AstrBot 选项名
  kind   family = 鱼力max 自家的；plugin = 别人家的插件；astrbot = AstrBot 自带的选项
  keys   插件关键字（插件名 / 目录名里有这几个就算装了；比的时候忽略大小写、下划线、横线）；astrbot 那几行是配置里的键
  what   我们让什么（这部分本插件怎么做）
  why    为什么
  fix    去对方哪项关 / 改（不用改的写「不用改」和原因）
"""

import re

FIELDS = ("id", "name", "kind", "keys", "what", "why", "fix")
KINDS = ("family", "plugin", "astrbot")

# fishkit.FAMILY 的简称 → 给人看的名字（延后的原因里写「群管说了算：群管让它静音着」这种）
PEER_NAME = {
    "aiguard": "认 AI", "alive": "活人感", "groupadmin": "群管说了算", "promise": "说到做到", "court": "法庭",
    "memhyg": "记忆卫生", "seememe": "看图懂梗", "sticker": "表情包懂你", "catchup": "掉线补回",
}

YIELDS = (
    {
        "id": "aiguard", "name": "鱼力max · 认 AI", "kind": "family", "keys": ("astrbot_plugin_fatfish_aiguard",),
        "what": "别人家的 AI 发的不补（问它的公开方法 is_bot）；配置里「不补这些 QQ 号」另外再挡一层（没装它时只有这一层，"
                "记「配置里不补的号」）；「之后群里的几句」里也不放它们的话",
        "why": "认出来的别家机器人 @ 它不算有人找它：补回去只会两个机器人互相接着聊",
        "fix": "不用改；认错了人去认 AI 的名单里改（没装认 AI：把别的机器人的 QQ 号填进「不补这些 QQ 号」）",
    },
    {
        "id": "groupadmin", "name": "鱼力max · 群管说了算", "kind": "family", "keys": ("astrbot_plugin_fatfish_groupadmin",),
        "what": "补之前问它（may_speak）：那个群在静音、它被禁言着 → 这几条先放进延后队列（不算补过），放行了再补；"
                "延后期间按原消息的时间算，超过「最长补多久」的记「延后期间过期」不补了。"
                "没装它时：群里补之前自己查一次禁言（get_group_member_info 查它自己的禁言到期时间、get_group_info 查全员禁言，"
                "缓存 5 分钟；查不到当没禁言），禁言中的同样先放进延后（「被禁言（到 14:30）」）",
        "why": "群管让它别说话的那段时间，补回的话也不该说；但不能扔：解除以后照补",
        "fix": "在那个群里发 /说了算 解除（群主 / 管理员），或者在 WebUI 左侧「扩展功能」→「群管说了算面板」里点「解除」",
    },
    {
        "id": "alive", "name": "鱼力max · 活人感", "kind": "family", "keys": ("astrbot_plugin_fatfish_alive",),
        "what": "免打扰时段里、又开着「免打扰时被 @ 也不回」：群里的补回先放进延后队列，过了时段再补（按原消息的时间算过期）；"
                "模型出错时它的「发出去前检查」会把报错拦下，本插件排在它前面，照样记成没回上",
        "why": "那个开关开着时，活人感会在叫模型之前把补回那一轮拦下：交出去就白补了，还记成补过",
        "fix": "活人感的配置（它卡片底部的齿轮）→「免打扰时被 @ 也不回」关掉，或者改它的免打扰时段",
    },
    {
        "id": "promise", "name": "鱼力max · 说到做到", "kind": "family", "keys": ("astrbot_plugin_fatfish_promise",),
        "what": "它说过暂时不在（「我去睡了」这种、还没到点）：这个会话的补回先放进延后队列",
        "why": "刚说完要走又回来补话，前后对不上",
        "fix": "不用改；到了它说的时间自然放行",
    },
    {
        "id": "angel_heart", "name": "天使之心 angel_heart", "kind": "plugin", "keys": ("angel_heart", "angelheart"),
        "what": "补回那一轮被拦下（这期间已经回过他了、补的时候模型又出错）之前，替它把这一轮记成结束",
        "why": "它放行一轮后要等发出去才收口；被拦下的那一轮不收口，它要等 300 秒才当超时，这期间这个群谁 @ 都不回",
        "fix": "不用改",
    },
    {
        "id": "outputpro", "name": "输出增强 outputpro", "kind": "plugin", "keys": ("outputpro",),
        "what": "补回那一轮被它的拦截词整条吞掉 → 不加 @、记「被别的插件清空了」，仍算处理过（不会发出一条光秃秃的 @）；"
                "它的分段会把前几段先发出去 →「这期间已经回过就不发」挪到它前面判（发送前钩子优先级 100，它是 15）",
        "why": "补回时模型知道自己刚才没回上，常先说一句「抱歉……」：它的默认拦截词里有「抱歉」「您好」「请稍后」，整条都会被吞掉",
        "fix": "输出增强的配置（它卡片底部的齿轮）→【消息拦截】的拦截关键词里删掉「抱歉」（还有「您好」「请稍后」）",
    },
    {
        "id": "error_pro", "name": "报错增强 error_pro", "kind": "plugin", "keys": ("error_pro", "errorpro"),
        "what": "补回那一轮的报错由本插件先认出、先拦下（不发报错、不 @，等这个会话回上了一句再补）；普通那一轮的报错照旧交给它",
        "why": "补回那一轮是本插件自己发起的：出错了没人在等这句，不该再往群里发报错、提醒管理员",
        "fix": "不用改（它的重试 / 换模型 / AI 解释对补回那一轮不生效，补回会等模型好了自己再补）",
    },
    {
        # 名字照 WebUI 上的写（两版 dashboard 的 config-metadata.json：「回复时 @ 发送人」「回复时引用发送人消息」）
        "id": "reply_with_mention", "name": "AstrBot「回复时 @ 发送人」", "kind": "astrbot",
        "keys": ("platform_settings.reply_with_mention",),
        "what": "开着：AstrBot 自己 @，本插件不重复加（要引用原话的那几句除外：本插件连 @ 带引用一起加，AstrBot 看到就不再加）",
        "why": "两边都加会 @ 两次；AstrBot 只给纯文字 / 图文的结果加 @，本插件先加了引用它就不加了",
        "fix": "不用改",
    },
    {
        "id": "reply_with_quote", "name": "AstrBot「回复时引用发送人消息」", "kind": "astrbot", "keys": ("platform_settings.reply_with_quote",),
        "what": "开着：本插件加了 @ 以后替它加上引用（引用他冲它说的那一句；太旧 / 撤回了退回最后那条；"
                "要发的结果里已经有引用就不再加）。关着也会引用：本插件的「群里补回时引用他的原话」（他那句之后已经有 5 条以上别的消息）",
        "why": "AstrBot 看到已经有 @ 就不再加引用；它自己加的引用是最后那条，原话早被刷上去时看不出在回哪一句",
        "fix": "不用改（不想引用：关掉本插件的「群里补回时引用他的原话」和 AstrBot 的「回复时引用发送人消息」）",
    },
    {
        "id": "streaming", "name": "AstrBot「流式输出」", "kind": "astrbot", "keys": ("provider_settings.streaming_response",),
        "what": "开着：补回那一轮按非流式发（只改这一轮）；真人那一轮在模型回完那一步记「回过他了」",
        "why": "流式时发送前钩子拿不到全文：@ 不上人、「这期间已经回过就不发」拦不住、报错也认不出",
        "fix": "不用改（QQ 本来就不支持流式，开着只是按段发）",
    },
    {
        "id": "segmented_reply", "name": "AstrBot「分段回复」", "kind": "astrbot", "keys": ("platform_settings.segmented_reply.enable",),
        "what": "开着：@ 和引用跟着第一段发（AstrBot 自己把它们放在第一段前面）；「这期间已经回过就不发」在分段之前就判了",
        "why": "分段在发送那一步才切，本插件的判断都在那之前",
        "fix": "不用改",
    },
)


# B8 体检：装了就标黄的几行（别的都是「正常」：一起装时谁做哪一块本来就是设计好的）。输出增强的默认拦截词里有「抱歉」「您好」「请稍后」，
# 补回时模型常先说一句「抱歉……」，整条会被吞掉 —— 我们读不到它的配置（不去读别的插件的内部配置），只能提醒去看
WARN_IDS = ("outputpro",)
# 体检明细最后那行「同类插件：认得 N 个，现在装了 M 个」认的是这几行（鱼力max 自家的 + 别人家的插件；AstrBot 自带的选项不算插件）
KNOWN = tuple(r for r in YIELDS if r.get("kind") in ("family", "plugin"))


def norm(s) -> str:
    """比关键字用：小写、只留字母数字和汉字（忽略下划线、横线、空格）"""
    return re.sub("[^a-z0-9" + chr(0x4E00) + "-" + chr(0x9FFF) + "]", "", str(s or "").lower())


def level(row) -> str:
    """体检里这一行标什么：WARN_IDS 里的 → warn；别的 → ok"""
    return "warn" if isinstance(row, dict) and row.get("id") in WARN_IDS else "ok"


def installed_names(stars, exclude=()) -> list:
    """context.get_all_stars() 给的插件元数据 → 装了并启用的那些的名字（name / root_dir_name / display_name 都放进去，给 match 认）。
    activated 是 False 的不算；exclude 里的插件名不算（本插件自己、刚卸掉的那个：卸掉的钩子来的时候它可能还在列表里）"""
    out = []
    skip = {str(x) for x in exclude or () if x}
    for st in stars or ():
        try:
            if getattr(st, "activated", True) is False:
                continue
            names = [str(x) for x in (getattr(st, "name", ""), getattr(st, "root_dir_name", ""), getattr(st, "display_name", "")) if x]
        except Exception:  # noqa: BLE001
            continue
        if not names or any(n in skip for n in names):
            continue
        out.extend(n for n in names if n not in out)
    return out


def rows(kind=None) -> list:
    """让路表（kind 给了就只要这一种）→ 每行一份 dict（拷贝，改了不影响表）"""
    return [dict(r) for r in YIELDS if kind is None or r.get("kind") == kind]


def get(rid):
    return next((dict(r) for r in YIELDS if r.get("id") == rid), None)


def match(names, kinds=("family", "plugin")) -> list:
    """装了并启用的插件名（插件名 / 目录名 / 显示名都可以）→ 让路表里对得上的那几行（每行只报一次，按表的顺序）"""
    have = [norm(n) for n in (names or ()) if norm(n)]
    out = []
    for r in YIELDS:
        if r.get("kind") not in kinds:
            continue
        keys = [norm(k) for k in r.get("keys") or () if len(norm(k)) >= 3]
        if any(k in h for k in keys for h in have):
            out.append(dict(r))
    return out


def markdown(kinds=KINDS) -> str:
    """README「和别的插件一起装」那张表（README 里原样放着这张：跟体检的「让路」那几项同一份，tests/test_docs.py 对一字不差）。
    一行一个（按表的顺序：鱼力max 自家的 → 别人家的插件 → AstrBot 自带的选项）：插件 / AstrBot 功能 | 一起装会怎样 | 为什么 | 去哪改"""
    lines = ["| 插件 / AstrBot 功能 | 一起装会怎样（本插件让什么） | 为什么 | 去哪改 |", "|---|---|---|---|"]
    for r in YIELDS:
        if r.get("kind") not in kinds:
            continue
        cells = [str(r.get(k) or "").replace("|", "\\|").replace("\n", " ") for k in ("name", "what", "why", "fix")]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def peer_label(short) -> str:
    """fishkit.family_may_speak 说「谁不让」的简称 → 给人看的名字（认不出就原样）"""
    s = str(short or "")
    return PEER_NAME.get(s, s or "别的插件")

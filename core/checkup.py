# -*- coding: utf-8 -*-
"""体检（统一做法三，catchup-09）+「哪里不对」表 + 演习的拼字。纯函数，不依赖 AstrBot（fishkit 经 core/fk.py 拿：只用它的
打掉长数字、流式判定）。调接口、收集输入、发消息都在 main.py（_ck_input / _selftest / _drill）。

一 统一结构（三.2：面板接口、指令、日志用同一份）
  report(inp) → {"plugin", "name", "version", "astrbot", "at", "summary": {error, warn, ok, skip}, "items": [项], "web", "probes"}
  项 = {"id", "group", "status", "title", "now", "why", "fix", "where", "ref", "scope"}
    status：error 错误（功能不工作 / 会出错）· warn 警告（能用，但会补重、白补、被盖住）· ok 正常 · skip 查不了（这一版拿不到、没装那个插件；
            灰色，不算问题）。统一做法里「提示」这一级：没装那个插件 → skip；只是告诉一声的事实 → 带说明的 ok（单独装的用户也看得到「全过」）
    where：WebUI 位置 + 配置键名（本插件的高级项写「先打开「显示高级项」」）；ref：plugin:键 / astrbot:键 / ''
    scope：global / group:群#xxxx（群里发指令只给 global 和本群的）
  每一项一个纯函数 rule(inp) → 一项 / 几项 / None（不适用）；run_all 跑全部时单项抛异常 → skip「这一项查不了：原因」，不影响别的项。
  inp 是 main.py 收好的一份 dict（全是打过码的字和数，见 INPUT）。
  chat_text：错误在前、最多列 CHAT_MAX 条（多的「还有 N 条，去面板看」）、不用 emoji、没有 5 位以上的数字；
  log_lines：只记错误和警告，外加一行汇总；status_line：/补回 第一行的「体检：x 项错误、y 项警告（发 /补回 体检 看）」。
  fishkit 1.1.1 没有体检框架（统一做法第八节的「体检框架」那一块）：先写在这里，写进了 fishkit_requests。

二 协议端自检（catchup-09②）：main.py 在 QQ 连上以后（收到 NapCat 的连上 / 第一个元事件；挂不上元事件的平台不跑）跑一次 ——
  get_version_info、get_recent_contact(count=1)、对最近一个群 get_group_msg_history(count=1)、对最近一个好友 get_friend_msg_history(count=1)、
  60 秒内有没有元事件 → probe_line「最近会话 ✓ · 群记录 ✓ · 私聊记录 ✓ · 断线识别 ✓ · 协议端 NapCat 4.8」（✓ / ✗ / ? 都不是 emoji）。

三 「哪里不对」表（FAQ，照活人感 core/doctor.py）：症状 → 先看什么 → 改哪项；第一行「装了没反应」，最后一行指向体检。
  面板「哪里不对」、README「常见问题」（faq_markdown）、体检的 fix 用同一份；单测对每个引用的配置项真有、中文名一字不差。

四 演习（catchup-09①：/补回 演习 [分钟]）：drill_minutes 夹分钟数，drill_text 拼回复（打码由 main.py 做好再传进来）。
"""

import re
import time

from .conf import CLAMP
from .fk import fk
from .notes import ago, skipped_text, span_text
from .yields import level as yield_level

PLUGIN = "astrbot_plugin_fatfish_catchup"
NAME = "鱼力max · 掉线补回"
STATUSES = ("error", "warn", "ok", "skip")
ORDER = {"error": 0, "warn": 1, "skip": 2, "ok": 3}  # 面板体检页的顺序：错误 → 警告 → 查不了 → 正常
LABEL = {"error": "错误", "warn": "警告", "ok": "正常", "skip": "查不了"}
TESTED = ("4.29.4", "4.30.0b2")  # 测过的 AstrBot 版本（别的标黄）
TESTED_TEXT = "4.29.4、4.30.0b2"
CHAT_MAX = 6  # 聊天里最多列几条（错误在前）
CACHE_SEC = 60  # 体检结果缓存这么久
CMD_EVERY = 30  # 同一个群（私聊：同一个人）这么久只回一次「/补回 体检」
BOOT_GRACE = 180  # 平台加载出来以后这么久里，QQ 还没连上不算问题（等 NapCat 连过来）
SESSIONS_MAX = 20  # 会话开关最多看最近说过话的几个会话
DENY_TEXT = "体检只给群主、群管理员和 AstrBot 管理员看"
# 复查（11-27）：私聊里被拒、演习被拒时给一条去路（AstrBot 默认 admins_id = ["astrbot"]，新装的人私聊谁都不是 AstrBot 管理员）
ADMIN_WAY = "AstrBot 配置 → 访问控制 →「管理员 ID」填上你的 QQ 号"
DENY_WAY = f"私聊里只认 AstrBot 管理员：{ADMIN_WAY}；也可以在你当群主 / 群管理员的群里发，或者看 WebUI 本插件页面的「体检」页"
DRILL_DENY = "演习只给 AstrBot 管理员用（要翻别人的聊天记录）。"
DRILL_WAY = f"要用：{ADMIN_WAY}；或者用 WebUI 本插件页面的「演习」按钮（不发消息、不花钱）"
CMD_HINT = "发 /补回 体检 看"
CMD_HINT_OTHERS = "AstrBot 管理员、群主可看；WebUI 本插件页面也有「体检」页"  # /补回 第一行：看不了体检的人不叫他去发 /补回 体检
ADV_NOTE = "先打开「显示高级项」"
ADV = f"（{ADV_NOTE}）"
MARK = {True: "✓", False: "✗", None: "?"}  # U+2713 / U+2717：普通符号，不是 emoji

# 本插件的配置项 → 中文名（单测对 _conf_schema.json 的 description：一字不差）
NAMES = {
    "enabled": "开启 鱼力max · 掉线补回",
    "names": "它的名字 / 外号",
    "max_age_min": "最长补多久以前的（分钟）",
    "model_fail": "模型出错没回上的也补",
    "private": "补私聊",
    "group": "补群里找它的",
    "show_advanced": "显示高级项",
    "max_lines": "每个对话最多带几条",
    "gap_sec": "对话之间隔几秒",
    "max_convs": "一次最多补几个对话",
    "nick_counts": "QQ 昵称也算「叫它名字」",
    "model_fail_global": "全局故障好了也补别的会话",
    "group_after_lines": "群里补回时带上之后群里别人说的几句",
    "media_max": "补回时最多带几张图",
    "quote_original": "群里补回时引用他的原话",
    "skip_ids": "不补这些 QQ 号",
    "react_skipped": "没补的贴个表情",
    "notify_admin": "掉线后私聊告诉管理员",
}
# 收在「显示高级项」下面的（schema 里写了 condition show_advanced：单测对）
ADVANCED = frozenset({"max_lines", "gap_sec", "max_convs", "nick_counts", "model_fail_global", "group_after_lines", "media_max",
                      "quote_original", "skip_ids", "react_skipped", "notify_admin"})
# AstrBot 的设置 → (WebUI 位置, 中文名)。两版的这几项菜单名一样（4.29.4 / 4.30 config/default.py 的 CONFIG_METADATA_3 核过）
ASTR = {
    "provider_settings.streaming_response": ("AstrBot 配置 → AI → 其他配置", "流式输出"),
    "provider_settings.unsupported_streaming_strategy": ("AstrBot 配置 → AI → 其他配置", "不支持流式回复的平台"),
    "provider_settings.wake_prefix": ("AstrBot 配置 → AI → 其他配置", "额外唤醒前缀"),
    "wake_prefix": ("AstrBot 配置 → 平台与消息 → 基本", "唤醒词"),
    "platform_settings.reply_with_mention": ("AstrBot 配置 → 平台与消息 → 基本", "回复时 @ 发送人"),
    "admins_id": ("AstrBot 配置 → 访问控制 → 管理员", "管理员 ID"),
    "provider_tts_settings.enable": ("AstrBot 配置 → AI → 模型", "语音回复"),  # 两版 config/default.py 的 ai 组里都叫这个
    "provider_ltm_settings.group_message_history_enable": ("AstrBot 配置 → 扩展功能 → 群聊上下文感知", "持久化群聊消息记录"),
    "timezone": ("AstrBot 配置 → 系统配置", "时区"),
    "platform": ("AstrBot WebUI → 机器人", "aiocqhttp（OneBot v11）平台"),
    "session": ("AstrBot WebUI → 自定义规则", "这个会话的开关"),
}


# ───────── 小工具 ─────────
def where_plugin(key) -> str:
    """本插件配置项 → 「本插件配置 →「它的名字 / 外号」（names）」；高级项「（skip_ids；先打开「显示高级项」）」"""
    k = str(key or "")
    tail = f"{k}；{ADV_NOTE}" if k in ADVANCED else k
    return f"本插件配置 →「{NAMES.get(k, k)}」（{tail}）"


def where_astr(key) -> str:
    """AstrBot 的设置 → 「AstrBot 配置 → AI → 其他配置 →「流式输出」（provider_settings.streaming_response）」"""
    k = str(key or "")
    path, name = ASTR.get(k, ("AstrBot 配置", k))
    return f"{path} →「{name}」（{k}）"


def ref_name(ref) -> tuple:
    """plugin:键 / astrbot:键 → (中文名, 去哪改)；别的 → ('', '')"""
    r = str(ref or "")
    if r.startswith("plugin:"):
        k = r[len("plugin:"):]
        return NAMES.get(k, k), where_plugin(k)
    if r.startswith("astrbot:"):
        k = r[len("astrbot:"):]
        return ASTR.get(k, ("", k))[1], where_astr(k)
    return "", ""


def _s(v, n=0) -> str:
    """给人看的一段：压成一行、5 位以上的数字打掉（n 给了再截短）"""
    return fk.clip(v, n)


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _truthy(v) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    return str(v).strip().lower() in ("1", "true", "yes", "on", "开")


def _get(d, path, default=None):
    """配置里按「a.b.c」取值（拿不到 → default）"""
    cur = d
    for p in str(path).split("."):
        if not hasattr(cur, "get"):
            return default
        try:
            cur = cur.get(p)
        except Exception:  # noqa: BLE001
            return default
        if cur is None:
            return default
    return cur


def norm_ver(v) -> str:
    """「4.30.0-beta.2」「v4.30.0b2」→「4.30.0b2」（跟 PyPI 的写法一样，好跟 TESTED 比）"""
    s = str(v or "").strip().lower().lstrip("v").replace(" ", "")
    s = re.sub(r"-?beta\.?", "b", s)
    s = re.sub(r"-?alpha\.?", "a", s)
    s = re.sub(r"-?rc\.?", "rc", s)
    return s


def item(iid, group, status, title, now="", why="", fix="", where="", ref="", scope="global") -> dict:
    """一项体检结果（三.2 的结构）"""
    st = status if status in STATUSES else "skip"
    return {"id": str(iid), "group": str(group), "status": st, "title": str(title), "now": str(now or ""), "why": str(why or ""),
            "fix": str(fix or ""), "where": str(where or ""), "ref": str(ref or ""), "scope": str(scope or "global")}


def _clean(x) -> dict:
    """规则给的一项 → 字段齐全、字符串里 5 位以上的数字打掉（兜底：协议端版本号、配置文件名这类外来的字）"""
    out = item(x.get("id"), x.get("group"), x.get("status"), x.get("title"), x.get("now"), x.get("why"), x.get("fix"),
               x.get("where"), x.get("ref"), x.get("scope"))
    for k in ("id", "group", "title", "now", "why", "fix", "where", "ref", "scope"):
        out[k] = fk.scrub_digits(out[k])
    return out


def mask_profile(name) -> str:
    """AstrBot 配置文件的名字照群名打码（一.2：前 2 个字 +「…」，不超过 2 个字的只留第 1 个字）：名字是管理员自己起的，常带群名、班级。
    默认那份照写「默认」"""
    s = re.sub(r"\s+", "", str(name or ""))
    if not s or s == "默认":
        return s
    return (s[:2] + "…") if len(s) > 2 else (s[:1] + "…")  # 最多留 2 个字：拼不出 5 位以上的数字


def _profile_tag(name, many) -> str:
    return f"（配置文件「{mask_profile(name)}」）" if many and str(name or "") else ""


def _ago_text(sec) -> str:
    if sec is None:
        return "还没有"
    return ago(max(0.0, _f(sec)))


# ───────── 规则（一项一个纯函数）─────────
def r_version(i):
    raw = str(i.get("astrbot") or "")
    v = norm_ver(raw)
    pv = str(i.get("version") or "?")
    if not v:
        return item("core.version", "版本", "skip", "认不出 AstrBot 的版本", now=f"插件 v{pv}；AstrBot 的版本号拿不到",
                    why="拿不到就当没测过：照样按能力检测跑，拿不到的接口退回旧做法")
    if v in TESTED:
        return item("core.version", "版本", "ok", "版本", now=f"插件 v{pv} · AstrBot {raw}（测过）")
    return item("core.version", "版本", "warn", "没测过的 AstrBot 版本", now=f"AstrBot {raw}（测过的是 {TESTED_TEXT}）",
                why="照样按能力检测跑，拿不到的接口退回旧做法；补回停了、认不出模型出错的话，先看这一页「能力」那几行",
                fix=f"换回 {TESTED_TEXT}，或者等本插件更新")


def r_platform(i):
    q = i.get("qq") or {}
    loaded = list(q.get("loaded") or [])
    configured = list(q.get("configured") or [])
    if loaded:
        names = "、".join(_s(p.get("pid"), 24) for p in loaded[:4])
        return item("qq.platform", "QQ", "ok", "QQ（aiocqhttp）平台", now=f"{len(loaded)} 个：{names}")
    if not q.get("ready"):
        return item("qq.platform", "QQ", "skip", "QQ 平台还没加载", now="开机时插件比平台先加载：平台加载出来以后再查")
    if configured:
        return item("qq.platform", "QQ", "error", "QQ 平台没加载出来", now=f"配置里有 {len(configured)} 个 aiocqhttp 平台，但一个都没起来",
                    why="掉线补回只认 QQ（aiocqhttp）：平台没起来就一条都补不了", fix="看 AstrBot 日志里这个平台为什么没起来（端口被占、配置写错）",
                    where=where_astr("platform"), ref="astrbot:platform")
    return item("qq.platform", "QQ", "error", "没有 QQ（aiocqhttp）平台", now="AstrBot 里没有开着的 aiocqhttp 平台",
                why="掉线补回只支持 QQ（NapCat 这类 OneBot v11 协议端）：别的平台一条都补不了",
                fix="在「机器人」里加一个 aiocqhttp（OneBot v11）平台，用反向 WebSocket 连上 NapCat",
                where=where_astr("platform"), ref="astrbot:platform")


def r_connected(i):
    q = i.get("qq") or {}
    loaded = list(q.get("loaded") or [])
    if not loaded:
        return None  # 平台那一项已经说了
    up = [p for p in loaded if p.get("conn") is True]
    down = [p for p in loaded if p.get("conn") is False]
    booting = bool(q.get("booting"))
    where = where_astr("platform")
    fix = "看 NapCat 开着没有、反向 WebSocket 的地址和端口跟「机器人」里填的一样不一样"
    why = "连不上就收不到消息、也翻不了聊天记录；连上以后照补（还按「最长补多久以前的」算，太久以前的不补）"

    def names(ps):
        return "、".join(_s(p.get("pid"), 24) for p in ps[:4])

    if down and not up:
        if booting:
            return item("qq.connected", "QQ", "skip", "QQ 还没连上", now="刚开机，还在等 NapCat 连过来")
        return item("qq.connected", "QQ", "error", "QQ 没连上", now=f"{names(down)}：现问 get_login_info 问不通", why=why, fix=fix,
                    where=where, ref="astrbot:platform")
    if down:
        return item("qq.connected", "QQ", "warn", "有的 QQ 平台没连上", now=f"没连上：{names(down)}；连着：{names(up)}", why=why, fix=fix,
                    where=where, ref="astrbot:platform")
    if not up:
        return item("qq.connected", "QQ", "skip", "还不知道 QQ 连没连上", now="这次运行里还没收到过 NapCat 的东西（发一条消息、或者发 /补回 体检 现问一次）")
    seen = [p.get("seen_ago") for p in up if p.get("seen_ago") is not None]
    tail = f"（{_ago_text(min(seen))}收到过 NapCat 的东西）" if seen else ""
    return item("qq.connected", "QQ", "ok", "QQ 已连上", now=f"{names(up)}{tail}")


def r_selftest(i):
    """协议端自检（每个平台最近一次的结果）"""
    probes = [p for p in (i.get("probes") or []) if isinstance(p, dict)]
    q = i.get("qq") or {}
    loaded = list(q.get("loaded") or [])
    if not probes:
        if not loaded:
            return None
        if i.get("probe_running"):
            return item("qq.selftest", "QQ", "skip", "协议端自检正在跑", now="过一会儿再发 /补回 体检 看结果")
        if not any(p.get("hooked") for p in loaded):
            return item("qq.selftest", "QQ", "skip", "协议端自检没跑", now="还没挂上 NapCat 的元事件：认不出「QQ 连上了」这一刻")
        return item("qq.selftest", "QQ", "skip", "协议端自检还没跑", now="QQ 连上以后自动跑一次（get_version_info、最近会话、翻一条聊天记录）")
    out = []
    many = len(probes) > 1
    for r in probes:
        pid = _s(r.get("pid"), 24)
        line = probe_line(r)
        tag = f"（平台 {pid}）" if many else ""
        why_of = r.get("why") if isinstance(r.get("why"), dict) else {}
        iid = "qq.selftest" + (f".{pid}" if many else "")
        where = where_astr("platform")
        if r.get("group") is False and r.get("friend") is False:
            out.append(item(iid, "QQ", "error", "翻不了聊天记录" + tag, now=line,
                            why="掉线那段一条都补不了（模型出错没回上的照补：那一路不翻记录）",
                            fix="换一个有 get_group_msg_history / get_friend_msg_history 的协议端（NapCat、Lagrange），或者升级它",
                            where=where))
        elif r.get("group") is False or r.get("friend") is False:
            kind = "群聊" if r.get("group") is False else "私聊"
            key = "group" if r.get("group") is False else "friend"
            detail = _s(why_of.get(key), 40)
            out.append(item(iid, "QQ", "warn", f"翻不了{kind}记录" + tag, now=line + (f"（{detail}）" if detail else ""),
                            why=f"掉线那段{kind}里找它的不补（另一种照补）", fix="升级协议端；NapCat 两种都有", where=where))
        elif r.get("recent") is False:
            out.append(item(iid, "QQ", "warn", "问不到最近会话" + tag, now=line,
                            why="补的时候改看本插件自己记的对话（装上以后、在线时有人说过话的），可能漏几个",
                            fix="升级协议端（NapCat 有 get_recent_contact）", where=where))
        else:
            note = ""
            if r.get("group") is None or r.get("friend") is None:
                note = "（「?」= 还没有那种对话可以试，有了下次连上再试）"
            if r.get("meta") is None:
                note += "（断线识别「?」= 60 秒里没收到 NapCat 的心跳：没开心跳的话，断开又连上时的「连上」事件照样认得出）"
            out.append(item(iid, "QQ", "ok", "协议端自检" + tag, now=line + note))
    return out


def r_enabled(i):
    c = i.get("conf") or {}
    if c.get("enabled", True):
        return item("core.enabled", "本插件设置", "ok", "总开关", now="开着")
    return item("core.enabled", "本插件设置", "warn", "总开关关着", now="关", why="AstrBot 重启、QQ 掉线、模型出错时没回上的话都不补",
                fix="要补就打开", where=where_plugin("enabled"), ref="plugin:enabled")


def r_sessions(i):
    """会话开关（4.30 的会话覆盖 / 4.29.4 的会话管理）：最近说过话的几个会话里，有没有单独关了本插件 / AI / 整个会话的（只是告诉一声）"""
    s = i.get("sessions") or {}
    checked = int(_f(s.get("checked")))
    off = [x for x in (s.get("off") or []) if isinstance(x, dict)]
    if checked <= 0:
        return item("core.sessions", "AstrBot 设置", "skip", "会话开关", now="还没有说过话的会话可以查")
    v430 = str((i.get("caps") or {}).get("session_switch") or "") == "4.30"
    where = (where_astr("session") + "：会话覆盖 disabled_plugins / provider_settings.enable / platform_settings.id_blacklist" if v430
             else where_astr("session") + "：会话管理（session_plugin_config / session_service_config）")
    # 复查（11-27）：开着会话隔离时群里一人一个会话（「QQ号_群号」）：按人关掉的这里只查得到出现过的那几个人；补回之前照样按人再查一次
    iso = "；开着会话隔离：按人关掉的这里列不全（补回之前会按人再查一次）" if s.get("isolated") else ""
    if not off:
        return item("core.sessions", "AstrBot 设置", "ok", "会话开关", now=f"最近说过话的 {checked} 个会话里，没有单独关掉本插件 / AI 的{iso}")
    g = [x for x in off if str(x.get("scope") or "").startswith("group:")]
    out = [item("core.sessions", "AstrBot 设置", "ok", "有会话单独关了本插件 / AI",
                now=f"{len(off)} 个（群 {len(g)} 个、私聊 {len(off) - len(g)} 个）：这些会话里不补{iso}",
                why="这是在 AstrBot 里按会话关的，本插件照着让路（不替你改）", fix="要补：把那个会话的开关打开", where=where)]
    for x in g[:20]:
        out.append(item(f"core.sessions.{_s(x.get('scope'), 40)}", "AstrBot 设置", "ok", f"本群：{_s(x.get('why'), 30) or '关了'}",
                        now="本群掉线、出错没回上的都不补", why="这是在 AstrBot 里按会话关的，本插件照着让路", fix="要补：把本群的这个开关打开",
                        where=where, scope=str(x.get("scope"))))
    return out


def r_busy(i):
    how = str(i.get("busy_probe") or "")
    if how.startswith("4.30"):
        return item("caps.busy", "能力", "ok", "查「这个会话是不是正在回」", now="4.30：读各个 runtime 的 active_turn（内部接口）")
    if how.startswith("4.29.4"):
        return item("caps.busy", "能力", "ok", "查「这个会话是不是正在回」", now="4.29.4：读 _ACTIVE_AGENT_RUNNERS（内部接口）")
    return item("caps.busy", "能力", "error", "补回停了：查不到会话是不是正在回",
                now="4.30 的 active_turn、4.29.4 的 _ACTIVE_AGENT_RUNNERS 都拿不到",
                why="补回之前要先确认这个会话不在回（4.30 会把补回那一轮并进正在跑的那一轮、拼好的事实段丢掉）：查不到就一律不发起，"
                    "掉线那段、模型出错的都只放进延后",
                fix=f"AstrBot 的内部结构多半改了：先换回测过的版本（{TESTED_TEXT}），或者等本插件更新")


def r_errors(i):
    c = i.get("caps") or {}
    if str(c.get("error_path") or "") == "4.30":
        return item("caps.errors", "能力", "ok", "认「模型出错没回上」", now="4.30：on_agent_done 看 run_end_reason（不靠报错文字）")
    return item("caps.errors", "能力", "ok", "认「模型出错没回上」",
                now="4.29.4：发送前认报错文字（先比人格自定义的报错文案，再看「LLM 响应错误: 」开头）+ on_agent_done 兜 runner 抛异常；"
                    "请求还没发出去就失败（这个会话没配对话模型）时 AstrBot 直接发报错、钩子拦不住：补回之前先看这个会话有没有对话模型，没有就先延后")


def r_provider(i):
    """4.29.4（复查 11-27）：默认会话拿不到对话模型 → 补回那一轮会被 AstrBot 直接回一句「未找到任何对话模型」（发送前钩子拦不住）：
    补回先延后。4.30 / 拿不准（None）→ 不写这一项"""
    has = i.get("provider")
    if has is None or str((i.get("caps") or {}).get("error_path") or "") == "4.30":
        return None
    if has:
        return item("caps.provider", "能力", "ok", "对话模型", now="默认会话拿得到对话模型")
    return item("caps.provider", "能力", "warn", "拿不到对话模型", now="默认会话没有可用的对话模型",
                why="这时补回那一轮 AstrBot 会直接回一句报错（发送前钩子拦不住）：本插件先把要补的放进延后，配好了再补",
                fix="在 AstrBot 里配一个对话模型（提供商）")


def r_tts(i):
    """语音回复（复查 11-27）：AstrBot 在所有发送前钩子跑完以后才把字转成语音（result_decorate），本插件加的 @ / 引用会剩下来单独发成
    一条只有「@某人」的空消息 → 开着时补回那一轮不 @、不引用（只是告诉一声：正常）。关着 → 不写这一项"""
    ps = _profiles(i)
    many = len(ps) > 1
    out = []
    for n, (name, cfg) in enumerate(ps, 1):
        if not _truthy(_get(cfg, "provider_tts_settings.enable", False)):
            continue
        out.append(item("astr.tts" + (f".{n}" if many else ""), "AstrBot 设置", "ok",
                        "TTS 开着：补回那一轮不 @、不引用" + _profile_tag(name, many), now="开（语音回复）",
                        why="AstrBot 把字转成语音以后，@ 和引用会剩下来单独发成一条空消息：所以补回那一轮不加",
                        where=where_astr("provider_tts_settings.enable"), ref="astrbot:provider_tts_settings.enable"))
    return out or None


def r_temp(i):
    c = i.get("caps") or {}
    if c.get("temp_part"):
        return item("caps.temp_part", "能力", "ok", "本轮临时段", now="有：补回那一轮的事实段放临时段，不进对话记录")
    return item("caps.temp_part", "能力", "warn", "拿不到本轮临时段", now="AstrBot 的 TextPart 导入不了",
                why="补回那一轮不加事实段（照样补，模型只看到合成的那条，不知道是掉线时发的）",
                fix=f"换回测过的 AstrBot 版本（{TESTED_TEXT}）")


def r_web(i):
    if i.get("web"):
        return item("caps.web", "能力", "ok", "面板接口", now="有：插件页「panel」能看")
    return item("caps.web", "能力", "skip", "没有面板接口", now="这个 AstrBot 没有 astrbot.api.web：不开面板（/补回、/补回 体检 照样能看）")


def r_meta(i):
    q = i.get("qq") or {}
    loaded = list(q.get("loaded") or [])
    if not loaded:
        return None
    if any(p.get("hooked") for p in loaded) or i.get("hooked"):
        return item("caps.meta", "能力", "ok", "认得出 NapCat 断开又连上", now="挂上了 NapCat 的元事件（连上 / 心跳）")
    return item("caps.meta", "能力", "warn", "认不出 NapCat 断开又连上", now="挂不上 aiocqhttp 的元事件",
                why="NapCat 断开又连上、AstrBot 没重启的那种掉线认不出、不补（重启那种照补）",
                fix="看日志里「挂不上 NapCat 的连上 / 心跳事件」那一行；重启 AstrBot 再看")


def _profiles(i):
    ps = [(str(n or ""), c if hasattr(c, "get") else {}) for n, c in (i.get("profiles") or [])]
    return ps or [("默认", {})]


def r_streaming(i):
    ps = _profiles(i)
    many = len(ps) > 1
    v430 = str((i.get("caps") or {}).get("error_path") or "") == "4.30"
    out = []
    for n, (name, cfg) in enumerate(ps, 1):
        if not fk.streaming_on(_get(cfg, "provider_settings", {}) or {}):
            continue
        why = ("补回那一轮本插件照样按非流式发（@ 得上人、「这期间回过就不发」拦得住）；真人那一轮「回过他了」改在模型回完那一步记"
               "（发完那一步可能不来）" if v430 else
               "补回那一轮本插件照样按非流式发；但真人那一轮的报错会混在流里直接发出去，认不出「模型出错没回上」，那一轮就不补了")
        out.append(item("astr.streaming" + (f".{n}" if many else ""), "AstrBot 设置", "warn",
                        "「流式输出」开着" + _profile_tag(name, many), now="开（QQ 上按「实时分段回复」边生成边发）", why=why,
                        fix="关掉；或者把「不支持流式回复的平台」选成「关闭流式回复」",
                        where=where_astr("provider_settings.streaming_response"), ref="astrbot:provider_settings.streaming_response"))
    return out or item("astr.streaming", "AstrBot 设置", "ok", "「流式输出」", now="关着（或者 QQ 上选了「关闭流式回复」）")


def r_mention(i):
    ps = _profiles(i)
    many = len(ps) > 1
    out = []
    for n, (name, cfg) in enumerate(ps, 1):
        if not _truthy(_get(cfg, "platform_settings.reply_with_mention", False)):
            continue
        out.append(item("astr.mention" + (f".{n}" if many else ""), "AstrBot 设置", "warn",
                        "「回复时 @ 发送人」开着" + _profile_tag(name, many), now="开",
                        why="AstrBot 每句回复都 @ 人：补回那一轮本插件就不再另加 @（不会 @ 两次），可在线时每句也都 @，群里显得吵",
                        fix="关掉：补回那一轮本插件自己 @ 他，在线时不 @", where=where_astr("platform_settings.reply_with_mention"),
                        ref="astrbot:platform_settings.reply_with_mention"))
    return out or item("astr.mention", "AstrBot 设置", "ok", "「回复时 @ 发送人」", now="关着（补回那一轮本插件自己 @ 他）")


def r_wake_empty(i):
    ps = _profiles(i)
    many = len(ps) > 1
    out = []
    for n, (name, cfg) in enumerate(ps, 1):
        wp = _get(cfg, "wake_prefix", [])
        wl = wp if isinstance(wp, (list, tuple)) else [wp]
        if not any(not str(x if x is not None else "").strip() for x in wl):
            continue
        out.append(item("astr.wake_empty" + (f".{n}" if many else ""), "AstrBot 设置", "warn",
                        "「唤醒词」里有空的" + _profile_tag(name, many), now="有一项是空的：每条消息都算叫它",
                        why="AstrBot 会接群里的每一句；补回只补冲它说的（@ / 引用 / 叫名字），群友之间的话不补，跟在线时对不上",
                        fix="把空的那一项删掉", where=where_astr("wake_prefix"), ref="astrbot:wake_prefix"))
    return out or item("astr.wake_empty", "AstrBot 设置", "ok", "「唤醒词」", now="没有空的")


def r_provider_wake(i):
    ps = _profiles(i)
    many = len(ps) > 1
    out = []
    for n, (name, cfg) in enumerate(ps, 1):
        pw = str(_get(cfg, "provider_settings.wake_prefix", "") or "").strip()
        if not pw:
            continue
        out.append(item("astr.provider_wake" + (f".{n}" if many else ""), "AstrBot 设置", "warn",
                        "「额外唤醒前缀」填了" + _profile_tag(name, many), now=f"填的是「{_s(pw, 8)}」",
                        why="消息开头没有这个前缀，AstrBot 不叫模型：补回的那条照原话合成，开头多半没有它，补了也白补（45 秒没进模型就算处理过）",
                        fix="清空", where=where_astr("provider_settings.wake_prefix"), ref="astrbot:provider_settings.wake_prefix"))
    return out or item("astr.provider_wake", "AstrBot 设置", "ok", "「额外唤醒前缀」", now="没填")


def r_admins(i):
    n = int(_f(i.get("admins")))
    if n > 0:
        return item("astr.admins", "AstrBot 设置", "ok", "AstrBot 管理员", now=f"admins_id 里有 {n} 个数字 QQ",
                    why="他们能用 /补回 现在、/补回 演习，私聊里 /补回 看全部")
    return item("astr.admins", "AstrBot 设置", "ok", "admins_id 里没有数字 QQ", now="只有默认的 astrbot（不是 QQ 号）",
                why="这时没人能用 /补回 现在、/补回 演习；群主、群管理员照样能在本群看体检",
                fix="要用的话：填上你的 QQ 号", where=where_astr("admins_id"), ref="astrbot:admins_id")


def r_history(i):
    ps = _profiles(i)
    on = any(_truthy(_get(cfg, "provider_ltm_settings.group_message_history_enable", False)) for _, cfg in ps)
    return item("astr.history", "AstrBot 设置", "ok", "「持久化群聊消息记录」",
                now=("开着：AstrBot 自己存了一份群聊记录（这一版补回还是翻 NapCat 的聊天记录，没用它）" if on
                     else "关着：不影响（补回翻的是 NapCat 的聊天记录）"),
                where=where_astr("provider_ltm_settings.group_message_history_enable"),
                ref="astrbot:provider_ltm_settings.group_message_history_enable")


def r_names(i):
    c = i.get("conf") or {}
    names = [str(n).strip() for n in (c.get("names") or []) if str(n or "").strip()]
    good = [n for n in names if len(n) >= 2]
    wake = int(_f(i.get("wake_words")))
    if good:
        return item("conf.names", "本插件设置", "ok", "它的名字", now=f"填了 {len(good)} 个")
    if wake > 0:
        # 复查（11-27）：唤醒词只在一句话开头才算叫它（跟 AstrBot 一样）；话里别处提到不算
        return item("conf.names", "本插件设置", "ok", "它的名字",
                    now=f"没填；以唤醒词（{wake} 个不是符号的）开头的也算叫它，话里别处提到不算（想让任意位置叫它都算：填上）")
    if c.get("nick_counts"):
        return item("conf.names", "本插件设置", "ok", "它的名字", now="没填；开着「QQ 昵称也算「叫它名字」」")
    now = "填的都只有 1 个字（太容易误认，不算）" if names else "没填"
    return item("conf.names", "本插件设置", "warn", "它的名字没填", now=now, why="群里只叫名字、没 @ 它的不补（只认 @ 和引用）",
                fix="填上它在群里的名字 / 外号（至少 2 个字）", where=where_plugin("names"), ref="plugin:names")


def r_clamp(i, clamp=None, defaults=None):
    """数字项填得超出代码里的范围（core/conf.py 的 CLAMP：滑块只管界面，保存时不校验）→ 按边界算；写坏了 → 按默认"""
    clamp = clamp or CLAMP
    defaults = defaults or DEFAULTS
    raw = i.get("raw_conf") or {}
    out = []
    for k, (lo, hi) in clamp.items():
        if not hasattr(raw, "get") or k not in raw or raw.get(k) is None or raw.get(k) == "":
            continue
        v = raw.get(k)
        try:
            x = float(v)
            bad = x != x
        except (TypeError, ValueError):
            x, bad = None, True
        if bad:
            now = f"写成了「{_s(v, 8)}」：按默认 {_val_text(k, defaults.get(k, lo))} 算"
        elif x < lo or x > hi:
            now = f"填的 {_val_text(k, x)}，超出 {_val_text(k, lo)}～{_val_text(k, hi)}：按 {_val_text(k, min(hi, max(lo, x)))} 算"
        else:
            continue
        out.append(item(f"conf.clamp.{k}", "本插件设置", "warn", f"「{NAMES.get(k, k)}」填得不对", now=now,
                        why="配置页的滑块只管界面、保存时不校验：代码里照这个范围夹住，实际按夹过的值算",
                        fix="改成范围里的数", where=where_plugin(k), ref=f"plugin:{k}"))
    return out or item("conf.clamp", "本插件设置", "ok", "数字项", now="都在范围里")


DEFAULTS = {"max_age_min": 120, "max_lines": 5, "gap_sec": 5, "max_convs": 10, "group_after_lines": 6, "media_max": 2}


def _val_text(k, x) -> str:
    """数字项的值写给人看：分钟数写成「2 小时」「7 天」（不出现 5 位以上的数字：日志兜底会把它换成 [号]）；别的照写"""
    x = _f(x)
    if k == "max_age_min":
        return span_text(max(0.0, x) * 60) if x >= 1 else f"{x:g} 分钟"
    if abs(x) >= 10000:
        return fk.fmt_count(x)
    return f"{int(x)}" if float(x).is_integer() else f"{x:g}"


def r_notify(i):
    c = i.get("conf") or {}
    n = int(_f(i.get("admins")))
    if not c.get("notify_admin"):
        return item("conf.notify", "本插件设置", "ok", "掉线后私聊告诉管理员", now="关着（默认）")
    if n > 0:
        return item("conf.notify", "本插件设置", "ok", "掉线后私聊告诉管理员", now=f"开着：私聊 {n} 个管理员",
                    why="得是它的 QQ 好友；不是好友 QQ 会拒收，这时只记一条日志")
    return item("conf.notify", "本插件设置", "warn", "开着「掉线后私聊告诉管理员」，可是没有数字 QQ", now="admins_id 里只有默认的 astrbot",
                why="一条都发不出去（只在日志里说一句）",
                fix="在 AstrBot 的「管理员 ID」里填你的 QQ 号（得是它的好友）；不要通知就关掉：" + where_plugin("notify_admin"),
                where=where_astr("admins_id"), ref="astrbot:admins_id")


def r_react(i):
    c = i.get("conf") or {}
    if not c.get("react_skipped"):
        return item("conf.react", "本插件设置", "ok", "没补的贴个表情", now="关着（默认）")
    where, ref = where_plugin("react_skipped"), "plugin:react_skipped"
    if i.get("react_dead"):
        return item("conf.react", "本插件设置", "warn", "贴表情的接口报过错", now="这次运行里 set_msg_emoji_like 报过错：不再贴，重启插件再试",
                    why="多半不是 NapCat（别的协议端没有这个接口）", fix="用 NapCat；或者关掉这一项", where=where, ref=ref)
    apps = [str(p.get("app") or "") for p in (i.get("probes") or []) if isinstance(p, dict) and p.get("app")]
    if apps and not any(a.lower() == "napcat" for a in apps):
        return item("conf.react", "本插件设置", "warn", "协议端不是 NapCat，贴不上表情", now=f"协议端：{_s(apps[0], 20)}",
                    why="只有 NapCat 有 set_msg_emoji_like：报一次错这次运行就不再贴", fix="用 NapCat；或者关掉这一项", where=where, ref=ref)
    return item("conf.react", "本插件设置", "ok", "没补的贴个表情", now="开着：用 NapCat 的 set_msg_emoji_like（每天最多 30 个；别的协议端没有这个接口）")


def r_cost(i):
    cnt = i.get("counts") or {}
    n = int(_f(cnt.get("replays")))
    return item("cost.today", "花费", "ok", "花费", now=f"默认不额外调模型；今天补了 {fk.fmt_count(n)} 轮",
                why="补回那一轮用这个会话的对话模型，跟在线时回一句一样；贴表情、私聊通知管理员都不调模型")


def r_store(i):
    st = i.get("store") or {}
    lf = str(st.get("loaded_from") or "")
    last = st.get("last_ago")
    where = "data/plugin_data/astrbot_plugin_fatfish_catchup/state.json"
    if st.get("readonly"):
        return item("store.health", "存档", "error", "存档读不了，这次运行不写盘", now=_s(st.get("health"), 80) or "读不了",
                    why="重启以后这次补过的会再补一遍、掉线那段认不准", fix="看是不是杀毒 / 同步盘 / 备份软件占着这个文件；解除以后重启插件",
                    where=where)
    if lf == "broken":
        return item("store.health", "存档", "error", "存档坏了，从空的开始", now="坏的那份改名成 .broken 留着，备份也读不了",
                    why="以前记的「收到过 / 补过」都没了：这次开机当成刚装好，重启那段不补（宁少勿重）", fix="不用管，接着用就好；要补就 AstrBot 管理员发 /补回 现在",
                    where=where)
    if lf.startswith("backup:"):
        return item("store.health", "存档", "warn", "存档坏了，用了备份", now="已用 backups 里最近的一份恢复，坏的那份改名成 .broken 留着",
                    why="备份里的「收到过 / 补过」不全（最多差一天）：这次开机重启那段不补（宁少勿重）", fix="不用管；要补就 AstrBot 管理员发 /补回 现在",
                    where=where)
    if st.get("dirty") and last is not None and _f(last) > 120:
        return item("store.health", "存档", "warn", "存档好一会儿没写进去了", now=f"最近一次写盘：{_ago_text(last)}",
                    why="多半写不了盘：重启以后补过的可能再补一遍", fix="看 data 目录能不能写、磁盘满没满", where=where)
    return item("store.health", "存档", "ok", "存档", now=f"能读能写；最近一次写盘：{_ago_text(last)}")


def r_tz(i):
    c = i.get("clock") or {}
    doc = str(c.get("doctor") or "")
    label = str(c.get("label") or "北京时间")
    name = str(c.get("name") or "")
    if doc:
        return item("tz.clock", "时区", "warn", "时区退回了", now=_s(doc, 120),
                    why="日志、/补回 里的几点，每天的名额按它算；跟 AstrBot 给模型的「现在」可能差几个小时",
                    fix="填对 AstrBot 的时区（比如 Asia/Shanghai）；Windows 上要装 tzdata", where=where_astr("timezone"), ref="astrbot:timezone")
    return item("tz.clock", "时区", "ok", "时区", now=f"按{label}算" + (f"（AstrBot 配置的 {_s(name, 30)}）" if name and name != label else ""))


def r_aiguard(i):
    if (i.get("family") or {}).get("aiguard"):
        return item("yield.aiguard", "让路", "ok", "装了认 AI", now="别家 AI 发的不补（问认 AI 的公开方法 is_bot）")
    return item("yield.aiguard", "让路", "skip", "没装认 AI", now="别家 AI @ 它的也补（只挡「不补这些 QQ 号」里填的）",
                fix="装「鱼力max · 认 AI」；或者把别的机器人的 QQ 号填进「不补这些 QQ 号」", where=where_plugin("skip_ids"), ref="plugin:skip_ids")


def r_groupadmin(i):
    if (i.get("family") or {}).get("groupadmin"):
        return item("yield.groupadmin", "让路", "ok", "装了群管说了算", now="补之前问它：静音 / 禁言时先放进延后，解除了再补")
    return item("yield.groupadmin", "让路", "skip", "没装群管说了算",
                now="群里补之前自己查一次禁言（get_group_member_info / get_group_info，缓存 5 分钟；查不到当没禁言）")


def r_yields(i):
    """让路表（core/yields.py）里检测到的别家插件 / 兄弟插件（认 AI、群管说了算另有一项）"""
    out = []
    for r in i.get("yields") or []:
        if not isinstance(r, dict) or r.get("id") in ("aiguard", "groupadmin") or r.get("kind") == "astrbot":
            continue
        st = yield_level(r)
        out.append(item(f"yield.{_s(r.get('id'), 24)}", "让路", st, f"装了{_s(r.get('name'), 30)}", now=_s(r.get("what"), 160),
                        why=_s(r.get("why"), 120), fix=_s(r.get("fix"), 120)))
    return out or None


def r_queue(i):
    cnt = i.get("counts") or {}
    d, o, f = int(_f(cnt.get("deferred"))), int(_f(cnt.get("owed"))), int(_f(cnt.get("failed")))
    if not (d or o or f):
        return item("state.queue", "补回情况", "ok", "补回情况", now="现在没有延后、欠着、等着补的")
    bits = []
    if d:
        why = cnt.get("deferred_why") if isinstance(cnt.get("deferred_why"), dict) else {}
        top = "、".join(f"{_s(k, 30)} {int(_f(v))} 条" for k, v in sorted(why.items(), key=lambda kv: -_f(kv[1]))[:3])
        bits.append(f"延后 {d} 条" + (f"（{top}）" if top else ""))
    if o:
        bits.append(f"欠着 {o} 笔" + (f"（{int(_f(cnt.get('owed_never')))} 笔是 QQ 一直没连上）" if _f(cnt.get("owed_never")) else ""))
    if f:
        bits.append(f"模型出错等着补 {f} 条")
    return item("state.queue", "补回情况", "ok", "补回情况", now=" · ".join(bits),
                why="延后的放行了再补、欠着的连上了 / 拿得到记录了接着补、模型出错的那个会话好了再补；都还按原消息的时间算「最长补多久以前的」")


# (id, 分组, 查不了时的标题, 函数)：顺序就是面板里同一种状态的顺序
RULES = (
    ("core.version", "版本", "AstrBot 版本", r_version),
    ("qq.platform", "QQ", "QQ（aiocqhttp）平台", r_platform),
    ("qq.connected", "QQ", "QQ 连没连上", r_connected),
    ("qq.selftest", "QQ", "协议端自检", r_selftest),
    ("caps.busy", "能力", "查「这个会话是不是正在回」", r_busy),
    ("caps.errors", "能力", "认「模型出错没回上」", r_errors),
    ("caps.temp_part", "能力", "本轮临时段", r_temp),
    ("caps.meta", "能力", "认 NapCat 断开又连上", r_meta),
    ("caps.provider", "能力", "对话模型", r_provider),
    ("caps.web", "能力", "面板接口", r_web),
    ("core.enabled", "本插件设置", "总开关", r_enabled),
    ("conf.names", "本插件设置", "它的名字", r_names),
    ("conf.clamp", "本插件设置", "数字项", r_clamp),
    ("conf.notify", "本插件设置", "掉线后私聊告诉管理员", r_notify),
    ("conf.react", "本插件设置", "没补的贴个表情", r_react),
    ("astr.streaming", "AstrBot 设置", "「流式输出」", r_streaming),
    ("astr.mention", "AstrBot 设置", "「回复时 @ 发送人」", r_mention),
    ("astr.tts", "AstrBot 设置", "语音回复（TTS）", r_tts),
    ("astr.wake_empty", "AstrBot 设置", "「唤醒词」", r_wake_empty),
    ("astr.provider_wake", "AstrBot 设置", "「额外唤醒前缀」", r_provider_wake),
    ("astr.admins", "AstrBot 设置", "AstrBot 管理员", r_admins),
    ("astr.history", "AstrBot 设置", "「持久化群聊消息记录」", r_history),
    ("core.sessions", "AstrBot 设置", "会话开关", r_sessions),
    ("cost.today", "花费", "花费", r_cost),
    ("store.health", "存档", "存档", r_store),
    ("tz.clock", "时区", "时区", r_tz),
    ("yield.aiguard", "让路", "认 AI", r_aiguard),
    ("yield.groupadmin", "让路", "群管说了算", r_groupadmin),
    ("yield.rows", "让路", "让路表", r_yields),
    ("state.queue", "补回情况", "补回情况", r_queue),
)


def run_all(inp, rules=None) -> list:
    """跑全部规则 → [项]（规则的顺序）。单项抛异常 → 这一项 skip「这一项查不了：原因」，别的照跑"""
    inp = inp if isinstance(inp, dict) else {}
    out = []
    for rid, group, title, fn in (RULES if rules is None else rules):
        try:
            got = fn(inp)
        except Exception as e:  # noqa: BLE001  一项查不了不连累别的
            out.append(item(rid, group, "skip", title, now=f"这一项查不了：{_s(type(e).__name__ + ' ' + str(e), 60)}"))
            continue
        if got is None:
            continue
        for x in (got if isinstance(got, list) else [got]):
            if isinstance(x, dict):
                out.append(_clean(x))
    return out


def summarize(items) -> dict:
    s = {k: 0 for k in STATUSES}
    for x in items or ():
        st = x.get("status") if isinstance(x, dict) else ""
        if st in s:
            s[st] += 1
    return s


def report(inp, rules=None, now=None) -> dict:
    """体检结果（三.2 的结构）：项按 错误 → 警告 → 查不了 → 正常 排（同一种按规则的顺序）"""
    inp = inp if isinstance(inp, dict) else {}
    now = time.time() if now is None else float(now)
    items = run_all(inp, rules)
    items.sort(key=lambda x: ORDER.get(x["status"], 9))
    return {
        "plugin": PLUGIN, "name": NAME, "version": f"v{_s(inp.get('version') or '?', 16)}",
        "astrbot": _s(inp.get("astrbot") or "", 24), "at": int(now), "summary": summarize(items), "items": items,
        "web": bool(inp.get("web")), "probes": [probe_line(p, _s(p.get("pid"), 24) if len(inp.get("probes") or []) > 1 else "")
                                                 for p in (inp.get("probes") or []) if isinstance(p, dict)],
    }


def visible(items, scope=None) -> list:
    """按谁在看过滤：scope=None 全部（私聊里的 AstrBot 管理员、面板、日志）；"global" 只要全局项；"group:群#x" 全局项 + 本群的"""
    if scope is None:
        return list(items or [])
    out = []
    for x in items or ():
        sc = str(x.get("scope") or "global")
        if sc == "global" or (str(scope).startswith("group:") and sc == str(scope)):
            out.append(x)
    return out


def summary_text(s) -> str:
    """{error, warn, ok, skip} →「1 项错误、2 项警告、9 项正常」/「全过（9 项正常、2 项查不了）」"""
    e, w, o, k = (int(s.get(x) or 0) for x in ("error", "warn", "ok", "skip"))
    if not e and not w:
        return "全过（" + "、".join(x for x in (f"{o} 项正常", f"{k} 项查不了" if k else "") if x) + "）"
    parts = [f"{e} 项错误" if e else "", f"{w} 项警告" if w else "", f"{o} 项正常"]
    return "、".join(x for x in parts if x)


def status_line(rep, scope=None, can_view=True) -> str:
    """/补回（看状态）第一行：「体检：1 项错误、2 项警告（发 /补回 体检 看）」/「体检：全过（发 /补回 体检 看）」。
    can_view=False（复查 11-27：发 /补回 的人自己看不了体检，比如私聊里的普通人）：括号里写「AstrBot 管理员、群主可看…」，不叫他去发了被拒"""
    hint = CMD_HINT if can_view else CMD_HINT_OTHERS
    items = visible((rep or {}).get("items") or [], scope)
    s = summarize(items)
    if not s["error"] and not s["warn"]:
        return f"体检：全过（{hint}）"
    parts = [f"{s['error']} 项错误" if s["error"] else "", f"{s['warn']} 项警告" if s["warn"] else ""]
    return "体检：" + "、".join(x for x in parts if x) + f"（{hint}）"


def fix_text(x) -> str:
    where, fix = str(x.get("where") or ""), str(x.get("fix") or "")
    if where and fix:
        return f"{where} → {fix}"
    return where or fix


def _short(x) -> str:
    t = str(x.get("title") or "")
    return t if len(t) <= 16 else t[:16] + "…"


def chat_text(rep, scope=None, limit=CHAT_MAX) -> str:
    """聊天里回的那段（三.3）：错误在前、最多列 limit 条，多的「还有 N 条，去面板看」；正常 / 查不了的各一行；不用 emoji"""
    rep = rep or {}
    items = visible(rep.get("items") or [], scope)
    s = summarize(items)
    head = f"{rep.get('name') or NAME} {rep.get('version') or ''} 体检（AstrBot {rep.get('astrbot') or '?'}）：{summary_text(s)}"
    probs = [x for x in items if x.get("status") in ("error", "warn")]
    probs.sort(key=lambda x: 0 if x.get("status") == "error" else 1)
    lines = [head]
    for n, x in enumerate(probs[: max(0, int(limit))], 1):
        lines.append(f"【{LABEL[x['status']]}】{n}. {x.get('title')}")
        if x.get("why"):
            lines.append(f"  影响：{x['why']}")
        fx = fix_text(x)
        if fx:
            lines.append(f"  改：{fx}")
    if len(probs) > limit:
        lines.append(f"还有 {len(probs) - limit} 条，去面板「体检」页看" if rep.get("web") else
                     f"还有 {len(probs) - limit} 条（私聊里的 AstrBot 管理员发 /补回 体检 看全部）")
    oks = [x for x in items if x.get("status") == "ok"]
    if oks:
        lines.append("正常：" + "、".join(_short(x) for x in oks[:5]) + ("……" if len(oks) > 5 else "") + f"（共 {len(oks)} 项）")
    skips = [x for x in items if x.get("status") == "skip"]
    if skips:
        lines.append("没装 / 查不了：" + "、".join(_short(x) for x in skips[:4]) + ("……" if len(skips) > 4 else "")
                     + f"（共 {len(skips)} 项，不算问题）")
    for p in rep.get("probes") or []:
        lines.append(f"协议端自检：{p}")
    lines.append("只读，没改任何设置。" + ("全部明细：面板「体检」页。" if rep.get("web") else ""))
    return "\n".join(fk.scrub_digits(x) for x in lines)


def log_lines(rep) -> list:
    """日志（开机那两次）：只记错误和警告（一条一行），外加一行汇总 → [(级别, 字)]。错误打 warning、警告打 info"""
    rep = rep or {}
    out = []
    for x in rep.get("items") or []:
        st = x.get("status")
        if st not in ("error", "warn"):
            continue
        s = f"体检【{LABEL[st]}】{x.get('title')}"
        if x.get("now"):
            s += f"（现在：{x['now']}）"
        if x.get("why"):
            s += f" —— {x['why']}"
        fx = fix_text(x)
        if fx:
            s += f" 改：{fx}"
        out.append(("warning" if st == "error" else "info", fk.scrub_digits(s)))
    s = summarize(rep.get("items") or [])
    out.append(("info", f"体检：{summary_text(s)}（只读；{CMD_HINT}明细）"))
    return out


# ───────── 二 协议端自检 ─────────
APPS = (("napcat", "NapCat"), ("lagrange", "Lagrange"), ("llonebot", "LLOneBot"), ("go-cqhttp", "go-cqhttp"), ("gocq", "go-cqhttp"),
        ("snowluma", "SnowLuma"), ("shamrock", "Shamrock"), ("luckylillia", "LuckyLilliaBot"))


def app_of(vi) -> tuple:
    """get_version_info 的结果 → (协议端名字, 版本)：「NapCat.Onebot」→「NapCat」；认不出 → ('', '')。长数字打掉、截短"""
    d = vi if isinstance(vi, dict) else {}
    if isinstance(d.get("data"), dict) and not d.get("app_name"):
        d = d["data"]
    name = str(d.get("app_name") or d.get("app") or d.get("impl") or "").strip()
    ver = str(d.get("app_version") or d.get("version") or "").strip()
    low = name.lower()
    for key, label in APPS:
        if key in low:
            name = label
            break
    return _s(name, 20), _s(ver, 16)


def pick_probe_targets(recent, own=()) -> tuple:
    """最近会话（get_recent_contact）+ 本插件自己记的对话（[(scene, 对方)]，新的在前）→ (最近一个群, 最近一个好友)；没有 → ''"""
    g = f = ""
    for c in recent or ():
        try:
            ct, peer = int(c.get("chatType") or 0), str(c.get("peerUin") or "")
        except (TypeError, ValueError, AttributeError):
            continue
        if not peer.isdigit():
            continue
        if ct == 2 and not g:
            g = peer
        elif ct == 1 and not f:
            f = peer
    for scene, peer in own or ():
        peer = str(peer or "")
        if not peer.isdigit():
            continue
        if scene == "group" and not g:
            g = peer
        elif scene == "private" and not f:
            f = peer
    return g, f


def probe_line(r, pid_text="") -> str:
    """一个平台的自检结果 →「最近会话 ✓ · 群记录 ✓ · 私聊记录 ✓ · 断线识别 ✓ · 协议端 NapCat 4.8」"""
    r = r if isinstance(r, dict) else {}
    app, ver = str(r.get("app") or ""), str(r.get("app_version") or "")
    why = r.get("why") if isinstance(r.get("why"), dict) else {}
    if app:
        tail = f"协议端 {app}" + (f" {ver}" if ver else "")
    elif why.get("app"):
        tail = "协议端 问不到"
    else:
        tail = "协议端 认不出"
    parts = [f"最近会话 {MARK.get(r.get('recent'), '?')}", f"群记录 {MARK.get(r.get('group'), '?')}",
             f"私聊记录 {MARK.get(r.get('friend'), '?')}", f"断线识别 {MARK.get(r.get('meta'), '?')}", tail]
    return fk.scrub_digits((f"{pid_text}：" if pid_text else "") + " · ".join(parts))


def probe_bad(r) -> bool:
    r = r if isinstance(r, dict) else {}
    return any(r.get(k) is False for k in ("recent", "group", "friend", "meta"))


def probe_log(r, pid_text="") -> str:
    """自检完写的那一行日志（问不通的那几样带上原因）"""
    r = r if isinstance(r, dict) else {}
    why = r.get("why") if isinstance(r.get("why"), dict) else {}
    s = f"协议端自检（平台 {pid_text}）：{probe_line(r)}" if pid_text else f"协议端自检：{probe_line(r)}"
    name = {"recent": "最近会话", "group": "群记录", "friend": "私聊记录", "meta": "断线识别"}
    bad = [f"{name[k]}：{_s(why.get(k), 40) or '问不通'}" for k in ("recent", "group", "friend", "meta") if r.get(k) is False]
    if bad:
        s += "（" + "；".join(bad) + "）"
    return fk.scrub_digits(s)


# ───────── 三 「哪里不对」表 ─────────
FAQ = [
    {
        "id": "nothing",
        "symptom": "装了没反应 / 掉线以后没补",
        "look": "发 /补回 体检：QQ 连没连上、协议端自检（翻得了聊天记录没有）；再发 /补回 看最近一次「没补」的原因。"
                "刚装好的那一次重启不补（那以前没记「收到过」，分不清哪些是当时就回过的）",
        "fix": [
            ("plugin:enabled", "确认开着"),
            ("plugin:max_age_min", "掉线比这还久的不补：要补更早的就调大"),
            ("", "想当场看效果：AstrBot 管理员发 /补回 演习 30（只读：不补、不发消息、不调模型）"),
        ],
    },
    {
        "id": "name",
        "symptom": "群里叫它名字、没 @ 它的没补",
        "look": "体检「它的名字没填」；/补回 的「没补」里有没有这一条",
        "fix": [
            ("plugin:names", "填上它在群里的名字 / 外号（至少 2 个字）"),
            ("plugin:nick_counts", "QQ 昵称也想算：打开" + ADV),
        ],
    },
    {
        "id": "flood",
        "symptom": "恢复以后一下补了好多 / 补了太久以前的",
        "look": "/补回：最近一次补了几个对话；「没补」里的「一次最多补几个对话」",
        "fix": [
            ("plugin:max_age_min", "调小"),
            ("plugin:max_convs", "调小" + ADV),
            ("plugin:gap_sec", "调大：补得慢一点、不刷屏" + ADV),
        ],
    },
    {
        "id": "model",
        "symptom": "模型挂了以后一直在补 / 不想补模型出错的",
        "look": "/补回 的「模型出错没回上、等着补的」",
        "fix": [
            ("plugin:model_fail", "不想补模型出错的：关掉"),
            ("plugin:model_fail_global", "只等各自的会话好了再补：关掉" + ADV),
        ],
    },
    {
        "id": "mention",
        "symptom": "在线时也每句都 @ 人 / 开着流式时模型出错的那几句没补",
        "look": "体检「回复时 @ 发送人」「流式输出」",
        "fix": [
            ("astrbot:platform_settings.reply_with_mention", "关掉：补回那一轮本插件自己 @ 他"),
            ("astrbot:provider_settings.streaming_response", "关掉；或者把「不支持流式回复的平台」选成「关闭流式回复」"),
        ],
    },
    {
        "id": "bots",
        "symptom": "别的机器人 @ 它的也补了 / 两个机器人聊起来",
        "look": "体检「没装认 AI」",
        "fix": [
            ("plugin:skip_ids", "填别的机器人的 QQ 号" + ADV),
            ("", "或者装「鱼力max · 认 AI」：它认出来的别家 AI 不补"),
        ],
    },
    {
        "id": "swallowed",
        "symptom": "补回的那句没发出来 / 只剩一个 @",
        "look": "日志里「被别的插件清空了」；体检「让路」那几行（装了输出增强）",
        "fix": [
            ("", "输出增强 →【消息拦截】的拦截词里删掉「抱歉」（还有「您好」「请稍后」）"),
        ],
    },
    {
        "id": "checkup",
        "symptom": "别的问题 / 不知道哪里不对",
        "look": "发 /补回 体检（群主、群管理员、AstrBot 管理员能看）：每一条都写了影响和去哪改",
        "fix": [
            ("", "照体检里的「改」去改；改完再发一次 /补回 体检"),
        ],
    },
]


def faq_refs() -> list:
    """表里引用的配置项（单测拿去对）"""
    return [r for e in FAQ for r, _ in e["fix"] if r]


def faq_rows() -> list:
    """给面板「哪里不对」：[{id, symptom, look, fix: [{ref, name, where, how}]}]"""
    out = []
    for e in FAQ:
        fx = []
        for ref, how in e["fix"]:
            name, where = ref_name(ref)
            fx.append({"ref": ref, "name": name, "where": where, "how": how})
        out.append({"id": e["id"], "symptom": e["symptom"], "look": e["look"], "fix": fx})
    return out


def faq_markdown() -> str:
    """README「常见问题」那张表（README 里原样放着这张：跟面板、体检同一份，tests/test_docs.py 对一字不差）。
    改哪项（统一做法六.1）：本插件的写「本插件配置 →「中文名」」（高级项的 how 里本来就带「（先打开「显示高级项」）」）；
    AstrBot 的设置写位置 + 键名（where_astr：「AstrBot 配置 → 平台与消息 → 基本 →「回复时 @ 发送人」（platform_settings.reply_with_mention）」）"""
    lines = ["| 症状 | 先看什么 | 改哪项 |", "|---|---|---|"]
    for e in faq_rows():
        fixes = []
        for f in e["fix"]:
            if not f["name"]:
                fixes.append(f["how"])
            elif str(f["ref"]).startswith("astrbot:"):
                fixes.append(f"{f['where']}：{f['how']}")
            else:
                fixes.append(f"本插件配置 →「{f['name']}」：{f['how']}")
        lines.append(f"| {e['symptom']} | {e['look']} | {'；'.join(fixes)} |")
    return "\n".join(lines)


# ───────── 四 演习 ─────────
DRILL_DEFAULT = 30


def drill_minutes(arg, max_age_min, default=DRILL_DEFAULT) -> tuple:
    """/补回 演习 [分钟] 的分钟数 → (分钟, 说明)。不给 = 30；夹到 [1, 最长补多久以前的]；不是数 → 按 30（说一声）"""
    s = str(arg or "").strip()
    hi = max(1, int(_f(max_age_min, default) or 1))
    note = ""
    m = re.match(r"^\d+(?:\.\d+)?", s)
    if not s:
        v = default
    elif m:
        v = int(float(m.group(0)))
    else:
        v, note = default, f"（「{_s(s, 8)}」不是分钟数：按 {default} 分钟算）"
    if v < 1:
        v, note = 1, "（至少看 1 分钟）"
    if v > hi:
        v, note = hi, f"（最多看「最长补多久以前的」那么久：按 {hi} 分钟算）"
    return v, note


def drill_text(minutes, span, total, shown, skipped, deferred=None, notes=(), *, hide="", left=None, note="", failed=0) -> str:
    """演习的回复（只有打过码的字和数）：
      minutes / span：看了最近几分钟、「13:30–14:00」；total：会补几个对话（全部的）；shown：[(打码的称呼, 几条)]（这个人该看的）；
      skipped：{原因: 条数}（全部的）；deferred：{原因: 几个对话}（会先延后的）；notes：备注（打码）；hide：「本群以外的不列」这种；
      left：今天还能演习几次；failed：模型出错等着补的（不在这次演习里）"""
    lines = [f"演习（只读：不补、不发消息、不调模型）：如果最近 {int(minutes)} 分钟" + (f"（{span}）" if span else "") + f"这段掉线了{note}"]
    if total:
        inner = "、".join(f"{w}（{n} 条）" for w, n in list(shown)[:10]) + (f" 等 {len(shown)} 个" if len(shown) > 10 else "")
        tail = "；".join(x for x in (inner, hide) if x)
        lines.append(f"会补 {int(total)} 个对话" + (f"：{tail}" if tail else ""))
    else:
        lines.append("会补 0 个对话（这段时间里没有冲它说、它又没回的）")
    sk = {k: v for k, v in (skipped or {}).items() if int(_f(v)) > 0}
    if sk:
        lines.append("不补：" + skipped_text(sk))
    dq = {k: v for k, v in (deferred or {}).items() if int(_f(v)) > 0}
    if dq:
        lines.append(f"其中会先延后 {sum(int(_f(v)) for v in dq.values())} 个对话（放行了再补）："
                     + "、".join(f"{k} {int(_f(v))} 个" for k, v in sorted(dq.items(), key=lambda kv: -_f(kv[1]))))
    ns = [x for x in dict.fromkeys(str(n) for n in notes or () if n)]
    if ns:
        lines.append("备注：" + "；".join(ns[:6]))
    if failed:
        lines.append(f"另外模型出错等着补的 {int(failed)} 条不在这次演习里（那个会话好了自己补）")
    if left is not None:
        lines.append(f"（今天还能演习 {max(0, int(left))} 次）")
    return "\n".join(fk.scrub_digits(x) for x in lines)


# ───────── 小工具：同一个群 N 秒只回一次 ─────────
class Throttle:
    """key → 上次放行的时间；every 秒里只放行一次（「/补回 体检」同一个群 30 秒只回一次）。只在内存里、有上限"""

    def __init__(self, every=CMD_EVERY, cap=500):
        self.every, self.cap, self.at = float(every), int(cap), {}

    def allow(self, key, now=None) -> bool:
        now = time.time() if now is None else float(now)
        last = self.at.get(key)
        if last is not None and now - last < self.every:
            return False
        self.at[key] = now
        if len(self.at) > self.cap:
            for k in sorted(self.at, key=self.at.get)[: len(self.at) - self.cap]:
                self.at.pop(k, None)
        return True

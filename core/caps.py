# -*- coding: utf-8 -*-
"""AstrBot 有什么、这一版各走哪一路（B3：catchup-02 / 11 / 19 + 统一做法一.5、八）。不 import AstrBot（内部模块按名字懒加载）；
fishkit 经 core/fk.py 拿。

一 「这个会话是不是正在回」（这一批只实现、只测解读；B4 发起补回之前用，B8 体检写走的哪一路）
  fishkit 1.1.1 只有 BusyTracker / steering_mode，没有统一做法第八节说的两条探测：在这里包一层（写进了 fishkit_requests：session_busy）。
  两条都是 AstrBot 的内部接口，getattr 包好、出错当拿不到：
    4.30：context.agent._runtimes（私有；AgentService 公开的只有 register_runtime / run_turn / close：agent_service.py:231-269）
          里每个 runtime 的 active_turn(umo)：主 runtime 读 _active_main（astr_agent_runtime/runtime.py:272-281；
          session.py:117-118 开跑时登记、:265-267 跑完摘掉）；基类的默认实现一律返回 None（agent/runtime.py:564）—— 不支持查，不算「闲」
    4.29.4：pipeline/process_stage/follow_up.py:12 的 _ACTIVE_AGENT_RUNNERS.get(umo)（agent_sub_stages/internal.py:329 登记、:480 摘掉）
  两条都拿不到 = 不知道 = 当正在回（默认安全：B4 不派发，B8 体检标红「补回停了」）。
  自己的信号另记：asking 里同一个 umo 的那几轮（进了模型、还没结果）、on_agent_begin / on_agent_done 维护的 BusyTracker
  （AstrBot 登记「正在跑」比 on_llm_request 晚：中间那一小段只有自己的信号看得到）。

二 会话开关（catchup-11）：补回之前跟着 AstrBot 自己的会话开关让路（fk.session_allows，need_llm=True）：
    4.30 读这个会话生效的配置（disabled_plugins / plugin_set / platform_settings.id_blacklist / provider_settings.enable）；
    4.29.4 读 sp 的 session_plugin_config / session_service_config；两版都看白名单。读不到一律当开着（只有明确关了才不补）。
  不加本插件自己的 skip_sessions（复核砍掉：跟 AstrBot 自带的会话级插件开关重复）。

三 临时段（统一做法一.1）：只用 TextPart(text=…).mark_as_temp()，拿不到这一轮就不加。不换成 fk.inject_facts（它拿不到临时段时会退回
  system_prompt：破坏提示词缓存）；永远不碰 req.contexts（两版都会把它写进历史）。

四 能力行：开机跑一次 fk.host_caps + 本插件自己的几行（临时段、正在回走哪一路、报错识别走哪一路、会话开关读哪、astrbot.api.web、
  NapCat 元事件挂没挂上、流式输出），存起来给体检（B8）、面板（B9）。只写事实和「拿不到退回什么」。
"""

import importlib
import time

from .fk import fk

BUSY, IDLE, UNKNOWN = "busy", "idle", "unknown"
FOLLOW_UP = "astrbot.core.pipeline.process_stage.follow_up"  # 4.29.4 的 _ACTIVE_AGENT_RUNNERS 在这里（4.30 这个模块还在，变量删了）
PROBE_UMO = "fatfish_probe:FriendMessage:0"  # 开机探一下走哪一路用的（不是真会话）
ASK_BUSY = 150  # asking 里的那一轮多久以内算「正在回」（跟 main.ASK_TIMEOUT 一样：再久就交给超时判断了）


def _get(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:  # noqa: BLE001  属性是 property 而且抛错
        return default


def follow_up_module():
    """4.29.4 的 follow_up 模块（AstrBot 自己早就导入过了，这里只是拿 sys.modules 里那份）；拿不到 → None"""
    try:
        return importlib.import_module(FOLLOW_UP)
    except Exception:  # noqa: BLE001
        return None


# ───────── 一 这个会话是不是正在回 ─────────
def _base_impl(rt) -> bool:
    """这个 runtime 的 active_turn 是不是基类 AgentRuntime 的默认实现（一律返回 None：不支持查）"""
    try:
        mro = type(rt).__mro__
    except Exception:  # noqa: BLE001
        return True
    for k in mro:
        if "active_turn" in vars(k):
            return k.__name__ == "AgentRuntime"
    return True


def probe_runtimes(context, umo) -> tuple:
    """4.30：context.agent._runtimes 里每个 runtime 的 active_turn(umo) → (busy / idle / unknown, 走的哪一路)。
    哪个 runtime 说有正在跑的一轮 = 忙；至少一个能查的 runtime 答了、都没有 = 闲；一个能查的都没有 / 都出错 = 不知道"""
    agent = _get(context, "agent")
    if agent is None:
        return UNKNOWN, ""
    rts = _get(agent, "_runtimes")
    try:
        items = list(rts.items())
    except Exception:  # noqa: BLE001
        return UNKNOWN, "4.30:没有 _runtimes"
    asked = []
    for name, rt in items:
        fn = _get(rt, "active_turn")
        if not callable(fn) or _base_impl(rt):
            continue
        try:
            turn = fn(umo)
        except Exception:  # noqa: BLE001
            continue
        if turn is not None:
            return BUSY, f"4.30:{name}.active_turn"
        asked.append(str(name))
    if asked:
        return IDLE, "4.30:" + ",".join(asked) + ".active_turn"
    return UNKNOWN, "4.30:active_turn 都拿不到"


def probe_runners(follow_up, umo) -> tuple:
    """4.29.4：follow_up._ACTIVE_AGENT_RUNNERS.get(umo) → (busy / idle / unknown, 走的哪一路)"""
    reg = _get(follow_up, "_ACTIVE_AGENT_RUNNERS")
    if reg is None or not hasattr(reg, "get"):
        return UNKNOWN, ""
    try:
        r = reg.get(umo)
    except Exception:  # noqa: BLE001
        return UNKNOWN, "4.29.4:_ACTIVE_AGENT_RUNNERS 读不了"
    return (BUSY if r is not None else IDLE), "4.29.4:_ACTIVE_AGENT_RUNNERS"


def host_busy(context, umo, *, follow_up=None) -> tuple:
    """AstrBot 自己说这个会话正在回没有 → (busy / idle / unknown, 走的哪一路)。先试 4.30 那条，答不了再试 4.29.4 那条。
    follow_up：测试里给假模块；False = 当没有这个模块；None = 去拿 AstrBot 的"""
    st, how = probe_runtimes(context, umo)
    if st != UNKNOWN:
        return st, how
    fu = follow_up if follow_up is not None else follow_up_module()
    st2, how2 = probe_runners(fu, umo)
    if st2 != UNKNOWN:
        return st2, how2
    return UNKNOWN, how or how2 or "两条都拿不到"


def asking_busy(asking, umo, now=None, ttl=ASK_BUSY) -> bool:
    """自己的信号：asking（进了模型、还没结果的那几轮）里有这个会话 ttl 秒以内的"""
    now = time.time() if now is None else float(now)
    try:
        recs = list((asking or {}).values())
    except Exception:  # noqa: BLE001
        return False
    for r in recs:
        if not isinstance(r, dict) or str(r.get("umo") or "") != str(umo or ""):
            continue
        try:
            t = float(r.get("t_req") or r.get("t") or 0)
        except (TypeError, ValueError):
            continue
        if now - t < ttl:
            return True
    return False


def session_busy(context, umo, *, asking=None, tracker=None, now=None, follow_up=None, ask_ttl=ASK_BUSY) -> dict:
    """这个会话是不是正在回 → {"state": busy / idle / unknown, "host": AstrBot 那条说的, "how": 走的哪一路, "own": "agent,asking" / ""}。
    AstrBot 说忙、或者自己的信号说忙 → busy；AstrBot 两条都拿不到（自己的也没说忙）→ unknown（= 当正在回）；都说闲 → idle"""
    host, how = host_busy(context, umo, follow_up=follow_up)
    own = []
    try:
        if tracker is not None and tracker.busy(umo, now):
            own.append("agent")
    except Exception:  # noqa: BLE001
        pass
    if asking_busy(asking, umo, now, ask_ttl):
        own.append("asking")
    if host == BUSY or own:
        state = BUSY
    elif host == UNKNOWN:
        state = UNKNOWN
    else:
        state = IDLE
    return {"state": state, "host": host, "how": how, "own": ",".join(own)}


def may_start(busy) -> bool:
    """B4 发起补回之前：只有确定「闲」才发起；正在回、不知道（两条探测都拿不到）都不发起（默认安全）"""
    st = busy.get("state") if isinstance(busy, dict) else busy
    return st == IDLE


# ───────── 二 会话开关 ─────────
GATE_OFF = "这个会话关了掉线补回"
GATE_AI = "这个会话关了 AI"
GATE_BLACK = "这个会话被 AstrBot 拉黑了"
GATE_WHITE = "这个会话不在 AstrBot 的白名单里"
GATE_STOP = "这个会话被停用了"


def umo_for(pid, scene, peer) -> str:
    """一个对话 → 它在 AstrBot 里的 UMO（「平台 id:GroupMessage:群号」/「平台 id:FriendMessage:QQ 号」：两版
    platform/message_session.py:18-19）—— 没隔离的那个。
    复查（11-27）：开了会话隔离（platform_settings.unique_session）时，群里的会话级开关挂在隔离以后的 UMO（run_umo）名下：
    4.29.4 的会话插件 / 服务开关读 event.unified_msg_origin（event_bus.py:104-124 改完以后的那个；WebUI 会话管理列的也是它），
    4.30 dispatch 按隔离后的 UMO 重新选配置（event_bus.py:78-89）、会话覆盖也挂在它名下。所以补回之前两个都问（main.py _prep），
    这个没隔离的只够「先粗查一遍整个群」（翻记录之前）"""
    return f"{pid}:{'GroupMessage' if scene == 'group' else 'FriendMessage'}:{peer}"


UNIQUE_SID = {"aiocqhttp": lambda uid, gid: f"{uid}_{gid}"}  # 两版 event_bus.py UNIQUE_SESSION_ID_BUILDERS 里 aiocqhttp 那一行


def run_umo(context, umo, *, scene="", uid="", gid="", platform="aiocqhttp") -> str:
    """这一轮在 AstrBot 流水线里真正的会话（B4）：开了会话隔离（platform_settings.unique_session）的群消息，event_bus 派发时把
    会话 id 换成「发送人_群号」（两版 event_bus.py _apply_session_isolation）—— commit 之前读到的 unified_msg_origin 还是没隔离的那个。
    「这个会话是不是正在回」、同一会话一轮一轮来，都要按隔离以后的这个查（AstrBot 的 runner / active_turn、本插件的钩子记的都是它）。
    会话级配置（session_gate）两个都问：没隔离的（整个群关了）+ 隔离以后的（按人关了：两版的会话开关都挂在它名下，见 umo_for）。
    读不到配置 / 不是群 / 认不出平台 → 原样"""
    umo = str(umo or "")
    if scene != "group" or not uid or not gid or ":" not in umo:
        return umo
    try:
        ps = (context.get_config(umo=umo) or {}).get("platform_settings") or {}
    except Exception:  # noqa: BLE001
        try:
            ps = (context.get_config() or {}).get("platform_settings") or {}
        except Exception:  # noqa: BLE001
            ps = {}
    try:
        on = bool(ps.get("unique_session"))
    except Exception:  # noqa: BLE001
        on = False
    b = UNIQUE_SID.get(str(platform or ""))
    if not on or b is None:
        return umo
    return f"{umo.split(':', 1)[0]}:GroupMessage:{b(str(uid), str(gid))}"


def gate_reason(why, how) -> str:
    """fk.session_allows 说不行 → 记进「没补」的原因（四种：关了掉线补回 / 关了 AI / 被拉黑 / 不在白名单；另有 4.29.4 的「被停用了」）"""
    h, w = str(how or ""), str(why or "")
    if h in ("disabled_plugins", "plugin_set", "session_plugin_config"):
        return GATE_OFF
    if h == "provider_settings.enable" or "AI" in w:
        return GATE_AI
    if h == "blacklist":
        return GATE_BLACK
    if h == "whitelist":
        return GATE_WHITE
    if "停用" in w:
        return GATE_STOP
    return fk.clip(w, 40) or GATE_OFF


async def session_gate(context, umo, plugin, *, sp=None) -> tuple:
    """补回之前问：这个会话里本插件还能不能说话、模型开没开 → (能不能, 没补的原因)。读不到 / 出错一律当能"""
    try:
        ok, why, how = await fk.session_allows(context, umo, plugin, need_llm=True, sp=sp)
    except Exception:  # noqa: BLE001
        return True, ""
    return (True, "") if ok else (False, gate_reason(why, how))


# ───────── 三 临时段 ─────────
def add_temp(req, text, part=None) -> bool:
    """这一轮给模型加一段（不进对话记录）：req.extra_user_content_parts.append(part(text=…).mark_as_temp())。
    part（TextPart 类）拿不到、出错、没有 extra_user_content_parts → 什么都不加（不退回 system_prompt，永远不碰 req.contexts）→ 加上了没有"""
    if part is None or not str(text or "").strip():
        return False
    parts = _get(req, "extra_user_content_parts")
    if not isinstance(parts, list):
        return False
    try:
        seg = part(text=str(text)).mark_as_temp()
    except Exception:  # noqa: BLE001
        return False
    if seg is None:
        return False
    parts.append(seg)
    return True


# ───────── 四 能力行 ─────────
def boot_caps(context, host=None, *, temp_part=False, web=False, streaming=False, follow_up=None) -> dict:
    """开机探一次：fk.host_caps 的结果 + 本插件的几行（NapCat 元事件挂没挂上是动态的：caps_rows 另给）"""
    c = dict(host or {})
    st, how = host_busy(context, PROBE_UMO, follow_up=follow_up)
    c.update(
        temp_part=bool(temp_part),
        busy_probe=how if st != UNKNOWN else "",
        error_path="4.30" if c.get("run_end_reason") else "4.29.4",
        session_switch="4.30" if c.get("agent_service") else "4.29.4",
        web=bool(web),
        streaming=bool(streaming),
    )
    return c


def _row(rid, title, ok, now):
    return {"id": rid, "title": title, "ok": bool(ok), "now": now}


def caps_rows(caps, *, hooked=None) -> list:
    """能力行（给体检、面板）：[{"id", "title", "ok", "now"}]；ok=False 的是会让补回打折扣的。hooked：NapCat 元事件现在挂没挂上"""
    c = caps if isinstance(caps, dict) else {}
    busy = str(c.get("busy_probe") or "")
    if busy.startswith("4.30"):
        busy_now = "4.30：读各个 runtime 的 active_turn（内部接口）"
    elif busy.startswith("4.29.4"):
        busy_now = "4.29.4：读 _ACTIVE_AGENT_RUNNERS（内部接口）"
    else:
        busy_now = "两条都拿不到 → 当正在回、不发起补回"
    rows = [
        _row("caps.astrbot", "AstrBot 版本", bool(c.get("astrbot")), str(c.get("astrbot") or "认不出")),
        _row("caps.temp_part", "本轮临时段（TextPart）", c.get("temp_part"),
             "有：补回那一轮的事实放临时段，不进对话记录" if c.get("temp_part")
             else "没有 → 补回那一轮不加事实段（照样补，模型只看到合成的那条）"),
        _row("caps.busy", "查「这个会话是不是正在回」", bool(busy), busy_now),
        _row("caps.errors", "认「这一轮模型出错没回上」", True,
             "4.30：on_agent_done 看 run_end_reason（不靠报错文字）" if c.get("error_path") == "4.30"
             else "4.29.4：发送前认报错文字（人格自定义的报错文案、「LLM 响应错误: 」开头…）+ on_agent_done 兜 runner 抛异常"),
        _row("caps.session", "会话开关读哪", True,
             "4.30：这个会话生效的配置（disabled_plugins / id_blacklist / provider_settings.enable）" if c.get("session_switch") == "4.30"
             else "4.29.4：sp 里的 session_plugin_config / session_service_config（钩子开头另问一次）"),
        _row("caps.web", "面板接口（astrbot.api.web）", c.get("web"), "有：开面板" if c.get("web") else "没有 → 不开面板（/补回 照样能看）"),
        _row("caps.streaming", "流式输出", not c.get("streaming"),
             "开着 → 补回那一轮按非流式发；真人那一轮在模型回完那一步记「回过他了」（发完那一步可能不来）" if c.get("streaming")
             else "关着"),
    ]
    if hooked is not None:
        rows.append(_row("caps.meta", "NapCat 断开又连上（元事件）", hooked,
                         "挂上了" if hooked else "还没挂上 → 只能靠重启时的心跳认掉线"))
    return rows


def b7_rows(conf, *, admins=0, react_dead=False, groupadmin=False, aiguard=False) -> list:
    """B7 的几行（给体检、面板）：单独装时的补位、两个可选功能拿不到时会怎样。只写事实和退回什么。
    admins：admins_id 里有几个数字 QQ；react_dead：这次运行里贴表情的接口报过错；groupadmin / aiguard：装没装那两个兄弟插件"""
    c = conf if isinstance(conf, dict) else {}
    skip_n = len(c.get("skip_ids") or [])
    rows = [
        _row("caps.mute", "被禁言先不补", True,
             "装了群管说了算：问它（静音 / 禁言都由它说了算）" if groupadmin
             else "没装群管说了算：群里补之前自己查一次禁言（get_group_member_info / get_group_info，缓存 5 分钟；查不到当没禁言）"),
        _row("caps.skip", "不补别家机器人", True,
             ("装了认 AI：以它为准" if aiguard else "没装认 AI：认不出别家机器人，只挡配置里「不补这些 QQ 号」填的")
             + (f"；配置里不补 {skip_n} 个号" if skip_n else "")),
    ]
    if c.get("notify_admin"):
        rows.append(_row("caps.notify", "掉线后私聊告诉管理员", admins > 0,
                         f"开着：私聊 {admins} 个管理员（得是它的 QQ 好友；不是好友 QQ 会拒收，这时只记一条日志）" if admins > 0
                         else "开着，但 AstrBot 的「管理员 ID」里没有数字 QQ（默认是 astrbot）→ 不发；"
                              "去 WebUI 左侧「配置文件」→ 访问控制 → 管理员 →「管理员 ID」填管理员的 QQ 号"))
    else:
        rows.append(_row("caps.notify", "掉线后私聊告诉管理员", True, "关着"))
    if c.get("react_skipped"):
        rows.append(_row("caps.react", "没补的贴个表情", not react_dead,
                         "开着：用 NapCat 的 set_msg_emoji_like（别的协议端没有这个接口：报一次错这次运行就不再贴）" if not react_dead
                         else "开着，但这次运行里接口报过错（多半不是 NapCat）→ 不再贴，重载插件（卡片底部的刷新图标）以后再试"))
    else:
        rows.append(_row("caps.react", "没补的贴个表情", True, "关着"))
    return rows

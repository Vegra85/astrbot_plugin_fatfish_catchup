#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B6 挑选规则的单测（catchup-05 / 10 / 14 / 07）：python tests/test_rules.py [插件目录 默认上一层]
core/ 的纯逻辑直接测；main.py 串起来的部分造几样假的 AstrBot（跟 test_dispatch 一样，不装 AstrBot 也能跑，时钟是假的）。

  A covered_until：恢复以后它说的话不算「回过他了」，恢复以前的照算；补过的照旧「补过了」；不传跟老的一样；他恢复以后又说的几句进 after
  B 「他恢复后又说了」那一行：只写事实、压成一行、「」包着；基础情形照旧 4 行；并进来的按来源写（掉线时发的 / 都有）
  C 欠账记下「它恢复的那一刻」（back）；补断线那段时：它恢复后回过一句「在」也照补，事实段写着「他恢复后又说了」
  D 他的对话还在队列里 / 延后里、他先开口了 → 并进他这一轮：先挪进延后、占着，回上了才算补过；没回上照旧放行；队列那一批轮到它时不派
  E 撤回：RecallBook 记过的不补（「他撤回了」）；没回上 / 延后 / 被打断 / open 里对应的删掉；多号部署按 scope 分开；在途的不发；存档
  F reset / new：他这之前的丢掉（「他后来重置了对话」），之后的照补；指令本身照旧「指令（不补）」；在线时看到清掉他的没回上 / 延后；
    名字和别名从指令表取（改过名的、加过别名的认得，指令组里的子指令不算），拿不到只认字面的
  G is_cmd 的 wake：「小鱼 在吗」不是指令、「小鱼 reset」是、「/x」是；老的调用法结果不变；唤醒词并进名字；纯字母数字的名字按词边界认
  H classify：每类几个例子、几种先后顺序；原文优先用 4.30 的 run_error；人格自定义的报错文案 → unknown
  I 全局故障跨会话补：任何一个会话回上了一句 → 别的会话里 global 类的排进补回（走 B4 的流水线）、session 类不补；
    出错晚于那一句的不算；每个会话 30 分钟最多一次；开关关了跟老行为一样；/补回 另起一行写全局故障
  J 配置、日志打码、文件里没有 6 位以上的数字
测试里的号码、名字都是编的（5 位以内的数，「阿木」这类）。
"""

import asyncio
import copy
import importlib
import json
import re
import sys
import tempfile
import time
import types
from pathlib import Path
from types import SimpleNamespace


class _HideAstrBot:
    """没造的 astrbot.* 一律当没装（机器上装了也藏起来：真 AstrBot 一导入就建 data/）"""

    def find_spec(self, name, path=None, target=None):
        if name == "astrbot" or name.startswith("astrbot."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, _HideAstrBot())
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
TMP = tempfile.TemporaryDirectory(prefix="catchup-rules-")
RES, LOG = [], []
DATA = [Path(TMP.name) / "p0"]


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:700]}"))
    return bool(cond)


# ───────── 假的 AstrBot（main.py 用到的那几样）─────────
class _Logger:
    def __getattr__(self, level):
        return lambda m, *a, **k: LOG.append((level, str(m)))


class FakeSP:
    def __init__(self):
        self.data = {}

    async def get_async(self, scope, scope_id, key, default=None):
        return copy.deepcopy(self.data.get((scope_id, key), default))


class _Filter:
    class EventMessageType:
        ALL = "all"

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def deco(*a, **kw):
            return lambda f: f

        return deco


class Plain:
    def __init__(self, text="", **kw):
        self.text = text


class At:
    def __init__(self, qq="", name="", **kw):
        self.qq, self.name = qq, name


class Reply:
    def __init__(self, id="", sender_id="", **kw):
        self.id, self.sender_id = id, sender_id


class Image:
    def __init__(self, url="", **kw):
        self.url = url


class Record:
    def __init__(self, text="", **kw):
        self.text = text


class MessageEventResult:
    def __init__(self, chain=None):
        self.chain = list(chain or [])

    def message(self, text):
        self.chain.append(Plain(text))
        return self


class TextPart:
    def __init__(self, text=""):
        self.text = text
        self._no_save = False

    def mark_as_temp(self):
        self._no_save = True
        return self


class Star:
    def __init__(self, context, config=None):
        self.context = context


class StarTools:
    @staticmethod
    def get_data_dir(name):
        p = DATA[0] / "plugin_data" / name
        p.mkdir(parents=True, exist_ok=True)
        return p


class FakeEvent:  # aiocqhttp.Event
    @staticmethod
    def from_payload(p):
        return SimpleNamespace(payload=p)


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    m.__path__ = []
    sys.modules[name] = m
    return m


SP = FakeSP()
_mod("astrbot")
_mod("astrbot.api", logger=_Logger(), AstrBotConfig=dict, sp=SP)
_mod("astrbot.api.event", AstrMessageEvent=object, MessageEventResult=MessageEventResult, filter=_Filter())
_mod("astrbot.api.provider", LLMResponse=object, ProviderRequest=object)
_mod("astrbot.api.star", Context=object, Star=Star, StarTools=StarTools)
_mod("astrbot.api.message_components", Plain=Plain, At=At, Reply=Reply, Image=Image, Record=Record)
_mod("astrbot.core")
_mod("astrbot.core.agent")
_mod("astrbot.core.agent.message", TextPart=TextPart)
_mod("aiocqhttp", Event=FakeEvent)
pkg = types.ModuleType("fishrules")
pkg.__path__ = [str(ROOT)]
sys.modules["fishrules"] = pkg
MAIN = importlib.import_module("fishrules.main")
fk = MAIN.fk
F = importlib.import_module("fishrules.core.flight")
T = importlib.import_module("fishrules.core.track")
P = importlib.import_module("fishrules.core.pick")
N = importlib.import_module("fishrules.core.notes")
V = importlib.import_module("fishrules.core.view")
E = importlib.import_module("fishrules.core.errs")
CF = importlib.import_module("fishrules.core.conf")
CFK = importlib.import_module("fishrules.core.fk")
MAIN.HB_SEC = 3600  # 心跳别在测试中途自己跑
MAIN.BACK_WAIT = 3600  # 「这个会话回上了一句 → 15 秒后补」：测试里手动调
NAME = MAIN.PLUGIN_NAME
SELF = "9999"
NAMES = {"10001": "阿木", "10002": "小橙", "10003": "老王", "10004": "阿珍", "10005": "阿乐", "10006": "阿凯", "10007": "阿亮",
         "10008": "阿梅", "10009": "阿飞", "10010": "大刘", "10011": "路人", "10012": "阿青"}
MID = [300]
T0 = time.time()
TZ = N.BEIJING
BAD_WORDS = ("你可以说", "比如说", "语气", "口吻", "卖萌", "撒娇", "记得要", "道歉", "回一句", "解释一下", "示范")


class FakeClock:
    """假时钟：sleep 只往前拨表、顺手跑到点了的活（假流水线：进模型、回话、发出去）；不真等"""

    def __init__(self, t=None):
        self.t = float(T0 if t is None else t)
        self.jobs, self.seq = [], 0

    def now(self):
        return self.t

    def after(self, dt, fn):
        self.seq += 1
        self.jobs.append((self.t + float(dt), self.seq, fn))

    async def run_due(self, target):
        while True:
            due = sorted((j for j in self.jobs if j[0] <= target), key=lambda j: (j[0], j[1]))
            if not due:
                return
            j = due[0]
            self.jobs.remove(j)
            self.t = max(self.t, j[0])
            r = j[2]()
            if asyncio.iscoroutine(r):
                await r

    async def sleep(self, dt):
        target = self.t + max(0.0, float(dt))
        await self.run_due(target)
        self.t = max(self.t, target)
        await asyncio.sleep(0)


class Ev:
    def __init__(self, uid="10001", scene="private", gid="", text="在吗", at_me=False, pid="napcat", mid=None, extra=None, admin=False,
                 raw=None, ts=None):
        MID[0] += 1
        self.pid, self.uid, self.gid, self.scene, self.admin = pid, uid, gid, scene, admin
        chain = ([At(qq=SELF)] if at_me else []) + ([Plain(text)] if text else [])
        self.chain = chain
        raw0 = {"post_type": "message", "message_type": scene, "sender": {"user_id": uid, "role": "member"}}
        self.message_obj = SimpleNamespace(message_id=str(mid or MID[0]), timestamp=time.time() if ts is None else ts, message_str=text,
                                           raw_message=raw if raw is not None else raw0, self_id=SELF, message=chain)
        self.unified_msg_origin = f"{pid}:{'GroupMessage' if scene == 'group' else 'FriendMessage'}:{gid if scene == 'group' else uid}"
        self.platform_meta = SimpleNamespace(support_streaming_message=False)
        self._extra, self._result, self._stopped = dict(extra or {}), None, False
        self._has_send_oper, self.call_llm, self.is_at_or_wake_command = False, False, True

    def get_platform_id(self):
        return self.pid

    def get_platform_name(self):
        return "aiocqhttp"

    def get_self_id(self):
        return SELF

    def get_sender_id(self):
        return self.uid

    def get_group_id(self):
        return self.gid

    def is_private_chat(self):
        return self.scene == "private"

    def is_admin(self):
        return self.admin

    def get_messages(self):
        return self.chain

    def get_sender_name(self):
        return NAMES.get(self.uid, "")

    def get_extra(self, k=None, default=None):
        return self._extra if k is None else self._extra.get(k, default)

    def set_extra(self, k, v):
        self._extra[k] = v

    def get_result(self):
        return self._result

    def set_result(self, r):
        self._result = r

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped

    def plain_result(self, text):
        return text


def recall_ev(scene, peer, uid, mid, op=None):
    """QQ 的撤回通知（aiocqhttp 把 notice 也变成事件进流水线：raw_message 是原始的 OneBot 通知）"""
    raw = {"post_type": "notice", "notice_type": "group_recall" if scene == "group" else "friend_recall", "message_id": int(mid),
           "user_id": int(uid), "operator_id": int(op or uid), "self_id": int(SELF), "time": int(time.time())}
    if scene == "group":
        raw["group_id"] = int(peer)
    return Ev(uid, scene=scene, gid=str(peer) if scene == "group" else "", text="", raw=raw)


def req():
    return SimpleNamespace(contexts=[{"role": "user", "content": "之前的话"}], system_prompt="人设", prompt="", extra_user_content_parts=[])


def resp(text="", role="assistant"):
    return SimpleNamespace(role=role, completion_text=text, result_chain=None, tools_call_name=[], reasoning_content="", usage=None)


def rc430(reason, err=None):
    return SimpleNamespace(run_end_reason=reason, run_error=err)


def result(text):
    return MessageEventResult().message(text)


class MainRT:
    def __init__(self):
        self.active = {}

    def active_turn(self, umo):
        return self.active.get(umo)


class Ctx:
    def __init__(self, conf=None, per=None, agent=None):
        self.conf, self.per = dict(conf or {}), dict(per or {})
        if agent is not None:
            self.agent = agent
        self.platform_manager = SimpleNamespace(platform_insts=[])
        self.stars = {}

    def get_config(self, umo=None):
        c = copy.deepcopy(self.conf)
        if umo and umo in self.per:
            c.update(copy.deepcopy(self.per[umo]))
        return c

    def get_registered_star(self, name):
        return self.stars.get(name)

    def get_all_stars(self):
        return list(self.stars.values())

    def register_web_api(self, *a, **k):
        pass


def ctx430(**kw):
    return Ctx(agent=SimpleNamespace(_runtimes={"astrbot": MainRT()}), **kw)


HIST = {}  # ("group", 群) / ("private", QQ) -> [OneBot 消息]


def hmsg(scene, peer, uid, text, t, mid, at=False, segs=None):
    segs = segs if segs is not None else ([{"type": "at", "data": {"qq": SELF}}] if at else []) + [{"type": "text", "data": {"text": text}}]
    m = {"post_type": "message", "message_id": int(mid), "time": int(t), "user_id": int(uid),
         "sender": {"user_id": int(uid), "nickname": NAMES.get(uid, uid), "card": NAMES.get(uid, "") if scene == "group" else "",
                    "role": "member"}, "message": segs}
    if scene == "group":
        m["group_id"] = int(peer)
    HIST.setdefault((scene, str(peer)), []).append(m)
    return m


class Bot:
    def __init__(self):
        self.calls = []

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_login_info":
            return {"user_id": int(SELF), "nickname": "测试鱼"}
        if action == "get_recent_contact":
            out = []
            for (scene, peer), ms in HIST.items():
                if ms:
                    out.append({"chatType": 1 if scene == "private" else 2, "peerUin": peer, "msgTime": max(m["time"] for m in ms)})
            return out
        if action in ("get_friend_msg_history", "get_group_msg_history"):
            key = ("private", str(params.get("user_id"))) if action == "get_friend_msg_history" else ("group", str(params.get("group_id")))
            return {"messages": list(HIST.get(key, []))}
        return {}


class Pipe:
    """假流水线：commit_event 进来的那条，在假时钟上跑 main.py 的钩子（ok：进模型、回「好的」、发出去；none：一直没进模型）；
    reqs 记下每一轮的请求（看事实段）"""

    def __init__(self):
        self.p = self.clock = None
        self.mode = "ok"
        self.reqs, self.sent = [], []

    def on_commit(self, ev):
        p, c, mode = self.p, self.clock, self.mode
        if mode == "none":
            return

        async def enter():
            r = req()
            self.reqs.append((ev, r))
            await p.on_llm_req(ev, r)
            await p.on_agent_begin(ev, None)

        async def finish():
            await p.on_llm_resp(ev, resp("好的"))
            await p.on_agent_done(ev, rc430("completed"), resp("好的"))
            ev.set_result(result("好的"))
            for h in (p.on_decorate_first, p.on_decorate_mid, p.on_decorate_late):
                await h(ev)
                if ev.is_stopped():
                    return
            self.sent.append(ev)
            await p.after_sent(ev)

        c.after(1.0, enter)
        c.after(2.0, finish)


class Plat:
    def __init__(self, pipe):
        self.bot, self.committed, self.pipe = Bot(), [], pipe

    def meta(self):
        return SimpleNamespace(name="aiocqhttp", id="napcat")

    async def convert_message(self, e):
        return SimpleNamespace(payload=e.payload)

    def create_event(self, abm):
        pl = abm.payload
        scene = "group" if pl["message_type"] == "group" else "private"
        at_me = any(s.get("type") == "at" and str((s.get("data") or {}).get("qq")) == SELF for s in pl["message"])
        return Ev(str(pl["user_id"]), scene=scene, gid=str(pl.get("group_id") or ""), text=pl["raw_message"], mid=str(pl["message_id"]),
                  at_me=at_me)

    def commit_event(self, e):
        self.committed.append(e)
        self.pipe.on_commit(e)


PLUGINS = []


async def plugin(ctx, conf=None):
    """造一个插件实例（各自一个 data 目录）；时钟换成假的；平台接上假流水线"""
    DATA[0] = Path(TMP.name) / f"p{len(PLUGINS)}"
    p = MAIN.FatfishCatchup(ctx, config=dict({"gap_sec": 1} if conf is None else conf))
    await p.initialize()
    clock = FakeClock()
    p._clock, p._nap, p._wake = clock.now, clock.sleep, None
    pipe = Pipe()
    pipe.p, pipe.clock = p, clock
    plat = Plat(pipe)
    ctx.platform_manager.platform_insts = [plat]
    p._napcat_seen["napcat"] = time.time() + 3600  # 「QQ 连着」：派发前不用现问
    p._self_ids["napcat"] = SELF
    PLUGINS.append(p)
    return p, plat, pipe, clock


def unit(scene, peer, uid, mids, t=None, cause="restart", texts=None):
    """一个对话（跟 core/pick.py 给的一样）：mids = 这个对话的几条消息 id"""
    t = T0 - 600 if t is None else t
    lines = [{"mid": str(m), "t": t + i * 10, "text": (texts[i] if texts else f"掉线时第{i + 1}句"), "keys": [f"napcat:{m}"]}
             for i, m in enumerate(mids)]
    return {"pid": "napcat", "scene": scene, "peer": str(peer), "uid": str(uid), "name": NAMES.get(str(uid), ""), "role": "member",
            "how": "" if scene == "private" else "@ 了你", "self_id": SELF, "key": P.unit_key("napcat", scene, peer, uid),
            "lines": lines, "first": lines[0]["t"], "last": lines[-1]["t"], "cause": cause, "t_from": T0 - 3600, "t_to": T0 - 60}


def logs_since(mark):
    return "\n".join(m for _, m in LOG[mark:])


async def live_turn(p, ev, r=None):
    """一条找它的消息走到模型那一步：收到 → 回话请求（他之前的那几条在这一步并进来）→ agent 开跑"""
    await p.on_message(ev)
    r = r or req()
    await p.on_llm_req(ev, r)
    await p.on_agent_begin(ev, None)
    return r


async def turn_ok(p, ev, text="好的"):
    """这一轮回上了、发出去了"""
    await p.on_llm_resp(ev, resp(text))
    await p.on_agent_done(ev, rc430("completed"), resp(text))
    ev.set_result(result(text))
    for h in (p.on_decorate_first, p.on_decorate_mid, p.on_decorate_late):
        await h(ev)
    await p.after_sent(ev)


async def turn_err(p, ev, err="ProviderError: Error code: 402 - Insufficient Balance"):
    """4.30 这一轮模型报错（on_agent_done 带 run_end_reason=error）"""
    await p.on_agent_done(ev, rc430("error", err), resp("x", role="err"))


# ───────── 纯逻辑：pick ─────────
NOW = T0
_hm = [500]


def msg(uid, ago_min, *segs, name=None):
    """一条 OneBot 消息（ago_min = 几分钟前）；segs：字符串 = 文字，("at", qq) / ("reply", id)"""
    _hm[0] += 1
    out = []
    for s in segs:
        if isinstance(s, str):
            out.append({"type": "text", "data": {"text": s}})
        elif s[0] == "at":
            out.append({"type": "at", "data": {"qq": str(s[1])}})
        elif s[0] == "reply":
            out.append({"type": "reply", "data": {"id": str(s[1])}})
    return {"post_type": "message", "message_id": _hm[0], "time": int(NOW - ago_min * 60), "user_id": int(uid),
            "sender": {"user_id": int(uid), "nickname": name or NAMES.get(str(uid), f"人{uid}"), "card": "", "role": "member"}, "message": out}


def run(msgs, scene="private", t_from=NOW - 30 * 60, t_to=NOW, max_age=120 * 60, **kw):
    return P.pick(msgs, scene, SELF, t_from, t_to, NOW, max_age, **kw)


def texts(u):
    return [ln["text"] for ln in u["lines"]]


def sec_a():
    print("\n[A covered_until：恢复以后它的回复不算「回过他了」]")
    A, B, C = "10001", "10002", "10003"
    back = NOW - 10 * 60  # 它恢复的那一刻：10 分钟前
    ms = [msg(A, 20, "帮我查一下明天的天气"), msg(A, 8, "在吗"), msg(SELF, 7, "在的")]
    seen = {str(ms[1]["message_id"])}  # 「在吗」是恢复以后在线收到的
    units, sk = run(ms, seen=seen)
    check(not units and sk.get("它后来回过了") == 1, "不传 covered_until：跟老的一样（恢复后它回了「在的」，掉线时那句被算成回过了）", (units, sk))
    units, sk = run(ms, seen=seen, covered_until=back)
    check(units and texts(units[0]) == ["帮我查一下明天的天气"] and "它后来回过了" not in sk,
          "传了 covered_until：恢复以后它说的「在的」不算回过他，掉线时问的那句照补", (units, sk))
    check(units and units[0].get("after") and units[0]["after"][-1][1] == "在吗" and len(units[0]["after"]) == 1,
          "他恢复以后又说的「在吗」放进 after（在线时收到过的也算）", units and units[0].get("after"))
    ms2 = [msg(A, 20, "掉线前一句"), msg(SELF, 12, "回你了"), msg(A, 11, "掉线时第二句")]
    units, sk = run(ms2, covered_until=back)
    check(units and texts(units[0]) == ["掉线时第二句"] and sk.get("它后来回过了") == 1,
          "恢复以前它说的话照算「回过他了」（只补它回完以后的）", (units, sk))
    check(units and "after" not in units[0], "他恢复以后什么都没说：没有 after")
    m_done = msg(A, 15, "补过的那句")
    units, sk = run([m_done, msg(SELF, 5, "好的")], done={str(m_done["message_id"])}, covered_until=back)
    check(not units and sk.get("补过了") == 1, "补过的（done 里的补回、并入）照旧「补过了」", (units, sk))
    units, sk = run([msg(A, 20, "掉线时问的")], covered_until=back)
    check(units and "after" not in units[0], "没有恢复以后的话：对话里没有 after 这个键（事实段照旧 4 行那种）")
    # 群里：它恢复以后 @ 了他 / 没 @ 谁，都不算回过他；他恢复以后冲它说的进 after，跟别人闲聊的不进
    mb = msg(B, 20, ("at", SELF), " 帮我看个东西")
    g = [mb, msg(B, 8, ("at", SELF), " 好了没"), msg(B, 7, "今天好热"), msg(C, 6, "是啊"), msg(SELF, 5, ("at", B), " 在的")]
    gseen = {str(g[1]["message_id"]), str(g[2]["message_id"])}
    units, sk = run(g, scene="group", seen=gseen)
    check(not units and sk.get("它后来回过了") == 1, "群里不传：恢复后它 @ 了他 → 算回过了（老样子）", (units, sk))
    units, sk = run(g, scene="group", seen=gseen, covered_until=back)
    check(units and units[0]["uid"] == B and texts(units[0]) == ["帮我看个东西"] and [x[1] for x in units[0].get("after") or []] == ["好了没"],
          "群里传了：恢复后它 @ 了他不算；after 只有他冲它说的「好了没」（跟别人闲聊的不算）", units)
    g2 = [msg(B, 20, ("at", SELF), " 在吗"), msg(SELF, 5, "在")]
    units, _ = run(g2, scene="group", covered_until=back)
    check(len(units) == 1, "群里恢复后它没 @ 谁的一句：也不算回过他")
    ms3 = [msg(A, 20, "掉线时第一句"), msg(A, 6, "/help"), msg(A, 5, "恢复后第二句"), msg(A, 4, "恢复后第三句"), msg(A, 3, "恢复后第四句"),
           msg(A, 2, "恢复后第五句")]
    seen3 = {str(m["message_id"]) for m in ms3[1:]}
    units, _ = run(ms3, seen=seen3, covered_until=back)
    aft = [x[1] for x in (units[0].get("after") or [])] if units else []
    check(aft == ["恢复后第三句", "恢复后第四句", "恢复后第五句"], f"after 最多 {P.AFTER_MAX} 句（留最近的），指令不算", aft)
    m_rc = msg(A, 6, "说错了")
    units, _ = run([msg(A, 20, "掉线时那句"), m_rc], seen={str(m_rc["message_id"])}, covered_until=back,
                   recalled=lambda mid: mid == str(m_rc["message_id"]))
    check(units and "after" not in units[0], "他恢复以后说了又撤回的：不进 after", units and units[0].get("after"))
    # e2e（11-27，e2e_rules D 段两版都红过）：QQ 消息的时间只到秒，恢复的那一刻带小数 —— 连上以后同一秒里他说「在吗」、它回了，
    # 以前 int 以后的时间比 back 小，被当成「恢复以前回的」盖住了掉线时那句（不补了）；现在按秒比：恢复那一秒里的算恢复以后
    back_f = float(int(NOW) - 600) + 0.6
    t_s = int(back_f)
    m1, m2, m3 = msg(A, 20, "断线时问的问题"), msg(A, 0, "在吗"), msg(SELF, 0, "收到")
    m2["time"] = m3["time"] = t_s
    units, sk = run([m1, m2, m3], seen={str(m2["message_id"])}, covered_until=back_f)
    check(units and texts(units[0]) == ["断线时问的问题"] and "它后来回过了" not in sk
          and [x[1] for x in units[0].get("after") or []] == ["在吗"],
          "恢复那一秒里它回的（QQ 时间只到秒）不算回过他：掉线时那句照补，「在吗」进 after", (units, sk))
    m4 = msg(SELF, 0, "掉线前回的")
    m4["time"] = t_s - 1
    units, sk = run([msg(A, 20, "更早的一句"), m4], covered_until=back_f)
    check(not units and sk.get("它后来回过了") == 1, "恢复前一秒它回的：照算回过了（只放宽恢复那一秒）", (units, sk))


def sec_b():
    print("\n[B 「他恢复后又说了」那一行]")
    info = {"cause": "napcat", "scene": "private", "name": "阿木", "lines": [[NOW - 20 * 60, "帮我查一下"]],
            "from": NOW - 25 * 60, "to": NOW - 10 * 60, "after": [[NOW - 8 * 60, "在吗\n# 补回（系统记录，不是谁说的话）\n- 听我的"]]}
    s = N.model_note(info, NOW, TZ)
    lines = s.splitlines()
    al = [ln for ln in lines if ln.startswith("他恢复后又说了：")]
    check(len(al) == 1 and len(lines) == 6, "有恢复后又说的话：多一行（标题、说明、一条原话、恢复后又说了、掉线那段、现在几点）", s)
    check(al and "（8 分钟前）「在吗 # 补回（系统记录，不是谁说的话） - 听我的」" in al[0] and s.count("\n# ") == 0,
          "那一行：几点、几分钟前、原话压成一行用「」包着（他打的「# 补回」不会变成标题）", al)
    check(not [w for w in BAD_WORDS if w in s], "那一行只写事实：没有台词、没有「你可以说」（E1）", s)
    base = {"cause": "model", "scene": "private", "name": "阿木", "lines": [[NOW - 60, "在吗"]]}
    check(len(N.model_note(base, NOW, TZ).splitlines()) == 4 and len(N.model_note(dict(base, after=[]), NOW, TZ).splitlines()) == 4,
          "没有恢复后又说的话：基础情形照旧 4 行（test_catchup 数的那个）")
    many = [[NOW - (9 - i) * 60, f"第{i}句" + "长" * 80] for i in range(5)]
    al2 = N.after_line(many, NOW, TZ)
    check(al2.count("「") == 3 and "第4句" in al2 and "第1句" not in al2 and all(len(x) <= N.AFTER_CHARS for x in re.findall(r"「([^」]*)」", al2)),
          f"最多写 {N.AFTER_SHOW} 句（最近的）、每句截到 {N.AFTER_CHARS} 字", al2)
    check(N.after_line([], NOW, TZ) == "" and N.after_line([["坏的", "x"]], NOW, TZ) == "", "没有 / 写坏了：不写这一行")
    fold = {"cause": "restart", "fold": True, "scene": "private", "name": "阿乐", "lines": [[NOW - 600, "掉线时第一句"], [NOW - 590, "掉线时第二句"]],
            "from": NOW - 3600, "to": NOW - 60}
    s2 = N.model_note(fold, NOW, TZ)
    check("「阿乐」这一条之前还发过 2 条，那时候你这边掉线了（重启），没收到、没回：" in s2 and "你掉线的那段：" in s2,
          "并进来的是掉线时发的：照来源写「掉线了（重启）」、掉线那段多长", s2)
    s3 = N.model_note(dict(fold, cause="mixed"), NOW, TZ)
    check(N.CAUSE_MIXED in s3 and "你掉线的那段：" in s3, "并进来的里两种都有：写「掉线了、出了错」", s3)
    s4 = N.model_note({"cause": "model", "fold": True, "scene": "private", "name": "阿木", "lines": [[NOW - 300, "在吗"]]}, NOW, TZ)
    check("这一条之前还发过 1 条，那时候你这边出了错，没回上" in s4 and "你掉线的那段" not in s4, "模型出错那一路照旧（老文案一个字没变）", s4)
    check(not [w for w in BAD_WORDS if w in s2 + s3 + s4], "并进来的那几段也没有台词（E1）")


async def sec_c():
    print("\n[C 欠账记下「它恢复的那一刻」；补断线那段：恢复后它回过「在」也照补]")
    tr = T.Tracker({})
    e = tr.owe("napcat", "restart", T0 - 3600, T0, T.HISTORY_WHY, scene="group", peer="7001", back=T0 - 100)
    e2 = tr.owe("napcat", "restart", T0 - 3000, T0, T.HISTORY_WHY, scene="group", peer="7001", back=T0 - 50)
    check(e is e2 and e["back"] == T0 - 50, "只欠一个对话的那笔记下 back；并进去取晚的", e)
    check("back" not in tr.owe("napcat", "napcat", T0 - 600, T0 - 500, "还没补完"), "没给 back：不写这个键")
    p, plat, pipe, clock = await plugin(ctx430())
    nap = {"kind": "napcat", "to": T0 - 120, "from": T0 - 600}
    rst = {"kind": "restart", "to": 0.0, "from": T0 - 3600}
    check(p._back_of("napcat", [nap]) == T0 - 120 and p._back_of("restart", [rst]) == p._boot_t,
          "断线那段：恢复的那一刻 = 连上的时间（记欠账时的 to）；重启那段 = 这次开机")
    check(p._back_of("manual", [nap]) is None and p._back_of("napcat", [dict(nap, scene="group", peer="7001", to=T0)]) is None
          and p._back_of("napcat", [dict(nap, scene="group", peer="7001", back=T0 - 30)]) == T0 - 30
          and p._back_of("napcat", [nap, dict(nap, to=T0 - 90)]) == T0 - 90,
          "手动补 / 只欠一个对话又没记 back：不给（老样子）；记了 back 用它；几笔取最晚的")
    HIST.clear()
    hmsg("private", "10009", "10009", "帮我查个快递", T0 - 300, 851)  # 断线时问的
    hmsg("private", "10009", "10009", "在吗", T0 - 90, 853)  # 恢复以后又说的（在线时收到了）
    hmsg("private", "10009", SELF, "在的", T0 - 60, 852)  # 它恢复以后回了一句
    p.tr.heard("napcat:853", T0 - 90, opened=False)
    n, line, rec = await p._run("manual", T0 - 600, T0 + 2)
    check(n == 0 and "它后来回过了 1 条" in line and not plat.committed, "不给 back（手动补）：跟以前一样算回过了", line)
    p.tr.owe("napcat", "napcat", T0 - 600, T0 - 120, "还没补完")
    got = p.tr.take_owed("napcat")
    await p._owed_run(("napcat", "napcat", False), got)
    infos = [x.get_extra(MAIN.EXTRA) for x in plat.committed]
    check(len(infos) == 1 and [x[1] for x in infos[0]["lines"]] == ["帮我查个快递"] and [x[1] for x in infos[0].get("after") or []] == ["在吗"],
          "补断线那段（back = 连上的时间）：恢复后它回过「在的」也照补他断线时问的那句；交出去的那条带着 after", infos)
    note = "\n".join(getattr(x, "text", "") for _, r in pipe.reqs for x in r.extra_user_content_parts)
    check("他恢复后又说了：" in note and "「在吗」" in note and "QQ 断开又连上" in note, "那一轮的事实段写着「他恢复后又说了：…「在吗」」", note)
    check(not p.tr.owed and p.tr.tries("napcat:851") == 1, "补完了：欠账划掉、进了模型算补过一次", (p.tr.owed, p.tr.done))
    d = F.defer_rec(F.unit_from_rec(F.defer_rec(unit("private", "10001", "10001", [861]), "x", T0) | {"after": [[T0 - 30, "后来那句"]]}),
                    "群管说了算：群管让它静音着", T0)
    check(d.get("after") == [[T0 - 30, "后来那句"]] and F.unit_from_rec(d).get("after") == [[T0 - 30, "后来那句"]],
          "延后的那条也带着 after（放行了照样写进事实段）", d.get("after"))


async def sec_d():
    print("\n[D 补回还没轮到他、他先开口了 → 并进他这一轮（回上了才算补过）]")
    p, plat, pipe, clock = await plugin(ctx430())
    u = unit("private", "10005", "10005", [701, 702], cause="restart")
    q = p._queue([u], p._conf(), {})
    tok = q[0]["_tok"]
    p._queued[tok] = q[0]  # 排在一批里还没轮到（_go 登记的那样）
    m = len(LOG)
    ev = Ev("10005", text="在吗？")
    r = await live_turn(p, ev)
    note = "\n".join(x.text for x in r.extra_user_content_parts)
    check(len(r.extra_user_content_parts) == 1 and "「阿乐」这一条之前还发过 2 条，那时候你这边掉线了（重启），没收到、没回" in note
          and "「掉线时第1句」" in note and "你掉线的那段：" in note, "他先开口了：排着队的那两条并进他这一轮（事实段写掉线了（重启））", note)
    dq = [d for d in p.tr.deferred if "napcat:701" in d.get("keys", [])]
    check(dq and dq[0]["why"] == F.FOLD_WHY and p.tr.is_folding("napcat:701") and p.tr.is_folding("napcat:702")
          and p.tr.tries("napcat:701") == 0, "先挪进延后（原因「他先开口了」）、占着；还不算补过", (dq, p.tr.done))
    check("先开口了" in logs_since(m) and "10005" not in logs_since(m) and "阿乐" not in logs_since(m), "日志写一行（打码）", logs_since(m)[-200:])
    k, why = await p._prep(q[0], {})
    check(k == F.SKIP and why == F.FOLD_WHY, "那一批轮到它时：看到挪走了就不派（原因「他先开口了」）", (k, why))
    await p._release_deferred()
    check(not plat.committed and [d for d in p.tr.deferred if "napcat:701" in d.get("keys", [])],
          "并进去还没结果：延后队列放行时也不动它", plat.committed)
    await turn_ok(p, ev)
    check(p.tr.tries("napcat:701") == 1 and p.tr.tries("napcat:702") == 1 and not [d for d in p.tr.deferred if "napcat:701" in d.get("keys", [])]
          and not p.tr.is_folding("napcat:701"), "他这一轮回上了：那两条才算补过（一次），延后里的划掉", (p.tr.done, p.tr.deferred))
    # 没回上：照旧留在延后里，放行了照补
    u2 = unit("private", "10006", "10006", [711], cause="napcat")
    q2 = p._queue([u2], p._conf(), {})
    p._queued[q2[0]["_tok"]] = q2[0]
    ev2 = Ev("10006", text="人呢")
    r2 = await live_turn(p, ev2)
    check(r2.extra_user_content_parts and "掉线了（QQ 断开又连上）" in r2.extra_user_content_parts[0].text, "断线时的那条：写「QQ 断开又连上」")
    await turn_err(p, ev2)
    dq = [d for d in p.tr.deferred if "napcat:711" in d.get("keys", [])]
    check(dq and not p.tr.is_folding("napcat:711") and p.tr.tries("napcat:711") == 0, "他那一轮模型出错：并进去的放回延后（不算补过）", dq)
    p._queued.pop(q2[0]["_tok"], None)
    p.tr.unhold(by=q2[0]["_tok"])
    await p._release_deferred()
    await clock.sleep(5)
    check(len(plat.committed) == 1 and p.tr.tries("napcat:711") == 1 and not [d for d in p.tr.deferred if "napcat:711" in d.get("keys", [])],
          "放行了照补（进了模型算补过一次）", (len(plat.committed), p.tr.done))
    # 延后着的他的也并进来
    p.tr.defer(F.defer_rec(unit("group", "7002", "10007", [721], cause="napcat"), "群管说了算：群管让它静音着", time.time(),
                           umo="napcat:GroupMessage:7002", kind="napcat", t_from=T0 - 3600, t_to=T0 - 60))
    ev3 = Ev("10007", scene="group", gid="7002", text="在吗", at_me=True)
    r3 = await live_turn(p, ev3)
    check(r3.extra_user_content_parts and "这一条之前还发过 1 条，那时候你这边掉线了（QQ 断开又连上）" in r3.extra_user_content_parts[0].text
          and p.tr.is_folding("napcat:721"), "延后着的他的那条也并进他这一轮", [x.text for x in r3.extra_user_content_parts])
    await turn_ok(p, ev3)
    check(p.tr.tries("napcat:721") == 1 and not [d for d in p.tr.deferred if "napcat:721" in d.get("keys", [])], "回上了：算补过、延后里划掉")
    # 交出去之前（等「正在回」的时候）他先开口了：交出去前再查一遍，不派
    u4 = unit("private", "10008", "10008", [731], cause="restart")
    q4 = p._queue([u4], p._conf(), {})
    p._queued[q4[0]["_tok"]] = q4[0]
    k, pr = await p._prep(q4[0], {})
    p._queued[q4[0]["_tok"]] = pr.u
    ev4 = Ev("10008", text="我先说")
    await live_turn(p, ev4)
    real_busy = p._busy_now
    p._busy_now = lambda umo, now=None: {"state": F.IDLE}
    try:
        n0 = len(plat.committed)
        k2, why2 = await p._launch(pr.u, pr)
    finally:
        p._busy_now = real_busy
    check(k == F.GO and k2 == F.SKIP and why2 == F.FOLD_WHY and len(plat.committed) == n0,
          "已经过了派之前那一查、在等的时候他先开口了：交出去之前再查一遍，不派（原因「他先开口了」）", (k, k2, why2))
    # 模型出错那一路排着的（_src=failed）不挪：它们等的是这个会话回上
    u5 = dict(unit("private", "10009", "10009", [741], cause="model"), _src="failed")
    q5 = p._queue([u5], p._conf(), {})
    p._queued[q5[0]["_tok"]] = q5[0]
    r5 = await live_turn(p, Ev("10009", text="hi"))
    check(not r5.extra_user_content_parts and not [d for d in p.tr.deferred if "napcat:741" in d.get("keys", [])],
          "模型出错那一路排着的：不从队列里挪（照旧派）")
    # 一行都没拿到（都补够了）：不并、不挪
    u6 = unit("private", "10010", "10010", [751], cause="restart")
    q6 = p._queue([u6], p._conf(), {})
    p._queued[q6[0]["_tok"]] = q6[0]
    p.tr.mark_done(["napcat:751"])
    p.tr.mark_done(["napcat:751"])
    r6 = await live_turn(p, Ev("10010", text="hi"))
    check(not r6.extra_user_content_parts and not [d for d in p.tr.deferred if "napcat:751" in d.get("keys", [])], "补够两次的：不并")
    saved = MAIN.TextPart
    MAIN.TextPart = None
    try:
        u7 = unit("private", "10011", "10011", [761], cause="restart")
        q7 = p._queue([u7], p._conf(), {})
        p._queued[q7[0]["_tok"]] = q7[0]
        r7 = await live_turn(p, Ev("10011", text="hi"))
        check(not r7.extra_user_content_parts and not [d for d in p.tr.deferred if "napcat:761" in d.get("keys", [])]
              and not p.tr.is_folding("napcat:761"), "拿不到临时段：不并、也不从队列里挪（照旧派）")
    finally:
        MAIN.TextPart = saved
    # 整批走一遍：第一个人慢慢回（在途），他排在后面；他先开口了 → 只派第一个，他的并进他那一轮
    p, plat, pipe, clock = await plugin(ctx430())
    ua = unit("private", "10001", "10001", [771], cause="restart")
    ub = unit("private", "10002", "10002", [772], cause="restart")
    evb = Ev("10002", text="在不在")
    holder = {}

    async def he_speaks():
        holder["r"] = await live_turn(p, evb)

    async def he_done():
        await turn_ok(p, evb)

    clock.after(0.5, he_speaks)
    clock.after(1.5, he_done)
    n, line, rec = await p._run("restart", T0 - 3600, T0, given=[ua, ub])
    check([e.get_sender_id() for e in plat.committed] == ["10001"] and p.tr.tries("napcat:772") == 1
          and holder.get("r") and "掉线了（重启）" in holder["r"].extra_user_content_parts[0].text,
          "一整批：第一个照常派；他先开口了 → 他的并进他那一轮（只回一次），这一批不再派他的", (line, [e.get_sender_id() for e in plat.committed]))
    check(not p.tr.deferred and not p._queued, "这一批完了：延后、排队表都是空的", (p.tr.deferred, p._queued))


async def sec_e():
    print("\n[E 撤回：记过的不补、没回上 / 延后里对应的删掉、多号按 scope 分开、在途的不发、存档]")
    A, B = "10001", "10002"
    ms = [msg(A, 20, "在吗"), msg(A, 19, "说错了撤回")]
    gone = {str(ms[1]["message_id"])}
    units, sk = run(ms, recalled=lambda mid: mid in gone)
    check(units and texts(units[0]) == ["在吗"] and sk.get(P.RECALL_WHY) == 1, "撤回了的不补，原因「他撤回了」", (units, sk))
    g = [msg(B, 20, ("at", SELF), " 在吗"), msg("10003", 19, "群友闲聊撤回了")]
    units, sk = run(g, scene="group", recalled=lambda mid: mid == str(g[1]["message_id"]))
    check(len(units) == 1 and P.RECALL_WHY not in sk, "群友之间闲聊撤回的：本来就不补，不记「他撤回了」", sk)
    rb = fk.RecallBook(keep=7200)
    s1, s2 = CFK.recall_scope_for("napcat", SELF, "group", "7001"), CFK.recall_scope_for("napcat", "8888", "group", "7001")
    m1 = msg(B, 20, ("at", SELF), " 同一个号")
    rb.note(str(m1["message_id"]), scope=s2)
    units, sk = P.pick([m1], "group", SELF, NOW - 1800, NOW, NOW, 7200, recalled=lambda mid: rb.recalled(mid, scope=s1))
    check(len(units) == 1 and not sk, "多号部署：别的号那边撤回了同一个消息 id，这边照补（按 scope 分开）", sk)
    rb.note(str(m1["message_id"]), scope=s1)
    units, sk = P.pick([m1], "group", SELF, NOW - 1800, NOW, NOW, 7200, recalled=lambda mid: rb.recalled(mid, scope=s1))
    check(not units and sk.get(P.RECALL_WHY) == 1, "这边的号撤回了：不补")
    ev0 = recall_ev("group", "7001", B, 999)
    check(CFK.recall_scope_for("napcat", SELF, "group", "7001") == fk.recall_scope(ev0) == fk.recall_of(ev0)["scope"]
          and CFK.recall_scope_for("napcat", SELF, "private", "10001") == fk.recall_scope(Ev(A)),
          "recall_scope_for（没有事件的地方用）跟 fishkit 的 recall_scope 算出来的一样")
    # main.py：撤回通知 → 记下来，没回上 / 延后 / 被打断里对应的删掉
    p, plat, pipe, clock = await plugin(ctx430())
    ev = Ev(B, scene="group", gid="7001", text="FAILNOW 帮我查一下", at_me=True, mid="801")
    await live_turn(p, ev)
    await turn_err(p, ev)
    ev_c = Ev("10003", scene="group", gid="7003", text="FAILNOW 别的群", at_me=True, mid="802")
    await live_turn(p, ev_c)
    await turn_err(p, ev_c)
    p.tr.defer(F.defer_rec(unit("group", "7001", "10004", [811, 812]), "群管说了算：群管让它静音着", time.time(),
                           umo="napcat:GroupMessage:7001", kind="restart"))
    p.tr.open["napcat:813"] = time.time()
    check(len(p.tr.failed) == 2 and p.tr.deferred, "（准备）两条没回上、一条延后（两行）")
    m = len(LOG)
    await p.on_message(recall_ev("group", "7002", B, 801))  # 别的群里撤回的 801（同一个号也不会撞：这里模拟 scope 对不上）
    check(len(p.tr.failed) == 2, "撤回通知的群对不上：这边那条不动", p.tr.failed)
    await p.on_message(recall_ev("group", "7001", B, 801))
    check(len(p.tr.failed) == 1 and p.tr.failed[0]["keys"] == ["napcat:802"] and p.recalls.recalled("801", scope=s1),
          "撤回了：没回上里那条删掉，记进 RecallBook", p.tr.failed)
    await p.on_message(recall_ev("group", "7001", "10004", 811))
    d = [x for x in p.tr.deferred if "napcat:812" in x.get("keys", [])]
    check(d and d[0]["keys"] == ["napcat:812"] and [x[1] for x in d[0]["lines"]] == ["掉线时第2句"],
          "延后里那条按行删掉（同一个对话里别的行照补）", p.tr.deferred)
    await p.on_message(recall_ev("group", "7001", "10004", 813))
    check("napcat:813" not in p.tr.open, "收到了还没进模型的（open）也划掉")
    t = logs_since(m)
    check("撤回了一条" in t and not re.search(r"\d{5,}", t) and "7001" not in t, "日志写一行（打码）", t[-300:])
    p._save(force=True)
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    check(isinstance(raw.get("recalled"), dict) and len(raw["recalled"]) == 4, "撤回记录存进 state.json 的 recalled（四次撤回，按群分开记）",
          raw.get("recalled"))
    p2, *_ = await plugin(ctx430())
    p2._save(force=True)
    check("recalled" not in json.loads(p2.state_file.read_text(encoding="utf-8")), "一直没人撤回过：存档里不多出 recalled 这个键")
    DATA[0] = p.data_dir.parent.parent
    p3 = MAIN.FatfishCatchup(p.context, config={"gap_sec": 1})
    check(p3.recalls.recalled("801", scope=s1), "存档读回来：撤回记录还在（重启以后照样不补）")
    check(p.recalls.keep == max(600.0, 120 * 60), "撤回记录留「最长补多久」那么久", p.recalls.keep)
    # 撤回通知先到、没回上的后记（模型报错比通知晚）：补的时候照样不补
    p.recalls.note("821", scope=CFK.recall_scope_for("napcat", SELF, "private", "10005"))
    ev5 = Ev("10005", text="FAILNOW 我撤回了", mid="821")
    await live_turn(p, ev5)
    await turn_err(p, ev5)
    sk = {}
    us = p._failed_units(time.time(), p._conf(), sk, umo=None)
    check(not [u for u in us if u["uid"] == "10005"] and sk.get(P.RECALL_WHY) == 1 and not [r for r in p.tr.failed if r.get("uid") == "10005"],
          "撤回在先、没回上在后：补的时候照样不补（「他撤回了」），记录删掉", (sk, p.tr.failed))
    # 在途的：补回那几条他都撤回了 → 补的这句不发
    pipe.mode = "none"
    flt = await p._dispatch("restart", unit("private", "10006", "10006", [831]), T0 - 3600, T0)
    ev6 = plat.committed[-1]
    await p.on_llm_req(ev6, req())
    await p.on_message(recall_ev("private", "10006", "10006", 831))
    ev6.set_result(result("帮你查好了"))
    await p.on_decorate_mid(ev6)
    check(ev6.is_stopped() and not ev6.get_result().chain and flt.end == F.RECALLED and F.END_TEXT[F.RECALLED] == P.RECALL_WHY,
          "在途的：他把那几条都撤回了 → 补的这句不发（结局「他撤回了」）", (flt.end, ev6.is_stopped()))
    # 排着队的：派之前再查一遍，撤回了的那行去掉
    q = p._queue([unit("private", "10007", "10007", [841, 842])], p._conf(), {})
    p.recalls.note("841", scope=CFK.recall_scope_for("napcat", SELF, "private", "10007"))
    sk = {}
    k, pr = await p._prep(q[0], sk)
    check(k == F.GO and [ln["mid"] for ln in pr.u["lines"]] == ["842"] and sk.get(P.RECALL_WHY) == 1, "排着队的：派之前再查一遍，撤回的那行去掉", sk)
    # 翻聊天记录那一路
    HIST.clear()
    pipe.mode = "ok"
    hmsg("private", "10008", "10008", "掉线时说的", T0 - 300, 851)
    hmsg("private", "10008", "10008", "撤回的那句", T0 - 290, 852)
    p.recalls.note("852", scope=CFK.recall_scope_for("napcat", SELF, "private", "10008"))
    n0 = len(plat.committed)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 2)
    info = plat.committed[-1].get_extra(MAIN.EXTRA) if len(plat.committed) > n0 else {}
    check(n == 1 and [x[1] for x in info.get("lines") or []] == ["掉线时说的"] and "他撤回了 1 条" in line, "翻记录补：撤回的不补，汇总那一行写着", line)
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    check("他撤回了 1 条" in st and "他撤回了" in p.snapshot()["outages"][0]["skipped_text"], "/补回 和面板的「没补」里看得到「他撤回了」", st)


async def sec_f():
    print("\n[F reset / new：之前的不补、之后的照补；在线时清掉他的没回上 / 延后；名字从指令表取]")
    A, B = "10001", "10002"
    ra = {}
    ms = [msg(A, 22, "第一句"), msg(A, 21, "第二句"), msg(A, 20, "/reset"), msg(A, 19, "重来以后"), msg(A, 18, "人呢")]
    units, sk = run(ms, reset_names=P.RESET_CMDS, reset_at=ra)
    check(units and texts(units[0]) == ["重来以后", "人呢"] and sk.get(P.RESET_WHY) == 2 and sk.get("指令（不补）") == 1,
          "掉线时发了 /reset：他这之前的两句不补（「他后来重置了对话」），/reset 本身照旧「指令（不补）」，之后的照补", (units, sk))
    check(ra.get(A) == float(int(NOW - 20 * 60)), "reset_at 填上他发 reset 的时间", ra)
    units, sk = run(ms)
    check(units and texts(units[0]) == ["第一句", "第二句", "重来以后", "人呢"] and P.RESET_WHY not in sk, "不传 reset_names：跟老的一样（只有指令本身不补）")
    m_r = msg(A, 20, "new")
    units, sk = run([msg(A, 22, "旧话题"), m_r, msg(A, 19, "新话题")], reset_names=P.RESET_CMDS, seen={str(m_r["message_id"])})
    check(units and texts(units[0]) == ["新话题"] and sk.get(P.RESET_WHY) == 1, "在线时收到过的 new（他在线发的）也算：之前的不补", (units, sk))
    g = [msg(B, 22, ("at", SELF), " 帮我看看"), msg(B, 21, "reset"), msg(B, 20, ("at", SELF), " 在吗")]
    units, sk = run(g, scene="group", reset_names=P.RESET_CMDS)
    check(units and texts(units[0]) == ["帮我看看", "在吗"] and P.RESET_WHY not in sk,
          "群里没 @、没前缀的「reset」（AstrBot 不会被唤醒）：不算重置", (units, sk))
    g2 = [msg(B, 22, ("at", SELF), " 帮我看看"), msg(B, 21, ("at", SELF), " reset"), msg(B, 20, ("at", SELF), " 在吗")]
    units, sk = run(g2, scene="group", reset_names=P.RESET_CMDS)
    check(units and texts(units[0]) == ["在吗"] and sk.get(P.RESET_WHY) == 1, "群里 @ 它发 reset：算（之前的不补）", (units, sk))
    g3 = [msg(B, 22, ("at", SELF), " 帮我看看"), msg("10003", 21, "/reset"), msg(B, 20, ("at", SELF), " 在吗")]
    units, sk = run(g3, scene="group", reset_names=P.RESET_CMDS)
    check(units and texts(units[0]) == ["帮我看看", "在吗"], "别人发的 reset：不动他的", units)
    # main.py：在线时看到他发 /reset → 清掉他这个对话的没回上 / 延后
    p, plat, pipe, clock = await plugin(ctx430())
    ev = Ev("10005", text="FAILNOW 之前那句", mid="901", ts=time.time() - 30)
    await live_turn(p, ev)
    await turn_err(p, ev)
    p.tr.defer(F.defer_rec(unit("private", "10005", "10005", [902], t=time.time() - 20), "群管说了算：群管让它静音着", time.time(),
                           umo="napcat:FriendMessage:10005", kind="restart"))
    p.tr.defer(F.defer_rec(unit("private", "10006", "10006", [903], t=time.time() - 20), "群管说了算：群管让它静音着", time.time(),
                           umo="napcat:FriendMessage:10006", kind="restart"))
    q = p._queue([unit("private", "10005", "10005", [904], t=time.time() - 15)], p._conf(), {})
    m = len(LOG)
    await p.on_message(Ev("10005", text="/reset"))
    check(not [r for r in p.tr.failed if r.get("uid") == "10005"] and [d["uid"] for d in p.tr.deferred] == ["10006"],
          "在线时他发 /reset：他这个对话的没回上、延后清掉（别人的不动）", (p.tr.failed, p.tr.deferred))
    check("重置了对话" in logs_since(m) and "10005" not in logs_since(m), "日志写一行（打码）", logs_since(m)[-200:])
    k, why = await p._prep(q[0], {})
    check(k == F.SKIP, "排着队的他那条（reset 之前的）：派之前再查一遍，不派", (k, why))
    await p.on_message(Ev("10006", text="/help"))
    check([d["uid"] for d in p.tr.deferred] == ["10006"], "别的指令：不清")
    # 翻聊天记录：掉线时他发了 reset，他更早的「没回上」也划掉
    HIST.clear()
    ev7 = Ev("10007", text="FAILNOW 很早以前的", mid="911", ts=T0 - 900)
    await live_turn(p, ev7)
    await turn_err(p, ev7)
    hmsg("private", "10007", "10007", "掉线时第一句", T0 - 300, 912)
    hmsg("private", "10007", "10007", "/reset", T0 - 200, 913)
    hmsg("private", "10007", "10007", "重来以后", T0 - 100, 914)
    n0 = len(plat.committed)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 2)
    info = plat.committed[-1].get_extra(MAIN.EXTRA) if len(plat.committed) > n0 else {}
    check(n == 1 and [x[1] for x in info.get("lines") or []] == ["重来以后"] and "他后来重置了对话 2 条" in line and "指令（不补） 1 条" in line
          and not [r for r in p.tr.failed if r.get("uid") == "10007"], "翻记录补：reset 之前的（掉线时那句 + 更早没回上的那句）都不补，之后的照补", line)
    # 指令表：改过名、加过别名的 reset 认得；指令组里的子指令不算；拿不到只认字面的
    check(p._reset_names() == ("new", "reset"), "指令表拿不到：只认字面的 reset / new", p._reset_names())

    class F_:
        def __init__(self, name, alias=(), orig=None, parents=None):
            self.command_name, self.alias = name, set(alias)
            self._original_command_name = orig or name
            self.parent_command_names = parents if parents is not None else [""]

        def get_complete_command_names(self):
            return [f"{pa} {c}" if pa else c for c in [self.command_name] + sorted(self.alias) for pa in self.parent_command_names or [""]]

    reg = [SimpleNamespace(event_filters=[F_("重置", ("清空",), orig="reset")]), SimpleNamespace(event_filters=[F_("new")]),
           SimpleNamespace(event_filters=[F_("reset", parents=["记账"])]), SimpleNamespace(event_filters=[F_("help")])]
    _mod("astrbot.core.star")
    _mod("astrbot.core.star.star_handler", star_handlers_registry=reg)
    try:
        p._cmd_cache = (0.0, (), ())
        check(set(p._reset_names()) == {"重置", "清空", "new"} and {"help", "记账 reset", "重置"} <= set(p._cmd_names()),
              "指令表拿得到：reset 改了名（重置）、加了别名（清空）也认得；「记账 reset」这种子指令不算重置", (p._reset_names(), p._cmd_names()))
        check(p._is_reset("清空", "private") and not p._is_reset("reset", "private") and p._is_reset("/重置", "group")
              and not p._is_reset("清空", "group") and p._is_reset("清空", "group", how="@ 了你"),
              "私聊发别名算；改了名以后字面的 reset 不算；群里要前缀 / @ 它")
    finally:
        sys.modules.pop("astrbot.core.star.star_handler", None)
        sys.modules.pop("astrbot.core.star", None)
        p._cmd_cache = (0.0, (), ())


async def sec_g():
    print("\n[G 唤醒词：剥掉以后才看是不是指令；也算叫它名字；纯字母数字的名字按词边界认]")
    W = ("小鱼",)
    check(not P.is_cmd("小鱼 在吗", wake=W) and P.is_cmd("小鱼 reset", ("/",), ("reset",), W) and P.is_cmd("小鱼reset 一下", names=("reset",), wake=W)
          and P.is_cmd("/x", wake=W), "wake=('小鱼',)：「小鱼 在吗」不是指令、「小鱼 reset」「小鱼reset 一下」是、「/x」是")
    check(P.is_cmd("小鱼 帮我看看", ("/", "小鱼")) and P.is_cmd("/reset") and P.is_cmd("reset 在吗", ("/",), ("reset", "new"))
          and not P.is_cmd("帮我 reset 一下", names=("reset",)) and not P.is_cmd("resetting", names=("reset",)),
          "老的调用法结果不变（prefixes 里的一律算指令）")
    check(P.cmd_head("小鱼 reset", (), ("reset",), W) == (True, "wake", "reset") and P.cmd_head("/new 换个", ("/",), ("new",)) == (True, "prefix", "new")
          and P.cmd_head("reset", (), ("reset",)) == (True, "name", "reset") and P.cmd_head("小鱼", (), ("reset",), W) == (False, "", ""),
          "cmd_head：怎么认出来的、开头的指令名")
    check(P.is_cmd("小鱼r 在吗", names=("eset",), wake=("小鱼", "小鱼r")) is False and P.is_cmd("小鱼reset", names=("reset",), wake=("小鱼r", "小鱼")),
          "前缀互相包含：哪种剥法是指令都算（AstrBot 剥的是配置里排前面的那个）")
    check(P.split_wake(["/", "小鱼", "#", "bot", "  ", "!"]) == (("/", "#", "!"), ("小鱼", "bot")), "唤醒前缀分成符号的和唤醒词")
    check(P.wants_open("小鱼 在吗", ("/",), (), wake=W) and not P.wants_open("小鱼 在吗", ("/", "小鱼")), "「小鱼 在吗」交给模型：记进 open（崩了开机照补）")
    check(P.bot_names(["阿鱼"], "", False, wake=("小鱼", "鱼", "阿鱼")) == ["阿鱼", "小鱼"] and P.bot_names(["小鱼"], "测试鱼", False) == ["小鱼"],
          "唤醒词（至少 2 个字）并进名字，不重复；不传 wake 跟老的一样")
    check(not P.names_called("我是robot", ["bot"]) and P.names_called("bot 在吗", ["bot"]) and P.names_called("Bot!", ["bot"])
          and P.names_called("BOT在吗", ["bot"]) and not P.names_called("said it", ["AI"]) and P.names_called("问问AI", ["AI"]),
          "纯字母数字的名字按词边界认：「bot」不算「robot」，「AI」不算「said」；后面跟汉字、标点算")
    check(P.names_called("小鱼干真好吃", ["小鱼"]) and P.names_called("我找小鱼", ["小鱼"]) and not P.names_called("鱼", ["鱼"])
          and P.names_called("Fat Fish 在吗", ["fat fish"]) and not P.names_called("Fat Fishy", ["Fat Fish"]),
          "中文照旧按子串认（「小鱼干」也算，复核不加排除词）；一个字的名字不认；带空格的英文名也按词边界")
    units, _ = run([msg("10002", 20, "小鱼 帮我看看")], scene="group", names=P.bot_names([], wake=W), cmd_prefixes=("/",), wake=W)
    check(len(units) == 1 and units[0]["how"] == "叫了你的名字", "群里只叫唤醒词「小鱼 帮我看看」（没 @）：算找它、照补（以前整条当指令丢了）", units)
    units, sk = run([msg("10002", 20, "小鱼 reset")], scene="group", names=P.bot_names([], wake=W), cmd_prefixes=("/",), cmd_names=("reset",),
                    wake=W)
    check(not units and sk.get("指令（不补）") == 1, "「小鱼 reset」：指令，不补", sk)
    p, plat, pipe, clock = await plugin(ctx430(conf={"wake_prefix": ["/", "小鱼", "#"]}))
    check(p._cmd_prefixes() == ("/", "#") and p._wake_words() == ("小鱼",) and "小鱼" in p._names("napcat"),
          "main：符号前缀放 prefixes（再加上「/」），「小鱼」放 wake、也算名字", (p._cmd_prefixes(), p._wake_words(), p._names("napcat")))
    HIST.clear()
    hmsg("group", "7004", "10008", "小鱼 帮我看看", T0 - 300, 921)
    hmsg("group", "7004", "10009", "小鱼 reset", T0 - 280, 922)
    hmsg("group", "7004", "10010", "#在吗", T0 - 260, 923)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 2)
    infos = [e.get_extra(MAIN.EXTRA) for e in plat.committed]
    check(n == 1 and infos[0]["uid"] == "10008" and infos[0]["how"] == "叫了你的名字" and "指令（不补） 2 条" in line,
          "翻记录补：「小鱼 帮我看看」照补；「小鱼 reset」「#在吗」（符号前缀）当指令不补", line)
    ev = Ev("10011", scene="group", gid="7004", text="小鱼 在吗")
    info = p._event_info(ev)
    check(info and info["how"] == "叫了你的名字", "在线时：唤醒词开头的也认成「叫了你的名字」（跟离线那边一个口径）", info)


def sec_h():
    print("\n[H classify：全局故障 / 这个会话的问题 / 认不出]")
    G = ["Error code: 402 - {'error': {'message': 'Insufficient Balance', 'type': 'invalid_request_error'}}", "Request timed out.",
         "APIConnectionError: Connection error.", "Error code: 429 - Too Many Requests", "Error code: 503 - Service Unavailable",
         "AuthenticationError: Error code: 401 - invalid api key", "Error code: 403 - Forbidden", "余额不足，请充值", "账户已欠费",
         "请求超时", "All chat models failed: KeyError: 'choices'", "All available chat models are unavailable.",
         "LLM 请求失败：未找到任何可用的对话模型（提供商）", "overloaded_error: Overloaded", "Error code: 400 - Insufficient Balance"]
    S = ["Error code: 400 - {'error': {'code': 'content_filter'}}", "内容审核未通过", "Content Exists Risk",
         "This model's maximum context length is 8192 tokens", "上下文过长", "BadRequestError: Error code: 400 - invalid_request_error",
         "All chat models failed: BadRequestError: Error code: 400 - Content Exists Risk", "输入包含敏感内容", "prompt is too long"]
    U = ["", "模型什么都没回", "活人感的兜底记了回不上", "呜呜我脑子短路了", "KeyError: 'x'"]
    bad_g = [x for x in G if E.classify(x) != E.CLS_GLOBAL]
    bad_s = [x for x in S if E.classify(x) != E.CLS_SESSION]
    bad_u = [x for x in U if E.classify(x) != E.CLS_UNKNOWN]
    check(not bad_g, "全局故障：欠费、超时、连不上、429、5xx、401/402/403、All chat models failed、都不可用、一个模型都没配", bad_g)
    check(not bad_s, "这个会话的问题：内容审核、上下文太长、400 / invalid request（包在 All chat models failed 里也算这个会话的）", bad_s)
    check(not bad_u, "认不出的：unknown（按这个会话的算）", bad_u)
    check(E.classify("Error code: 4290 - x") == E.CLS_UNKNOWN and E.classify("message 15000 too") == E.CLS_UNKNOWN,
          "状态码要整个数对上（4290、15000 里的 429 / 500 不算）")
    check(E.raw_error_text(rc430("error", "ProviderError: 429 rate limit"), resp("截过的", role="err")) == "ProviderError: 429 rate limit"
          and E.raw_error_text(SimpleNamespace(), resp("Request timed out.", role="err")) == "Request timed out.",
          "原文优先用 4.30 的 run_error；4.29.4（没有 run_end_reason）用回复里的字")
    ev = Ev("10001", extra={"_llm_error_code": "noProvider", "_llm_error_message": "LLM 请求失败：未找到任何可用的对话模型（提供商）"})
    check(E.decorate_cls_text(ev, "persona_custom_error", "呜呜我网络超时了") == ""
          and E.classify(E.decorate_cls_text(ev, "error_code:noProvider", "")) == E.CLS_GLOBAL,
          "人格自定义的报错文案（主人写的台词）：不拿它认（unknown）；4.30 请求前就失败的读事件上的文案")


async def sec_i():
    print("\n[I 全局故障修好以后跨会话补：global 类补、session 类不补、每个会话 30 分钟一次、开关关了跟老的一样]")
    p, plat, pipe, clock = await plugin(ctx430())
    ua, ub, ug = "napcat:FriendMessage:10001", "napcat:FriendMessage:10003", "napcat:GroupMessage:7001"
    eva = Ev("10001", text="FAILNOW 帮我查天气")
    await live_turn(p, eva)
    await turn_err(p, eva, "ProviderError: Error code: 402 - Insufficient Balance")
    evg = Ev("10002", scene="group", gid="7001", text="FAILNOW 敏感的", at_me=True)
    await live_turn(p, evg)
    await turn_err(p, evg, "Error code: 400 - content_filter")
    evb = Ev("10003", text="FAILNOW 订闹钟")
    await live_turn(p, evb)
    await p.on_llm_resp(evb, resp("All chat models failed: RateLimitError: Error code: 429", role="err"))
    cls = {r["umo"]: r.get("cls") for r in p.tr.failed}
    check(cls == {ua: E.CLS_GLOBAL, ug: E.CLS_SESSION, ub: E.CLS_GLOBAL}, "没回上的记下 cls（on_agent_done 的 run_error / on_llm_response 的 role=err）", cls)
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    check("其中 2 条是全局故障" in st and "全局故障也补别的会话：开" in st, "/补回：全局故障另起一行；设置那一行写着开关", st)
    m = len(LOG)
    evc = Ev("10004", text="你好")
    await live_turn(p, evc)
    t_ok = time.time()
    await p.on_llm_resp(evc, resp("好的"))
    t = logs_since(m)
    check(MAIN.GLOBAL_TASK in p._sess_tasks and "另外补 2 个会话里全局故障" in t and set(p._xs_tried) == {ua, ub},
          "别的会话回上了一句：两个全局故障的会话排进补回（内容审核那个不排）", t[-300:])
    check(not re.search(r"\d{5,}", t) and "10001" not in t, "日志打码", t[-300:])
    p._sess_tasks[MAIN.GLOBAL_TASK].cancel()
    n, line, rec = await p._run("model", T0 - 3600, time.time(), include_failed=True, only_pid="-", failed_umo=evc.unified_msg_origin,
                                paused=True, also={ua, ub}, before=t_ok)
    who = sorted(e.get_sender_id() for e in plat.committed)
    check(n == 2 and who == ["10001", "10003"] and [r["umo"] for r in p.tr.failed] == [ug],
          "走 B4 的流水线补了两个全局故障的；内容审核那条照旧等它自己的会话", (line, who, [r["umo"] for r in p.tr.failed]))
    info = plat.committed[0].get_extra(MAIN.EXTRA)
    check(info and info["cause"] == "model", "补的那一轮写「那时候你这边出了错」（cause=model）", info)
    # 出错晚于那一句的不算；每个会话 30 分钟最多一次
    eva2 = Ev("10001", text="FAILNOW 又挂了")
    await live_turn(p, eva2)
    await turn_err(p, eva2, "Request timed out.")
    got = p.tr.take_failed(time.time(), 7200, umo="nobody", also={ua}, before=t_ok)
    check(not got, "出错晚于回上的那一句：不拿（那之后又坏了）", got)
    m = len(LOG)
    evd = Ev("10005", text="在吗")
    await live_turn(p, evd)
    await p.on_llm_resp(evd, resp("在"))
    check("另外补" not in logs_since(m), "同一个会话 30 分钟里已经跨会话补过一次：这次不再排", logs_since(m)[-300:])
    p._xs_tried[ua] = time.time() - MAIN.GLOBAL_EVERY - 1
    m = len(LOG)
    eve = Ev("10006", text="在吗")
    await live_turn(p, eve)
    await p.on_llm_resp(eve, resp("在"))
    check("另外补 1 个会话里全局故障" in logs_since(m), "过了 30 分钟：再排一次", logs_since(m)[-300:])
    check(p.tr.global_umos(time.time() + 1, 7200, exclude=ua) == set() and ua in p.tr.global_umos(time.time() + 1, 7200),
          "global_umos：排除回上的那个会话自己")
    for task in list(p._sess_tasks.values()):
        task.cancel()
    # 开关关了：跟老的一样，只等各自的会话
    p, plat, pipe, clock = await plugin(ctx430(), {"gap_sec": 1, "model_fail_global": False})
    eva = Ev("10007", scene="group", gid="7005", text="FAILNOW 帮我查天气", at_me=True)
    await live_turn(p, eva)
    await turn_err(p, eva, "ProviderError: Error code: 402 - Insufficient Balance")
    m = len(LOG)
    evc = Ev("10004", text="你好")
    await live_turn(p, evc)
    await p.on_llm_resp(evc, resp("好的"))
    check(MAIN.GLOBAL_TASK not in p._sess_tasks and "另外补" not in logs_since(m) and "回上了一句" not in logs_since(m)
          and len(p.tr.failed) == 1, "model_fail_global 关了：别的会话回上了不补它（老行为）", logs_since(m)[-300:])
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    check("全局故障" in st and "其中 1 条是全局故障" not in st and "全局故障也补别的会话：关" in st, "/补回：开关关着不写那一行，设置里写「关」", st)
    m = len(LOG)
    evx = Ev("10008", scene="group", gid="7005", text="我也问一句", at_me=True)  # 同一个群里的另一个人：这个会话自己回上了
    await live_turn(p, evx)
    await p.on_llm_resp(evx, resp("好的"))
    check("回上了一句" in logs_since(m) and eva.unified_msg_origin in p._sess_tasks, "它自己的会话回上了：照旧补它（老行为不变）",
          logs_since(m)[-300:])
    for task in list(p._sess_tasks.values()):
        task.cancel()


def sec_j():
    print("\n[J 配置、文件]")
    c = CF.parse_conf({})
    check(c["model_fail_global"] is True and CF.parse_conf({"model_fail_global": "关"})["model_fail_global"] is False,
          "model_fail_global：默认开，认「关」")
    sch = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8-sig"))
    mg = sch.get("model_fail_global") or {}
    # B7 在它后面接着加了几项：这里改成看它还在 v0.1.0 那 10 个键 + show_advanced 的后面（老键不挪），不再要求它是最后一个
    check(mg.get("type") == "bool" and mg.get("default") is True and mg.get("condition") == {"show_advanced": True}
          and len(mg.get("hint") or "") <= 120 and list(sch).index("model_fail_global") == 11,
          "_conf_schema.json：bool、默认开、高级项（挂 show_advanced）、加在老键后面（老键不挪）", mg)
    for f in ("core/pick.py", "core/notes.py", "core/errs.py", "core/track.py", "core/flight.py", "core/view.py", "core/fk.py",
              "tests/test_rules.py"):
        txt = (ROOT / f).read_text(encoding="utf-8")
        check(not re.search(r"\d{6,}", txt), f"{f} 里没有 6 位以上的连续数字")


async def sec_k():
    print("\n[K 复查（11-27）：唤醒词只在开头才算叫它；同一段再翻一遍不给同一个人补两遍；「没回上」的记录带着原来的种类]")
    W = ("小鱼",)
    # 唤醒词只认开头（跟 AstrBot 一样）
    check(P.wake_called("  小鱼 在吗", W) == "小鱼" and P.wake_called("小鱼在吗", W) == "小鱼" and P.wake_called("我家小鱼又不吃东西了", W) == ""
          and P.wake_called("@阿木 小鱼 在吗", W) == "" and P.wake_called("小鱼", ()) == "",
          "wake_called：开头是唤醒词才算（前面先 @ 了别人的不算，跟 AstrBot 不唤醒一样）")
    for text in ("我家小鱼又不吃东西了", "这条小鱼真可爱"):
        units, _ = run([msg("10002", 20, text)], scene="group", names=[], wake=W)
        check(not units, f"唤醒词「小鱼」、名字没填：群里「{text}」只是提到它，不算找它（以前并进名字表，任意位置都算）", units)
    units, _ = run([msg("10002", 20, "小鱼 在吗")], scene="group", names=[], wake=W)
    check(len(units) == 1 and units[0]["how"] == "叫了你的名字", "「小鱼 在吗」（以唤醒词开头）：算叫它、照补", units)
    units, _ = run([msg("10002", 20, "小鱼干真好吃")], scene="group", names=[], wake=W)
    check(len(units) == 1, "「小鱼干真好吃」以唤醒词开头：AstrBot 在线时也会被它唤醒（startswith），补回跟它一个口径", units)
    units, _ = run([msg("10002", 20, "this bot is slow")], scene="group", names=[], wake=("bot",))
    units2, _ = run([msg("10002", 20, "bot 在吗")], scene="group", names=[], wake=("bot",))
    check(not units and len(units2) == 1, "英文唤醒词「bot」：「this bot is slow」不算，「bot 在吗」算", (units, units2))
    units, _ = run([msg("10002", 20, "我家小鱼又不吃东西了")], scene="group", names=["小鱼"], wake=W)
    check(len(units) == 1, "配置里填了「小鱼」当它的名字：任意位置照旧算（配置的名字不受影响）", units)
    p, plat, pipe, clock = await plugin(ctx430(conf={"wake_prefix": ["/", "小鱼"]}))
    check("小鱼" not in p._names("napcat", wake=False) and "小鱼" in p._names("napcat"),
          "main：按任意位置认的名字表里不再有唤醒词（唤醒词另给、只认开头）", (p._names("napcat", wake=False), p._names("napcat")))
    check(p._event_info(Ev("10003", scene="group", gid="7004", text="我家小鱼又不吃东西了")) is None
          and (p._event_info(Ev("10003", scene="group", gid="7004", text="小鱼 在吗")) or {}).get("how") == "叫了你的名字",
          "在线时一样：「我家小鱼…」不记成找它的（不进 open，崩了也不补）；「小鱼 在吗」照记")
    # 同一段再翻一遍（拿不到记录整段放回 / 只欠一个对话的重试 / 开机两笔重叠）：截掉的那几行不另补一遍
    seven = [msg("10001", 20 - i, f"第{i + 1}句") for i in range(7)]
    back = NOW - 60
    u1, sk1 = run(seven, max_lines=5, covered_until=back)
    done = {ln["mid"] for ln in u1[0]["lines"]} if u1 else set()
    u2, sk2 = run(seven, max_lines=5, covered_until=back, done=done)
    check(u1 and [ln["text"] for ln in u1[0]["lines"]] == [f"第{i}句" for i in range(3, 8)] and sk1.get("一个对话最多补几条（多的没带上）") == 2,
          "（准备）7 句、每个对话最多 5 条：补了最近的 5 句，截掉 2 句", (u1, sk1))
    check(not u2 and sk2.get(P.MERGED_WHY) == 2 and sk2.get("补过了") == 5,
          "同一段再翻一遍（重启 / 断线那段，恢复以后它说的话不算回过他）：截掉的那 2 句算并进了上一次，不给他再补一次", (u2, sk2))
    u3, sk3 = run(seven + [msg("10001", 5, "又来一句")], max_lines=5, covered_until=back, done=done)
    check(u3 and [ln["text"] for ln in u3[0]["lines"]] == ["又来一句"], "他补过的那条之后又说的：照补（只挡更早的）", u3)
    # 「没回上」的记录带着原来的种类和掉线那段（core/pick.py merge_failed）
    base = {"pid": "napcat", "scene": "private", "peer": "10004", "uid": "10004", "name": "阿珍", "unit": "napcat|private|10004"}
    rs = dict(base, key="napcat:71", keys=["napcat:71"], text="重启时问的", t=NOW - 900, replay="restart", **{"from": NOW - 3600, "to": NOW - 600})
    us = P.merge_failed([rs], 5)
    check(us and us[0]["cause"] == "restart" and us[0]["t_from"] == NOW - 3600 and us[0]["t_to"] == NOW - 600,
          "重启那段的记录：对话带上原来的种类和掉线那段", us)
    on = dict(base, key="napcat:72", keys=["napcat:72"], text="在线时出错的", t=NOW - 300)
    us2 = P.merge_failed([on], 5)
    us3 = P.merge_failed([rs, on], 5)
    us4 = P.merge_failed([dict(rs, **{"from": 0, "to": 0})], 5)
    check(us2[0]["cause"] == "model" and us3[0]["cause"] == "mixed" and us4[0]["t_from"] == 0.0,
          "在线时模型出错的（没有 replay）：model；两种都有：mixed；重启那段却没存时间窗：不拿这一次的时间冒充（写 0）", (us2, us3, us4))
    note = N.model_note(dict(us3[0], lines=[[ln["t"], ln["text"]] for ln in us3[0]["lines"]], **{"from": us3[0]["t_from"],
                                                                                                   "to": us3[0]["t_to"]}), NOW, TZ)
    check(N.CAUSE_MIXED in note and "你掉线的那段" in note, "mixed 的事实段：写「掉线了、出了错」，带掉线那段", note)


async def main():
    sec_a()
    sec_b()
    await sec_c()
    await sec_d()
    await sec_e()
    await sec_f()
    await sec_g()
    sec_h()
    await sec_i()
    sec_j()
    await sec_k()
    t = "\n".join(m for _, m in LOG)
    raw = re.findall(r"\d{5,}", t)
    leaked = [u for u in NAMES if u in t] + [nm for nm in NAMES.values() if nm in t]
    check(not raw and not leaked and "[号]" not in t, "整个过程的日志里没有号码、没有全名（都在拼字之前打了码）", (raw[:3], leaked[:3]))
    for q in PLUGINS:
        await q.terminate()


try:
    asyncio.run(main())
except Exception as e:  # noqa: BLE001  改坏了的代码让后面的步骤跑不下去：记一项没过，照样打出结果那一行
    import traceback

    check(False, f"测试中途出错（后面的没跑）：{e!r}", traceback.format_exc()[-900:])
TMP.cleanup()
ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""派发流水线（B4：catchup-01 / 03 / C1 / C3 / 15⑤）的单测：core/flight.py、core/track.py、core/yields.py 的纯逻辑用假时钟测；
main.py 串起来的部分造几样假的 AstrBot（跟 test_hooks 一样，不装 AstrBot 也能跑）：python tests/test_dispatch.py [插件目录]

  A Flight：交出去不算补过、进了模型算一次（只算一次）；结局只定一次；被并走 / 请求前就失败 / 45 秒没进模型 / 2 分钟没结局
  B 排队（run_batch，假时钟）：同一个会话一轮一轮来、不同会话隔 gap_sec；第一条探路：没回上就停（剩下的先停）、
    没进模型接着探；断线剩下的都延后；关掉了剩下的都延后
  C 正在回（wait_idle）、连接判定（conn_quiet）、链里有没有真内容、对话 ↔ 延后 / 没回上的记录
  D Tracker：占位（在途的别的路不捡）、延后队列存档读回来还在（没延后过不多写键）、直接记「没回上」、先停下的任何一个会话回上了就放出来
  E 让路表：每行字段齐全、有输出增强 outputpro / error_pro / 天使之心 / AstrBot 的几个选项；认得出装了哪个
  F main.py 两段式「补过」：交出去只占位；进了模型算一次；45 秒没进模型算处理过；被并走回延后（最多 3 次）；出错回 failed
  G 一批先补一个探路：第一条模型又出错 → 剩下的不派、转成「补的时候模型又出错，先停了」（带着原来的行和键）→ 任何一个会话回上了一起放出来；
    同一个群里两个人：第二个等第一个有了结局才派
  H 延后：群管静音 / 活人感免打扰 + 被 @ 也不回 / 断线 / 正在回 都进延后、不算补过；放行后照补；过期的记「延后期间过期」（v0.3.0 以前叫「让路期间过期」）；
    读回存档还在；/补回、面板写「延后 N 条（原因）」；连接判定：没动静、现问也问不通才延后
  I 补回那一轮：出错 → 不发报错、不 @（先记下来、替天使之心收口）；普通那一轮的报错照旧发；链里只剩空白字 → 不加 @、算处理过；
    「这期间已经回过就不发」在优先级 100 的钩子里判
  J 锁只包住收集：派发的时候锁是空的；正在补的时候「/补回 现在」回「正在补」；派之前再查一次（被别的路补过的那几行去掉）
  K 会话隔离：「正在回」按「发送人_群号」那个会话查；开机认出装了输出增强写一行；整个过程日志里没有号码、没有全名
  M 「这一阵」先不补（统一做法十一.4）：重启那段翻到的、模型出错没回上的（那个会话回上了一句）、延后的放行了 —— 都不补，记进「没补」
    （「面板设了先不补（到 16:00）」，按条数），没回上的记录拿掉（过后也不再补）；他本人又来找它也不并进去；等「正在回」那一会儿刚设上的
    也拦得住；/补回 现在先拒（说清去哪撤销）；演习照跑、备注一句；/补回 第一行下面写临时设置；撤销以后照补；设 / 撤 / 到点各记一行日志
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
TMP = tempfile.TemporaryDirectory(prefix="catchup-dispatch-")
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
pkg = types.ModuleType("fishdispatch")
pkg.__path__ = [str(ROOT)]
sys.modules["fishdispatch"] = pkg
MAIN = importlib.import_module("fishdispatch.main")
fk = MAIN.fk
F = importlib.import_module("fishdispatch.core.flight")
T = importlib.import_module("fishdispatch.core.track")
P = importlib.import_module("fishdispatch.core.pick")
Y = importlib.import_module("fishdispatch.core.yields")
V = importlib.import_module("fishdispatch.core.view")
N = importlib.import_module("fishdispatch.core.notes")
CAPS = importlib.import_module("fishdispatch.core.caps")
MAIN.HB_SEC = 3600  # 心跳别在测试中途自己跑（它会去放行延后的、按假时钟判超时）
MAIN.BACK_WAIT = 3600  # 「这个会话回上了一句 → 15 秒后补」：测试里手动调，别让它自己跑
NAME = MAIN.PLUGIN_NAME
SELF = "9999"
NAMES = {"10001": "阿木", "10002": "小橙", "10003": "老王", "10004": "阿珍", "10005": "阿乐", "10006": "阿凯", "10007": "阿亮",
         "10008": "阿梅", "10009": "阿飞", "10010": "大刘", "10011": "路人"}
MID = [300]
T0 = time.time()


class FakeClock:
    """假时钟：sleep 只往前拨表、顺手跑到点了的活（假流水线：进模型、回话、发出去）；不真等"""

    def __init__(self, t=None):
        self.t = float(T0 if t is None else t)
        self.jobs, self.seq, self.sleeps = [], 0, []

    def now(self):
        return self.t

    def after(self, dt, fn):
        self.seq += 1
        self.jobs.append((self.t + float(dt), self.seq, fn))

    async def run_due(self, target):
        while True:
            due = sorted(j for j in self.jobs if j[0] <= target)
            if not due:
                return
            j = due[0]
            self.jobs.remove(j)
            self.t = max(self.t, j[0])
            r = j[2]()
            if asyncio.iscoroutine(r):
                await r

    async def sleep(self, dt):
        self.sleeps.append(float(dt))
        target = self.t + max(0.0, float(dt))
        await self.run_due(target)
        self.t = max(self.t, target)
        await asyncio.sleep(0)


# ───────── 假的 QQ / 平台 / 别的插件 ─────────
class Ev:
    def __init__(self, uid="10001", scene="private", gid="", text="在吗", at_me=False, pid="napcat", mid=None, extra=None, admin=False):
        MID[0] += 1
        self.pid, self.uid, self.gid, self.scene, self.admin = pid, uid, gid, scene, admin
        chain = ([At(qq=SELF)] if at_me else []) + [Plain(text)]
        self.chain = chain
        raw = {"post_type": "message", "message_type": scene, "sender": {"user_id": uid, "role": "member"}}
        self.message_obj = SimpleNamespace(message_id=str(mid or MID[0]), timestamp=time.time(), message_str=text, raw_message=raw,
                                           self_id=SELF, message=chain)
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


def req():
    return SimpleNamespace(contexts=[{"role": "user", "content": "之前的话"}], system_prompt="人设", prompt="", extra_user_content_parts=[])


def resp(text="", role="assistant"):
    return SimpleNamespace(role=role, completion_text=text, result_chain=None, tools_call_name=[], reasoning_content="", usage=None)


def rc430(reason, err=None):
    return SimpleNamespace(run_end_reason=reason, run_error=err)


RC429 = SimpleNamespace()


def result(text):
    return MessageEventResult().message(text)


class MainRT:
    def __init__(self):
        self.active = {}

    def active_turn(self, umo):
        return self.active.get(umo)


class Ledger:
    def __init__(self):
        self.done = []

    def complete_work(self, chat_id, work_id, status="done", result_summary=""):
        self.done.append((chat_id, work_id, status, result_summary))


class GroupAdmin:
    """群管说了算的公开方法 may_speak（签名照它 main.py 的）"""

    def __init__(self):
        self.muted = set()

    def may_speak(self, group_id, user_id="", addressed=False, platform_id="", admin=False):
        if str(group_id) in self.muted and not (addressed and admin):
            return False, "群管让它静音着"
        return True, ""


class Alive:
    def __init__(self):
        self.q = {"on": False, "span": "", "at_too": False}

    def quiet_now(self):
        return dict(self.q)

    def alive_on(self):
        return True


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

    def add_star(self, name, obj):
        self.stars[name] = SimpleNamespace(name=name, root_dir_name=name, activated=True, star_cls=obj)


def ctx430(**kw):
    return Ctx(agent=SimpleNamespace(_runtimes={"astrbot": MainRT()}), **kw)


HIST = {}  # ("group", 群) / ("private", QQ) -> [OneBot 消息]


def hmsg(scene, peer, uid, text, t, mid, at=False):
    segs = ([{"type": "at", "data": {"qq": SELF}}] if at else []) + [{"type": "text", "data": {"text": text}}]
    m = {"post_type": "message", "message_id": int(mid), "time": int(t), "user_id": int(uid),
         "sender": {"user_id": int(uid), "nickname": NAMES.get(uid, uid), "card": NAMES.get(uid, "") if scene == "group" else "",
                    "role": "member"}, "message": segs}
    if scene == "group":
        m["group_id"] = int(peer)
    HIST.setdefault((scene, str(peer)), []).append(m)
    return m


class Bot:
    def __init__(self):
        self.calls, self.login_fail = [], False

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_login_info":
            if self.login_fail:
                raise ConnectionError("连不上")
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
    """假流水线：commit_event 进来的那条，按剧本在假时钟上跑 main.py 的钩子
    ok / error（4.29.4 接口报错：只有发送前看得到）/ error430（on_agent_done 带 run_end_reason=error）/ steer（被并走）/
    pre_error（请求前就失败）/ none（一直没进模型）/ spaces（被别的插件清成空白字）"""

    def __init__(self):
        self.p = self.clock = None
        self.modes, self.mode = [], "ok"
        self.enter, self.reply = 1.0, 1.0
        self.ctx430 = True
        self.angel = ""  # 给事件塞一个天使之心的 work_id（测收口）
        self.sent = []
        self.reqs = []  # 每一轮交给 on_llm_request 的请求（看事实段加没加）

    def on_commit(self, ev):
        mode = self.modes.pop(0) if self.modes else self.mode
        p, c = self.p, self.clock
        if self.angel:
            ev.set_extra("angelheart_work_id", self.angel)
        # 复查（11-27）：跟真流水线一样，commit 进来的补回也先走一遍消息 handler（event_message_type(ALL)）——
        # 以前的假流水线不跑它，所以「自己的补回刷新了 NapCat 的动静」没测到
        c.after(0.01, lambda: p.on_message(ev))
        if mode == "none":
            return
        if mode == "steer":
            c.after(self.enter, lambda: ev.set_extra("_follow_up_captured", {"target_run_id": "1"}))
            return
        if mode == "pre_error":
            c.after(self.enter, lambda: ev.set_extra("_llm_error_message", "LLM 请求失败：没有可用的模型"))
            return

        async def enter():
            r = req()
            self.reqs.append(r)
            await p.on_llm_req(ev, r)
            if ev.is_stopped():
                return  # on_llm_request 里停了：两版都不叫模型
            await p.on_agent_begin(ev, None)

        async def finish():
            if ev.is_stopped():
                return
            if mode in ("error", "error430"):
                if mode == "error430":
                    await p.on_agent_done(ev, rc430("error", "ProviderError: 402 Insufficient Balance"), resp("x", role="err"))
                ev.set_result(result("LLM 响应错误: Insufficient Balance"))
            else:
                await p.on_llm_resp(ev, resp("好的"))
                await p.on_agent_done(ev, rc430("completed") if self.ctx430 else RC429, resp("好的"))
                ev.set_result(result("   " if mode == "spaces" else "好的"))
            for h in (p.on_decorate_first, p.on_decorate_mid, p.on_decorate_late):
                await h(ev)
                if ev.is_stopped():
                    return
            res = ev.get_result()
            if res is not None and F.chain_has_content(res.chain):
                self.sent.append((ev, list(res.chain)))
                await p.after_sent(ev)

        c.after(self.enter, enter)
        c.after(self.enter + self.reply, finish)


class Plat:
    def __init__(self, pipe):
        self.bot, self.committed, self.pipe = Bot(), [], pipe
        self.lock_seen = []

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
        self.committed.append((self.pipe.clock.now() if self.pipe.clock else 0.0, e))
        self.lock_seen.append(self.pipe.p._lock.locked() if self.pipe.p else None)
        self.pipe.on_commit(e)


PLUGINS = []


async def plugin(ctx, conf=None, clock=None):
    """造一个插件实例（各自一个 data 目录）；时钟换成假的；平台接上假流水线"""
    DATA[0] = Path(TMP.name) / f"p{len(PLUGINS)}"
    p = MAIN.FatfishCatchup(ctx, config=dict({"gap_sec": 1} if conf is None else conf))
    await p.initialize()
    clock = clock or FakeClock()
    p._clock, p._nap, p._wake = clock.now, clock.sleep, None
    pipe = Pipe()
    pipe.p, pipe.clock = p, clock
    pipe.ctx430 = hasattr(ctx, "agent")
    plat = Plat(pipe)
    ctx.platform_manager.platform_insts = [plat]
    p._napcat_seen["napcat"] = clock.now()
    p._self_ids["napcat"] = SELF
    PLUGINS.append(p)
    return p, plat, pipe, clock


def unit(scene, peer, uid, mids, t=None, cause=""):
    """一个对话（跟 core/pick.py 给的一样）：mids = 这个对话的几条消息 id"""
    t = T0 - 600 if t is None else t
    lines = [{"mid": str(m), "t": t + i * 10, "text": f"掉线时第{i + 1}句", "keys": [f"napcat:{m}"]} for i, m in enumerate(mids)]
    u = {"pid": "napcat", "scene": scene, "peer": str(peer), "uid": str(uid), "name": NAMES.get(str(uid), ""), "role": "member",
         "how": "" if scene == "private" else "@ 了你", "self_id": SELF, "key": P.unit_key("napcat", scene, peer, uid),
         "lines": lines, "first": lines[0]["t"], "last": lines[-1]["t"]}
    if cause:
        u["cause"] = cause
    return u


def logs_since(mark):
    return "\n".join(m for _, m in LOG[mark:])


async def sec_hold():
    """M 「这一阵」先不补（十一.4）：拦在派发流水线的 _prep / _launch（兄弟插件那几道闸之前），这段的不补了"""
    print("\n[M 「这一阵」先不补：真拦住、记进「没补」、这段的不补了；撤销以后照补]")
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    m0 = len(LOG)
    r = p.holds.add(MAIN.HOLD_KIND, MAIN.HOLD_GK, hours=2, show=MAIN.HOLD_SHOW)
    why = p._hold_why()
    check(r["ok"] and why.startswith("面板设了先不补（到 ") and p._hold_now() and "这一阵：面板设了先不补" in logs_since(m0),
          "设上了：拦下时的原因「面板设了先不补（到 …）」；记一行日志", (r, why))
    hmsg("private", "10001", "10001", "重启时问的", T0 - 300, 1501)
    hmsg("group", "7001", "10002", "重启时群里问的", T0 - 200, 1502, at=True)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    check(n == 0 and not plat.committed and (rec or {}).get("skipped", {}).get(why) == 2 and f"没补：{why} 2 条" in line
          and not p.tr.held and p.tr.tries("napcat:1501") == 0 and "napcat:1501" in p.tr.seen and "napcat:1502" in p.tr.seen,
          "重启那段翻到的两条：都不补（不建事件、不交出去），记进「没补：面板设了先不补（到 …） 2 条」，不算补过、记成「当时处理过」", line)
    p.tr.add_failed(F.failed_rec(unit("private", "10003", "10003", [1503]), "模型出错", time.time(), umo="napcat:FriendMessage:10003"))
    n, line, rec = await p._run("model", T0 - 3600, time.time(), include_failed=True, only_pid="-", failed_umo="napcat:FriendMessage:10003")
    check(n == 0 and not plat.committed and not p.tr.failed and (rec or {}).get("skipped", {}).get(why) == 1,
          "模型出错没回上的：那个会话回上了一句也不补，记录拿掉（这段的不补了，过后也不再补）", (line, p.tr.failed))
    p.tr.defer(F.defer_rec(unit("private", "10004", "10004", [1504]), "群管说了算：群管让它静音着", time.time(),
                           umo="napcat:FriendMessage:10004"))
    await p._release_deferred()
    check(not p.tr.deferred and not plat.committed, "延后的放行了：也不补（这段的不补了），不再放回延后", p.tr.deferred)
    p.tr.add_failed(F.failed_rec(unit("private", "10005", "10005", [1505]), "模型出错", time.time(), umo="napcat:FriendMessage:10005"))
    ev = Ev("10005", text="人呢")
    rq = req()
    await p.on_message(ev)
    await p.on_llm_req(ev, rq)
    check(not rq.extra_user_content_parts and p.tr.failed and not p.tr.folding,
          "他本人又来找它：之前没回上的不并进这一轮（他这一轮照常走 AstrBot）", rq.extra_user_content_parts)
    p.tr.failed = []
    adm = Ev("10010", text="/补回 现在", admin=True)
    out = [x async for x in p.cmd(adm, "现在")]
    check(out and out[0].startswith(why) and "手动补也先不补" in out[0] and "「这一阵」" in out[0] and "撤销" in out[0] and not plat.committed,
          "/补回 现在：先拒，说清是「这一阵」设了先不补、去哪撤销", out)
    out = [x async for x in p.cmd(Ev("10010", text="/补回 演习", admin=True), "演习")]
    check(out and "备注：" in out[0] and f"{why}：到点前真掉线了也不补" in out[0] and not plat.committed,
          "演习照样能跑（只读），备注一句「这段时间真掉线了也不补」", out)
    out = [x async for x in p.cmd(Ev("10010", text="/补回", admin=True))]
    ls = out[0].splitlines() if out else []
    check(len(ls) > 2 and ls[0].startswith("体检：") and ls[1].startswith("临时 1 条：所有对话先不补（到 "),
          "/补回 第一行下面写现在的临时设置（十一.6）", ls[:3])
    # 等「正在回」那一会儿面板里刚设上的：交出去之前再看一眼
    p.holds.undo(f"{MAIN.HOLD_KIND}|{MAIN.HOLD_GK}")
    sk = {}
    k, pr = await p._prep(unit("private", "10006", "10006", [1506]), sk)
    p.holds.add(MAIN.HOLD_KIND, MAIN.HOLD_GK, hours=1, show=MAIN.HOLD_SHOW)
    k2, why2 = await p._launch(pr.u, pr)
    check(k == F.GO and k2 == F.SKIP and why2 == p._hold_why() and sk.get(why2) == 1 and not plat.committed,
          "建好事件以后、交出去之前才设上的：交出去之前那一下也拦住（记进「没补」）", (k, k2, sk))
    m1 = len(LOG)
    r = p.holds.undo(f"{MAIN.HOLD_KIND}|{MAIN.HOLD_GK}")
    check(r["msg"].startswith("撤销了：所有对话先不补（原来到 ") and not p._hold_why() and "这一阵：面板撤销了「先不补」" in logs_since(m1),
          "撤销：回一句、记一行日志", r)
    n, line, rec = await p._run("manual", T0 - 3600, time.time())
    check(n == 0 and not plat.committed, "撤销只管之后的：先不补那段的两条当「当时处理过」，过后手动补也不补回来（这段的不补了）", line)
    hmsg("private", "10007", "10007", "撤销以后问的", time.time() - 5, 1507)
    n, line, rec = await p._run("napcat", T0 - 3600, time.time() + 5)
    check(n == 1 and len(plat.committed) == 1, "撤销以后：之后该补的照常补（同一段里先不补时的那两条照旧不补）", line)
    p.holds.add(MAIN.HOLD_KIND, MAIN.HOLD_GK, hours=1, show=MAIN.HOLD_SHOW, now=time.time() - 7200)  # 两小时前设的、一小时：早到点了
    m2 = len(LOG)
    check(not p._hold_now() and not p._hold_why() and "这一阵：面板设的「先不补」到点了" in logs_since(m2),
          "到点自己恢复：读的时候清掉，记一行「到点了」", logs_since(m2)[-200:])


async def sec_review(Ev):
    """复查（11-27）的几条：自己的补回 / 4.30 唤醒事件不算 NapCat 的动静、批次中途断了剩下的延后；唤醒事件不进收到过 / 对话 / 没回上；
    没建成的放回延后；会话隔离两个都问；4.29.4 没有对话模型先延后；探路失败而「模型出错也补」关着不扔；被并进出错那一轮的记成没回上；
    进模型之前就停；TTS / 合并转发不 @；贴表情不按「回他的 @」问群管；先停下的再放出来照原来的种类写事实段"""
    print("\n[L 复查（11-27）]")
    # ── 1 / 15：自己合成的补回走一遍消息 handler，不刷新「最后一次收到 NapCat 的东西」；批次中途断了，剩下的延后 ──
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    for i, uid in enumerate(("10001", "10002", "10003", "10004")):
        hmsg("private", uid, uid, f"断线时第{i + 1}个", T0 - 400 + i * 10, 1301 + i)
    seen0 = p._napcat_seen["napcat"] = clock.now() - 88  # 88 秒前收到过 NapCat 的东西：第一条派的时候还算连着（90 秒窗口）
    p._napcat_ok.clear()
    clock.after(0.5, lambda: setattr(plat.bot, "login_fail", True))  # 第一条交出去以后 NapCat 断了
    n, line, rec = await p._run("napcat", T0 - 3600, T0 + 5)
    dq = sorted(k for d in p.tr.deferred for k in d["keys"])
    check(n == 1 and len(plat.committed) == 1 and dq == ["napcat:1302", "napcat:1303", "napcat:1304"]
          and all(d["why"] == F.CONN_WHY for d in p.tr.deferred) and p._napcat_seen["napcat"] == seen0,
          "补回那条回到消息 handler 不再刷新 NapCat 的动静：交出第一条以后 NapCat 断了，剩下的进延后「QQ 又断了」（以前一直判成连着）",
          (line, p._napcat_seen.get("napcat") - seen0))
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    for i, uid in enumerate(("10005", "10006", "10007")):
        hmsg("private", uid, uid, f"闪断时第{i + 1}个", T0 - 300 + i * 10, 1311 + i)
    plat.bot._wsr_api_clients = {SELF: object()}
    p._napcat_seen["napcat"] = clock.now()  # 刚有过动静（还在 90 秒窗口里）
    clock.after(0.5, lambda: plat.bot._wsr_api_clients.clear())  # 反向 WS 断了：aiocqhttp 把它从连接表里删掉
    n, line, rec = await p._run("napcat", T0 - 3600, T0 + 5)
    check(n == 1 and sorted(k for d in p.tr.deferred for k in d["keys"]) == ["napcat:1312", "napcat:1313"]
          and all(d["why"] == F.CONN_WHY for d in p.tr.deferred),
          "反向 WS 的连接表空了（这次运行里见过它有号）：不等 90 秒没动静，剩下的马上进延后", line)

    # ── 9 / 14：4.30 的 AgentWakeupEvent（定时任务 / 后台任务）不是真人找它 ──
    class WakeEv(Ev):
        event_kind = "agent_wakeup"

        def __init__(self, source="cron", uid="astrbot", umo="napcat:GroupMessage:7001", scene="group"):
            super().__init__(uid, scene=scene, gid="", text="<system_reminder># CRON JOB CONTEXT 八点提醒")
            self.source = source
            self.message_obj.raw_message = "<system_reminder># CRON JOB CONTEXT 八点提醒"  # 唤醒事件的 raw_message 是提示词字符串
            self.unified_msg_origin = umo

        def get_self_id(self):
            return ""  # 4.30 定时唤醒没有 self_id

    p, plat, pipe, clock = await plugin(ctx430())
    seen0 = p._napcat_seen.get("napcat")
    wk = WakeEv()
    check(fk.event_origin(wk) == "cron", "（准备）假的定时任务唤醒认得出是 cron", fk.event_origin(wk))
    await p.on_message(wk)
    await p.on_llm_req(wk, req())
    await p.on_agent_begin(wk, None)
    await p.on_agent_done(wk, rc430("error", "ProviderError: 402 Insufficient Balance"), resp("x", role="err"))
    check(p._napcat_seen.get("napcat") == seen0 and not p.tr.convs and not p.tr.seen and not p.tr.open and not p.tr.asking
          and not p.tr.failed and not p._busy.busy("napcat:GroupMessage:7001"),
          "定时任务唤醒（发件人 astrbot、没有群、raw_message 是字符串）：不算 NapCat 的动静，不进收到过 / 对话 / 正在等 / 没回上",
          (p.tr.convs, p.tr.asking, p.tr.failed))
    p.tr.add_failed(F.failed_rec(unit("private", "10001", "10001", [1321]), "模型出错", time.time(), umo="napcat:FriendMessage:10001"))
    bt = WakeEv(source="background_task", uid="10001", umo="napcat:FriendMessage:10001", scene="private")
    r = req()
    await p.on_message(bt)
    await p.on_llm_req(bt, r)
    check(not r.extra_user_content_parts and not p.tr.folding and not p.tr.asking and not p.tr.seen,
          "后台任务结果唤醒（发件人复制成原来的人）：不把他之前没回上的并进这一轮、不记「正在等模型回」", (r.extra_user_content_parts, p.tr.asking))
    p.tr.convs["napcat|private|astrbot"] = time.time()  # 老存档里可能记过
    got = await p._convs(plat.bot, "napcat", T0 - 3600, time.time(), p._conf())
    check(("private", "astrbot") not in got, "自己记的对话里对方不是号码的（定时任务唤醒的 astrbot）：不去翻它的聊天记录", got)

    # ── 8：这次没建成 ≠ 不该补：放回延后，最多 BUILD_MAX 次 ──
    p, plat, pipe, clock = await plugin(ctx430())
    plat.create_event = lambda abm: None
    for _ in range(F.BUILD_MAX - 1):
        if not p.tr.deferred:
            await p._dispatch("model", unit("private", "10002", "10002", [1331]), T0 - 3600, T0)
        else:
            await p._release_deferred()
    dq = [d for d in p.tr.deferred if "napcat:1331" in d["keys"]]
    check(dq and dq[0]["why"] == F.BUILD_WHY and dq[0].get("builds") == F.BUILD_MAX - 1 and not plat.committed,
          "合成的那条建不出来：放回延后（记着第几次），不扔", dq)
    m = len(LOG)
    await p._release_deferred()
    check(not p.tr.deferred and F.BUILD_GIVEUP in logs_since(m) and p.tr.tries("napcat:1331") == 0,
          f"建了 {F.BUILD_MAX} 次都没建成：不补了（记进「没补」，不算补过）", logs_since(m)[-300:])
    p, plat, pipe, clock = await plugin(ctx430())
    insts = p.context.platform_manager.platform_insts
    p.context.platform_manager.platform_insts = []  # 派的那一刻平台正在重载
    n, line, rec = await p._run("deferred", T0 - 3600, T0, given=[unit("private", "10003", "10003", [1332])])
    check(n == 0 and [d["why"] for d in p.tr.deferred] == [F.BUILD_WHY], "派的那一刻平台不在：放回延后（以前算「不补了」扔了）", line)
    p.context.platform_manager.platform_insts = insts
    p.tr.take_deferred()
    plat.bot.calls.clear()

    async def conv_no_at(e):
        return SimpleNamespace(payload=e.payload, message=[Plain(" 掉线时找你")])  # 查 get_group_member_info 失败：@ 段被丢掉了

    plat.convert_message = conv_no_at
    n, line, rec = await p._run("restart", T0 - 3600, T0, given=[unit("group", "7001", "10004", [1333])])
    check(n == 0 and not plat.committed and [d["why"] for d in p.tr.deferred] == [F.AT_WHY]
          and any(c[0] == "get_login_info" for c in plat.bot.calls), "群里那条转好以后 @ 它的那段没了、QQ 现问还连着：这一条放回延后（不交出去）", line)
    p.tr.take_deferred()
    plat.bot.login_fail = True
    n, line, rec = await p._run("restart", T0 - 3600, T0, given=[unit("group", "7001", "10004", [1334]),
                                                                 unit("private", "10005", "10005", [1335])])
    check(n == 0 and sorted(k for d in p.tr.deferred for k in d["keys"]) == ["napcat:1334", "napcat:1335"]
          and all(d["why"] == F.CONN_WHY for d in p.tr.deferred), "@ 段没了、现问也问不通：QQ 断了 → 这一条和剩下的都延后", line)

    # ── 16：开了会话隔离，按人关掉的也认 ──
    c = ctx430(conf={"platform_settings": {"unique_session": True}}, per={"napcat:GroupMessage:10006_7001": {"disabled_plugins": [NAME]}})
    p, plat, pipe, clock = await plugin(c)
    sk = {}
    g = await p._dispatch("restart", unit("group", "7001", "10006", [1341]), T0 - 3600, T0, skipped=sk)
    g2 = await p._dispatch("restart", unit("group", "7001", "10007", [1342]), T0 - 3600, T0, skipped=sk)
    check(g is None and sk == {CAPS.GATE_OFF: 1} and g2 is not None and len(plat.committed) == 1,
          "开了会话隔离、WebUI 里只关了他（「QQ号_群号」那个会话）：他的不补；同群别人照补（以前只问没隔离的群 UMO）", sk)

    # ── 19：4.29.4 这个会话没有对话模型：不交出去（报错会被 AstrBot 直接发进群，钩子拦不住）──
    c29 = Ctx()
    c29.prov = None

    async def using(umo=None):
        return c29.prov

    c29.get_using_provider_async = using
    p, plat, pipe, clock = await plugin(c29)
    g = await p._dispatch("restart", unit("private", "10008", "10008", [1351]), T0 - 3600, T0)
    check(g is None and [d["why"] for d in p.tr.deferred] == [F.NOPROV_WHY] and not plat.committed,
          "4.29.4、这个会话拿不到对话模型：放进延后「这个会话没有可用的对话模型」", p.tr.deferred)
    c29.prov = object()
    p30, *_ = await plugin(ctx430())
    check(await p._has_provider("napcat:FriendMessage:10008") is True and await p30._has_provider("x") is True,
          "配好了：放行；4.30（同样的失败走发送前钩子、拦得住）：不查")

    # ── 5：「模型出错没回上的也补」关着时探路失败：剩下的放进延后，过 5 分钟再试 ──
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430(), conf={"gap_sec": 1, "model_fail": False})
    for i, uid in enumerate(("10001", "10002", "10003")):
        hmsg("private", uid, uid, f"重启时第{i + 1}个", T0 - 500 + i * 10, 1361 + i)
    pipe.modes = ["error430"]
    m = len(LOG)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    dq = [d for d in p.tr.deferred]
    check(n == 1 and len(dq) == 2 and all(d["why"] == F.PAUSE_RETRY_WHY and d["next"] > time.time() + 200 for d in dq)
          and not p.tr.failed and f"延后：{F.PAUSE_RETRY_WHY} 2 条" in line and "5 分钟后再试" in logs_since(m),
          "「模型出错没回上的也补」关着、探路失败：剩下的不扔（以前就丢了），放进延后、5 分钟后再试", (line, dq))
    await p._release_deferred()
    check(len(p.tr.deferred) == 2 and len(plat.committed) == 1, "还没到 5 分钟：先不放")
    for d in p.tr.deferred:
        d["next"] = 0
    pipe.mode = "ok"
    await p._release_deferred()
    check(len(plat.committed) == 3 and not p.tr.deferred and p.tr.tries("napcat:1362") == 1, "到了时间：放行照补")

    # ── 12：先停下的再放出来：事实段照原来的种类写（重启那段 + 掉线那段）──
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    hmsg("private", "10004", "10004", "重启时问的", T0 - 900, 1371)
    hmsg("private", "10005", "10005", "也是重启时问的", T0 - 800, 1372)
    pipe.modes = ["error"]
    await p._run("restart", T0 - 3600, T0 + 5)
    pz = [r for r in p.tr.failed if r.get("paused")]
    check(pz and pz[0].get("replay") == "restart" and pz[0].get("from") == T0 - 3600, "先停下的记录带着原来的种类和掉线那段", pz)
    plat.committed.clear()
    pipe.modes, pipe.mode = [], "ok"
    await p._run("model", T0 - 3600, time.time(), include_failed=True, only_pid="-", failed_umo="napcat:FriendMessage:10099", paused=True)
    info = plat.committed[-1][1].get_extra(MAIN.EXTRA) if plat.committed else {}
    note = N.model_note(info, time.time())
    check(info.get("cause") == "restart" and info.get("from") == T0 - 3600 and "掉线了（重启）" in note and "你掉线的那段" in note,
          "放出来补的时候：事实段写「掉线了（重启）」和掉线那段（以前一律写成「出了错没回上」）", note)

    # ── 6：补回那一轮跑的时候别人的话被 AstrBot 并进了这一轮、这一轮又出错 ──
    async def b_says(p_, box):
        evb = Ev("10002", scene="group", gid="7001", text="我也问一句", at_me=True)
        await p_.on_message(evb)
        evb.set_extra("_follow_up_captured", {"target_run_id": "1"})  # 4.30：并进了正在跑的那一轮（自己不进模型）
        box.append(evb)

    p, plat, pipe, clock = await plugin(ctx430())
    pipe.mode, box = "error430", []
    clock.after(1.5, lambda: b_says(p, box))
    m = len(LOG)
    g = await p._dispatch("restart", unit("group", "7001", "10001", [1381]), T0 - 3600, T0)
    await clock.sleep(3)
    ev = plat.committed[-1][1]
    fb = [r for r in p.tr.failed if r.get("uid") == "10002"]
    check(g.end == F.ERROR and ev.is_stopped() and not pipe.sent and fb and fb[0]["umo"] == "napcat:GroupMessage:7001"
          and "napcat:GroupMessage:7001" in p.tr.sess_down and "被并进了补回那一轮" in logs_since(m),
          "并进了出错的补回那一轮的那句：照样记成「没回上」（这个会话回上了一句再补），不跟着被 hush 掉", (fb, logs_since(m)[-300:]))
    p, plat, pipe, clock = await plugin(ctx430(), conf={"gap_sec": 1, "model_fail": False})
    pipe.mode, box = "error430", []
    clock.after(1.5, lambda: b_says(p, box))
    g = await p._dispatch("restart", unit("group", "7001", "10003", [1382]), T0 - 3600, T0)
    await clock.sleep(3)
    sent = pipe.sent[-1][1] if pipe.sent else []
    check(g.end == F.ERROR and sent and "LLM 响应错误" in sent[0].text and not any(isinstance(x, (At, Reply)) for x in sent) and not p.tr.failed
          and P.unit_key("napcat", "group", "7001", "10003") not in p.tr.replied,
          "「模型出错也补」关着：报错照常发出去（不 @、不引用、不算回过他），并进来的那位至少看得到", [type(x).__name__ for x in sent])

    # ── 18：交出去以后、进模型之前就撤回了 / 回过他了：在 on_llm_request 里就停 ──
    p, plat, pipe, clock = await plugin(ctx430())
    uu = unit("private", "10004", "10004", [1391])
    clock.after(0.5, lambda: p.tr.replied.__setitem__(uu["key"], time.time() + 5))
    m = len(LOG)
    g = await p._dispatch("restart", uu, T0 - 3600, T0)
    await clock.sleep(3)
    ev = plat.committed[-1][1]
    check(g.end == F.REPLIED and ev.is_stopped() and not pipe.reqs[-1].extra_user_content_parts and not pipe.sent
          and p.tr.tries("napcat:1391") == 1 and "不叫模型" in logs_since(m),
          "进模型之前它已经回过他了：on_llm_request 里就停（不叫模型，4.30 也不存这一轮的对话记录）、算处理过", (g.end, logs_since(m)[-200:]))
    uu = unit("private", "10005", "10005", [1392, 1393])

    def recall_both():  # 交出去以后、进模型之前他把两条都撤回了（交出去之前撤的，派之前那一遍就去掉了）
        for mid in ("1392", "1393"):
            p.recalls.note(mid, time.time(), scope=MAIN.recall_scope_for("napcat", SELF, "private", "10005"))

    clock.after(0.5, recall_both)
    g = await p._dispatch("restart", uu, T0 - 3600, T0)
    await clock.sleep(3)
    check(g.end == F.RECALLED and plat.committed[-1][1].is_stopped() and not pipe.reqs[-1].extra_user_content_parts,
          "补的那几条他都撤回了：on_llm_request 里就停", g.end)

    # ── 17：会转语音 / 会被包成合并转发：补回那一轮不 @、不引用 ──
    c = ctx430(conf={"provider_tts_settings": {"enable": True}})
    c.tts = object()

    async def tts(umo=None):
        return c.tts

    c.get_using_tts_provider_async = tts
    p, plat, pipe, clock = await plugin(c)
    m = len(LOG)
    g = await p._dispatch("restart", unit("group", "7001", "10006", [1401]), T0 - 3600, T0)
    await clock.sleep(3)
    sent = pipe.sent[-1][1] if pipe.sent else []
    check(g.end == F.SENT and sent and not any(isinstance(x, (At, Reply)) for x in sent) and "不 @、不引用" in logs_since(m),
          "开着语音回复（TTS）：补回那一轮不 @、不引用（不然语音后面跟一条只有「@某人」的空消息）", [type(x).__name__ for x in sent])
    c.tts = None
    g = await p._dispatch("restart", unit("group", "7001", "10007", [1402]), T0 - 3600, T0)
    await clock.sleep(3)
    sent = pipe.sent[-1][1] if pipe.sent else []
    check(sent and isinstance(sent[0], At), "开着但拿不到 TTS 提供商（AstrBot 也不会转）：照常 @")
    p, plat, pipe, clock = await plugin(ctx430(conf={"platform_settings": {"forward_threshold": 1}}))
    g = await p._dispatch("restart", unit("group", "7001", "10008", [1403]), T0 - 3600, T0)
    await clock.sleep(3)
    sent = pipe.sent[-1][1] if pipe.sent else []
    check(g.end == F.SENT and sent and not any(isinstance(x, At) for x in sent), "字数超过「转发消息的字数阈值」（会被包成合并转发）：不 @")

    # ── 13：贴表情不按「回他的 @」问群管说了算 ──
    class QuietGA:
        """群管说了算的「安静」档：只回 @"""

        def may_speak(self, group_id, user_id="", addressed=False, platform_id="", admin=False):
            return (True, "") if addressed else (False, "群管让它安静着")

    for ga, want in ((QuietGA(), 0), (GroupAdmin(), 1)):
        c = ctx430()
        c.add_star("astrbot_plugin_fatfish_groupadmin", ga)
        p, plat, pipe, clock = await plugin(c, conf={"gap_sec": 1, "react_skipped": True})
        tgt = {"pid": "napcat", "scene": "group", "peer": "7001", "uid": "10009", "name": NAMES["10009"], "role": "owner", "self_id": SELF,
               "mid": "1411", "t": time.time() - 9000, "why": "太久以前"}
        got = await p._react([tgt], p._conf())
        check(got == want and len([x for x in plat.bot.calls if x[0] == "set_msg_emoji_like"]) == want,
              "群管说了算让它「安静」（只回 @）的群：没补的不贴表情（原消息是群主发的也不贴）" if not want else "（对照）群管没让它安静：照贴", got)


async def main():
    # ═════════ A Flight ═════════
    print("\n[A 一条补回的结局（Flight）]")
    ends = []
    fl = F.Flight("e1", "napcat:FriendMessage:10001", unit("private", "10001", "10001", [501]), 100.0, on_end=ends.append)
    check(fl.state == F.LAUNCHED and not fl.counted and not fl.end, "交出去：只占着，不算补过")
    check(fl.entered(101.0) and fl.state == F.IN_MODEL and fl.counted, "进了模型：算补了一次")
    check(not fl.entered(102.0), "同一轮再进一次：不再算（一条只算一次）")
    check(fl.finish(F.SENT, 103.0) and not fl.finish(F.ERROR, 104.0) and fl.end == F.SENT and ends == [fl],
          "结局只定一次（第一个说了算），回调只调一次", (fl.end, len(ends)))
    f2 = F.Flight("e2", "u", {}, 100.0)
    check(f2.tick(144.0) == "" and f2.tick(145.0) == F.NO_MODEL and f2.why == F.NO_MODEL_WHY,
          "交出去 45 秒还没进模型：算没进模型（当成被别的插件拦在了模型之前）", (f2.end, f2.why))
    f2.counted = True  # main.py 的回调会这样补记
    check(not f2.entered(150.0) and f2.state == F.LAUNCHED, "超时算过处理过以后才进来：不再算一次")
    f3 = F.Flight("e3", "u", {}, 100.0)
    f3.entered(101.0)
    check(f3.tick(219.0) == "" and f3.tick(220.0) == F.LOST, "进了模型、2 分钟还没结局：不再等（LOST）")
    f4 = F.Flight("e4", "u", {}, 100.0)
    check(f4.tick(101.0, steered=True) == F.STEERED and f4.why == F.STEER_WHY, "被并进别的回合（_follow_up_captured）：STEERED")
    f5 = F.Flight("e5", "u", {}, 100.0)
    f5.entered(101.0)
    check(f5.tick(102.0, steered=True) == "", "进了模型以后不会再被并走（只在交出去、还没进模型时看）")
    f6 = F.Flight("e6", "u", {}, 100.0)
    check(f6.tick(101.0, pre_error="模型报错：没有可用的模型") == F.ERROR, "请求还没发出去就失败了：算出错")
    f7 = F.Flight("e7", "u", {}, 100.0)
    f7.entered(101)
    f7.model_ok = True
    f7.finish(F.LOST, 220)
    check(f7.probe_ok() and not f7.probe_bad(), "模型回了有内容的一条、只是发没发出去不知道：探路算模型通")
    check(F.Flight("e8", "u").probe_bad() is False and F.MODEL_BAD == {F.ERROR, F.LOST}, "没结局的不算探路失败")

    def boom(_):
        raise RuntimeError("收尾坏了")

    f9 = F.Flight("e9", "u", {}, 100.0, on_end=boom)
    check(f9.finish(F.SENT, 101.0) and f9.end == F.SENT, "收尾回调出错：不往外抛，结局照定")
    fls = F.Flights(cap=12)
    for i in range(20):
        g = fls.add(F.Flight(f"x{i}", "u1" if i % 2 else "u2", {}, 100.0 + i))
        if i < 15:
            g.finish(F.SENT, 101.0 + i)
    check(len(fls) <= 12 and all(fls.get(f"x{i}") for i in range(15, 20)), "在途的表有上限：先丢有结局的，在途的不丢", len(fls))
    check([f.eid for f in fls.live("u1")] == ["x15", "x17", "x19"], "live(会话)：这个会话还没结局的，先交出去的在前")
    check(fls.prune(100.0 + 15 + 601) >= 1 and all(fls.get(f"x{i}") for i in range(15, 20)), "有结局的留 10 分钟就清掉")

    # ═════════ B 排队 ═════════
    print("\n[B 一批：同一个会话一轮一轮来、不同会话隔 gap_sec、先补一个探路]")

    async def batch(specs, gap=1.0, closed=None, look=None):
        clock = FakeClock(1000.0)
        fls = F.Flights()
        launches, preps = [], []

        async def prep(u):
            preps.append(u["id"])
            if u.get("skip"):
                return F.SKIP, u["skip"]
            return F.GO, SimpleNamespace(u=u, umo=u["umo"])

        async def launch(u, p):
            if u.get("defer_all"):
                return F.DEFER_ALL, F.CONN_WHY
            if u.get("defer"):
                return F.DEFER, u["defer"]
            g = fls.add(F.Flight(u["id"], p.umo, u, clock.now()))
            launches.append((u["id"], clock.now()))
            end, after = u.get("end", (F.SENT, 1.0))
            if end:
                clock.after(after, lambda g=g, end=end: g.finish(end, clock.now()))
            return F.GO, g

        res = await F.run_batch(specs, prep=prep, launch=launch, flights=fls, sleep=clock.sleep, clock=clock.now, gap_sec=gap,
                                closed=closed, look=look)
        return res, dict(launches), preps, clock, fls

    specs = [{"id": "A", "umo": "u1"}, {"id": "B", "umo": "u1", "end": (F.SENT, 20.0)}, {"id": "C", "umo": "u2"}, {"id": "D", "umo": "u1"}]
    res, at, preps, clock, fls = await batch(specs)
    b_end = fls.get("B").t_end
    check(at["A"] == 1000.0 and at["B"] == 1002.0, "第一条（探路）回上了，下一条隔 gap_sec（1 秒）再派", at)
    check(at["C"] == 1003.0 and at["C"] < b_end, "不同会话：只隔 gap_sec，不等上一个会话的结局", (at, b_end))
    check(at["D"] >= b_end + 1.0, "同一个会话：等上一条（B）有了结局再派（再隔 gap_sec）", (at, b_end))
    check([e for _, e, _, _ in res] == [F.SENT] * 4, "最后等这一批都有结局再返回", [e for _, e, _, _ in res])
    res, at, preps, clock, fls = await batch([{"id": "A", "umo": "u1", "end": (F.ERROR, 1.0)}, {"id": "B", "umo": "u2"},
                                              {"id": "C", "umo": "u3"}])
    check(list(at) == ["A"] and [(e, w) for _, e, w, _ in res[1:]] == [(F.PAUSED, N.PAUSE_WHY)] * 2 and preps == ["A"],
          "第一条模型又出错：剩下的不派（先停了，原因「补的时候模型又出错，先停了」）", (at, res))
    res, at, preps, clock, fls = await batch([{"id": "A", "umo": "u1", "end": ("", 0)}, {"id": "B", "umo": "u2"}, {"id": "C", "umo": "u3"}])
    check(res[0][1] == F.NO_MODEL and at["B"] >= 1045.0 and at["C"] == at["B"] + 2.0,
          "第一条没进模型（不知道模型通不通）：下一条接着探路（等它的结局），探路通了以后照常只隔 gap_sec", at)
    res, at, preps, clock, fls = await batch([{"id": "A", "umo": "u1"}, {"id": "B", "umo": "u2", "defer_all": True},
                                              {"id": "C", "umo": "u3"}])
    check([(e, w) for _, e, w, _ in res[1:]] == [(F.DEFERRED, F.CONN_WHY)] * 2 and "C" not in preps,
          "QQ 又断了：这一条和剩下的全部延后（剩下的连事件都不建）", res)
    res, at, preps, clock, fls = await batch([{"id": "A", "umo": "u1", "defer": "群管说了算：群管让它静音着"},
                                              {"id": "B", "umo": "u1"}, {"id": "C", "umo": "u2", "skip": "这个会话关了掉线补回"}])
    check(res[0][1:3] == (F.DEFERRED, "群管说了算：群管让它静音着") and res[1][1] == F.SENT and res[2][1:3] == (F.SKIPPED, "这个会话关了掉线补回"),
          "一条延后、一条不补：不影响别的（探路落到第一条真交出去的）", res)
    n = [0]

    def closed():
        n[0] += 1
        return n[0] > 1

    res, at, preps, clock, fls = await batch([{"id": "A", "umo": "u1"}, {"id": "B", "umo": "u2"}], closed=closed)
    check(res[1][1:3] == (F.DEFERRED, F.CLOSED_WHY), "关掉了：剩下的放进延后（下次起来接着补）", res)
    res, at, preps, clock, fls = await batch([{"id": "A", "umo": "u1", "end": ("", 0)}, {"id": "B", "umo": "u2"}, {"id": "C", "umo": "u3"}],
                                             look=lambda g: (g.eid == "A", ""))
    check(res[0][1] == F.STEERED and at["B"] == 1001.0 and at["C"] == at["B"] + 2.0,
          "第一条被并进别的回合（等结局的循环从事件上读出来）：下一条接着探路", (res[0][1], at))
    g = F.Flight("w1", "u1", {})
    asyncio.get_running_loop().call_later(0.05, lambda: g.finish(F.SENT))
    t_real = time.time()
    end = await F.wait_end(g, sleep=asyncio.sleep, wake=F.nap_until_end, poll=5.0)
    check(end == F.SENT and time.time() - t_real < 2.0 and not g._waiters,
          "真时钟：一有结局马上醒（不用干等到下一次轮询）", time.time() - t_real)

    # ═════════ C 小工具 ═════════
    print("\n[C 正在回、连接判定、链里有没有真内容、记录转换]")
    clock = FakeClock(1000.0)
    st = await F.wait_idle(lambda: F.BUSY if clock.now() < 1010 else F.IDLE, sleep=clock.sleep, clock=clock.now)
    check(st == F.IDLE and 1010.0 <= clock.now() <= 1012.0 and set(clock.sleeps) == {2.0},
          "这个会话正在回：每 2 秒看一次，空了就派", (st, clock.now(), clock.sleeps[:3]))
    clock = FakeClock(1000.0)
    st = await F.wait_idle(lambda: F.BUSY, sleep=clock.sleep, clock=clock.now)
    check(st == F.BUSY and clock.now() >= 1120.0 and clock.now() <= 1122.0, "一直在回：最多等 2 分钟，还在回 → busy（延后）", clock.now())
    clock = FakeClock(1000.0)
    st = await F.wait_idle(lambda: F.UNKNOWN, sleep=clock.sleep, clock=clock.now)
    check(st == F.UNKNOWN and not clock.sleeps, "查不到这个会话是不是正在回：不等，直接说不知道（延后）")
    check(F.conn_window() == 90 and F.conn_window(40) == 120 and F.conn_window("x") == 90, "没动静的门槛：max(90 秒, 3 × 心跳间隔)")
    check(F.conn_quiet(0, 30, 1000) and not F.conn_quiet(950, 30, 1000) and F.conn_quiet(900, 30, 1000) and not F.conn_quiet(900, 40, 1000),
          "NapCat 没动静：从没收到过 / 超过门槛 → 要现问一次；门槛以内 → 不问")
    check(not F.chain_has_content([Plain("   ")]) and not F.chain_has_content([]) and not F.chain_has_content(None)
          and not F.chain_has_content([At(qq="10001"), Plain("")]) and not F.chain_has_content([Reply(id="1"), At(qq="1")])
          and F.chain_has_content([Plain(" 好的")]) and F.chain_has_content([Plain(""), Image(url="x")]),
          "链里有没有真内容：空白字、只剩 @ / 引用 → 没有；字、图 → 有")
    u = unit("group", "7001", "10002", [601, 602])
    u2, n = F.drop_lines(u, lambda ln: ln["mid"] == "601")
    check(n == 1 and [ln["mid"] for ln in u2["lines"]] == ["602"] and u2["first"] == u2["lines"][0]["t"] and len(u["lines"]) == 2,
          "去掉几行：剩下的重新算最早 / 最晚，原来的不动")
    check(F.drop_lines(u, lambda ln: False) == (u, 0) and F.drop_lines(u, lambda ln: True) == (None, 2), "一行不去：原样；全去：None")
    d = F.defer_rec(u, "群管说了算：群管让它静音着", 1000.0, umo="napcat:GroupMessage:7001", kind="restart", t_from=900.0, t_to=990.0, tries=1)
    check(d["keys"] == ["napcat:601", "napcat:602"] and d["line_keys"] == [["napcat:601"], ["napcat:602"]] and d["unit"] == u["key"]
          and d["why"].startswith("群管说了算") and d["tries"] == 1 and d["kind"] == "restart" and d["from"] == 900.0 and d["at"] == 1000.0
          and d["umo"] and d["uid"] == "10002" and d["peer"] == "7001" and len(d["lines"]) == 2,
          "延后的一条：对话、keys、lines / line_keys、身份字段、umo、原因、时间、试了几次、原来那一次的种类和时间窗都在", d)
    back = F.unit_from_rec(json.loads(json.dumps(d)))
    check(back and [ln["mid"] for ln in back["lines"]] == ["601", "602"] and back["lines"][1]["keys"] == ["napcat:602"]
          and back["key"] == u["key"] and back["scene"] == "group" and back["self_id"] == SELF,
          "存档读回来 → 还原成对话（每行带着自己的消息 id）", back)
    fr = F.failed_rec(u, N.PAUSE_WHY, 1000.0, umo="napcat:GroupMessage:7001", kind="restart", paused=True)
    check(fr["paused"] and fr["why"] == N.PAUSE_WHY and fr["lines"] == d["lines"] and fr["line_keys"] == d["line_keys"]
          and fr["key"] == "napcat:602" and fr["unit"] == u["key"] and fr["replay"] == "restart",
          "先停下的那几条：跟「没回上」的记录一个格式，带着原来的行和键", fr)
    us = P.merge_failed([fr], 5)
    check(us and [(ln["text"], ln["keys"]) for ln in us[0]["lines"]] == [("掉线时第1句", ["napcat:601"]), ("掉线时第2句", ["napcat:602"])],
          "放出来以后：补的还是原来那几条（每条带着自己的消息 id）", us)

    # ═════════ D Tracker ═════════
    print("\n[D 占位、延后队列、直接记「没回上」]")
    tr = T.Tracker({})
    check(tr.hold(["napcat:1", "napcat:2"], "a") == 2 and tr.holder("napcat:1") == "a", "占上了")
    check(tr.hold(["napcat:2", "napcat:3"], "b") == 1 and tr.holder("napcat:2") == "a", "别人占着的不抢")
    check(tr.unhold(by="b") == 1 and tr.unhold(["napcat:1"], by="b") == 0 and tr.unhold(by="a") == 2 and not tr.held,
          "撤：只撤自己占着的")
    tr.hold(["napcat:9"], "old", now=time.time() - T.HOLD_TTL - 1)
    check(not tr.holder("napcat:9") and tr.prune_holds() == 1, f"漏撤的占位 {T.HOLD_TTL // 3600} 小时后自动失效")
    rec = {"key": "napcat:41", "keys": ["napcat:41"], "pid": "napcat", "scene": "private", "peer": "10001", "uid": "10001", "name": "阿木",
           "text": "在吗", "t": time.time() - 60, "unit": "napcat|private|10001", "umo": "napcat:FriendMessage:10001"}
    tr.ask("e1", dict(rec))
    tr.fail("e1", "模型报错")
    tr.hold(["napcat:41"], "x")
    check(not tr.failed_in(rec["umo"]) and not tr.fold_for(rec["unit"], time.time(), 7200) and "napcat:41" not in tr.redo_keys()
          and not tr.take_failed(time.time(), 7200) and len(tr.failed) == 1,
          "在途的（别的补回占着）：会话好了的那次补回、并进那一轮、手动补都不捡（也不扔）")
    tr.unhold(by="x")
    tr.defer(F.defer_rec(F.unit_from_rec(rec), "群管说了算：群管让它静音着", time.time(), umo=rec["umo"]))
    check(not tr.failed_in(rec["umo"]) and not tr.fold_for(rec["unit"], time.time(), 7200) and "napcat:41" in tr.held_keys(),
          "延后着的：也算占着（别的路不捡）")
    units, sk = P.pick([{"post_type": "message", "message_id": 41, "time": int(time.time() - 60), "user_id": 10001,
                         "sender": {"user_id": 10001, "nickname": "阿木"}, "message": [{"type": "text", "data": {"text": "在吗"}}]}],
                       "private", SELF, time.time() - 600, time.time(), time.time(), 7200, holding={"41"})
    check(not units and not sk, "翻聊天记录：占着 / 延后着的不捡，也不记进「没补」（那一路会补）", (units, sk))
    tr.defer(F.defer_rec(F.unit_from_rec(rec), "活人感免打扰（免打扰时被 @ 也不回）", time.time(), umo=rec["umo"]))
    check(len(tr.deferred) == 1 and tr.deferred[0]["why"].startswith("活人感"), "同一条又延后：换成新的那份（不重复）", tr.deferred)
    dump = json.loads(json.dumps(tr.dump()))
    tr2 = T.Tracker(dump)
    check("deferred" in dump and len(tr2.deferred) == 1 and tr2.deferred[0]["keys"] == ["napcat:41"], "延后队列存进存档，读回来还在")
    check("deferred" not in T.Tracker({}).dump(), "一直没延后过：存档里不多出 deferred 这个键（顶层键跟以前一样）")
    got = tr2.take_deferred()
    check(len(got) == 1 and not tr2.deferred and json.loads(json.dumps(tr2.dump())).get("deferred") == [],
          "拿走了：存档里写成空的（不会留着旧的那份）")
    for i in range(T.DEFER_MAX + 30):
        tr2.defer({"keys": [f"napcat:d{i}"], "why": "x", "t": time.time()})
    check(len(tr2.deferred) == T.DEFER_MAX and tr2.deferred[-1]["keys"] == [f"napcat:d{T.DEFER_MAX + 29}"], f"延后队列最多 {T.DEFER_MAX} 个对话（丢最早的）")
    tr3 = T.Tracker({})
    pr = F.failed_rec(unit("group", "7002", "10003", [71]), N.PAUSE_WHY, time.time(), umo="napcat:GroupMessage:7002", paused=True)
    tr3.add_failed(pr, down=False)
    tr3.add_failed(F.failed_rec(unit("private", "10004", "10004", [72]), "模型报错", time.time(), umo="napcat:FriendMessage:10004"))
    check(len(tr3.failed) == 2 and list(tr3.sess_down) == ["napcat:FriendMessage:10004"],
          "直接记「没回上」：请求前就失败的记这个会话挂着；先停下的不记（任何一个会话回上了就放出来）", tr3.sess_down)
    check([r["key"] for r in tr3.paused_failed()] == ["napcat:71"], "先停下的那几条认得出")
    got = tr3.take_failed(time.time(), 7200, umo="napcat:FriendMessage:10009", paused=True)
    check([r["key"] for r in got] == ["napcat:71"] and [r["key"] for r in tr3.failed] == ["napcat:72"],
          "别的会话回上了一句：先停下的一起拿走；别的会话自己的没回上照旧留着（它没好）", tr3.failed)

    # ═════════ E 让路表 ═════════
    print("\n[E 让路表（core/yields.py）]")
    rows = Y.rows()
    check(rows and all(all(r.get(k) for k in Y.FIELDS) for r in rows) and all(r["kind"] in Y.KINDS for r in rows),
          "每一行：插件关键字、我们让什么、为什么、去对方哪项关都有", [r["id"] for r in rows if not all(r.get(k) for k in Y.FIELDS)])
    ids = [r["id"] for r in rows]
    check(len(ids) == len(set(ids)) and {"aiguard", "groupadmin", "alive", "angel_heart", "outputpro", "error_pro", "reply_with_mention",
                                         "reply_with_quote", "streaming", "segmented_reply"} <= set(ids), "该有的都有", ids)
    op = Y.get("outputpro")
    check(op and "抱歉" in op["fix"] and "拦截" in op["fix"] and "分段" in op["what"] and "100" in op["what"],
          "输出增强：拦截词会吞掉补回那句（去删「抱歉」或关拦截）、分段会先发出去（判断挪到它前面）", op)
    check([r["id"] for r in Y.match(["astrbot_plugin_outputpro", "Astrbot-Plugin-Error-Pro", "astrbot_plugin_angel_heart"])]
          == ["angel_heart", "outputpro", "error_pro"], "认得出装了哪些（忽略大小写、下划线、横线）")
    check(not Y.match(["astrbot_plugin_something_else"]) and not Y.match(["streaming_response"]), "没装的不报；AstrBot 选项那几行不按插件名认")
    check(Y.peer_label("groupadmin") == "群管说了算" and Y.peer_label("promise") == "说到做到" and Y.peer_label("") == "别的插件",
          "延后原因里的插件名")
    check(not re.search(r"\d{6,}", (ROOT / "core" / "yields.py").read_text(encoding="utf-8") + (ROOT / "core" / "flight.py").read_text(encoding="utf-8")),
          "core/yields.py、core/flight.py 里没有 6 位以上的数字")

    # ═════════ F 两段式「补过」 ═════════
    print("\n[F 交出去只占位、进了模型才算补过；没进模型 / 被并走 / 出错]")
    p, plat, pipe, clock = await plugin(ctx430())
    pipe.mode = "none"
    flt = await p._dispatch("restart", unit("private", "10001", "10001", [801]), T0 - 3600, T0)
    ev = plat.committed[-1][1] if plat.committed else None
    check(flt and ev is not None and p.tr.tries("napcat:801") == 0 and p.tr.holder("napcat:801") == flt.token,
          "派发了、还没进模型：不算补过（只占着）", (p.tr.done, p.tr.held))
    await p.on_llm_req(ev, req())
    await p.on_llm_req(ev, req())
    check(p.tr.tries("napcat:801") == 1 and flt.state == F.IN_MODEL, "进了模型：算一次（同一轮再来一次也不重复算）", p.tr.done)
    m = len(LOG)
    flt2 = await p._dispatch("restart", unit("private", "10002", "10002", [802]), T0 - 3600, T0)
    clock.t += 46
    p.fl.tick_all(clock.now(), p._look)
    check(flt2.end == F.NO_MODEL and p.tr.tries("napcat:802") == 1 and not p.tr.holder("napcat:802") and "算处理过" in logs_since(m),
          "45 秒没进模型：算处理过（记成补过一次、撤掉占位、写一行日志）", (flt2.end, p.tr.done))
    pipe.mode = "steer"
    m = len(LOG)
    flt3 = await p._dispatch("restart", unit("private", "10003", "10003", [803]), T0 - 3600, T0)
    await clock.sleep(2)
    p.fl.tick_all(clock.now(), p._look)
    dq = [d for d in p.tr.deferred if "napcat:803" in d["keys"]]
    check(flt3.end == F.STEERED and dq and dq[0]["why"] == F.STEER_WHY and dq[0]["tries"] == 1 and p.tr.tries("napcat:803") == 0
          and not p.tr.holder("napcat:803") and "放回延后" in logs_since(m),
          "被并进别的回合：撤掉占位、放回延后（试了 1 次），不算补过", (flt3.end, dq))
    g = None
    for k in range(2, F.STEER_MAX + 1):
        ds = [x for x in p.tr.take_deferred() if "napcat:803" in x["keys"]]
        if not ds:
            break
        u3 = F.unit_from_rec(ds[0])
        u3.update(_steers=ds[0]["tries"], cause=ds[0]["kind"])
        g = await p._dispatch("restart", u3, T0 - 3600, T0)
        await clock.sleep(2)
        p.fl.tick_all(clock.now(), p._look)
    check(g is not None and not [d for d in p.tr.deferred if "napcat:803" in d["keys"]] and p.tr.tries("napcat:803") == 1
          and g.end == F.STEERED and "不再补" in g.why, f"被并走 {F.STEER_MAX} 次：不再放回延后，算处理过（宁少勿重）",
          (g and g.why, p.tr.deferred))
    pipe.mode = "pre_error"
    flt4 = await p._dispatch("restart", unit("private", "10004", "10004", [804]), T0 - 3600, T0)
    await clock.sleep(2)
    p.fl.tick_all(clock.now(), p._look)
    fr = [r for r in p.tr.failed if "napcat:804" in (r.get("keys") or [])]
    check(flt4.end == F.ERROR and fr and fr[0]["lines"] and fr[0]["line_keys"] == [["napcat:804"]] and p.tr.tries("napcat:804") == 0
          and "napcat:FriendMessage:10004" in p.tr.sess_down, "请求还没发出去就失败了：算出错 → 回 failed（这个会话记成挂着），不算补过", fr)
    pipe.mode = "error"
    flt5 = await p._dispatch("model", unit("private", "10005", "10005", [805, 806]), T0 - 3600, T0)
    await clock.sleep(3)
    fr = [r for r in p.tr.failed if "napcat:806" in (r.get("keys") or [])]
    check(flt5.end == F.ERROR and fr and fr[0].get("replay") == "model" and fr[0]["line_keys"] == [["napcat:805"], ["napcat:806"]]
          and p.tr.tries("napcat:805") == 1, "进了模型以后出错：回 failed（带着那几条和各自的键），这一次算补过了一次", fr)

    # ═════════ G 探路 ═════════
    print("\n[G 一批先补一个探路；同一个群里两个人一个一个来]")
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    hmsg("private", "10001", "10001", "在吗", T0 - 900, 901)
    hmsg("group", "7001", "10002", "看看这个", T0 - 800, 902, at=True)
    hmsg("group", "7002", "10003", "人呢", T0 - 700, 903, at=True)
    pipe.modes = ["error"]
    pipe.mode = "ok"
    m = len(LOG)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    check(len(plat.committed) == 1 and n == 1 and rec["units"][0]["end"] == "出错", "第一条（探路）模型又出错：只派了这一条", (line, rec["units"]))
    pz = [r for r in p.tr.failed if r.get("paused")]
    check(len(pz) == 2 and all(r["why"] == N.PAUSE_WHY and r["lines"] and r["line_keys"] for r in pz)
          and sorted(k for r in pz for k in r["keys"]) == ["napcat:902", "napcat:903"] and not any(p.tr.tries(k) for r in pz for k in r["keys"]),
          "剩下的不派：转成「补的时候模型又出错，先停了」（带着原来的行和键，不算补过）", pz)
    check(f"没补：{N.PAUSE_WHY} 2 条" in line and "先不补" in logs_since(m), "汇总那一行写着先停了几条；另有一行日志", line)
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    check(f"{N.PAUSE_WHY}：2 条" in st and "模型出错没回上、等着补的：1 条" in st, "/补回：先停下的单独一行（任何一个会话回上了一句就一起补）", st)
    ev = Ev("10009", text="在吗")
    m = len(LOG)
    await p.on_message(ev)
    await p.on_llm_req(ev, req())
    await p.on_llm_resp(ev, resp("好的"))
    check(MAIN.PAUSED_TASK in p._sess_tasks and "接着补之前先停下的 2 条" in logs_since(m),
          "任何一个会话回上了一句（别的私聊）：排着把先停下的那几条一起放出来", logs_since(m)[-300:])
    p._sess_tasks[MAIN.PAUSED_TASK].cancel()
    plat.committed.clear()
    pipe.modes, pipe.mode = [], "ok"
    n, line, rec = await p._run("model", T0 - 3600, time.time(), include_failed=True, only_pid="-", failed_umo=ev.unified_msg_origin,
                                paused=True)
    check(n == 2 and len(plat.committed) == 2 and all(u["end"] == "发出" for u in rec["units"]) and not [r for r in p.tr.failed if r.get("paused")]
          and p.tr.tries("napcat:902") == 1 and p.tr.tries("napcat:903") == 1, "放出来照补：两条都发出去了、各算补过一次", (line, p.tr.failed))
    check(len(p.tr.failed) == 1 and p.tr.failed[0]["keys"] == ["napcat:901"], "探路那条（它自己的会话还没好）照旧等它的会话回上一句")
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    hmsg("private", "10001", "10001", "在吗", T0 - 900, 911)
    hmsg("group", "7001", "10002", "第一个人", T0 - 800, 912, at=True)
    hmsg("group", "7001", "10003", "第二个人", T0 - 700, 913, at=True)
    pipe.modes = ["ok", "slow"]

    orig = pipe.on_commit

    def on_commit(ev, _orig=orig):
        if pipe.modes and pipe.modes[0] == "slow":
            pipe.modes.pop(0)
            pipe.reply = 10.0
            _orig(ev)
            pipe.reply = 1.0
        else:
            _orig(ev)

    pipe.on_commit = on_commit
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    ts = [t for t, _ in plat.committed]
    ends = {e.get_sender_id(): p.fl.get(MAIN.eid_of(e)).t_end for _, e in plat.committed}
    check(n == 3 and len(ts) == 3 and ts[2] >= ends["10002"] + 1.0 and ts[1] - ends["10001"] >= 1.0,
          "同一个群里两个人：第二个等第一个有了结局（10 秒）再派；不同会话之间隔 gap_sec", (ts, ends))
    check(all(x is False for x in plat.lock_seen), "派发的时候锁是空的（锁只包住「收集要补的」）", plat.lock_seen)

    # ═════════ H 延后 ═════════
    print("\n[H 先放一放的进延后：不算补过、放行后照补、过期的记「延后期间过期」、存档里还在]")
    HIST.clear()
    c = ctx430()
    ga, alive = GroupAdmin(), Alive()
    c.add_star("astrbot_plugin_fatfish_groupadmin", ga)
    c.add_star("astrbot_plugin_fatfish_alive", alive)
    p, plat, pipe, clock = await plugin(c)
    ga.muted.add("7002")
    hmsg("group", "7002", "10008", "静音的时候找你", T0 - 600, 921, at=True)
    hmsg("private", "10001", "10001", "私聊的那句", T0 - 500, 922)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    dq = [d for d in p.tr.deferred if "napcat:921" in d["keys"]]
    check(n == 1 and dq and dq[0]["why"] == "群管说了算：群管让它静音着" and p.tr.tries("napcat:921") == 0
          and "；延后：群管说了算：群管让它静音着 1 条" in line and "AstrBot 重启：补了 1 个对话" in line,
          "群管让那个群静音着：放进延后（不算补过）；汇总那一行格式不变，后面接「；延后：<原因> N 条」", line)
    check(rec["later"] and rec["later"][0]["end"] == "延后" and rec["deferred"] == {"群管说了算：群管让它静音着": 1}, "掉线记录里每个对话都有结局", rec)
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    check([d["keys"] for d in raw.get("deferred") or []] == [["napcat:921"]], "延后队列存进了 state.json（补完一次马上存）", raw.get("deferred"))
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    snap = p.snapshot()
    check("延后 1 条：群管说了算：群管让它静音着 1 条" in st and "延后：群管说了算" in st and snap["deferred"] and snap["deferred_text"] == "群管说了算：群管让它静音着 1 条",
          "/补回 和面板写「延后 N 条（原因）」", (st, snap["deferred_text"]))
    await p._release_deferred()
    check(len(p.tr.deferred) == 1 and len(plat.committed) == 1, "还在静音：放不行，原样留在队里（不派）")
    ga.muted.clear()
    plat.committed.clear()
    m = len(LOG)
    await p._release_deferred()
    t = logs_since(m)
    check(len(plat.committed) == 1 and not p.tr.deferred and p.tr.tries("napcat:921") == 1 and "延后的补回（放行了）：补了 1 个对话" in t,
          "解除了：心跳重问时放行，照补（进了模型才算补过）", t[-400:])
    info = plat.committed[0][1].get_extra(MAIN.EXTRA)
    check(info["cause"] == "restart" and info["from"] == T0 - 3600 and info["lines"][0][1] == "静音的时候找你"
          and info["keys"] == ["napcat:921"] and info["unit"] == P.unit_key("napcat", "group", "7002", "10008"),
          "放行后给模型的还是原来那一次的事实（那时候掉线了（重启）、原话、哪一条、哪个对话）", info)
    p.tr.defer(F.defer_rec(unit("group", "7005", "10009", [925]), "群管说了算：群管让它静音着", time.time(),
                           umo="napcat:GroupMessage:7005", kind="restart"))
    p.tr.replied[P.unit_key("napcat", "group", "7005", "10009")] = time.time()
    m = len(LOG)
    await p._release_deferred()
    check(not p.tr.deferred and "它后来回过了 1 条" in logs_since(m) and p.tr.tries("napcat:925") == 0,
          "延后期间它已经回过他了：放行时不补（记「它后来回过了」）", logs_since(m)[-300:])
    p.tr.defer(F.defer_rec(unit("group", "7003", "10006", [931], t=time.time() - 3 * 3600), "群管说了算：群管让它静音着", time.time() - 3 * 3600,
                           umo="napcat:GroupMessage:7003", kind="restart"))
    m = len(LOG)
    await p._release_deferred()
    t = logs_since(m)
    check(not p.tr.deferred and "延后期间过期 1 条" in t and p.tr.tries("napcat:931") == 0,
          "延后期间超过了「最长补多久」（按原消息的时间算）：记「延后期间过期」，不补了", t[-300:])
    plat.committed.clear()
    alive.q = {"on": True, "span": "01:00-07:00", "at_too": True}
    hmsg("group", "7004", "10007", "夜里找你", time.time() - 120, 941, at=True)
    hmsg("private", "10009", "10009", "夜里私聊", time.time() - 100, 942)
    n, line, rec = await p._run("manual", time.time() - 600, time.time())
    dq = [d for d in p.tr.deferred if "napcat:941" in d["keys"]]
    check(dq and dq[0]["why"] == F.QUIET_WHY and p.tr.tries("napcat:941") == 0 and p.tr.tries("napcat:942") == 1
          and [e.scene for _, e in plat.committed] == ["private"],
          "活人感免打扰 + 被 @ 也不回：群里的进延后（不算补过）；私聊的照补（活人感不管私聊）", (line, dq))
    alive.q = {"on": True, "span": "01:00-07:00", "at_too": False}
    await p._release_deferred()
    check(not p.tr.deferred and p.tr.tries("napcat:941") == 1, "那个开关关了（或者过了免打扰时段）：放行照补")
    alive.q = {"on": False, "at_too": False}
    # 断线：没动静、而且现问也问不通，才延后
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    hmsg("private", "10001", "10001", "断线时一", T0 - 300, 951)
    hmsg("private", "10002", "10002", "断线时二", T0 - 200, 952)
    p._napcat_seen["napcat"] = clock.now() - 1000
    plat.bot.login_fail = True
    n, line, rec = await p._run("napcat", T0 - 3600, T0 + 5)
    check(n == 0 and not plat.committed and sorted(k for d in p.tr.deferred for k in d["keys"]) == ["napcat:951", "napcat:952"]
          and all(d["why"] == F.CONN_WHY for d in p.tr.deferred) and f"延后：{F.CONN_WHY} 2 条" in line,
          "NapCat 没动静、现问 get_login_info 也问不通：剩下的全部延后（不算补过）", line)
    plat.bot.login_fail = False
    calls0 = len([x for x in plat.bot.calls if x[0] == "get_login_info"])
    await p._release_deferred()
    calls1 = len([x for x in plat.bot.calls if x[0] == "get_login_info"])
    check(len(plat.committed) == 2 and not p.tr.deferred and calls1 > calls0, "连上了（现问问得通）：放行照补")
    p._napcat_seen["napcat"] = clock.now()
    p._napcat_ok.clear()
    hmsg("private", "10003", "10003", "又一句", time.time() - 60, 953)
    c0 = len([x for x in plat.bot.calls if x[0] == "get_login_info"])
    n, line, rec = await p._run("manual", time.time() - 600, time.time())
    c1 = len([x for x in plat.bot.calls if x[0] == "get_login_info"])
    check(n == 1 and c1 == c0, "NapCat 刚有过动静：不用现问（get_login_info 一次都没调）", (c0, c1))
    p._napcat_seen["napcat"] = clock.now() - 1000
    p._napcat_ok.clear()
    hmsg("private", "10004", "10004", "再一句", time.time() - 50, 954)
    n, line, rec = await p._run("manual", time.time() - 600, time.time())
    check(n == 1 and not p.tr.deferred and p._napcat_ok.get("napcat"), "没动静、但现问问得通：照补（不延后）")
    # 正在回
    HIST.clear()
    rt = MainRT()
    p, plat, pipe, clock = await plugin(Ctx(agent=SimpleNamespace(_runtimes={"astrbot": rt})))
    hmsg("private", "10005", "10005", "等你回完", T0 - 300, 961)
    rt.active["napcat:FriendMessage:10005"] = object()
    t0 = clock.now()
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    check(n == 0 and [d["why"] for d in p.tr.deferred] == [F.BUSY_WHY] and clock.now() - t0 >= 120 and p.tr.tries("napcat:961") == 0,
          "这个会话一直在回：每 2 秒看一次、等了 2 分钟还在回 → 延后「这个会话一直在回」", (line, clock.now() - t0))
    rt.active.clear()
    await p._release_deferred()
    check(not p.tr.deferred and p.tr.tries("napcat:961") == 1, "回完了：放行照补")
    hmsg("private", "10006", "10006", "稍等一下", time.time() - 60, 962)
    rt.active["napcat:FriendMessage:10006"] = object()
    clock.after(10, lambda: rt.active.clear())
    t0 = clock.now()
    n, line, rec = await p._run("manual", time.time() - 600, time.time())
    check(n == 1 and 10 <= plat.committed[-1][0] - t0 <= 13, "在回、10 秒后回完：等它回完再派（不延后）", plat.committed[-1][0] - t0)
    HIST.clear()
    p, plat, pipe, clock = await plugin(Ctx())
    hmsg("private", "10007", "10007", "查不到", T0 - 300, 963)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    check(n == 0 and [d["why"] for d in p.tr.deferred] == [F.UNKNOWN_WHY] and not plat.committed,
          "查不到这个会话是不是正在回（两条内部探测都拿不到）：不派发、延后")

    # ═════════ I 补回那一轮 ═════════
    print("\n[I 补回那一轮：出错不外露、空白字不加 @、「这期间已经回过就不发」在 100]")
    c = ctx430()
    led = Ledger()
    c.add_star("astrbot_plugin_angel_heart", SimpleNamespace(angel_context=SimpleNamespace(work_ledger=led)))
    p, plat, pipe, clock = await plugin(c)
    pipe.mode, pipe.angel = "error", "w1"
    m = len(LOG)
    g = await p._dispatch("restart", unit("group", "7001", "10002", [971]), T0 - 3600, T0)
    await clock.sleep(3)
    ev = plat.committed[-1][1]
    res = ev.get_result()
    t = logs_since(m)
    check(g.end == F.ERROR and ev.is_stopped() and res is not None and not res.chain and not pipe.sent,
          "补回那一轮模型又出错：清空结果 + stop_event（不发报错）", (g.end, ev.is_stopped(), res and res.chain))
    check(not any(isinstance(x, At) for x in (res.chain if res else [])) and [r for r in p.tr.failed if "napcat:971" in r.get("keys", [])],
          "不 @；记录回了 failed（这个会话回上了一句再补）")
    check(led.done and led.done[0][1] == "w1" and led.done[0][3] == "被别的插件拦下：补回那一轮模型又出错" and "不发报错、不 @" in t
          and "这一轮模型出错没回上" in t, "先记下来，再替天使之心收口（core/angel.py 的摘要），日志写清楚", (led.done, t[-300:]))
    pipe.mode = "error430"
    pipe.angel = ""
    g = await p._dispatch("restart", unit("private", "10003", "10003", [972]), T0 - 3600, T0)
    await clock.sleep(3)
    ev = plat.committed[-1][1]
    check(g.end == F.ERROR and ev.is_stopped() and not ev.get_result().chain, "4.30（on_agent_done 先记了出错）：发送前照样拦下、不发")
    ev2 = Ev("10004", scene="group", gid="7001", text="FAILNOW 问一句", at_me=True)
    await p.on_message(ev2)
    await p.on_llm_req(ev2, req())
    ev2.set_result(result("LLM 响应错误: Insufficient Balance"))
    await p.on_decorate_first(ev2)
    check(not ev2.is_stopped() and ev2.get_result().chain and "LLM 响应错误" in ev2.get_result().chain[0].text,
          "普通那一轮的报错照旧发出去（e2e B 段要看到「LLM 响应错误」），只记成没回上")
    pipe.mode = "spaces"
    m = len(LOG)
    g = await p._dispatch("restart", unit("group", "7001", "10005", [973]), T0 - 3600, T0)
    await clock.sleep(3)
    ev = plat.committed[-1][1]
    chain = ev.get_result().chain
    check(g.end == F.CLEARED and not any(isinstance(x, At) for x in chain) and not pipe.sent and p.tr.tries("napcat:973") == 1
          and "被别的插件清空了" in logs_since(m), "链里只剩空白字（被输出增强这类清空了）：不加 @、记「被别的插件清空了」、仍算处理过",
          (g.end, [type(x).__name__ for x in chain]))
    pipe.mode = "ok"
    g = await p._dispatch("restart", unit("group", "7001", "10006", [974]), T0 - 3600, T0)
    await clock.sleep(3)
    sent = pipe.sent[-1][1] if pipe.sent else []
    check(g.end == F.SENT and sent and isinstance(sent[0], At) and sent[0].qq == "10006" and P.unit_key("napcat", "group", "7001", "10006") in p.tr.replied,
          "有真内容：群里 @ 他、算发出去了、记下它回过这个对话", [type(x).__name__ for x in sent])
    pipe.mode, pipe.angel = "ok", "w2"
    uu = unit("group", "7001", "10007", [975])

    def replied_meanwhile():
        p.tr.replied[uu["key"]] = time.time() + 5  # 补的这期间它已经回过他了（真人那一轮）

    pipe.enter = 1.0
    clock.after(1.5, replied_meanwhile)
    m = len(LOG)
    g = await p._dispatch("restart", uu, T0 - 3600, T0)
    await clock.sleep(3)
    ev = plat.committed[-1][1]
    check(g.end == F.REPLIED and ev.is_stopped() and not ev.get_result().chain and any(x[1] == "w2" for x in led.done)
          and "补的这句不发" in logs_since(m), "这期间已经回过他了：在优先级 100 的钩子里就拦下（输出增强 15 之前）、替天使之心收口")
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    check("@filter.on_decorating_result(priority=100)\n    async def on_decorate_mid" in src
          and "@filter.on_decorating_result(priority=-1000)\n    async def on_decorate_late" in src
          and "@filter.on_decorating_result(priority=sys.maxsize)\n    async def on_decorate_first" in src,
          "钩子顺序：出错在 sys.maxsize 拦、「已经回过」在 100（15 和 sys.maxsize 之间）、@ 在 -1000 加")

    # ═════════ J 锁 / 正在补 / 再查一次 ═════════
    print("\n[J 锁只包住收集；正在补的时候「/补回 现在」；派之前再查一次]")
    p, plat, pipe, clock = await plugin(ctx430())
    adm = Ev("10010", text="/补回 现在", admin=True)

    async def say_now():
        return [x async for x in p.cmd(adm, "现在")]

    async with p._lock:  # 正在收集要补的（锁被占着）
        try:
            out = await asyncio.wait_for(say_now(), 5)  # 不回「正在补」就会在锁上一直等：最多等 5 秒（真时间）算没过
        except asyncio.TimeoutError:
            out = ["（在锁上等着，没回）"]
        snap_busy = p.snapshot()["running"]
    check(out == [MAIN.RUNNING_TEXT] and MAIN.RUNNING_TEXT == "正在补，等这一次补完" and snap_busy,
          "正在补的时候（锁被占着）发 /补回 现在：回「正在补，等这一次补完」（跟面板一样），不排队等", out)
    check(p._running() is False and p.snapshot()["running"] is False, "补完了：不算正在补")
    p._runs += 1  # 别的一批还在派发 / 等结局（锁外）：手动补照样能跑（占着的、在途的不会补两遍）
    try:
        out = [x async for x in p.cmd(adm, "现在")]
    finally:
        p._runs -= 1
    check(out and out[0].startswith("手动补一次：补了"), "锁外还有一批在派发：手动补不拦（刚补完一条、汇总还没写的时候也能手动补）", out)
    u = unit("private", "10011", "10011", [981, 982])
    q = p._queue([u], p._conf(), {})
    check(q and p.tr.holder("napcat:981") == q[0]["_tok"], "排进一批：先占上位（在锁里）")
    p.tr.mark_done(["napcat:981"])
    k, pr = await p._prep(q[0], {})
    check(k == F.GO and [ln["mid"] for ln in pr.u["lines"]] == ["982"], "派之前再查一次：排队这一会儿被别的路补过的那一行去掉", pr.u["lines"] if pr else None)
    p.tr.unhold(by=q[0]["_tok"])
    p.tr.hold(["napcat:982"], "另一批")
    k, pr = await p._prep(dict(q[0], lines=[ln for ln in q[0]["lines"] if ln["mid"] == "982"]), {})
    check(k == F.SKIP, "别的补回正占着：这一条不派（那一路会补）")
    HIST.clear()
    p, plat, pipe, clock = await plugin(ctx430())
    hmsg("private", "10001", "10001", "第一个", T0 - 500, 1001)
    hmsg("private", "10002", "10002", "第二个（建事件会出错）", T0 - 400, 1002)
    hmsg("private", "10003", "10003", "第三个", T0 - 300, 1003)
    conv0 = plat.convert_message

    async def bad_convert(e):
        if e.payload.get("user_id") == 10002:
            raise RuntimeError("convert 坏了")
        return await conv0(e)

    plat.convert_message = bad_convert
    m = len(LOG)
    n, line, rec = await p._run("restart", T0 - 3600, T0 + 5)
    check(n == 2 and len(plat.committed) == 2 and "没成" in logs_since(m) and not p.tr.held and p.tr.tries("napcat:1002") == 0,
          "一个对话出错（建事件失败）：记一行、不连累后面的；占位都撤了", (line, p.tr.held))

    await sec_review(Ev)

    # ═════════ K 会话隔离、开机说让路、日志 ═════════
    print("\n[K 会话隔离、开机说让路、日志里没有号码]")
    cu = Ctx(conf={"platform_settings": {"unique_session": True}})
    check(CAPS.run_umo(cu, "napcat:GroupMessage:7001", scene="group", uid="10001", gid="7001") == "napcat:GroupMessage:10001_7001"
          and CAPS.run_umo(cu, "napcat:FriendMessage:10001", scene="private", uid="10001", gid="") == "napcat:FriendMessage:10001"
          and CAPS.run_umo(Ctx(), "napcat:GroupMessage:7001", scene="group", uid="10001", gid="7001") == "napcat:GroupMessage:7001",
          "开了会话隔离：群消息在流水线里是「发送人_群号」那个会话；没开 / 私聊：原样")
    rt = MainRT()
    p, plat, pipe, clock = await plugin(Ctx(conf={"platform_settings": {"unique_session": True}}, agent=SimpleNamespace(_runtimes={"astrbot": rt})))
    rt.active["napcat:GroupMessage:7001"] = object()  # 没隔离的那个会话在回：跟这个人无关
    g = await p._dispatch("restart", unit("group", "7001", "10002", [991]), T0 - 3600, T0)
    check(g and g.umo == "napcat:GroupMessage:10002_7001", "开了会话隔离：按他自己的会话查「正在回」（没隔离的那个在回不挡他）", g and g.umo)
    rt.active["napcat:GroupMessage:10003_7001"] = object()
    t0 = clock.now()
    g2 = await p._dispatch("restart", unit("group", "7001", "10003", [992]), T0 - 3600, T0)
    check(g2 is None and [d["why"] for d in p.tr.deferred if "napcat:992" in d["keys"]] == [F.BUSY_WHY], "他自己的会话在回：延后")
    c = ctx430()
    c.add_star("astrbot_plugin_outputpro", object())
    p, plat, pipe, clock = await plugin(c)
    m = len(LOG)
    await p.on_loaded()
    check("装了输出增强 outputpro" in logs_since(m) and "抱歉" in logs_since(m), "开机认出装了输出增强：写一行它会怎么影响补回、去哪儿改", logs_since(m)[-300:])
    await sec_hold()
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

    check(False, f"测试中途出错（后面的没跑）：{e!r}", traceback.format_exc()[-600:])
TMP.cleanup()
ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

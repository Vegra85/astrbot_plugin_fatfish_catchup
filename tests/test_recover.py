#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""恢复不丢（B5：catchup-C2 / 08 / 18）的单测。纯逻辑用假接口、假时钟测；main.py 串起来的部分造几样假的 AstrBot
（跟 test_dispatch 一样，不装 AstrBot 也能跑）：python tests/test_recover.py [插件目录]

  A 欠账（core/track.py）：写下、并进去、正在补的不并、划掉、放回去（出错算一次、试够了不再试）、过期、存档读回、条数上限、
    一直没欠过不多写键；被打断的（pending）派发以后才删；take_failed(keep=True) 只给出来不拿走
  B 翻聊天记录（core/history.py，假接口）：第一次报错、第二次成功；按时间停；空页停；这一页都看过了停；游标不动停；游标绕回停；
    6 页封顶；条数少于 count 不当到头；ActionFailed 时换参数风格（别的错不换）；重试用完：留着已经拿到的
  C 毫秒时间戳折成秒（pick.norm、history.secs）
  D main.py 开机：先记一笔（落盘）；QQ 一直没连上 → 欠账留着、/补回 写「还欠着」；后来连上（last=0）→ 补；
    两个平台各等各的（先连上的先补，后连上的照补、不记「QQ 没连上」）；最后见到 NapCat 的时间早于上次心跳 → 窗口从它开始（仍受「最长补多久」管）
  E 某个对话重试完还拿不到：用已经拿到的照补、这个对话记一笔欠账；心跳里再试：又没拿到算一次、翻到了划掉、试够了不再试
  F 热重载 / 关机：收集到一半被关掉 → 欠账、被打断的都留着；热重载起来（不跑开机补回）接着补，但不新开开机那段；
    派发到一半被关掉 → 没派的放回去（翻记录来的进延后、模型出错那一路的还在 failed），关掉时存下来的就是放回去以后的；
    延后的放行了、还在等锁时被关掉 → 放回延后
  G 最近会话（100 个）和自己记的对话取并集（有上限；NapCat 回齐了只再兜一点底）；接口走 fk.call_onebot（连着好几个号时才带 self_id）
  H NapCat 断开又连上：记一笔「NapCat 那段」（马上落盘）、按欠账补（日志「NapCat 重新连上」照旧）；热重载以后 NapCat 才重新连上也认得出
  I 日志里没有号码、没有全名；新文件里没有 6 位以上的数字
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
TMP = tempfile.TemporaryDirectory(prefix="catchup-recover-")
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
pkg = types.ModuleType("fishrecover")
pkg.__path__ = [str(ROOT)]
sys.modules["fishrecover"] = pkg
MAIN = importlib.import_module("fishrecover.main")
fk = MAIN.fk
F = importlib.import_module("fishrecover.core.flight")
T = importlib.import_module("fishrecover.core.track")
P = importlib.import_module("fishrecover.core.pick")
H = importlib.import_module("fishrecover.core.history")
V = importlib.import_module("fishrecover.core.view")
MAIN.HB_SEC = 3600  # 心跳别在测试中途自己跑（测试里手动调 _check_owed）
MAIN.BACK_WAIT = 3600
NAME = MAIN.PLUGIN_NAME
SELF = "9999"
NAMES = {"10001": "阿木", "10002": "小橙", "10003": "老王", "10004": "阿珍", "10005": "阿乐", "10006": "阿凯", "10007": "阿亮",
         "10008": "阿梅", "10009": "阿飞"}
MID = [300]
T0 = time.time()
DAY = 86400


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


# ───────── 假的 QQ / 平台 ─────────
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
    return SimpleNamespace(contexts=[], system_prompt="人设", prompt="", extra_user_content_parts=[])


def resp(text="", role="assistant"):
    return SimpleNamespace(role=role, completion_text=text, result_chain=None, tools_call_name=[], reasoning_content="", usage=None)


def result(text):
    return MessageEventResult().message(text)


class MainRT:
    def __init__(self):
        self.active = {}

    def active_turn(self, umo):
        return self.active.get(umo)


class Ctx:
    def __init__(self, conf=None):
        self.conf = dict(conf or {})
        self.agent = SimpleNamespace(_runtimes={"astrbot": MainRT()})  # 4.30：「正在回」问得到
        self.platform_manager = SimpleNamespace(platform_insts=[])
        self.stars = {}

    def get_config(self, umo=None):
        return copy.deepcopy(self.conf)

    def get_registered_star(self, name):
        return self.stars.get(name)

    def get_all_stars(self):
        return list(self.stars.values())

    def register_web_api(self, *a, **k):
        pass


def hmsg(store, scene, peer, uid, text, t, mid, at=False):
    """一条 OneBot 消息放进某个平台的聊天记录（store：Bot.hist）"""
    segs = ([{"type": "at", "data": {"qq": SELF}}] if at else []) + [{"type": "text", "data": {"text": text}}]
    m = {"post_type": "message", "message_id": int(mid), "message_seq": int(mid), "time": int(t), "user_id": int(uid),
         "sender": {"user_id": int(uid), "nickname": NAMES.get(uid, uid), "card": NAMES.get(uid, "") if scene == "group" else "",
                    "role": "member"}, "message": segs}
    if scene == "group":
        m["group_id"] = int(peer)
    store.setdefault((scene, str(peer)), []).append(m)
    return m


class Bot:
    """假 NapCat：聊天记录照 message_seq 往回给（给了游标就给比它早的，跟 e2e 的假 NapCat 一样）；
    login_fail：get_login_info 问不通；fail[(scene, peer)]：这个对话的翻记录还要失败几次（-1 一直失败）；
    fail_after[(scene, peer)]：前几次成功、之后一直失败；hang：翻记录卡在这个 Event 上"""

    def __init__(self):
        self.calls, self.login_fail, self.hist = [], False, {}
        self.fail, self.fail_after, self.ok_calls = {}, {}, {}
        self.recent = None  # None = 按聊天记录算；列表 = 原样回；"fail" = 报错
        self.hang = None
        self._wsr_api_clients = {}

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_login_info":
            if self.login_fail:
                raise ConnectionError("连不上")
            return {"user_id": int(SELF), "nickname": "测试鱼"}
        if action == "get_recent_contact":
            if self.recent == "fail":
                raise RuntimeError("不支持")
            if isinstance(self.recent, list):
                return list(self.recent)
            out = []
            for (scene, peer), ms in self.hist.items():
                if ms:
                    out.append({"chatType": 1 if scene == "private" else 2, "peerUin": peer, "msgTime": max(m["time"] for m in ms)})
            return out
        if action in ("get_friend_msg_history", "get_group_msg_history"):
            key = ("private", str(params.get("user_id"))) if action == "get_friend_msg_history" else ("group", str(params.get("group_id")))
            if self.hang is not None:
                await self.hang.wait()
            n = self.fail.get(key, 0)
            if n:
                if n > 0:
                    self.fail[key] = n - 1
                raise TimeoutError("超时")
            k = self.ok_calls.get(key, 0)
            if key in self.fail_after and k >= self.fail_after[key]:
                raise TimeoutError("超时")
            self.ok_calls[key] = k + 1
            ms = sorted(self.hist.get(key, []), key=lambda m: (m["time"], m["message_id"]))
            seq = int(params.get("message_seq") or 0)
            if seq:
                ms = [m for m in ms if m["message_seq"] < seq]
            return {"messages": ms[-int(params.get("count") or 20):]}
        return {}


class Pipe:
    """假流水线：commit_event 进来的那条，按剧本在假时钟上跑 main.py 的钩子（ok：进模型、回「好的」、发出去；none：一直没进模型）"""

    def __init__(self):
        self.p = self.clock = None
        self.mode = "ok"
        self.sent = []

    def on_commit(self, ev):
        p, c, mode = self.p, self.clock, self.mode
        if mode == "none" or p is None or c is None:
            return

        async def enter():
            await p.on_llm_req(ev, req())
            await p.on_agent_begin(ev, None)

        async def finish():
            await p.on_llm_resp(ev, resp("好的"))
            await p.on_agent_done(ev, SimpleNamespace(run_end_reason="completed", run_error=None), resp("好的"))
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
    def __init__(self, pid="napcat"):
        self.pid, self.bot, self.pipe = pid, Bot(), Pipe()
        self.committed, self.at = [], []

    def meta(self):
        return SimpleNamespace(name="aiocqhttp", id=self.pid)

    async def convert_message(self, e):
        return SimpleNamespace(payload=e.payload)

    def create_event(self, abm):
        pl = abm.payload
        scene = "group" if pl["message_type"] == "group" else "private"
        at_me = any(s.get("type") == "at" and str((s.get("data") or {}).get("qq")) == SELF for s in pl["message"])
        return Ev(str(pl["user_id"]), scene=scene, gid=str(pl.get("group_id") or ""), text=pl["raw_message"], mid=str(pl["message_id"]),
                  at_me=at_me, pid=self.pid)

    def commit_event(self, e):
        self.committed.append(e)
        self.at.append(self.pipe.clock.now() if self.pipe.clock else 0.0)
        self.pipe.on_commit(e)


def seed_state(name, **kw):
    """事先写好一份 state.json（e2e 那样：改心跳 / 没正常关），模拟上次运行留下的"""
    d = Path(TMP.name) / name / "plugin_data" / NAME
    d.mkdir(parents=True, exist_ok=True)
    st = {"schema": 2, "hb": T0 - 3600, "clean": False, "installed": T0 - 10 * DAY, "seen": {}, "open": {}, "done": {}, "asking": [],
          "pending": [], "failed": [], "replied": {}, "convs": {}, "outages": [], "sess_down": {}}
    st.update(kw)
    (d / "state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    return d / "state.json"


PLUGINS = []


async def plugin(name, plats=(), conf=None, clock=None, ctx=None):
    """造一个插件实例（data 目录用 name：同一个 name = 同一份存档，热重载那种）；时钟在 initialize 之前换成假的（开机那一趟也用它）"""
    DATA[0] = Path(TMP.name) / name
    ctx = ctx or Ctx()
    ctx.platform_manager.platform_insts = list(plats)
    p = MAIN.FatfishCatchup(ctx, config=dict({"gap_sec": 1} if conf is None else conf))
    clock = clock or FakeClock()
    p._clock, p._nap, p._wake = clock.now, clock.sleep, None
    for pl in plats:
        pl.pipe.p, pl.pipe.clock = p, clock
    await p.initialize()
    PLUGINS.append(p)
    return p, clock


async def idle(p, limit=8.0):
    """等这个插件排出去的那几个后台任务（开机那一趟、补欠账、接着补）都跑完（真时间最多 limit 秒）"""
    end = time.time() + limit
    while time.time() < end:
        live = [t for t in list(p._tasks) if not t.done()]
        if not live:
            return True
        await asyncio.wait(live, timeout=0.2)
    return False


def logs_since(mark):
    return "\n".join(m for _, m in LOG[mark:])


def infos(plat):
    return [e.get_extra(MAIN.EXTRA) for e in plat.committed]


class ActionFailed(Exception):
    """跟 aiocqhttp 的同名（按类名认）"""


class MyActionFailed(ActionFailed):
    pass


def page_msgs(n, t_last, step=10, mid0=500, uid="10001"):
    """n 条，从早到晚，最晚那条在 t_last，每条隔 step 秒；message_id = message_seq = mid0 起"""
    return [{"post_type": "message", "message_id": mid0 + i, "message_seq": mid0 + i, "time": t_last - (n - 1 - i) * step,
             "user_id": int(uid), "sender": {"user_id": int(uid), "nickname": "阿木"}, "message": [{"type": "text", "data": {"text": f"第{i}句"}}]}
            for i in range(n)]


class Api:
    """假的翻记录接口（只管 core/history.py）：照游标往回给；fails：前几次调用抛的错（None = 这次不抛）；
    reject：这种参数风格一律 ActionFailed；fixed：不认 count，每页固定给这么多条（go-cqhttp 那种）；ignore_cursor：游标不管用（每次都给最新的）；
    pages：直接按顺序给这几页（造游标不动 / 绕回）"""

    def __init__(self, msgs=(), fails=(), reject="", fixed=0, ignore_cursor=False, pages=None, always_fail=0):
        self.msgs = sorted(msgs, key=lambda m: m["time"])
        self.fails, self.reject, self.fixed, self.ignore, self.pages = list(fails), reject, fixed, ignore_cursor, pages
        self.calls, self.ok = [], 0
        self.always_fail = always_fail  # 成功这么多次以后一直失败（0 = 不）

    async def __call__(self, api, **p):
        self.calls.append((api, dict(p)))
        if self.fails:
            e = self.fails.pop(0)
            if e is not None:
                raise e
        style = H.MSGID if "reverse_order" in p else H.NAPCAT
        if self.reject and style == self.reject:
            raise ActionFailed({"status": "failed", "retcode": 1})
        if self.always_fail and self.ok >= self.always_fail:
            raise TimeoutError("超时")
        self.ok += 1
        if self.pages is not None:
            return {"messages": self.pages.pop(0) if self.pages else []}
        n = self.fixed or int(p.get("count") or 20)
        cur = p.get("message_id") if style == H.MSGID else p.get("message_seq")
        ms = self.msgs
        if cur and not self.ignore:
            key = "message_id" if style == H.MSGID else "message_seq"
            ms = [m for m in ms if m[key] < int(cur)]
        return {"messages": ms[-n:]}


class Sleeper:
    def __init__(self):
        self.waits = []

    async def __call__(self, dt):
        self.waits.append(dt)


async def main():
    # ═════════ A 欠账（core/track.py）═════════
    print("\n[A 欠账：写下、并进去、划掉、放回去、过期、读回]")
    now = [T0]
    tr = T.Tracker({}, clock=lambda: now[0])
    d0 = tr.dump()
    check("owed" not in d0 and "qq_seen" not in d0, "一直没欠过、没见过 NapCat：存档里不多出 owed / qq_seen 这两个键（顶层键跟以前一样）")
    e = tr.owe("napcat", "restart", T0 - 3600, 0.0, T.WAIT_WHY)
    check(e["id"] and e["pid"] == "napcat" and e["kind"] == "restart" and e["from"] == T0 - 3600 and e["to"] == 0.0
          and e["why"] == T.WAIT_WHY and e["at"] == T0 and e["n"] == 0 and "scene" not in e,
          "写下一笔：平台、种类、从几点、到几点（0 = 还没连上）、原因、时间", e)
    e2 = tr.owe("napcat", "restart", T0 - 7200, T0 - 60, "")
    check(e2 is e and e["from"] == T0 - 7200 and e["to"] == 0.0 and e["why"] == T.WAIT_WHY and len(tr.owed) == 1,
          "同一个平台同一种、没在补：并进去（起点取早的；有一边还没连上就算没连上；原因不给不换）", e)
    nc = tr.owe("napcat", "napcat", T0 - 600, T0 - 500, "还没补完")
    nc2 = tr.owe("napcat", "napcat", T0 - 550, T0 - 400)
    cv = tr.owe("napcat", "restart", T0 - 3600, T0, T.HISTORY_WHY, scene="group", peer="7001")
    check(nc2 is nc and nc["from"] == T0 - 600 and nc["to"] == T0 - 400 and len(tr.owed) == 3 and cv["scene"] == "group"
          and cv["peer"] == "7001", "都有终点的并进去：终点取晚的；种类不同、只欠一个对话的：各记各的", tr.owed)
    got = tr.take_owed("napcat", now=T0)
    check(len(got) == 3 and tr.owed_busy == {x["id"] for x in got} and not tr.owed_of("napcat", ready=True, now=T0),
          "拿走：标成正在补（再拿就没有了）")
    nc3 = tr.owe("napcat", "napcat", T0 - 100, T0 - 50, "又闪断了")
    check(nc3 is not nc and len(tr.owed) == 4 and tr.owed_of("napcat", ready=True, now=T0) == [nc3],
          "正在补的那一笔不并：另记一笔（这一趟补完下一轮接着补）")
    check(tr.settle_owed([e["id"]]) == 1 and e not in tr.owed and e["id"] not in tr.owed_busy, "补完了：划掉")
    check(not tr.release_owed([nc["id"]]) and nc in tr.owed and nc["id"] not in tr.owed_busy and nc["n"] == 0
          and nc in tr.owed_of("napcat", ready=True, now=T0), "没补完（QQ 没连上、被关掉打断）：放回去接着欠，不算试过一次、马上能再补")
    tr.release_owed([cv["id"]], fail=True, now=T0)
    check(cv["n"] == 1 and cv["next"] == T0 + T.OWED_RETRY and cv not in tr.owed_of("napcat", ready=True, now=T0 + 10)
          and cv in tr.owed_of("napcat", ready=True, now=T0 + T.OWED_RETRY), f"出错 / 又没拿到记录：算试了一次，{T.OWED_RETRY // 60} 分钟以后再试")
    tr.take_owed("napcat", now=T0 + T.OWED_RETRY)
    tr.release_owed([cv["id"]], fail=True, now=T0 + T.OWED_RETRY)
    tr.take_owed("napcat", now=T0 + 2 * T.OWED_RETRY)
    gone = tr.release_owed([cv["id"], nc["id"], nc3["id"]], fail=False, now=T0) + tr.release_owed([cv["id"]], fail=True, now=T0)
    check([x["id"] for x in gone] == [cv["id"]] and cv not in tr.owed, f"试够 {T.OWED_TRIES} 次都没成：不再试（划掉，交回去写日志）", tr.owed)
    tr.qq_seen["napcat"] = T0 - 30
    dump = json.loads(json.dumps(tr.dump(), ensure_ascii=False))
    tr2 = T.Tracker(dump, clock=lambda: now[0])
    check([x["id"] for x in tr2.owed] == [x["id"] for x in tr.owed] and not tr2.owed_busy and tr2.qq_seen == {"napcat": T0 - 30}
          and dump["owed"][0]["kind"] == "napcat", "存档读回来：欠账都在（正在补的标记不存：重启了就是没补完的）、最后见到 NapCat 的时间也在",
          dump.get("owed"))
    tr2.settle_owed([x["id"] for x in tr2.owed])
    check(json.loads(json.dumps(tr2.dump())).get("owed") == [], "欠过以后都补完了：存档里写成空的（不会留着旧的那份）")
    tr3 = T.Tracker({}, clock=lambda: now[0])
    tr3.owe("napcat", "napcat", T0 - 9000, T0 - 8000, "x")  # 终点比「最长补多久」（2 小时）还早
    keep = tr3.owe("napcat", "restart", T0 - 9000, 0.0, T.NEVER_WHY)  # 还在等 QQ 连上
    old = tr3.owe("qq2", "restart", T0 - 9000, 0.0, T.NEVER_WHY, now=T0 - 3 * DAY)
    busy = tr3.owe("qq3", "napcat", T0 - 9000, T0 - 8000, "x")
    tr3.take_owed("qq3", now=T0)
    gone = tr3.prune_owed(T0, 7200)
    check({x["pid"] for x in gone} == {"napcat", "qq2"} and keep in tr3.owed and busy in tr3.owed and old not in tr3.owed,
          "跟「最长补多久」一起过期：那一段终点太早的清掉；还在等 QQ 的留着（最多留两天多）；正在补的不动", [(x["pid"], x["kind"]) for x in gone])
    tr4 = T.Tracker({}, clock=lambda: now[0])
    for i in range(T.OWED_MAX + 15):
        tr4.owe("napcat", "manual", T0 - 600, T0, T.HISTORY_WHY, scene="group", peer=str(7000 + i), now=T0 + i)
    check(len(tr4.owed) == T.OWED_MAX and tr4.owed[-1]["peer"] == str(7000 + T.OWED_MAX + 14), f"最多记 {T.OWED_MAX} 笔（丢最老的）")
    tr5 = T.Tracker({}, clock=lambda: now[0])
    a = tr5.owe(T.ANY_PID, "restart", T0 - 3600, 0.0, T.WAIT_WHY, froms={"napcat": T0 - 5000})
    a2 = tr5.owe(T.ANY_PID, "restart", T0 - 3000, 0.0, "", froms={"napcat": T0 - 6000, "qq2": T0 - 4000})
    check(tr5.owed_any() is a is a2 and a["from"] == T0 - 3600 and a["froms"] == {"napcat": T0 - 6000, "qq2": T0 - 4000}
          and not tr5.owed_of("napcat"), "开机那一笔（pid=\"*\"）：各平台更早的起点并进去取早的；它不算哪个平台的", a)

    print("\n[A2 被打断的、没回上的：派发以后才删]")
    tr = T.Tracker({"open": {"napcat:71": T0 - 100, "napcat:72": T0 - 90},
                    "asking": [{"key": "napcat:72", "keys": ["napcat:72"], "pid": "napcat", "scene": "private", "peer": "10001", "t": T0 - 90}]},
                   clock=lambda: T0)
    check(tr.pending_inflight == {"napcat:72"}, "从 asking 读回来的（上次正在等模型回的）认得出来")
    check(tr.open_to_pending() == 1 and not tr.prev_open and sorted(k for r in tr.pending for k in r["keys"]) == ["napcat:71", "napcat:72"],
          "开机：上次 open 着的并进被打断的（同一条不重复）")
    check(tr.forget_pending(["napcat:71"]) == 1 and [r["key"] for r in tr.pending] == ["napcat:72"], "翻完了 / 补过了才从被打断的里删")
    fr = {"key": "napcat:81", "keys": ["napcat:81"], "pid": "napcat", "scene": "private", "peer": "10002", "uid": "10002", "name": "小橙",
          "text": "在吗", "t": T0 - 100, "unit": "napcat|private|10002", "umo": "napcat:FriendMessage:10002"}
    old = dict(fr, key="napcat:82", keys=["napcat:82"], t=T0 - 9 * 3600)
    tr.add_failed(fr, down=False)
    tr.add_failed(old, down=False)
    got = tr.take_failed(T0, 7200, keep=True)
    check([r["key"] for r in got] == ["napcat:81"] and [r["key"] for r in tr.failed] == ["napcat:81"],
          "take_failed(keep=True)：够格的只给出来、还留在 failed 里；不够格的（太久以前）照样扔", tr.failed)
    check(tr.forget_failed(["napcat:81"]) == 1 and not tr.failed, "派发了才删（forget_failed）")
    tr.add_failed(fr, down=False)
    check([r["key"] for r in tr.take_failed(T0, 7200)] == ["napcat:81"] and not tr.failed, "不带 keep：跟以前一样拿走就没了")

    # ═════════ B 翻聊天记录（core/history.py）═════════
    print("\n[B 翻聊天记录：重试、按时间停、几种停法、换参数风格]")
    ms = page_msgs(120, T0 - 10)
    sl = Sleeper()
    api = Api(ms, fails=[TimeoutError("超时")])
    g = await H.fetch(api, "group", "7001", T0 - 3 * 3600, sleep=sl)
    check(g.ok and sl.waits == [1.0] and g.retries == 1 and api.calls[0] == api.calls[1] and len(g.msgs) == 120,
          "第一页第一次超时：等 1 秒再试一次就成了（以前整个对话放弃）", (g.stop, sl.waits))
    sl = Sleeper()
    api = Api(ms)
    since = ms[60]["time"]
    g = await H.fetch(api, "group", "7001", since, sleep=sl)
    check(g.ok and g.stop == H.REACHED and g.pages == 2 and g.oldest <= since and min(m["time"] for m in g.msgs) <= since,
          "按时间往回翻：最早一条早于 since 就停（不多翻）", (g.stop, g.pages))
    check(api.calls[0][1] == {"group_id": 7001, "message_seq": 0, "count": 50, "reverseOrder": False}
          and api.calls[1][1]["message_seq"] == min(m["message_seq"] for m in ms[-50:]),
          "NapCat 风格：第一页 message_seq=0，下一页的游标是这一页最早那条的 message_seq", api.calls[:2])
    api = Api(page_msgs(20, T0 - 10))
    g = await H.fetch(api, "private", "10001", T0 - 3 * 3600, sleep=Sleeper())
    check(g.ok and g.stop == H.EMPTY and len(api.calls) == 2 and len(g.msgs) == 20,
          "第一页只回了 20 条（少于 30）：不当成到头了，接着问下一页；下一页是空的才停", (g.stop, len(api.calls)))
    api = Api(page_msgs(200, T0 - 10), fixed=20)  # 每页 20 条、每条隔 10 秒：一页 200 秒
    g = await H.fetch(api, "group", "7001", T0 - 1000, sleep=Sleeper())
    check(g.ok and g.stop == H.REACHED and g.pages == 5 and min(m["time"] for m in g.msgs) <= T0 - 1000,
          "go-cqhttp 那种（不认 count、每页固定给一批）：照样翻到 since（以前第一页就停了）", (g.stop, g.pages))
    api = Api(page_msgs(30, T0 - 10), ignore_cursor=True)
    g = await H.fetch(api, "group", "7001", T0 - 3 * 3600, sleep=Sleeper())
    check(g.ok and g.stop == H.SEEN_ALL and len(api.calls) == 2 and len(g.msgs) == 30, "游标不管用（每次都给同一页）：这一页都看过了就停")

    def m1(mid, seq, t):
        return {"message_id": mid, "message_seq": seq, "time": t, "user_id": 10001, "message": []}

    api = Api(pages=[[m1(11, 50, T0 - 100)], [m1(12, 50, T0 - 200)], [m1(13, 40, T0 - 300)]])
    g = await H.fetch(api, "group", "7001", T0 - 9000, sleep=Sleeper())
    check(g.ok and g.stop == H.STUCK and len(api.calls) == 2 and len(g.msgs) == 2, "游标不动（这一页最早那条的游标跟上一页一样）：停", g.stop)
    api = Api(pages=[[m1(21, 50, T0 - 100)], [m1(22, 40, T0 - 200)], [m1(23, 50, T0 - 300)], [m1(24, 30, T0 - 400)]])
    g = await H.fetch(api, "group", "7001", T0 - 9000, sleep=Sleeper())
    check(g.ok and g.stop == H.LOOP and len(api.calls) == 3, "游标绕回（又绕到用过的游标）：停", g.stop)
    api = Api(pages=[[{"message_id": 0, "time": T0 - 100}], [m1(32, 40, T0 - 200)]])
    g = await H.fetch(api, "group", "7001", T0 - 9000, sleep=Sleeper())
    check(g.ok and g.stop == H.NO_CURSOR and len(api.calls) == 1, "最早那条拿不出游标（没有 message_seq、message_id 是 0）：停", g.stop)
    api = Api(page_msgs(500, T0 - 10))
    g = await H.fetch(api, "group", "7001", T0 - 30 * DAY, sleep=Sleeper())
    check(g.ok and g.stop == H.CAP and g.pages == H.PAGES == 6 and len(api.calls) == 6 and len(g.msgs) == 300,
          "6 页封顶（私聊、群一样；以前 3 页）", (g.stop, g.pages))
    api = Api(page_msgs(500, T0 - 10))
    g = await H.fetch(api, "private", "10001", T0 - 30 * DAY, sleep=Sleeper())
    check(g.pages == 6 and len(g.msgs) == 180 and api.calls[0][1]["count"] == 30, "私聊每页 30 条，同样 6 页封顶")
    sl = Sleeper()
    api = Api(page_msgs(80, T0 - 10), reject=H.NAPCAT)
    g = await H.fetch(api, "group", "7001", T0 - 3 * 3600, sleep=sl)
    check(g.ok and g.style == H.MSGID and g.switched and not sl.waits and len(g.msgs) == 80
          and "message_seq" in api.calls[0][1] and api.calls[1][1] == {"group_id": 7001, "count": 50, "reverse_order": True}
          and api.calls[2][1].get("message_id") == min(m["message_id"] for m in g.msgs[:50]) and "reverseOrder" not in api.calls[2][1],
          "协议端不认 NapCat 那套参数（ActionFailed）：马上换 message_id + reverse_order 再试（不算重试、不等），后面几页接着用它", api.calls[:3])
    sl = Sleeper()
    api = Api(page_msgs(10, T0 - 10), fails=[TimeoutError("超时")])
    g = await H.fetch(api, "group", "7001", T0 - 3 * 3600, sleep=sl)
    check(g.ok and g.style == H.NAPCAT and not g.switched and sl.waits == [1.0], "别的错（超时）不换参数风格：等 1 秒照原样重试")
    api = Api(page_msgs(10, T0 - 10), fails=[MyActionFailed("子类也认")], reject=H.MSGID)
    g = await H.fetch(api, "group", "7001", T0 - 3 * 3600, sleep=Sleeper())
    check(g.ok and g.style == H.NAPCAT and len(g.msgs) == 10 and H.action_failed(MyActionFailed()) and not H.action_failed(TimeoutError()),
          "换了也不行（另一种也 ActionFailed）：退回原来的风格照常重试；ActionFailed 按类名认（子类也算）")
    g = await H.fetch(Api(page_msgs(10, T0 - 10)), "group", "7001", T0 - 3 * 3600, sleep=Sleeper(), style=H.MSGID)
    check(g.ok and g.style == H.MSGID, "上次换过的风格（main.py 记着）：这次直接用它")
    sl = Sleeper()
    api = Api(page_msgs(200, T0 - 10), always_fail=1)
    g = await H.fetch(api, "group", "7001", T0 - 3 * 3600, sleep=sl)
    check(not g.ok and g.stop == H.FAILED and len(g.msgs) == 50 and sl.waits == [1.0, 2.0] and g.retries == 2 and isinstance(g.error, TimeoutError),
          "第二页重试 2 次（等 1 秒、2 秒）还是拿不到：留着第一页已经拿到的 50 条（ok=False，main.py 照补并记欠账）", (g.stop, sl.waits))
    check(H.params(H.NAPCAT, "private", "10001") == {"user_id": 10001, "message_seq": 0, "count": 30, "reverseOrder": False}
          and H.params(H.MSGID, "group", "7001") == {"group_id": 7001, "count": 50, "reverse_order": True}
          and H.params(H.MSGID, "group", "7001", 321)["message_id"] == 321 and H.page_msgs([{"a": 1}, 3]) == [{"a": 1}]
          and H.page_msgs("坏的") == [], "两种参数风格；msgid 风格第一页不带 message_id；回来的一页认 {messages: [...]} 和直接是列表")

    # ═════════ C 毫秒时间戳 ═════════
    print("\n[C 毫秒时间戳折成秒]")
    t_ms = (T0 - 600) * 1000
    items = P.norm([{"message_id": 1, "time": t_ms, "user_id": 10001, "message": [{"type": "text", "data": {"text": "在吗"}}]}], SELF)
    check(items and abs(items[0]["t"] - (T0 - 600)) < 1, "time 大于 1e10 的当毫秒（pick.norm 折成秒）", items and items[0]["t"])
    units, sk = P.pick([{"message_id": 2, "time": t_ms, "user_id": 10001, "sender": {"user_id": 10001, "nickname": "阿木"},
                         "message": [{"type": "text", "data": {"text": "在吗"}}]}], "private", SELF, T0 - 900, T0, T0, 7200)
    check(len(units) == 1 and not sk, "毫秒的那条照样挑得出来（以前当成几万年以后，不在时间窗里）", (units, sk))
    check(abs(H.secs(t_ms) - (T0 - 600)) < 1 and H.secs(str(int(T0))) == int(T0) and H.secs(None) == 0.0 and H.secs("x", 5) == 5,
          "history.secs：毫秒折成秒、字符串也认、拿不到给默认值")

    # ═════════ D 开机 ═════════
    print("\n[D 开机：先记一笔；QQ 一直没连上 → 欠账留着；后来连上 → 补]")
    pl = Plat()
    pl.bot.login_fail = True
    hmsg(pl.bot.hist, "private", "10001", "10001", "重启的时候发的", T0 - 1800, 901)
    sf = seed_state("d1", hb=T0 - 3 * 3600)
    m = len(LOG)
    p, clock = await plugin("d1", [pl])
    raw = json.loads(sf.read_text(encoding="utf-8"))
    check([x["pid"] for x in raw.get("owed") or []] == [T.ANY_PID] and raw["owed"][0]["kind"] == "restart"
          and raw["owed"][0]["from"] == T0 - 3 * 3600 - 60,
          "开补之前先写下：开机就落盘一笔「重启那段」（还不知道有哪几个平台：pid=\"*\"，从上次心跳往前 60 秒）", raw.get("owed"))
    await asyncio.wait_for(p._boot_task, 10)
    es = p.tr.owed_of("napcat")
    t = logs_since(m)
    check(len(es) == 1 and es[0]["kind"] == "restart" and es[0]["why"] == T.NEVER_WHY and es[0]["to"] == 0.0 and not p.tr.owed_any()
          and not pl.committed and not [c for c in pl.bot.calls if "history" in c[0]],
          "等满 10 分钟 QQ 还没连上：不放弃，这个平台的「重启那段」留着（QQ 一直没连上），聊天记录一页都没翻", p.tr.owed)
    check("QQ 还没连上" in t and "欠账" in t and "这次不补" not in t, "日志：等满了还没连上，记成欠账、连上了再补（不再说「这次不补」）", t[-300:])
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    check("还欠着：AstrBot 重启那段" in st and T.NEVER_WHY in st and "平台 napcat" in st, "/补回：多一行「还欠着：…（QQ 一直没连上）」", st)
    snap = p.snapshot()
    check(snap["owed"] and snap["owed"][0]["why"] == T.NEVER_WHY and "AstrBot 重启那段" in snap["owed_text"] and "还欠着" in snap["status"],
          "面板：欠账一份（打码），状态里也有那一行", snap["owed"])
    pl.bot.login_fail = False
    m = len(LOG)
    check(not p._napcat_seen.get("napcat"), "（准备）开机以后一直没收到过 NapCat 的东西（last = 0）")
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await idle(p)
    info = infos(pl)
    check(len(pl.committed) == 1 and info[0]["cause"] == "restart" and info[0]["lines"][0][1] == "重启的时候发的"
          and info[0]["from"] == T0 - 3 * 3600 - 60 and not p.tr.owed,
          "后来第一次连上（lifecycle.connect，last = 0 也算）：补这个平台，还按开机那段补（原来的起点），补完划掉", (info, p.tr.owed))
    check(p.tr.outages and p.tr.outages[-1]["kind"] == "restart" and "AstrBot 重启：补了 1 个对话" in logs_since(m)
          and "NapCat 重新连上" not in logs_since(m), "汇总那一行照旧是「AstrBot 重启：补了 1 个对话」（不当成 NapCat 断开又连上）",
          logs_since(m)[-300:])

    print("\n[D2 两个平台各等各的]")
    pa, pb = Plat("qq1"), Plat("qq2")
    pb.bot.login_fail = True
    hmsg(pa.bot.hist, "private", "10002", "10002", "找一号机", T0 - 1200, 911)
    hmsg(pb.bot.hist, "private", "10003", "10003", "找二号机", T0 - 1100, 912)
    seed_state("d2", hb=T0 - 3600)
    clock = FakeClock()
    clock.after(40, lambda: setattr(pb.bot, "login_fail", False))
    p, clock = await plugin("d2", [pa, pb], clock=clock)
    await asyncio.wait_for(p._boot_task, 10)
    await idle(p)
    ia, ib = infos(pa), infos(pb)
    check(len(pa.committed) == 1 and len(pb.committed) == 1 and ia[0]["lines"][0][1] == "找一号机" and ib[0]["lines"][0][1] == "找二号机",
          "两个平台都补了（后连上的二号机没被记成「QQ 没连上」跳过）", (ia, ib))
    check(pa.at[0] < T0 + 40 <= pb.at[0], "一号机先连上就先补，不等二号机；二号机连上了再补它（各等各的）", (pa.at, pb.at))
    outs = [o for o in p.tr.outages if o.get("kind") == "restart"]
    check(len(outs) == 2 and all(not o.get("notes") for o in outs) and not p.tr.owed and ia[0]["from"] == ib[0]["from"] == T0 - 3660,
          "两次「AstrBot 重启」各补各的平台，都没有「QQ 没连上」的备注；欠账都划掉了", [o.get("note") for o in outs])

    print("\n[D3 NapCat 先断、AstrBot 跟着又重启：窗口从最后一次见到 NapCat 开始]")
    for case, seen, want in (("d3a", T0 - 3000, 1), ("d3b", None, 0)):
        pl = Plat()
        hmsg(pl.bot.hist, "private", "10004", "10004", "NapCat 断了以后发的", T0 - 2000, 921)
        kw = {"hb": T0 - 600}
        if seen:
            kw["qq_seen"] = {"napcat": seen}
        seed_state(case, **kw)
        p, clock = await plugin(case, [pl])
        await asyncio.wait_for(p._boot_task, 10)
        await idle(p)
        if want:
            check(len(pl.committed) == 1 and infos(pl)[0]["from"] == T0 - 3060,
                  "上次心跳 10 分钟前、但最后一次收到 NapCat 的东西是 50 分钟前：窗口从 50 分钟前开始（那段发的照补）", infos(pl))
        else:
            check(not pl.committed, "对照：没有那个时间（老存档）→ 只从上次心跳开始，那条不在窗口里")
    pl = Plat()
    hmsg(pl.bot.hist, "private", "10005", "10005", "四小时前的", T0 - 4 * 3600, 931)
    seed_state("d3c", hb=T0 - 600, qq_seen={"napcat": T0 - 5 * 3600})
    p, clock = await plugin("d3c", [pl])
    await asyncio.wait_for(p._boot_task, 10)
    await idle(p)
    check(not pl.committed and (p.tr.outages[-1].get("skipped") or {}).get("太久以前") == 1,
          "窗口从 5 小时前开始也照样受「最长补多久」（2 小时）管：4 小时前的不补（太久以前 1 条）", p.tr.outages[-1:])
    pl = Plat()
    hmsg(pl.bot.hist, "private", "10006", "10006", "上上次重启时发的", T0 - 4000, 935)
    any0 = {"id": "abcdefabcdef", "pid": T.ANY_PID, "kind": "restart", "from": T0 - 5000, "to": 0.0, "why": T.WAIT_WHY, "at": T0 - 700,
            "n": 0, "next": 0.0}
    seed_state("d4", hb=T0 - 600, owed=[any0])  # 上次刚起来、还没看到平台就又被杀掉了：开机那一笔还在
    p, clock = await plugin("d4", [pl])
    check(len(p.tr.owed) == 1 and p.tr.owed[0]["from"] == T0 - 5000, "这次开机的那一笔并进上次没分出去的那一笔（起点取早的），不另记一笔", p.tr.owed)
    await asyncio.wait_for(p._boot_task, 10)
    await idle(p)
    check([i["lines"][0][1] for i in infos(pl)] == ["上上次重启时发的"] and infos(pl)[0]["from"] == T0 - 5000 and not p.tr.owed,
          "上上次重启那段照补（不会因为中间又重启了一次就整段丢掉）", infos(pl))

    # ═════════ E 拿不到记录 → 对话级的欠账 ═════════
    print("\n[E 某个对话重试完还拿不到：用已经拿到的照补、记一笔欠账，下次再试]")
    pl = Plat()
    hmsg(pl.bot.hist, "group", "7001", "10006", "群里找你", T0 - 300, 941, at=True)
    hmsg(pl.bot.hist, "private", "10007", "10007", "私聊找你", T0 - 200, 942)
    pl.bot.fail_after[("group", "7001")] = 1  # 第一页拿到了，第二页起一直超时
    p, clock = await plugin("e1", [pl])
    p._napcat_seen["napcat"] = clock.now()
    m = len(LOG)
    n, line, rec = await p._run("manual", T0 - 600, T0 + 5)
    t = logs_since(m)
    es = p.tr.owed_of("napcat")
    check(n == 2 and sorted(i["lines"][0][1] for i in infos(pl)) == ["私聊找你", "群里找你"],
          "群里那个对话第二页起一直超时：第一页已经拿到的那句照补（以前整个对话放弃、拿到的也扔）；私聊照补", (line, infos(pl)))
    check(len(es) == 1 and es[0]["scene"] == "group" and es[0]["peer"] == "7001" and es[0]["kind"] == "manual" and es[0]["why"] == T.HISTORY_WHY,
          "这个对话记一笔欠账（只欠这一个对话：哪一种、哪段时间、拿不到记录）", es)
    check("拿不到聊天记录" in line and "记一笔欠账" in t and "重试了 2 次" in t, "汇总那一行写「拿不到聊天记录」；日志写清楚重试了几次、记了欠账", t[-400:])
    st = V.reply_text(p.tr, p._conf(), time.time(), None, "0.2.0", True, None, p.mask)
    check(f"还欠着：{p.mask.gid('7001')}（拿不到记录）" in st, "/补回：还欠着那个群（打码）", st)
    pl.bot.fail[("group", "7001")] = -1
    m = len(LOG)
    p._check_owed(time.time())
    await idle(p)
    t = logs_since(m)
    check(es[0] in p.tr.owed and es[0]["n"] == 1 and es[0]["next"] > time.time() + 200 and "接着补欠着的" in t,
          "心跳里再试（只翻那一个对话）：又没拿到 → 算试了一次，过 5 分钟再试；那一行写明是接着补欠着的", (es, t[-300:]))
    p._check_owed(time.time())
    check(not p._rec_running("napcat"), "还没到再试的时间：心跳里不排")
    pl.bot.fail.pop(("group", "7001"))
    pl.bot.fail_after.pop(("group", "7001"))
    es[0]["next"] = 0.0
    c0 = len(pl.committed)
    p._check_owed(time.time())
    await idle(p)
    check(not p.tr.owed and len(pl.committed) == c0, "再试翻到了：划掉（那句早补过了，不会再补一遍）", p.tr.owed)
    e = p.tr.owe("napcat", "manual", T0 - 600, T0 + 5, T.HISTORY_WHY, scene="group", peer="7001")
    e["n"] = T.OWED_TRIES - 1
    pl.bot.fail[("group", "7001")] = -1
    m = len(LOG)
    p._check_owed(time.time())
    await idle(p)
    check(e not in p.tr.owed and "欠账不补了" in logs_since(m) and f"试了 {T.OWED_TRIES} 次" in logs_since(m),
          f"试够 {T.OWED_TRIES} 次还是拿不到：不再试，写一行日志", logs_since(m)[-300:])
    pl.bot.fail.pop(("group", "7001"))

    print("\n[E2 连着几个对话都拿不到（NapCat 连着但卡住了）：这次先停，别一直去敲它]")
    pl = Plat()
    for i in range(6):
        hmsg(pl.bot.hist, "group", str(7201 + i), "10001", f"群里第{i}句", T0 - 300 + i, 9201 + i, at=True)
        pl.bot.fail[("group", str(7201 + i))] = -1
    seed_state("e2", hb=T0 - 3600)
    m = len(LOG)
    p, clock = await plugin("e2", [pl])
    await asyncio.wait_for(p._boot_task, 10)
    await idle(p)
    hist = {c[1].get("group_id") for c in pl.bot.calls if "history" in c[0]}
    es = p.tr.owed_of("napcat")
    check(len(hist) == MAIN.HIST_BREAK == 3 and len(es) == 1 and not es[0].get("scene") and es[0]["why"] == MAIN.BREAK_WHY
          and es[0]["n"] == 0 and es[0]["next"] > time.time() + 200,
          "开机那一段：连着 3 个群都拿不到记录 → 剩下 3 个这次先不翻；这一整段放回去（不算试过，5 分钟后从头翻），刚记的那 3 个群不另记一笔",
          (sorted(hist), es))
    check("连着 3 个对话都拿不到聊天记录" in logs_since(m) and "剩下的 3 个这次先不翻" in logs_since(m), "日志写清楚先停了", logs_since(m)[-300:])
    p._check_owed(time.time())
    check(not p._rec_running("napcat"), "还没到 5 分钟：心跳里不再去敲它")
    n, line, rec = await p._run("manual", T0 - 600, T0 + 5)
    cs = [e for e in p.tr.owed_of("napcat") if e.get("scene")]
    check(len(cs) == 6 and len([e for e in cs if e["why"] == MAIN.BREAK_WHY and e["next"] > time.time() + 200]) == 3
          and len([e for e in cs if e["why"] == T.HISTORY_WHY]) == 3 and "这次还有 3 个对话没翻" in line,
          "手动补那种（没有一整段的欠账）：拿不到的 3 个、没翻的 3 个各记一笔（没翻的 5 分钟后再试）", (line, cs))
    for i in range(6):
        pl.bot.fail.pop(("group", str(7201 + i)), None)

    # ═════════ F 热重载 / 关机 ═════════
    print("\n[F 收集到一半被关掉 → 欠账、被打断的留着；热重载起来接着补（不新开开机那段）]")
    pl = Plat()
    hmsg(pl.bot.hist, "private", "10001", "10001", "被打断的那句", T0 - 1000, 951)
    hmsg(pl.bot.hist, "group", "7002", "10002", "群里那句", T0 - 900, 952, at=True)
    asking = [{"key": "napcat:951", "keys": ["napcat:951"], "mid": "951", "pid": "napcat", "scene": "private", "peer": "10001",
               "uid": "10001", "name": "阿木", "text": "被打断的那句", "t": T0 - 1000, "t_req": T0 - 1000, "unit": "napcat|private|10001",
               "umo": "napcat:FriendMessage:10001"}]
    sf = seed_state("f1", hb=T0 - 3600, asking=asking, seen={"napcat:951": T0 - 1000})
    pl.bot.hang = asyncio.Event()
    p1, clock = await plugin("f1", [pl])
    for _ in range(200):
        if any("history" in c[0] for c in pl.bot.calls):
            break
        await asyncio.sleep(0.01)
    owed0 = [dict(x) for x in p1.tr.owed]
    check(p1._running() and len(owed0) == 1 and owed0[0]["pid"] == "napcat", "（准备）开机补回卡在翻聊天记录那一步（锁占着）", owed0)
    await p1.terminate()
    raw = json.loads(sf.read_text(encoding="utf-8"))
    check(raw["clean"] and [x["id"] for x in raw.get("owed") or []] == [owed0[0]["id"]] and [r["key"] for r in raw.get("pending") or []] == ["napcat:951"]
          and not pl.committed, "关掉时还在收集：那一笔欠账原样留着、被打断的那条也还在（存下来了，正常关的标记也在）", raw.get("owed"))
    pl.bot.hang = None
    m = len(LOG)
    p2, clock = await plugin("f1", [pl])
    t = logs_since(m)
    check("不跑开机补回" in t and "上次还欠着 1 笔" in t and not p2.tr.owed_any() and [x["id"] for x in p2.tr.owed] == [owed0[0]["id"]],
          "热重载起来：照旧不跑开机补回（不新开开机那段：没有新的一笔），但说了接着补上次欠着的", t[-400:])
    await idle(p2)
    info = infos(pl)
    check(sorted(i["lines"][0][1] for i in info) == ["群里那句", "被打断的那句"] and all(i["cause"] == "restart" for i in info)
          and all(i["from"] == owed0[0]["from"] for i in info) and not p2.tr.owed and not p2.tr.pending,
          "接着补：还按原来那一段（重启、原来的起点）补，被打断的那条照补（它在线时收到过），补完欠账划掉、被打断的删掉", info)

    print("\n[F1b 热重载接着补：上次正在等模型回的那几条不当成要重补的（多半还在 AstrBot 的流水线里）]")
    pl = Plat()
    hmsg(pl.bot.hist, "private", "10007", "10007", "热重载那一刻正在等模型回的", T0 - 100, 991)
    hmsg(pl.bot.hist, "private", "10008", "10008", "欠着的那段里漏掉的", T0 - 90, 992)
    inflight = [{"key": "napcat:991", "keys": ["napcat:991"], "mid": "991", "pid": "napcat", "scene": "private", "peer": "10007",
                 "uid": "10007", "name": "阿亮", "text": "热重载那一刻正在等模型回的", "t": T0 - 100, "t_req": T0 - 100,
                 "unit": "napcat|private|10007", "umo": "napcat:FriendMessage:10007"}]
    ow = {"id": "fedcbafedcba", "pid": "napcat", "kind": "restart", "from": T0 - 3600, "to": 0.0, "why": T.WAIT_WHY, "at": T0 - 3600,
          "n": 0, "next": 0.0}
    seed_state("f1b", hb=T0 - 20, clean=True, asking=inflight, seen={"napcat:991": T0 - 100}, owed=[ow])
    p, clock = await plugin("f1b", [pl])
    await idle(p)
    got = [i["lines"][0][1] for i in infos(pl)]
    check(got == ["欠着的那段里漏掉的"] and p._inflight == {"napcat:991"} and not p.tr.owed,
          "接着补欠着的那段：漏掉的照补；热重载那一刻正在等模型回的那条不补（不跟 AstrBot 那边正在回的撞成两遍）", got)

    print("\n[F2 派发到一半被关掉 → 没派的放回去]")
    pl = Plat()
    pl.pipe.mode = "none"  # 第一条（探路）交出去以后一直没结局
    for i, (uid, txt) in enumerate((("10001", "第一个"), ("10002", "第二个"), ("10003", "第三个"))):
        hmsg(pl.bot.hist, "private", uid, uid, txt, T0 - 500 + i * 100, 961 + i)
    p, clock = await plugin("f2", [pl])
    p._napcat_seen["napcat"] = clock.now()
    fr = {"key": "napcat:969", "keys": ["napcat:969"], "mid": "969", "pid": "napcat", "scene": "private", "peer": "10004", "uid": "10004",
          "name": "阿珍", "text": "模型出错那句", "t": T0 - 100, "t_req": T0 - 100, "unit": "napcat|private|10004",
          "umo": "napcat:FriendMessage:10004", "why": "模型报错"}
    p.tr.add_failed(fr, down=True)
    gate = asyncio.Event()

    async def nap(dt):
        if dt == F.POLL:
            await gate.wait()  # 等探路那一条的结局：卡住（模拟一直在等）
        else:
            await asyncio.sleep(0)

    p._nap = nap
    p._spawn(p._run("manual", T0 - 600, T0 + 5, include_failed=True))
    for _ in range(200):
        if pl.committed:
            break
        await asyncio.sleep(0.01)
    check(len(pl.committed) == 1 and [r["key"] for r in p.tr.failed] == ["napcat:969"] and p.tr.holder("napcat:969"),
          "（准备）探路那一条交出去了；模型出错的那条排着（还在 failed 里、占着：派发以后才删）")
    await p.terminate()
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    dq = sorted(k for d in raw.get("deferred") or [] for k in d["keys"])
    check(dq == ["napcat:962", "napcat:963"] and all(d["why"] == F.CLOSED_WHY for d in raw["deferred"])
          and [r["key"] for r in raw.get("failed") or []] == ["napcat:969"] and "napcat:961" not in dq,
          "关掉了：翻记录来的、还没派的两个放进延后（关掉了，下次起来接着补）；模型出错那一路的还在 failed；交出去的那条不放回（不补两遍）",
          (dq, raw.get("failed")))
    check(raw["clean"], "而且这些是在收尾跑完以后才存的（terminate 先等它们放回去）")

    print("\n[F3 延后的放行了、还在等锁时被关掉 → 放回延后]")
    pl = Plat()
    p, clock = await plugin("f3", [pl])
    p._napcat_seen["napcat"] = clock.now()
    u = {"pid": "napcat", "scene": "private", "peer": "10005", "uid": "10005", "name": "阿乐", "role": "member", "how": "", "self_id": SELF,
         "key": P.unit_key("napcat", "private", "10005", "10005"),
         "lines": [{"mid": "971", "t": T0 - 300, "text": "延后的那句", "keys": ["napcat:971"]}], "first": T0 - 300, "last": T0 - 300}
    p.tr.defer(F.defer_rec(u, "群管说了算：群管让它静音着", time.time(), umo="napcat:FriendMessage:10005", kind="restart"))
    await p._lock.acquire()  # 别的补回正在收集（锁占着）
    tsk = p._spawn(p._release_deferred())
    for _ in range(50):
        await asyncio.sleep(0.01)
    check(not p.tr.deferred and not tsk.done(), "（准备）放行了、正在等锁（这时它已经从延后队列里拿出来了）")
    tsk.cancel()
    try:
        await tsk
    except asyncio.CancelledError:
        pass
    p._lock.release()
    check([d["keys"] for d in p.tr.deferred] == [["napcat:971"]] and p.tr.deferred[0]["why"] == F.CLOSED_WHY and not p.tr.held,
          "关掉了：放回延后（以前等锁时被关掉就丢了），占位也撤了", p.tr.deferred)

    # ═════════ G 最近会话 ∪ 自己记的；call_onebot ═════════
    print("\n[G 最近会话和自己记的对话取并集；多个号时才带 self_id]")
    pl = Plat()
    p, clock = await plugin("g1", [pl])
    conf = p._conf()
    p.tr.convs.update({"napcat|private|10002": T0 - 100, "napcat|group|7003": T0 - 9000, "napcat|group|7004": T0 - 1000,
                       "qq2|group|7005": T0 - 50})
    pl.bot.recent = [{"chatType": 2, "peerUin": "7001", "msgTime": T0 - 50}, {"chatType": 1, "peerUin": "10006", "msgTime": (T0 - 40) * 1000},
                     {"chatType": 2, "peerUin": "7009", "msgTime": T0 - 9000}]
    pend = [{"pid": "napcat", "scene": "private", "peer": "10005", "keys": ["napcat:1"]}]
    out = await p._convs(pl.bot, "napcat", T0 - 600, T0, conf, pend)
    cnt = [c[1].get("count") for c in pl.bot.calls if c[0] == "get_recent_contact"]
    check(out == [("private", "10005"), ("private", "10006"), ("group", "7001"), ("private", "10002"), ("group", "7004")] and cnt == [100],
          "被打断的那几个 → NapCat 的最近会话（要 100 个；毫秒的 msgTime 也认）→ 自己记的（t_from 前 1 小时以来有动静的）；太老的、别的平台的不要", out)
    pl.bot.recent = "fail"
    out = await p._convs(pl.bot, "napcat", T0 - 600, T0, conf)
    check(out == [("private", "10002"), ("group", "7004")], "问不到最近会话：只看自己记的", out)
    for i in range(50):
        p.tr.convs[f"napcat|group|{7100 + i}"] = T0 - 200 - i
    pl.bot.recent = [{"chatType": 2, "peerUin": "7001", "msgTime": T0 - 50}]
    out = await p._convs(pl.bot, "napcat", T0 - 600, T0, conf)
    check(len(out) == 1 + MAIN.OWN_EXTRA, f"NapCat 回齐了（没到 100 个）：自己记的只再并进 {MAIN.OWN_EXTRA} 个兜底", len(out))
    pl.bot.recent = [{"chatType": 2, "peerUin": str(8000 + i), "msgTime": T0 - 10 - i} for i in range(100)]
    out = await p._convs(pl.bot, "napcat", T0 - 600, T0, conf)
    check(len(out) == MAIN.CONVS_MAX and out[:100] == [("group", str(8000 + i)) for i in range(100)],
          f"最近会话正好 100 个、最老的还在这段里（可能被截断了）：自己记的照上限并进来（一共最多 {MAIN.CONVS_MAX} 个）", len(out))
    pl.bot.calls.clear()
    pl.bot._wsr_api_clients = {SELF: object()}
    p._self_ids["napcat"] = SELF
    await p._history(pl.bot, "private", "10001", T0 - 600, pid="napcat")
    pl.bot._wsr_api_clients = {SELF: object(), "8888": object()}
    await p._history(pl.bot, "private", "10001", T0 - 600, pid="napcat")
    sids = [c[1].get("self_id") for c in pl.bot.calls]
    check(sids[0] is None and sids[-1] == SELF, "翻记录走 fk.call_onebot：只连着一个号不带 self_id（跟以前一样）；连着好几个号才带上它的号", sids)
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    check("call_action(" not in src and "fk.call_onebot(" in src, "main.py 里不再直接 bot.call_action（都走 fk.call_onebot）")

    # ═════════ H NapCat 断开又连上 ═════════
    print("\n[H NapCat 断开又连上：按欠账补；热重载以后才重新连上也认得出]")
    pl = Plat()
    p, clock = await plugin("h1", [pl])
    hmsg(pl.bot.hist, "private", "10008", "10008", "断线时发的", time.time() - 300, 981)
    p._napcat_seen["napcat"] = time.time() - 600
    m = len(LOG)
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    check([x["kind"] for x in raw.get("owed") or []] == ["napcat"] and "NapCat 重新连上" in logs_since(m),
          "断开又连上：日志照旧「NapCat 重新连上」，记一笔「NapCat 那段」马上落盘（补之前就被杀掉也不丢）", raw.get("owed"))
    await idle(p)
    info = infos(pl)
    check(len(pl.committed) == 1 and info[0]["cause"] == "napcat" and not p.tr.owed and "QQ（NapCat）断开又连上：补了 1 个对话" in logs_since(m),
          "按欠账补完（请求里写的还是 QQ 断开又连上），补完划掉", info)
    p._sync_seen()
    await p.terminate()
    pl2 = Plat()
    pl2.bot.hist = pl.bot.hist
    hmsg(pl2.bot.hist, "private", "10009", "10009", "热重载以后断线时发的", time.time() - 5, 982)
    p2, clock = await plugin("h1", [pl2])
    check(not p2._napcat_seen and p2._seen_prev.get("napcat"), "（准备）热重载起来：这次运行还没收到过 NapCat 的东西，上次最后见到它的时间留着")
    m = len(LOG)
    await p2._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await idle(p2)
    check("NapCat 重新连上" in logs_since(m) and [i["lines"][0][1] for i in infos(pl2)] == ["热重载以后断线时发的"],
          "热重载以后 NapCat 才重新连上：从上次最后见到它的时间算，那段发的照补（以前 last = 0，整段漏掉）", logs_since(m)[-300:])
    pl3 = Plat()
    p3, clock = await plugin("h2", [pl3])
    p3._napcat_seen["napcat"] = time.time() - 600
    t3 = p3._spawn(asyncio.sleep(3600))
    p3._rec_tasks["napcat"] = t3  # 正在补
    m = len(LOG)
    p3._napcat_back("napcat", time.time() - 100, time.time(), "重新连上")
    check("并进排着的那一次补回" in logs_since(m) and p3._rec_again.get("napcat") and p3.tr.owed_of("napcat", kinds=("napcat",)),
          "正在补的时候又闪断：记下新的一笔，这一趟补完再看一遍（B2 的 go() 循环照旧）")
    t3.cancel()

    # ═════════ 复查（11-27）第 2 条 ═════════
    print("\n[复查 只欠一个对话的那笔：QQ 没连上（问不到 get_login_info）时不当成补完划掉]")
    pl = Plat()
    pl.bot.login_fail = True
    now0 = time.time()
    hmsg(pl.bot.hist, "group", "7301", "10002", "拿不到记录的那个群", now0 - 300, 9301, at=True)
    p, clock = await plugin("r2", [pl])
    p._self_ids.clear()  # 还没缓存它的号：收集那一步得现问 get_login_info（问不通）
    e = p.tr.owe("napcat", "restart", now0 - 900, now0 + 5, T.HISTORY_WHY, scene="group", peer="7301")
    await p._owed_run(("napcat", "restart", True), p.tr.take_owed("napcat"))
    left = [x for x in p.tr.owed if x.get("id") == e["id"]]
    check(left and int(left[0].get("n") or 0) == 0 and left[0]["why"] == T.NEVER_WHY and not pl.committed and e["id"] not in p.tr.owed_busy,
          "上次记了一笔「群 A 拿不到记录」、这次 QQ 没连上（一个对话都没翻）：欠账原样留着（QQ 一直没连上，不算试过）—— 以前被当成翻到了划掉",
          p.tr.owed)
    pl.bot.login_fail = False
    await p._owed_run(("napcat", "restart", True), p.tr.take_owed("napcat"))
    await idle(p)
    check(not [x for x in p.tr.owed if x.get("id") == e["id"]] and [i["lines"][0][1] for i in infos(pl)] == ["拿不到记录的那个群"],
          "连上了、翻到了：补上、划掉", (p.tr.owed, infos(pl)))

    # ═════════ I 隐私 / 文件 ═════════
    print("\n[I 日志里没有号码、没有全名；文件里没有 6 位以上的数字]")
    for q in PLUGINS:
        if not q._closed:
            await q.terminate()
    t = "\n".join(m for _, m in LOG)
    raw_ids = re.findall(r"\d{5,}", t)
    leaked = [u for u in NAMES if u in t] + [nm for nm in NAMES.values() if nm in t]
    check(not raw_ids and not leaked and "[号]" not in t, "整个过程的日志里没有号码、没有全名（都在拼字之前打了码）", (raw_ids[:3], leaked[:3]))
    for f in ("core/history.py", "core/track.py", "core/view.py", "main.py", "tests/test_recover.py"):
        check(not re.search(r"\d{6,}", (ROOT / f).read_text(encoding="utf-8")), f"{f} 里没有 6 位以上的连续数字")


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

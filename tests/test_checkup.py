#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""体检 + 演习（B8：catchup-09）的单测：core/checkup.py 的规则是纯函数，直接拿一份输入测；main.py 串起来的部分造几样假的 AstrBot
（跟 test_dispatch 一样，不装 AstrBot 也能跑）：python tests/test_checkup.py [插件目录]

  A 每条规则触发 / 不触发各一例（v0.3.0 照十.1 分四级）：流式（4.29.4 建议、4.30 提示）、回复时 @（提示）、空唤醒词、额外唤醒前缀、
    名字没填（提示）、admins_id 不是数字（提示）、通知管理员没有数字 QQ、没测过的 AstrBot 版本（提示）、aiocqhttp 没有 / 没连上、
    「正在回」拿不到 → 要处理、两个版本的报错识别、存档坏了（已经自己恢复：提示）、时区退回（跟北京时间一样的：提示）、
    单独装 → 同类插件不列、会话覆盖（提示）、同类插件检测、协议端自检失败的项、临时段 / 元事件 / 面板（缺接口：提示）、总开关、
    数字项越界、贴表情、补回情况、回退对话模型（十.7：没配 → 提示，两版的键名都写；第三方 runner 不查）；全新安装的一份输入没有要处理 / 建议
  B 跑全部：单项抛异常 → skip「这一项查不了」，不影响别的项；排序 要处理 → 建议 → 提示 → 正常 → 查不了；按群过滤；
    report 带 headline、peers（认得 / 装了的同类插件）；要处理 / 建议的项带 faq（q 在常见问题表里一字不差）
  C 去哪改（十一.1）：插件自己那份位置表删掉了，一律 fishkit 的 where_text（两个版本各跑一遍：只写这一版的点法）；每个 plugin: 引用在
    _conf_schema.json 里真有、中文名一字不差、高级项带「先打开「显示高级项」」；没有老叫法；要处理 / 建议都有 ref；check_attach 以后
    每条有 ref 的都带「去改」（白名单里的开关、数字就地改，别的给直达地址 + 点法）；面板白名单就那几项
  D 聊天文字（fishkit.check_chat，十一.2）：要处理 / 建议最多 6 条、要处理在前、多的「还有 N 条」；再列 2 条提示（新手先做的在前），
    别的提示和正常只数个数；最后一行写面板在哪；没有 5 位以上的数字、没有 emoji；正常；/补回 第一行（fishkit.check_status_line）
  E 日志（fishkit.check_log）：只有要处理 / 建议的行 + 一行汇总，提示不写成警告
  F 常见问题表：第一行「装了没反应」、最后一行指向体检、每行引用的配置都存在、每条都有一两句怎么办；README 那张表
  G 协议端自检的拼字（认协议端、挑最近一个群 / 好友、✓ ✗ ?）
  H main.py 开机体检：日志只有问题行 + 一行汇总；再跑一次不重复写
  I 权限：AstrBot 管理员、本群群主、本群管理员能看；普通群友、私聊里的普通人不能；群名片写成「群主」但 role 是 member 的不能；
    同一个群 30 秒只回一次；只读（不派发、不发消息、不改配置）
  J 协议端自检：挂着元事件的平台连上了跑一次（5 分钟里不重跑）；没挂上的不跑；失败的项进体检；不是元事件叫起来的等 60 秒看元事件
  K /补回 第一行写体检汇总 + 协议端自检；面板 state / doctor
  L 演习：非管理员被拒；分钟夹到范围里；不派发（假队列为空）、不发消息；seen 传空、done 照用；输出打码（群里只列本群的）；
    名额用完 / 不到 1 分钟被拒；QQ 没连上不扣次数
  M 同类插件表：装上 / 卸掉别的插件时重算（on_plugin_loaded / on_plugin_unloaded）
  N 文件里没有 6 位以上的数字；体检的字里没有 e2e 会搜的那几句原文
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
# 插件版本号读 metadata.yaml（统一做法六.5：单测里不写死版本号，升版本不用改单测）
VER = re.search(r"(?m)^version:\s*[\"']?v?(\d+\.\d+\.\d+)", (ROOT / "metadata.yaml").read_text(encoding="utf-8")).group(1)
TMP = tempfile.TemporaryDirectory(prefix="catchup-checkup-")
RES, LOG = [], []
DATA = [Path(TMP.name) / "p0"]


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:900]}"))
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
pkg = types.ModuleType("fishcheckup")
pkg.__path__ = [str(ROOT)]
sys.modules["fishcheckup"] = pkg
MAIN = importlib.import_module("fishcheckup.main")
fk = MAIN.fk
C = importlib.import_module("fishcheckup.core.checkup")
CONF = importlib.import_module("fishcheckup.core.conf")
Y = importlib.import_module("fishcheckup.core.yields")
MAIN.HB_SEC = 3600  # 心跳别在测试中途自己跑
MAIN.BACK_WAIT = 3600
NAME = MAIN.PLUGIN_NAME
SELF = "9999"
ADMIN = "10010"
NAMES = {"10001": "阿木", "10002": "小橙", "10003": "老王", "10004": "阿珍", "10005": "阿乐", "10006": "阿凯", "10007": "阿亮",
         "10008": "阿梅", "10009": "阿飞", "10010": "大刘", "10011": "路人"}
GROUPS = ("7001", "7002", "7003", "7004", "7005")
MID = [300]
T0 = time.time()
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
# e2e / 别的单测会在日志里搜的原文（只能由原来那几处写）：体检的字一个都不能带
E2E_PHRASES = ("回上了一句", "这一轮模型出错没回上", "这一轮模型报错没回上", "出错（这", "补回出错", "没成：", "AstrBot 重启：补了",
               "NapCat 重新连上", "不跑开机补回", "第一次装上", "上次活着是", "中间空了", "这次不补", "另外补", "并进这一轮",
               "这一轮是流式输出", "开着「流式输出」：补回那一轮按非流式发", "Traceback")
EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-⛿✅✔✖❌❎❓-❕❗➕-➗➰➿"
                   "⭐⭕️‍]")


# ───────── 假的 QQ / 平台 ─────────
class Ev:
    def __init__(self, uid="10001", scene="private", gid="", text="在吗", at_me=False, pid="napcat", mid=None, extra=None, admin=False,
                 role="member", card=""):
        MID[0] += 1
        self.pid, self.uid, self.gid, self.scene, self.admin = pid, uid, gid, scene, admin
        chain = ([At(qq=SELF)] if at_me else []) + [Plain(text)]
        self.chain = chain
        raw = {"post_type": "message", "message_type": scene, "sender": {"user_id": int(uid), "role": role, "card": card,
                                                                         "nickname": NAMES.get(uid, "")}}
        if scene == "group":
            raw["group_id"] = int(gid)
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


HIST = {}  # ("group", 群) / ("private", QQ) -> [OneBot 消息]


def hmsg(scene, peer, uid, text, t, mid, at=False):
    segs = ([{"type": "at", "data": {"qq": SELF}}] if at else []) + [{"type": "text", "data": {"text": text}}]
    m = {"post_type": "message", "message_id": int(mid), "message_seq": int(mid), "time": int(t), "user_id": int(uid),
         "sender": {"user_id": int(uid), "nickname": NAMES.get(uid, uid), "card": NAMES.get(uid, "") if scene == "group" else "",
                    "role": "member"}, "message": segs}
    if scene == "group":
        m["group_id"] = int(peer)
    HIST.setdefault((scene, str(peer)), []).append(m)
    return m


class Bot:
    """假 NapCat（没有 subscribe：挂不上元事件）。fail：这几个接口报错；version：get_version_info 回什么；login_fail：get_login_info 问不通"""

    def __init__(self):
        self.calls, self.fail, self.login_fail = [], set(), False
        self.version = {"app_name": "NapCat.Onebot", "app_version": "4.8.93", "protocol_version": "v11"}

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action in self.fail:
            raise TimeoutError("超时")
        if action == "get_login_info":
            if self.login_fail:
                raise ConnectionError("连不上")
            return {"user_id": int(SELF), "nickname": "测试鱼"}
        if action == "get_version_info":
            return dict(self.version)
        if action == "get_recent_contact":
            out = []
            for (scene, peer), ms in HIST.items():
                if ms:
                    out.append({"chatType": 1 if scene == "private" else 2, "peerUin": peer, "msgTime": max(m["time"] for m in ms)})
            out.sort(key=lambda c: -c["msgTime"])
            return out[: int(params.get("count") or 10)]
        if action in ("get_friend_msg_history", "get_group_msg_history"):
            key = ("private", str(params.get("user_id"))) if action == "get_friend_msg_history" else ("group", str(params.get("group_id")))
            ms = sorted(HIST.get(key, []), key=lambda m: (m["time"], m["message_id"]))
            seq = int(params.get("message_seq") or 0)
            if seq:
                ms = [m for m in ms if m["message_seq"] < seq]
            return {"messages": ms[-int(params.get("count") or 20):]}
        return {}

    def n(self, action):
        return len([c for c in self.calls if c[0] == action])


class HookBot(Bot):
    """挂得上元事件的假 NapCat（aiocqhttp 的 CQHttp 有 subscribe）"""

    def __init__(self):
        super().__init__()
        self.subs = []

    def subscribe(self, ev, h):
        self.subs.append((ev, h))

    def unsubscribe(self, ev, h):
        self.subs = [x for x in self.subs if x != (ev, h)]


class Plat:
    def __init__(self, pid="napcat", hooked=True):
        self.pid, self.bot, self.committed = pid, (HookBot() if hooked else Bot()), []

    def meta(self):
        return SimpleNamespace(name="aiocqhttp", id=self.pid)

    async def convert_message(self, e):
        return SimpleNamespace(payload=e.payload)

    def create_event(self, abm):
        pl = abm.payload
        scene = "group" if pl["message_type"] == "group" else "private"
        return Ev(str(pl["user_id"]), scene=scene, gid=str(pl.get("group_id") or ""), text=pl["raw_message"], mid=str(pl["message_id"]))

    def commit_event(self, e):
        self.committed.append(e)


class MainRT:
    def __init__(self):
        self.active = {}

    def active_turn(self, umo):
        return self.active.get(umo)


class Ctx:
    def __init__(self, conf=None, per=None, agent=None):
        self.conf = {"timezone": "Asia/Shanghai", "admins_id": [ADMIN], "wake_prefix": ["/"],
                     "platform": [{"id": "napcat", "type": "aiocqhttp", "enable": True}]}
        self.conf.update(conf or {})
        self.per = dict(per or {})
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

    def add_star(self, name, obj=None):
        self.stars[name] = SimpleNamespace(name=name, root_dir_name=name, display_name="", activated=True, star_cls=obj or object())


def ctx430(**kw):
    return Ctx(agent=SimpleNamespace(_runtimes={"astrbot": MainRT()}), **kw)


PLUGINS = []


class Naps:
    """自检等元事件用的假 sleep：只记下睡了几次、不真等；at 给了：睡到第几次时来一个元事件"""

    def __init__(self, p=None, pid="napcat", at=None):
        self.n, self.p, self.pid, self.at = 0, p, pid, at

    async def __call__(self, dt):
        self.n += 1
        if self.at is not None and self.n >= self.at and self.p is not None:
            self.p._meta_at[self.pid] = time.time()
        await asyncio.sleep(0)


async def plugin(ctx=None, conf=None, plats=None, hooked=True):
    """造一个插件实例（各自一个 data 目录）：平台在 initialize 之前就放好（热重载那种）"""
    DATA[0] = Path(TMP.name) / f"p{len(PLUGINS)}"
    ctx = ctx or ctx430()
    plats = [Plat(hooked=hooked)] if plats is None else plats
    ctx.platform_manager.platform_insts = list(plats)
    p = MAIN.FatfishCatchup(ctx, config=dict({"gap_sec": 1, "names": ["小鱼"]} if conf is None else conf))
    p._st_nap = Naps(p)
    await p.initialize()
    PLUGINS.append(p)
    return p, (plats[0] if plats else None)


async def done(p, limit=5.0):
    """等自检那几个后台任务跑完（真时间最多 limit 秒）"""
    end = time.time() + limit
    while time.time() < end:
        live = [t for t in list(p._st_tasks.values()) if t is not None and not t.done()]
        if not live:
            return True
        await asyncio.wait(live, timeout=0.2)
    return False


def logs_since(mark):
    return "\n".join(m for _, m in LOG[mark:])


def base(**over):
    """一份全都正常的体检输入（4.29.4、装了认 AI 和群管说了算）；over 里给的盖上去（dict 只盖那几个键）"""
    i = {
        "version": VER, "astrbot": "4.29.4", "conf": CONF.parse_conf({"names": ["小鱼"]}), "raw_conf": {},
        "profiles": [("默认", {"timezone": "Asia/Shanghai", "admins_id": [ADMIN], "wake_prefix": ["/"],
                              "provider_settings": {"streaming_response": False, "wake_prefix": ""},
                              "platform_settings": {"reply_with_mention": False}})],
        "caps": {"error_path": "4.29.4", "temp_part": True, "session_switch": "4.29.4"},
        "busy_probe": "4.29.4:_ACTIVE_AGENT_RUNNERS", "hooked": True, "web": True,
        "qq": {"configured": ["napcat"], "loaded": [{"pid": "napcat", "conn": True, "hooked": True, "seen_ago": 5.0}], "ready": True,
               "booting": False},
        "probes": [{"pid": "napcat", "recent": True, "group": True, "friend": True, "meta": True, "app": "NapCat", "app_version": "4.8",
                    "why": {}}],
        "probe_running": False,
        "store": {"health": "", "readonly": False, "loaded_from": "ok", "last_ago": 2.0, "dirty": False},
        "clock": {"name": "Asia/Shanghai", "label": "北京时间", "doctor": ""},
        "counts": {"deferred": 0, "deferred_why": {}, "owed": 0, "owed_never": 0, "failed": 0, "replays": 0},
        "sessions": {"checked": 3, "off": []},
        "family": {"aiguard": True, "groupadmin": True}, "yields": [], "admins": 1, "react_dead": False, "wake_words": 0, "now": T0,
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(i.get(k), dict) and k not in ("raw_conf",):
            i[k] = dict(i[k], **v)
        else:
            i[k] = v
    return i


def prof(**cfg):
    """一份 AstrBot 配置（照默认的那份改几项）"""
    c = copy.deepcopy(base()["profiles"][0][1])
    for path, v in cfg.items():
        cur = c
        parts = path.split("__")
        for x in parts[:-1]:
            cur = cur.setdefault(x, {})
        cur[parts[-1]] = v
    return [("默认", c)]


def items(inp):
    return C.report(inp, now=T0)["items"]


def get(inp, iid):
    return [x for x in items(inp) if x["id"] == iid or x["id"].startswith(iid + ".")]


def st(inp, iid):
    got = get(inp, iid)
    return got[0]["status"] if got else None


def sec_a():
    print("\n[A 每条规则：触发 / 不触发]")
    rep = C.report(base(), now=T0)
    check(rep["summary"]["error"] == 0 and rep["summary"]["warn"] == 0 and rep["summary"]["ok"] > 15 and rep["headline"] == "正常",
          "全都正常的一份输入：没有要处理、没有建议，一句话状态「正常」", rep["summary"])
    # 全新安装（十.1 的目标）：AstrBot 出厂设置（admins_id 只有 astrbot、回退模型空的）+ 本插件默认配置（名字没填）+ NapCat，单独装
    fresh = base(conf=CONF.parse_conf({}), admins=0, family={"aiguard": False, "groupadmin": False},
                 profiles=prof(agent_runner={"runner_type": "local", "config": {"model": {"provider_id": "", "fallback_provider_ids": []}}}))
    fr = C.report(fresh, now=T0)
    infos = sorted(x["id"] for x in fr["items"] if x["status"] == "info")
    check(fr["summary"]["error"] == 0 and fr["summary"]["warn"] == 0 and fr["headline"] == "正常"
          and {"conf.names", "astr.admins", "astr.fallback"} <= set(infos),
          "全新安装：状态条是绿的（没有要处理 / 建议）；名字没填、管理员 ID 没 QQ 号、回退模型没配都是「提示」", (fr["summary"], infos))
    firsts = sorted(x["id"] for x in fr["items"] if x.get("first"))
    check(firsts == ["astr.admins", "conf.names"] and all(x["status"] == "info" for x in fr["items"] if x.get("first"))
          and "state.hold" not in infos,
          "全新安装最该做的两条提示标了「新手先做」（first）：它的名字没填、管理员 ID 没 QQ 号；没有「这一阵」那条", firsts)
    # 「这一阵」（十一.4）：面板设了先不补 → 一条提示（不亮状态条）；没设 → 没有这一项
    hd = base(hold={"on": True, "until_text": "16:00", "left": "1 小时 5 分"})
    hx = get(hd, "state.hold")
    rh = C.report(hd, now=T0)
    check(hx and hx[0]["status"] == "info" and hx[0]["title"] == "这一阵有临时设置（到点自己恢复）"
          and hx[0]["now"] == "面板设了先不补，到 16:00（还剩 1 小时 5 分）自己恢复" and "过后也不再补" in hx[0]["why"]
          and "撤销" in hx[0]["fix"] and rh["headline"] == "正常" and not get(base(), "state.hold")
          and not get(base(hold={"on": False}), "state.hold"),
          "这一阵设了先不补：体检多一条提示（写到几点自己恢复、还剩多久、去哪撤销），状态条照旧是绿的；没设：没有这一项", hx)
    hc = C.chat_text(rh)
    check(hc.splitlines()[1] == "这一阵：面板设了先不补，到 16:00（还剩 1 小时 5 分）自己恢复" and hc.count("先不补") == 1,
          "群里的 /补回 体检：第一行下面写一句「这一阵：…」（不再占两条提示的名额）", hc[:200])
    # 流式
    check(st(base(), "astr.streaming") == "ok", "流式关着：正常")
    on = base(profiles=prof(provider_settings__streaming_response=True))
    x = get(on, "astr.streaming")[0]
    check(x["status"] == "warn" and x["ref"] == "astrbot:provider_settings.streaming_response" and "报错会混在流里" in x["why"],
          "流式开着（4.29.4）：警告，写明真人那一轮的报错认不出", x)
    x430 = get(base(profiles=prof(provider_settings__streaming_response=True), caps={"error_path": "4.30"}), "astr.streaming")[0]
    check(x430["status"] == "info" and "回完那一步" in x430["why"] and "混在流里" not in x430["why"],
          "流式开着（4.30）：已经自动避开了 → 提示，影响按这一版写", x430)
    check(st(base(profiles=prof(provider_settings__streaming_response=True, provider_settings__unsupported_streaming_strategy="turn_off")),
             "astr.streaming") == "ok", "开着流式但选了「关闭流式回复」：QQ 上不算流式，正常")
    # 回复时 @
    check(st(base(profiles=prof(platform_settings__reply_with_mention=True)), "astr.mention") == "info"
          and st(base(), "astr.mention") == "ok", "回复时 @ 发送人：开着是提示（本插件已经不重复 @）、关着正常")
    # 空唤醒词 / 额外唤醒前缀
    check(st(base(profiles=prof(wake_prefix=["/", ""])), "astr.wake_empty") == "warn" and st(base(profiles=prof(wake_prefix=["/", " "])),
                                                                                             "astr.wake_empty") == "warn"
          and st(base(), "astr.wake_empty") == "ok", "唤醒词里有空的（或全是空白）：警告；没有：正常")
    pw = get(base(profiles=prof(provider_settings__wake_prefix="chat")), "astr.provider_wake")[0]
    check(pw["status"] == "warn" and "chat" in pw["now"] and "白补" in pw["why"] and st(base(), "astr.provider_wake") == "ok",
          "额外唤醒前缀填了：警告（补回那条开头没有它，AstrBot 不叫模型）；没填：正常", pw)
    # 名字
    nm = get(base(conf=CONF.parse_conf({})), "conf.names")[0]
    check(nm["status"] == "info" and nm["ref"] == "plugin:names" and "没 @ 它的不补" in nm["why"], "名字没填：提示（默认配置就是空的，不亮状态条）", nm)
    check(st(base(), "conf.names") == "ok", "名字填了：正常")
    check(st(base(conf=CONF.parse_conf({"names": ["鱼"]})), "conf.names") == "info"
          and "1 个字" in get(base(conf=CONF.parse_conf({"names": ["鱼"]})), "conf.names")[0]["now"], "填的名字只有 1 个字（不算）：照样提示")
    check(st(base(conf=CONF.parse_conf({}), wake_words=1), "conf.names") == "ok", "名字没填、但唤醒词里有不是符号的：正常（它也算叫名字）")
    check(st(base(conf=CONF.parse_conf({"nick_counts": True})), "conf.names") == "ok", "名字没填、开着「QQ 昵称也算」：正常")
    # admins_id
    ad0 = get(base(admins=0), "astr.admins")[0]
    check(ad0["status"] == "info" and "没有 QQ 号" in ad0["title"] and ad0["ref"] == "astrbot:admins_id",
          "admins_id 里没有数字 QQ（AstrBot 的出厂设置）：提示", ad0)
    check(get(base(), "astr.admins")[0]["title"] == "AstrBot 管理员", "admins_id 里有数字 QQ：正常")
    nt = get(base(admins=0, conf=CONF.parse_conf({"names": ["小鱼"], "notify_admin": True})), "conf.notify")[0]
    check(nt["status"] == "warn" and nt["ref"] == "astrbot:admins_id" and "「掉线后私聊告诉管理员」（先打开「显示高级项」）" in nt["fix"]
          and nt.get("refs") == ["plugin:notify_admin"] and "「管理员 ID」" in nt["where"],
          "开着通知管理员、admins_id 没有数字 QQ：建议（去改指「管理员 ID」，不要通知去哪关也写了）", nt)
    check(st(base(conf=CONF.parse_conf({"names": ["小鱼"], "notify_admin": True})), "conf.notify") == "ok"
          and st(base(admins=0), "conf.notify") == "ok", "开着通知、有数字 QQ：正常；关着（默认）：正常")
    # AstrBot 版本
    check(st(base(astrbot="4.31.0"), "core.version") == "info" and st(base(astrbot="4.30.0-beta.2"), "core.version") == "ok"
          and st(base(astrbot="v4.30.0b2"), "core.version") == "ok" and st(base(), "core.version") == "ok",
          "没测过的 AstrBot 版本：提示（不是用户配错了）；4.29.4、4.30.0-beta.2（= 4.30.0b2）：正常")
    check(st(base(astrbot=""), "core.version") == "skip", "版本号拿不到：查不了（灰）")
    # aiocqhttp 没有 / 没连上
    q0 = get(base(qq={"configured": [], "loaded": [], "ready": True, "booting": False}), "qq.platform")[0]
    check(q0["status"] == "error" and q0["ref"] == "astrbot:platforms" and q0["where"] == "左侧「机器人」" and "创建机器人" in q0["fix"],
          "没有 aiocqhttp 平台：错误（去改：左侧「机器人」→「创建机器人」）", q0)
    check(st(base(qq={"configured": ["napcat"], "loaded": [], "ready": True, "booting": False}), "qq.platform") == "error",
          "配了 aiocqhttp 但没加载出来：错误")
    check(st(base(qq={"configured": [], "loaded": [], "ready": False, "booting": True}), "qq.platform") == "skip",
          "开机时平台还没加载（插件比平台先加载）：查不了，不算问题")
    down = {"loaded": [{"pid": "napcat", "conn": False, "hooked": True, "seen_ago": None}], "booting": False}
    check(st(base(qq=down), "qq.connected") == "error", "QQ 没连上：错误")
    check(st(base(qq=dict(down, booting=True)), "qq.connected") == "skip", "刚开机、还在等 NapCat 连上：不算问题")
    mixed = {"loaded": [{"pid": "qq1", "conn": True, "hooked": True, "seen_ago": 3.0}, {"pid": "qq2", "conn": False, "hooked": True}]}
    check(st(base(qq=mixed), "qq.connected") == "warn" and st(base(), "qq.connected") == "ok", "两个平台一个没连上：警告；都连着：正常")
    check(st(base(qq={"loaded": [{"pid": "napcat", "conn": None, "hooked": True}]}), "qq.connected") == "skip",
          "这次运行还没收到过 NapCat 的东西（不知道）：查不了")
    # 「正在回」
    b0 = get(base(busy_probe=""), "caps.busy")[0]
    check(b0["status"] == "error" and b0["title"].startswith("补回停了") and "一律不补" in b0["why"]
          and (b0.get("faq") or {}).get("q") == C.FAQ[0]["symptom"], "「正在回」两条都拿不到 → 要处理「补回停了」（带常见问题第一条）", b0)
    b430, b429 = get(base(busy_probe="4.30:astrbot.active_turn"), "caps.busy")[0], get(base(), "caps.busy")[0]
    check(b430["status"] == b429["status"] == "ok" and not re.search(r"active_turn|_ACTIVE|内部接口", b430["now"] + b429["now"]),
          "拿得到：正常，写成大白话（不写 active_turn、_ACTIVE_AGENT_RUNNERS 这些内部接口名）", (b430, b429))
    # 报错识别两条路
    e430 = get(base(caps={"error_path": "4.30"}), "caps.errors")[0]
    e429 = get(base(), "caps.errors")[0]
    check(e430["status"] == e429["status"] == "ok" and "为什么结束" in e430["now"] and "LLM 响应错误" in e429["now"]
          and not re.search(r"run_end_reason|on_agent_done", e430["now"] + e429["now"]),
          "报错识别：4.30 看 AstrBot 记的这一轮为什么结束；4.29.4 发出去之前认报错那句（大白话，不写钩子名）", (e430, e429))
    # 存档
    check(st(base(store={"loaded_from": "broken"}), "store.health") == "info", "存档坏了、备份也读不了（从空的开始、已经接着用了）：提示")
    check(st(base(store={"readonly": True, "health": "读不了"}), "store.health") == "error", "存档读不了（只读）：要处理")
    check(st(base(store={"loaded_from": "backup:state.bak-2026-11-26.json"}), "store.health") == "info", "存档坏了、用了备份（不用管）：提示")
    check(st(base(store={"dirty": True, "last_ago": 900.0}), "store.health") == "warn", "存档好一会儿没写进去：警告")
    check(st(base(), "store.health") == "ok" and "最近一次写盘" in get(base(), "store.health")[0]["now"], "存档正常：写最近一次写盘的时间")
    # 时区
    tzw = get(base(clock={"doctor": "时区「Asia/Beijing」认不出：本插件按北京时间算", "name": "Asia/Beijing"}), "tz.clock")[0]
    check(tzw["status"] == "warn" and tzw["ref"] == "astrbot:timezone", "时区认不出、退回北京时间：建议", tzw)
    tzi = get(base(clock={"doctor": "时区「Asia/Shanghai」本插件按北京时间算；AstrBot 自己读不了它（没装 tzdata）", "name": "Asia/Shanghai"}), "tz.clock")[0]
    check(tzi["status"] == "info" and "按北京时间算" in tzi["title"] and "tzdata" in tzi["fix"],
          "Asia/Shanghai 但没装时区数据：按北京时间算结果一样 → 提示", tzi)
    check(st(base(), "tz.clock") == "ok", "时区正常")
    # 单独装 → skip
    alone = base(family={"aiguard": False, "groupadmin": False})
    ra = C.report(alone, now=T0)
    check(not get(alone, "yield.aiguard") and not get(alone, "yield.groupadmin") and ra["summary"]["warn"] == 0
          and ra["peers"]["installed"] == [] and len(ra["peers"]["known"]) == len(Y.KNOWN) >= 7,
          "单独装（没装认 AI、群管说了算）：同类插件不列（十.1：只列装了的），peers 写认得几个、装了 0 个", ra["peers"])
    rb = C.report(base(yields=[Y.get("angel_heart")]), now=T0)
    check(st(base(), "yield.aiguard") == "ok" and st(base(), "yield.groupadmin") == "ok"
          and rb["peers"]["installed"] == ["鱼力max · 认 AI", "鱼力max · 群管说了算", "天使之心 angel_heart"],
          "装了：正常；peers 的「装了」按同类插件表的顺序列", rb["peers"])
    # 会话覆盖
    so = base(sessions={"checked": 5, "off": [{"where": "群#abcd", "scope": "group:群#abcd", "why": "这个会话关了 AI"},
                                              {"where": "私聊", "scope": "private", "why": "这个会话关了掉线补回"}]})
    gl = [x for x in items(so) if x["id"] == "core.sessions"]
    grp = [x for x in items(so) if x["id"].startswith("core.sessions.")]
    check(gl and gl[0]["status"] == "info" and "群 1 个、私聊 1 个" in gl[0]["now"] and grp and grp[0]["scope"] == "group:群#abcd"
          and grp[0]["status"] == "info", "会话覆盖关了本插件 / AI（已经跟着不补了）：提示（全局一项只写条数 + 本群一项）", (gl, grp))
    check(st(base(), "core.sessions") == "ok" and st(base(sessions={"checked": 0, "off": []}), "core.sessions") == "skip",
          "没有关掉的：正常；没有会话可查：查不了")
    # 同类插件检测
    yl = base(yields=[Y.get("outputpro"), Y.get("angel_heart")])
    yo = get(yl, "yield.outputpro")[0]
    check(yo["status"] == "warn" and yo["group"] == "同类插件" and (yo.get("faq") or {}).get("q") == "补回的那句没发出来 / 只剩一个 @"
          and st(yl, "yield.angel_heart") == "ok" and not get(base(), "yield.outputpro"),
          "检测到输出增强：建议（拦截词会吞掉补回那句，带常见问题那一条）；天使之心：正常；没装：没有这一项", yo)
    # 协议端自检失败的项
    pr = base()["probes"][0]
    both = base(probes=[dict(pr, group=False, friend=False)])
    check(st(both, "qq.selftest") == "error" and "翻不了聊天记录" in get(both, "qq.selftest")[0]["title"], "群记录、私聊记录都翻不了：错误")
    gx = get(base(probes=[dict(pr, group=False, why={"group": "TimeoutError"})]), "qq.selftest")[0]
    check(gx["status"] == "warn" and "群聊" in gx["title"] and "群记录 ✗" in gx["now"], "群记录翻不了：建议", gx)
    check(st(base(probes=[dict(pr, recent=False)]), "qq.selftest") == "warn", "问不到最近会话（不是 NapCat 的协议端）：建议")
    check(st(base(), "qq.selftest") == "ok" and "最近会话 ✓" in get(base(), "qq.selftest")[0]["now"],
          "NapCat 回得出最近会话（真协议端正常时）：不报「问不到最近会话」")
    okp = get(base(), "qq.selftest")[0]
    check(okp["status"] == "ok" and "最近会话 ✓ · 群记录 ✓ · 私聊记录 ✓ · 断线识别 ✓ · 协议端 NapCat 4.8" in okp["now"], "自检都过：正常", okp)
    check(st(base(probes=[]), "qq.selftest") == "skip" and st(base(probes=[], probe_running=True), "qq.selftest") == "skip"
          and "正在跑" in get(base(probes=[], probe_running=True), "qq.selftest")[0]["title"], "还没跑 / 正在跑：查不了")
    unhooked = {"loaded": [{"pid": "napcat", "conn": True, "hooked": False}]}
    check("没跑" in get(base(probes=[], qq=unhooked, hooked=False), "qq.selftest")[0]["title"], "没挂上元事件的平台：写「没跑」")
    # 别的几样能力
    check(st(base(caps={"temp_part": False}), "caps.temp_part") == "info" and st(base(), "caps.temp_part") == "ok",
          "这一版 AstrBot 拿不到临时段（太老缺接口）：提示")
    check(st(base(qq=unhooked, hooked=False), "caps.meta") == "info" and st(base(), "caps.meta") == "ok",
          "挂不上元事件（AstrBot 的适配器变了）：提示（NapCat 断开又连上认不出）")
    check(st(base(web=False), "caps.web") == "info" and st(base(), "caps.web") == "ok", "这一版 AstrBot 没有面板接口：提示")
    en = get(base(conf=CONF.parse_conf({"names": ["小鱼"], "enabled": False})), "core.enabled")[0]
    check(en["status"] == "warn" and C.ADV_NOTE in en["where"] and (en.get("faq") or {}).get("q") == C.FAQ[0]["symptom"],
          "总开关关着：建议（「开启」收在高级项里：去哪改写「先打开「显示高级项」」；带常见问题第一条）", en)
    # 回退对话模型（十.7）：两版的配置各一份
    v429 = {"runner_type": "local", "config": {"model": {"provider_id": "", "fallback_provider_ids": []}}}
    v430 = {"runtime": "astrbot", "config": {"model": {"provider_id": "", "fallback_provider_ids": []}}}
    f9, f0 = get(base(profiles=prof(agent_runner=v429)), "astr.fallback")[0], get(base(profiles=prof(agent=v430)), "astr.fallback")[0]
    check(f9["status"] == f0["status"] == "info" and f9["title"] == "AstrBot 的回退对话模型没配" and "当场就换" in f9["fix"]
          and "不用等补回" in f9["fix"] and f9["where"] == "配置文件 → AI → AstrBot 内置 AI → 模型 →「回退对话模型」"
          and f9["ref"] == C.FALLBACK_REF and "模型提供商" in f9["fix"] and "faq" not in f9,
          "回退对话模型没配（4.29.4 / 4.30 两种写法都认）：提示「配一个，模型出错时当场就换，不用等补回」；去哪配是 WebUI 上真有的点法，"
          "下拉里没有第二个模型先去「模型提供商」加", f9)
    v429b = {"runner_type": "local", "config": {"model": {"fallback_provider_ids": ["deepseek_backup"]}}}
    fb = get(base(profiles=prof(agent_runner=v429b)), "astr.fallback")[0]
    check(fb["status"] == "ok" and "配了 1 个" in fb["now"], "配了回退模型：正常（写配了几个）", fb)
    check(not get(base(profiles=prof(agent={"runtime": "dify", "config": {}})), "astr.fallback")
          and not get(base(profiles=prof(agent_runner={"runner_type": "coze", "config": {}})), "astr.fallback"),
          "用 Dify / Coze 这类第三方 runner：模型不归 AstrBot 管，不写这一项")
    two = base(profiles=[("默认", prof(agent_runner=v429b)[0][1]), ("初三二班群配置", prof(agent_runner=v429)[0][1])])
    ft = get(two, "astr.fallback")
    check(len(ft) == 1 and ft[0]["status"] == "info" and "「初三…」" in ft[0]["title"] and "二班" not in ft[0]["title"],
          "几份配置有一份没配：提示里写是哪份配置文件（照群名打码）", ft)
    check(st(base(profiles=prof(provider_settings__fallback_chat_models=["x"])), "astr.fallback") == "ok",
          "更老的写法（provider_settings.fallback_chat_models）也认")
    # 数字项越界
    cl = get(base(raw_conf={"max_age_min": 99999}), "conf.clamp")[0]
    check(cl["status"] == "warn" and cl["ref"] == "plugin:max_age_min" and "按 7 天" in cl["now"] and not re.search(r"\d{5,}", cl["now"]),
          "「最长补多久以前的」填得超出代码里的范围：建议，写按多少算（不出现 5 位以上的数字）", cl)
    check(st(base(raw_conf={"gap_sec": "abc"}), "conf.clamp") == "warn" and st(base(raw_conf={"max_age_min": 1440}), "conf.clamp") == "ok",
          "写坏了：建议；滑块以外但在代码范围里的老值（1440）：正常")
    # 贴表情
    rc = CONF.parse_conf({"names": ["小鱼"], "react_skipped": True})
    check(st(base(conf=rc, react_dead=True), "conf.react") == "warn" and st(base(conf=rc, probes=[dict(pr, app="Lagrange")]), "conf.react") == "warn"
          and st(base(conf=rc), "conf.react") == "ok" and st(base(), "conf.react") == "ok",
          "贴表情开着：接口报过错 / 协议端不是 NapCat → 建议；NapCat → 正常；关着（默认）→ 正常")
    # 补回情况、花费
    qx = get(base(counts={"deferred": 2, "deferred_why": {"群管说了算：群管让它静音着": 2}, "owed": 1, "failed": 3, "replays": 4}), "state.queue")[0]
    check(qx["status"] == "ok" and "延后 2 条" in qx["now"] and "欠着 1 笔" in qx["now"] and "模型出错等着补 3 条" in qx["now"], "补回情况：延后、欠着、等着补各几条", qx)
    cx = get(base(counts={"replays": 4}), "cost.today")[0]
    check(cx["status"] == "ok" and "默认不额外调模型" in cx["now"] and "4 轮" in cx["now"], "花费：默认不额外调模型 + 今天补了几轮", cx)
    check(st(base(profiles=prof(provider_ltm_settings__group_message_history_enable=True)), "astr.history") == "ok", "群聊记录持久化：只是提示")
    many = base(profiles=prof(platform_settings__reply_with_mention=True) + [("小号", copy.deepcopy(base()["profiles"][0][1]))])
    mx = get(many, "astr.mention")
    check(len(mx) == 1 and "配置文件「默认」" in mx[0]["title"], "几份 AstrBot 配置：每份都查，结果写明哪份配置文件", mx)
    many2 = base(profiles=[("默认", base()["profiles"][0][1]), ("初三二班群配置", prof(platform_settings__reply_with_mention=True)[0][1])])
    mx2 = get(many2, "astr.mention")
    check(len(mx2) == 1 and "配置文件「初三…」" in mx2[0]["title"] and "二班" not in json.dumps(mx2, ensure_ascii=False),
          "配置文件的名字照群名打码（前 2 个字 +「…」：名字里常带群名、班级）", mx2)
    check(C.mask_profile("默认") == "默认" and C.mask_profile("A") == "A…" and C.mask_profile("小号") == "小…" and C.mask_profile("") == "",
          "mask_profile：默认照写；不超过 2 个字的只留第 1 个字")


def sec_b():
    print("\n[B 跑全部：单项抛异常 → skip；排序；按群过滤]")

    def boom(i):
        raise RuntimeError("坏了")

    rules = C.RULES[:2] + (("x.boom", "测试", "会抛错的一项", boom),) + C.RULES[2:]
    a, b = C.report(base(), now=T0), C.report(base(), rules=rules, now=T0)
    bx = [x for x in b["items"] if x["id"] == "x.boom"]
    check(bx and bx[0]["status"] == "skip" and bx[0]["now"].startswith("这一项查不了") and len(b["items"]) == len(a["items"]) + 1,
          "一项抛异常：这一项变成「查不了：原因」，别的项照样都在", bx)
    bad = C.report(base(qq="坏的输入"), now=T0)
    ids = [x["id"] for x in bad["items"]]
    check(any(x["id"] == "qq.platform" and x["status"] == "skip" and "查不了" in x["now"] for x in bad["items"]) and "store.health" in ids,
          "输入坏了（qq 不是 dict）：用到它的几项查不了，存档那些照查", ids)
    mix = C.report(base(busy_probe="", conf=CONF.parse_conf({}), web=False), now=T0)
    order = [C.ORDER[x["status"]] for x in mix["items"]]
    check(order == sorted(order) and mix["items"][0]["status"] == "error" and "info" in [x["status"] for x in mix["items"]],
          "排序：要处理 → 建议 → 提示 → 正常 → 查不了", [x["status"] for x in mix["items"]][:8])
    k0 = set(C.item("x", "g", "ok", "t"))
    extra = {"short", "faq", "refs", "first"}  # 可选：一句话状态里「→」后面那截、常见问题、另外提到的项、「新手先做」
    check(all(k0 <= set(x) <= k0 | extra for x in mix["items"]) and k0 == {"id", "group", "status", "title", "now", "why", "fix", "where", "ref", "scope"},
          "每一项都是三.2 的字段：id、group、status、title、now、why、fix、where、ref、scope（可选 short、faq、refs、first）")
    check(set(mix) >= {"plugin", "name", "version", "astrbot", "at", "summary", "items", "headline", "peers"} and mix["version"] == f"v{VER}"
          and mix["plugin"] == NAME and set(mix["summary"]) == {"error", "warn", "info", "ok", "skip"},
          "整份结构：plugin、name、version、astrbot、at、summary（五级）、items、headline、peers")
    check(mix["headline"].startswith("有 1 件事要处理：补回停了") and " → " in mix["headline"] and mix["headline"] == C.fk.check_headline(mix["summary"], mix["items"]),
          "一句话状态（fishkit.check_headline）：「有 1 件事要处理：补回停了… → 怎么改」", mix["headline"])
    faqs = [x for x in mix["items"] if x.get("faq")]
    qs = {e["symptom"] for e in C.FAQ}
    check(faqs and all(x["status"] in ("error", "warn") and x["faq"]["q"] in qs and x["faq"]["a"] for x in faqs)
          and not [x for x in mix["items"] if x["status"] not in ("error", "warn") and x.get("faq")],
          "要处理 / 建议的项带 faq（q 是常见问题表里的症状、一字不差；a 一两句怎么办）；提示、正常不带", [x["id"] for x in faqs])
    known = {e["id"] for e in C.FAQ}
    check(all(fid in known for _, fid in C.FAQ_OF), "FAQ_OF 指的常见问题都在表里", C.FAQ_OF)
    so = base(sessions={"checked": 2, "off": [{"where": "群#abcd", "scope": "group:群#abcd", "why": "这个会话关了 AI"}]})
    rep = C.report(so, now=T0)
    mine = [x["id"] for x in C.visible(rep["items"], "group:群#abcd")]
    other = [x["id"] for x in C.visible(rep["items"], "group:群#wxyz")]
    check(any(i.startswith("core.sessions.") for i in mine) and not any(i.startswith("core.sessions.") for i in other)
          and len(C.visible(rep["items"], None)) == len(rep["items"]) and not any(i.startswith("core.sessions.") for i in
                                                                                  [x["id"] for x in C.visible(rep["items"], "global")]),
          "按群过滤：群里只给全局项和本群的；看全部的不过滤", (mine[-3:], other[-3:]))


def sec_c():
    print("\n[C 引用（十一.1）：去哪改一律用 fishkit 的位置表；plugin: 在 schema 里真有、中文名一字不差、高级项写了先打开；每条有 ref 的都带「去改」]")
    check(set(C.NAMES) == set(SCHEMA) and all(C.NAMES[k] == SCHEMA[k]["description"] for k in SCHEMA),
          "NAMES 跟 _conf_schema.json 一一对上、中文名一字不差", [k for k in SCHEMA if C.NAMES.get(k) != SCHEMA[k]["description"]])
    adv = {k for k, v in SCHEMA.items() if v.get("condition") == {"show_advanced": True}}
    check(C.ADVANCED == adv and C.SCHEMA == SCHEMA, "ADVANCED 就是 schema 里挂在「显示高级项」下面的那几项；C.SCHEMA 读的就是 _conf_schema.json",
          sorted(adv ^ set(C.ADVANCED)))
    check(not hasattr(C, "ASTR") and not hasattr(C, "where_astr") and not hasattr(C, "where_plugin") and not hasattr(C, "FALLBACK_WHERE"),
          "插件自己那份 AstrBot 位置表（ASTR / where_astr / where_plugin）删掉了（十一.1：9 个插件同一张表）")
    # 把能触发的规则全触发一遍，再看每一项的 ref / where（两个版本各一遍：体检只写这一版的点法）
    for ver in ("4.29.4", "4.30.0b2"):
        worst = base(busy_probe="", conf=CONF.parse_conf({"notify_admin": True, "react_skipped": True, "enabled": False}), admins=0,
                     raw_conf={"max_age_min": 99999, "gap_sec": "x", "media_max": 9}, react_dead=True, astrbot=ver,
                     profiles=prof(provider_settings__streaming_response=True, platform_settings__reply_with_mention=True,
                                   wake_prefix=["", "/"], provider_settings__wake_prefix="chat", provider_tts_settings__enable=True),
                     clock={"doctor": "认不出"}, family={"aiguard": False, "groupadmin": False}, yields=[Y.get("outputpro")],
                     store={"readonly": True, "health": "读不了"}, caps={"temp_part": False}, web=False, provider=False,
                     probes=[dict(base()["probes"][0], group=False, friend=False)],
                     qq={"loaded": [{"pid": "napcat", "conn": False, "hooked": False}]}, hooked=False,
                     sessions={"checked": 3, "off": [{"where": "群#abcd", "scope": "group:群#abcd", "why": "这个会话被 AstrBot 拉黑了"}]})
        its = items(worst)
        bad = []
        for x in its:
            ref = x["ref"]
            kind, _, k = ref.partition(":")
            if kind == "plugin":
                ok = (k in SCHEMA and f"「{SCHEMA[k]['description']}」" in x["where"] and (k not in adv or C.ADV_NOTE in x["where"])
                      and x["where"].startswith("插件卡片上的齿轮 →"))
            elif kind == "astrbot":
                w = fk.astr_where(k, ver)
                ok = not w["missing"] and x["where"] == w["text"] and (w["hash"] or k == "update")
            elif kind in ("card", "outside", "peer"):
                ok = bool(fk.where_text(ref, plugin=NAME, name=C.NAME))
            else:
                ok = ref == "" and x["status"] in ("ok", "skip", "info")
            if not ok:
                bad.append((x["id"], ref, x["where"]))
        probs = [x for x in its if x["status"] in ("error", "warn")]
        check(not bad and sum(1 for x in its if x["ref"].startswith("plugin:")) >= 4 and probs and all(x["ref"] for x in probs),
              f"{ver}：每个要处理 / 建议都有 ref；plugin: 的去哪改是「插件卡片上的齿轮 →「中文名」」（高级项带先打开）；"
              "astrbot: 的是 fishkit 位置表里这一版的点法（有直达地址）", bad)
        old = [(x["id"], m.group(0)) for x in its for t in (x["where"], x["fix"], x["now"], x["why"])
               for m in [re.search(r"AstrBot\s*配置\s*→|AI\s*→\s*其他配置|系统配置\s*→|会话管理|本插件配置\s*→|重启插件|点「停用」|服务提供商|总开关", t)] if m]
        check(not old, f"{ver}：体检的字里没有 WebUI 上找不到的老叫法（AstrBot 配置 →、AI → 其他配置、系统配置、会话管理、本插件配置、重启插件、总开关…）", old)
        # 「去改」（十一.2）：check_attach 以后每一项有 ref 的都带 go；白名单里的项（开关、数字）面板就地画控件，别的给直达地址 + 点法
        ce = fk.ConfEdit(dict(CONF.parse_conf({"enabled": False, "react_skipped": True})), SCHEMA, MAIN.CONF_PANEL)
        out = fk.check_attach(C.report(worst, now=T0), schema=SCHEMA, plugin=NAME, name=C.NAME, astrbot=ver, conf=ce)
        nogo = [x["id"] for x in out["items"] if x.get("ref") and not x.get("go")]
        gos = {x["id"]: x["go"] for x in out["items"] if x.get("go")}
        en, rx, cl = gos.get("core.enabled") or {}, gos.get("conf.react") or {}, gos.get("conf.clamp.max_age_min") or {}
        st_ = gos.get("astr.streaming") or {}
        check(not nogo and en.get("kind") == "conf" and en.get("type") == "bool" and en.get("value") is False
              and rx.get("kind") == "conf" and cl.get("kind") == "conf" and cl.get("min") == 10 and cl.get("max") == 1440
              and st_.get("kind") == "link" and st_.get("hash") == "/config" and st_.get("steps"),
              f"{ver}：体检每条有 ref 的都带「去改」：「开启」「贴表情」两个开关、填出范围的数字就地改（数字带配置页滑块的范围），"
              "AstrBot 的设置给直达地址 + 点法", (nogo, en, cl, st_))
    check(all(C.ADV_NOTE in C.where_of(f"plugin:{k}") for k in adv) and all(C.ADV_NOTE not in C.where_of(f"plugin:{k}") for k in set(SCHEMA) - adv),
          "where_of：高级项带「（先打开「显示高级项」）」、常用项不带")
    check(set(MAIN.CONF_PANEL) == {"enabled", "react_skipped", "max_age_min", "max_lines", "gap_sec", "max_convs", "group_after_lines", "media_max"}
          and all(SCHEMA[k]["type"] in ("bool", "int", "float") for k in MAIN.CONF_PANEL)
          and all("slider" in SCHEMA[k] for k in MAIN.CONF_PANEL if SCHEMA[k]["type"] != "bool")
          and not {"names", "skip_ids", "notify_admin"} & set(MAIN.CONF_PANEL),
          "面板白名单（十一.3）：体检 warn 指着的两个开关 + 填出范围的那几个数字（都有滑块范围）；名字、号码名单不在面板改", sorted(MAIN.CONF_PANEL))


def sec_d():
    print("\n[D 聊天文字（fishkit.check_chat）：只列要处理 / 建议、最多 6 条、要处理在前、没有长数字、没有 emoji]")
    worst = base(busy_probe="", qq={"configured": [], "loaded": [], "ready": True, "booting": False},
                 conf=CONF.parse_conf({"notify_admin": True}), admins=0, raw_conf={"max_age_min": 99999, "gap_sec": "x"},
                 profiles=[("群12345配置", prof(provider_settings__streaming_response=True, platform_settings__reply_with_mention=True,
                                              wake_prefix=["", "/"])[0][1])], clock={"doctor": "认不出"}, astrbot="4.31.0")
    rep = C.report(worst, now=T0)
    txt = C.chat_text(rep)
    heads = [ln for ln in txt.splitlines() if ln.startswith("【")]
    probs_ = [ln for ln in heads if not ln.startswith("【提示】")]
    tips = [ln for ln in heads if ln.startswith("【提示】")]
    kinds = [ln[1:3] for ln in probs_]
    nprob = rep["summary"]["error"] + rep["summary"]["warn"]
    check(len(probs_) == 6 and nprob > 6 and f"还有 {nprob - 6} 条" in txt, "要处理 / 建议最多列 6 条，多的写「还有 N 条，去面板「体检明细」看」", txt)
    check(kinds == sorted(kinds, key=lambda k: 0 if k == "要处" else 1) and kinds[0] == "要处" and "建议" in kinds
          and heads[:6] == probs_, "要处理在前、建议在后，提示排在它们后面", kinds)
    check(len(tips) == 2 and all(t.endswith("（新手先做）") for t in tips) and "它的名字没填" in tips[0] + tips[1]
          and "「管理员 ID」里没有 QQ 号" in tips[0] + tips[1],
          "十一.2：再列最要紧的 2 条提示（标了「新手先做」的在前：名字没填、管理员 ID 没 QQ 号）", tips)
    loose = {"name": C.NAME, "version": f"v{VER}", "astrbot": "4.29.4",
             "items": [C.item("w1", "g", "warn", "先来的建议"), C.item("e1", "g", "error", "后来的要处理"), C.item("i1", "g", "info", "一条提示"),
                       C.item("i2", "g", "info", "又一条提示"), C.item("i3", "g", "info", "新手先做的那条", first=True)]}
    lt = [ln for ln in C.chat_text(loose).splitlines() if ln.startswith("【")]
    check(lt == ["【要处理】1. 后来的要处理", "【建议】2. 先来的建议", "【提示】3. 新手先做的那条（新手先做）", "【提示】4. 一条提示"]
          and "另有 1 条提示" in C.chat_text(loose), "没排过序的结果也是要处理在前；提示列 2 条（新手先做的在前），别的只数个数", lt)
    check(not re.search(r"\d{5,}", txt) and not EMOJI.search(txt) and "配置文件" not in txt.split("\n")[0], "没有 5 位以上的数字、没有 emoji", txt[:300])
    check(txt.splitlines()[0].startswith(f"鱼力max · 掉线补回 v{VER} 体检（AstrBot 4.31.0）：有 ") and "只读，没改任何设置" in txt
          and "影响：" in txt and "改：" in txt and re.search(r"另有 \d+ 条提示", txt),
          "开头一行：插件、版本、AstrBot 版本、几件要处理几条建议；每条写影响和改哪；提示只数个数；最后写只读", txt[:200])
    good = C.report(base(), now=T0)
    gt = C.chat_text(good)
    gl = gt.splitlines()
    check(gl[0].endswith("：正常") and "【要处理】" not in gt and "【建议】" not in gt and "项正常" in gt and gl[-3].startswith("协议端自检：最近会话 ✓")
          and gl[-2] == "只读，没改任何设置；要改的请 AstrBot 管理员在 WebUI 里改。"
          and gl[-1] == "面板：WebUI 左侧「扩展功能」→「掉线补回面板」（最上面点开「体检明细」）",
          "正常：第一行写「正常」，没有一条问题；协议端自检那一行在「只读…」前面；最后一行写面板在哪（十一.2）", gt)
    check(C.status_line(good) == "体检：正常" and C.status_line(rep).startswith("体检：有 ")
          and f"{rep['summary']['error']} 件事要处理" in C.status_line(rep) and "（发 /补回 体检 看）" in C.status_line(rep),
          "/补回 第一行：「体检：有 x 件事要处理、y 条建议（发 /补回 体检 看）」/「体检：正常」", (C.status_line(good), C.status_line(rep)))
    alone = C.report(base(family={"aiguard": False, "groupadmin": False}, web=False), now=T0)
    at = C.chat_text(alone)
    check(at.splitlines()[0].endswith("：正常") and "面板：" not in at and "去面板" not in at and "面板「体检明细」里看" not in at,
          "单独装、没有面板：照样「正常」，不叫人去面板看", at)


def sec_e():
    print("\n[E 日志（fishkit.check_log）：只有要处理 / 建议的行 + 一行汇总]")
    rep = C.report(base(busy_probe="", conf=CONF.parse_conf({}), raw_conf={"gap_sec": "x"},
                        profiles=prof(platform_settings__reply_with_mention=True)), now=T0)
    lines = C.log_lines(rep)
    nprob = rep["summary"]["error"] + rep["summary"]["warn"]
    check(nprob >= 2 and len(lines) == nprob + 1 and lines[-1][1].startswith("体检：") and all(t.startswith("体检【") for _, t in lines[:-1]),
          "问题几条就几行（要处理 / 建议），最后一行汇总", lines)
    check(all(lv == "warning" for lv, _ in lines[:-1]) and lines[-1][0] == "info" and "【要处理】" in lines[0][1],
          "问题行打 warning、汇总打 info")
    quiet = [x["title"] for x in rep["items"] if x["status"] in ("info", "ok", "skip")]
    logged = [t.split("】", 1)[1] for _, t in lines[:-1]]
    check(rep["summary"]["info"] and not any(x.startswith(q) for q in quiet for x in logged) and "条提示" in lines[-1][1],
          "提示、正常、查不了都不写成一行（提示不写成警告，只在汇总里数个数）", lines)
    good = C.log_lines(C.report(base(), now=T0))
    check(len(good) == 1 and good[0][1].startswith("体检：正常"), "正常：只有一行汇总", good)


def sec_f():
    print("\n[F 常见问题表]")
    check(C.FAQ[0]["symptom"].startswith("装了没反应") and "体检" in (C.FAQ[-1]["symptom"] + C.FAQ[-1]["look"]),
          "第一行「装了没反应」，最后一行指向体检", (C.FAQ[0]["symptom"], C.FAQ[-1]["look"]))
    adv = {k for k, v in SCHEMA.items() if v.get("condition") == {"show_advanced": True}}
    bad = []
    for e in C.FAQ:
        for ref, how in e["fix"]:
            if not ref:
                continue
            if ref.startswith("plugin:"):
                k = ref[len("plugin:"):]
                if k not in SCHEMA or (k in adv and C.ADV_NOTE not in C.where_of(ref)) or C.ADV_NOTE in how:
                    bad.append(ref)
            elif ref.startswith("astrbot:"):
                if fk.astr_where(ref[len("astrbot:"):], "")["missing"] or not fk.astr_where(ref[len("astrbot:"):], "")["hash"]:
                    bad.append(ref)
            else:
                bad.append(ref)
    check(not bad and C.faq_refs(), "每行引用的配置都存在（AstrBot 的在 fishkit 的位置表里、有直达地址）；高级项的「先打开「显示高级项」」由去哪改那一句带", bad)
    rows = C.faq_rows()
    check(all(f["name"] and "「" + f["name"] + "」" in f["where"] for r in rows for f in r["fix"] if f["ref"]) and len(rows) == len(C.FAQ)
          and all(r["a"] and len(r["a"]) <= 80 for r in rows), "每个引用都带中文名和去哪改；每条都有一两句怎么办（体检里那条常见问题后面跟的）")
    md = C.faq_markdown()
    check(md.startswith("| 症状 | 先看什么 | 改哪项 |") and all(e["symptom"] in md for e in C.FAQ), "README「常见问题」那张表：同一份数据")
    # 十一.1：改哪项写成 fishkit 位置表的那一句（README 不知道用户是哪版 AstrBot：两版不一样的地方两版都写），跟体检里「改：」同一种写法
    miss = [r for r in C.faq_refs() if fk.where_text(r, schema=SCHEMA, plugin=NAME, name=C.NAME, astrbot="") not in md]
    old = re.findall(r"AstrBot\s*配置\s*→|AI\s*→\s*其他配置|系统配置\s*→|会话管理|本插件配置\s*→|重启插件|点「停用」", md)
    check(not miss and not old and len(md.splitlines()) == len(C.FAQ) + 2 and all(ln.count("|") == 4 for ln in md.splitlines())
          and "插件卡片上的齿轮 →「一次最多补几个对话」（先打开「显示高级项」）→ 调小" in md
          and "配置文件 → AI → 通用设置 → 消息处理 →「流式输出」→ 关掉" in md,
          "那张表的「改哪项」：fishkit 位置表的那一句 →「怎么改」（「插件卡片上的齿轮 →「…」（先打开「显示高级项」）→ 调小」）；没有老叫法",
          (miss, old))
    check(4 <= len(C.FAQ) <= 8, "4～8 行（统一做法六.1：README 第一屏放得下）", len(C.FAQ))


def sec_g():
    print("\n[G 协议端自检的拼字]")
    check(C.app_of({"app_name": "NapCat.Onebot", "app_version": "4.8.93"}) == ("NapCat", "4.8.93") and C.app_of({}) == ("", "")
          and C.app_of({"data": {"app_name": "Lagrange.OneBot", "app_version": "0.1"}}) == ("Lagrange", "0.1")
          and C.app_of("坏的") == ("", ""), "认协议端：NapCat / Lagrange（有的包在 data 里）；认不出 → 空")
    check(not re.search(r"\d{5,}", "".join(C.app_of({"app_name": "x", "app_version": "1.0.0-20261" + "12"}))), "版本号里的长数字打掉")
    check(C.pick_probe_targets([{"chatType": 2, "peerUin": "7001"}], [("private", "10001"), ("group", "7002")]) == ("7001", "10001")
          and C.pick_probe_targets([], []) == ("", "") and C.pick_probe_targets([{"chatType": 1, "peerUin": "x"}], []) == ("", ""),
          "最近会话里没有的那种用自己记的对话补上；不是数字的不要")
    r = {"recent": True, "group": False, "friend": None, "meta": True, "app": "NapCat", "app_version": "4.8", "why": {"group": "TimeoutError"}}
    line = C.probe_line(r)
    check(line == "最近会话 ✓ · 群记录 ✗ · 私聊记录 ? · 断线识别 ✓ · 协议端 NapCat 4.8" and not EMOJI.search(line), "「最近会话 ✓ · 群记录 ✗ · …」（不是 emoji）", line)
    check(C.probe_bad(r) and not C.probe_bad(dict(r, group=True)) and "群记录：TimeoutError" in C.probe_log(r, "napcat")
          and "协议端 问不到" in C.probe_line({"why": {"app": "TimeoutError"}}) and "协议端 认不出" in C.probe_line({}),
          "有 ✗ 的算没过；日志带原因；问不到 / 认不出分开写")


async def sec_h():
    print("\n[H main.py 开机体检：日志只有问题行 + 一行汇总]")
    m = len(LOG)
    p, plat = await plugin(Ctx(), conf={"gap_sec": 1})  # 4.29.4（没有 follow_up 模块）：「正在回」拿不到；名字没填（提示，不进日志）
    lines = [t for _, t in LOG[m:] if "体检" in t]
    probs = [t for t in lines if "体检【" in t]
    summ = [t for t in lines if "体检：" in t and "体检【" not in t]
    check(len(summ) == 1 and probs and all(t.startswith("[掉线补回] 体检【") for t in probs) and len(lines) == len(probs) + 1,
          "开机：只写问题行（一条一行）+ 一行汇总", lines)
    check(any("体检【要处理】补回停了" in t for t in probs) and not any("它的名字没填" in t for t in probs)
          and [lv for lv, t in LOG[m:] if "补回停了" in t and "体检【" in t] == ["warning"],
          "要处理（补回停了）打 warning；提示（名字没填）不写成一行", probs)
    check(not any(x in "\n".join(lines) for x in ("体检【正常】", "体检【提示】", "存档：能读能写", "「回复时 @ 发送人」（现在")), "正常的、提示的项不进日志")
    m2 = len(LOG)
    await p.on_platform_loaded()
    again = [t for _, t in LOG[m2:] if "体检" in t]
    check(not again, "on_platform_loaded 之后再跑一次：问题一样就不再写（几个平台各来一次也不刷屏）", again)
    m3 = len(LOG)
    p.config["names"] = []
    p.context.conf["provider_settings"] = {"streaming_response": True}
    await p._boot_checkup()
    new = [t for _, t in LOG[m3:] if "体检" in t]
    check(len(new) == 2 and "体检【建议】「流式输出」开着" in new[0] and new[1].startswith("[掉线补回] 体检："), "多了一条问题（4.29.4 的流式：建议）：只写新的那条 + 汇总", new)
    t = "\n".join(x for _, x in LOG[m:] if "体检" in x)
    check(not re.search(r"\d{5,}", t) and "[号]" not in t and not [x for x in E2E_PHRASES if x in t], "开机体检的日志里没有长数字、没有 e2e 会搜的原文",
          [x for x in E2E_PHRASES if x in t])


async def sec_i():
    print("\n[I 权限 + 同一个群 30 秒只回一次 + 只读]")
    p, plat = await plugin()
    conf0 = dict(p.config)

    async def ask(ev):
        return [x async for x in p.cmd(ev, "体检")]

    adm = Ev(ADMIN, text="/补回 体检", admin=True)
    out = await ask(adm)
    check(out and out[0].startswith("鱼力max · 掉线补回 v") and "体检（AstrBot" in out[0], "AstrBot 管理员私聊：能看（全部）", out)
    ow = await ask(Ev("10002", scene="group", gid="7001", text="/补回 体检", role="owner"))
    check(ow and "体检（AstrBot" in ow[0], "本群群主：能看", ow)
    ga = await ask(Ev("10003", scene="group", gid="7002", text="/补回 体检", role="admin"))
    check(ga and "体检（AstrBot" in ga[0], "本群管理员：能看", ga)
    mb = await ask(Ev("10004", scene="group", gid="7003", text="/补回 体检", role="member"))
    check(mb == [C.DENY_TEXT] and C.DENY_TEXT == "体检只给群主、群管理员和 AstrBot 管理员看", "普通群友：回「体检只给群主、群管理员和 AstrBot 管理员看」", mb)
    fake = await ask(Ev("10005", scene="group", gid="7004", text="/补回 体检", role="member", card="群主"))
    check(fake == [C.DENY_TEXT], "群名片写成「群主」、QQ 给的 role 是 member：不能看（防冒充）", fake)
    pv = await ask(Ev("10006", text="/补回 体检"))
    # 复查（11-27）第 11 条：私聊里被拒那句后面带去路（以前只有光秃秃的 DENY_TEXT：新装、admins_id 还是默认的 astrbot 时没有下一步）
    check(len(pv) == 1 and pv[0].startswith(C.DENY_TEXT) and C.ADMIN_WAY in pv[0] and "体检（AstrBot" not in pv[0],
          "私聊里的普通人：不能看（拒绝那句带去路）", pv)
    again = await ask(Ev("10007", scene="group", gid="7001", text="/补回 体检", role="admin"))
    check(again == [], "同一个群 30 秒里第二次（换了个管理员也一样）：不回", again)
    for k in list(p._ck_gate.at):
        p._ck_gate.at[k] -= C.CMD_EVERY + 1
    later = await ask(Ev("10007", scene="group", gid="7001", text="/补回 体检", role="admin"))
    check(later and "体检（AstrBot" in later[0], "过了 30 秒：又能回了", later)
    mb2 = await ask(Ev("10004", scene="group", gid="7005", text="/补回 体检", role="member"))
    ow2 = await ask(Ev("10002", scene="group", gid="7005", text="/补回 体检", role="owner"))
    check(mb2 == [C.DENY_TEXT] and ow2 and "体检（AstrBot" in ow2[0], "普通群友被拒以后，群主马上发的那一次照样回（拒绝那句不占本群的名额）", (mb2, ow2))
    allt = "\n".join(x for x in out + ow + ga + later + ow2)
    check(not re.search(r"\d{5,}", allt) and not [n for n in NAMES.values() if n in allt] and not EMOJI.search(allt),
          "回复里没有号码、没有群友名字、没有 emoji", allt[:300])
    sends = [c for c in plat.bot.calls if c[0].startswith("send_") or c[0] == "set_msg_emoji_like"]
    check(not plat.committed and not sends and dict(p.config) == conf0, "只读：没派发、没发消息、没改配置", (plat.committed, sends))
    # 群里只给全局项和本群的
    p.tr.convs = {"napcat|group|7001": time.time(), "napcat|group|7002": time.time() - 5}
    SP.data[("napcat:GroupMessage:7001", "session_service_config")] = {"llm_enabled": False}
    rep = await p.checkup_report(force=True)
    g1 = p.mask.gid("7001")
    sess = [x for x in rep["items"] if x["id"].startswith("core.sessions.")]
    check(sess and sess[0]["scope"] == f"group:{g1}" and "关了 AI" in sess[0]["title"], "会话开关：本群关了 AI 的那一项只挂在本群", sess)
    for k in list(p._ck_gate.at):
        p._ck_gate.at[k] -= C.CMD_EVERY + 1
    p._ck_cache = None
    t1 = (await ask(Ev("10002", scene="group", gid="7001", text="/补回 体检", role="owner")))[0]
    t2 = (await ask(Ev("10003", scene="group", gid="7002", text="/补回 体检", role="admin")))[0]
    t3 = (await ask(Ev(ADMIN, text="/补回 体检", admin=True)))[0]

    def n_ok(t):  # 本群关了 AI 的那一项是提示（已经跟着不补了）：数「另有 N 条提示」
        got = re.search(r"另有 (\d+) 条提示", t)
        return int(got.group(1)) if got else 0

    check(n_ok(t2) == n_ok(t1) - 1 == n_ok(t3) - 1 and n_ok(t1) > 0, "本群那一项只给本群（7001 的群主、私聊里的 AstrBot 管理员看得到，7002 看不到）",
          (n_ok(t1), n_ok(t2), n_ok(t3)))
    check(p._ck_who(Ev("10002", scene="group", gid="7001", role="owner")) == (True, f"group:{g1}") and p._ck_who(adm) == (True, None)
          and p._ck_who(Ev(ADMIN, scene="group", gid="7003", admin=True)) == (True, f"group:{p.mask.gid('7003')}")
          and p._ck_who(Ev("10006"))[0] is False, "看的范围：群里（AstrBot 管理员也一样）只看全局项和本群的；私聊里的 AstrBot 管理员看全部")
    SP.data.clear()


async def sec_j():
    print("\n[J 协议端自检]")
    HIST.clear()
    hmsg("group", "7001", "10002", "大家好", T0 - 300, 1001)
    hmsg("private", "10001", "10001", "在吗", T0 - 200, 1002)
    p, plat = await plugin()
    check(plat.bot.subs, "（准备）挂上了这个平台的元事件")
    m = len(LOG)
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    r = p._probes.get("napcat")
    acts = [c[0] for c in plat.bot.calls]
    check(r and r["recent"] is True and r["group"] is True and r["friend"] is True and r["meta"] is True and r["app"] == "NapCat",
          "QQ 连上（lifecycle.connect）：跑一次，最近会话 / 群记录 / 私聊记录 / 断线识别都过，认出 NapCat", r)
    rc = [c[1] for c in plat.bot.calls if c[0] == "get_recent_contact"]
    hs = [c for c in plat.bot.calls if c[0] in ("get_group_msg_history", "get_friend_msg_history")]
    check("get_version_info" in acts and rc[:1] == [{"count": 1}] and len(hs) == 2 and all(c[1].get("count") == 1 for c in hs)
          and {c[1].get("group_id") or c[1].get("user_id") for c in hs} == {7001, 10001},
          "调了 get_version_info、get_recent_contact(count=1)、最近一个群 / 好友各一条聊天记录（count=1）", plat.bot.calls)
    check(rc == [{"count": 1}, {"count": MAIN.SELFTEST_RECENT}], "count=1 只给了好友那一种、自己记的对话里也没有群（刚装上）：再要一页找群", rc)
    lg = logs_since(m)
    check("协议端自检（平台 napcat）：最近会话 ✓ · 群记录 ✓ · 私聊记录 ✓ · 断线识别 ✓ · 协议端 NapCat 4.8.93" in lg
          and not re.search(r"\d{5,}", lg), "写一行日志「最近会话 ✓ · 群记录 ✓ · …」（没有长数字）", lg[-300:])
    n0 = len(plat.bot.calls)
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    check(len(plat.bot.calls) == n0, "5 分钟里又连上一次：不重跑", plat.bot.calls[n0:])
    p._st_at.clear()
    p.tr.convs = {"napcat|group|7001": time.time()}  # 自己记过这个群
    n1 = len(plat.bot.calls)
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    rc2 = [c[1] for c in plat.bot.calls[n1:] if c[0] == "get_recent_contact"]
    check(rc2 == [{"count": 1}] and p._probes["napcat"]["group"] is True, "自己记的对话里有群：不再多要（只问 count=1）", rc2)
    # 失败的项进体检
    p._st_at.clear()
    plat.bot.fail = {"get_group_msg_history"}
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    rep = await p.checkup_report(force=True)
    x = [i for i in rep["items"] if i["id"] == "qq.selftest"]
    check(p._probes["napcat"]["group"] is False and x and x[0]["status"] == "warn" and "群聊" in x[0]["title"]
          and [lv for lv, t in LOG if "协议端自检（平台" in t][-1] == "warning", "群记录翻不了：体检里是建议，日志打 warning", x)
    p._st_at.clear()
    plat.bot.fail = {"get_group_msg_history", "get_friend_msg_history", "get_version_info"}
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    rep = await p.checkup_report(force=True)
    x = [i for i in rep["items"] if i["id"] == "qq.selftest"]
    check(x and x[0]["status"] == "error" and "协议端 问不到" in x[0]["now"], "两种记录都翻不了：要处理；get_version_info 问不到", x)
    p._st_at.clear()
    plat.bot.fail = {"get_recent_contact"}
    p.tr.convs = {"napcat|group|7001": time.time(), "napcat|private|10001": time.time() - 9}
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    r = p._probes["napcat"]
    rep = await p.checkup_report(force=True)
    x = [i for i in rep["items"] if i["id"] == "qq.selftest"]
    check(r["recent"] is False and r["group"] is True and r["friend"] is True and x and x[0]["status"] == "warn" and "最近会话" in x[0]["title"],
          "问不到最近会话（协议端没有这个接口）：建议；翻记录改用自己记的对话照样试", (r, x))
    plat.bot.fail = set()
    # 没挂上元事件的平台：不跑
    p2, plat2 = await plugin(hooked=False)
    await p2._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await p2.on_message(Ev("10001", text="在吗"))
    await done(p2)
    check(not p2._probes and plat2.bot.n("get_version_info") == 0, "没挂上元事件的平台：不跑自检（体检写「没跑」）")
    rep2 = await p2.checkup_report(force=True)
    check([i["title"] for i in rep2["items"] if i["id"] == "qq.selftest"] == ["协议端自检没跑"], "体检：协议端自检没跑", rep2["items"][:3])
    # 收到消息叫起来的（热重载、NapCat 没发元事件）：等 60 秒看元事件
    p3, plat3 = await plugin()
    p3._st_nap = Naps(p3)
    await p3.on_message(Ev("10001", text="在吗"))
    await done(p3)
    r3 = p3._probes.get("napcat")
    check(r3 and r3["meta"] is None and p3._st_nap.n == MAIN.SELFTEST_META_WAIT // 2, "收到消息叫起来的、60 秒里没有元事件：断线识别写「?」（不当成 ✗）",
          (r3, p3._st_nap.n))
    p4, plat4 = await plugin()
    p4._st_nap = Naps(p4, at=3)
    await p4.on_message(Ev("10001", text="在吗"))
    await done(p4)
    check(p4._probes.get("napcat", {}).get("meta") is True and p4._st_nap.n == 3, "等的时候来了元事件：断线识别 ✓", p4._probes.get("napcat"))
    # 问不通 get_login_info：不记结果，下次再试
    p5, plat5 = await plugin()
    plat5.bot.login_fail = True
    await p5._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p5)
    check(not p5._probes and "napcat" not in p5._st_at and plat5.bot.n("get_version_info") == 0, "get_login_info 问不通：不记结果，下次连上再试")


async def sec_k():
    print("\n[K /补回 第一行；面板 state / doctor]")
    HIST.clear()
    hmsg("private", "10001", "10001", "在吗", T0 - 200, 1102)
    p, plat = await plugin()
    await p._on_meta("napcat", {"meta_event_type": "lifecycle", "sub_type": "connect"})
    await done(p)
    out = [x async for x in p.cmd(Ev(ADMIN, text="/补回", admin=True))]
    lines = out[0].splitlines() if out else []
    check(lines and lines[0] == "体检：正常" and lines[1].startswith("协议端自检：最近会话 ✓")
          and lines[2].startswith("鱼力max · 掉线补回 v"), "/补回 第一行：「体检：正常」；第二行协议端自检；然后跟以前一样", lines[:4])
    mo = [x async for x in p.cmd(Ev("10004", scene="group", gid="7001", text="/补回", role="member"))]
    check(mo and mo[0].startswith("体检："), "普通群友 /补回：第一行也写体检汇总（只有条数）", mo[:1])
    check(p._ck_scope(Ev("10004")) == "global" and p._ck_scope(Ev(ADMIN, admin=True)) is None
          and p._ck_scope(Ev("10004", scene="group", gid="7001")) == f"group:{p.mask.gid('7001')}",
          "第一行的条数按谁在看算：私聊里的普通人只算全局项、AstrBot 管理员算全部、群里算全局项 + 本群的")
    snap = p.snapshot()
    check(isinstance(snap.get("checkup"), dict) and set(snap["checkup"]) == {"error", "warn", "info", "ok", "skip"}
          and snap.get("selftest") and "最近会话 ✓" in snap["selftest"][0], "面板 state：体检五级各几项 + 协议端自检那一行", snap.get("checkup"))
    d = await p.web_doctor()
    data = d.get("data") or {}
    js = json.dumps(d, ensure_ascii=False)
    check(d.get("status") == "ok" and data.get("items") and data.get("summary") and data.get("headline") == "正常"
          and isinstance(data.get("peers"), dict) and "faq" not in data and not [u for u in NAMES if u in js]
          and not [n for n in NAMES.values() if n in js],
          "面板 doctor 接口：三.2 的结构 + headline + peers（没有「哪里不对」整张表了），没有号码、没有群友名字", js[:300])
    r1 = await p.checkup_report()
    r2 = await p.checkup_report()
    r3 = await p.checkup_report(force=True)
    check(r1 is r2 and r3 is not r1, "结果缓存 60 秒（force 重查）")


async def sec_l():
    print("\n[L 演习]")
    HIST.clear()
    now = time.time()
    hmsg("private", "10001", "10001", "掉线时我找你", now - 600, 1201)  # 它没回 → 会补
    hmsg("private", "10002", "10002", "你在吗", now - 900, 1202)
    hmsg("private", "10002", SELF, "在的", now - 880, 1203)  # 它后来回过了
    hmsg("group", "7001", "10003", "小鱼帮我看看", now - 500, 1204, at=True)  # 群里 @ 它、没回 → 会补
    hmsg("group", "7002", "10004", "小鱼在吗", now - 400, 1205, at=True)  # 别的群
    hmsg("private", "10005", "10005", "/help", now - 300, 1206)  # 指令：不补
    hmsg("private", "10006", "10006", "补过的那句", now - 300, 1207)
    p, plat = await plugin(conf={"gap_sec": 1, "names": ["小鱼"], "max_age_min": 120})
    p.tr.mark_done(["napcat:1207"])
    p.tr.heard("napcat:1201", now - 600)  # 在线时收到过：演习当它没收到过（seen 传空），照样算会补
    no = [x async for x in p.cmd(Ev("10001", text="/补回 演习"), "演习")]
    check(no and no[0].startswith("演习只给 AstrBot 管理员用"), "不是 AstrBot 管理员：被拒", no)
    gno = [x async for x in p.cmd(Ev("10002", scene="group", gid="7001", text="/补回 演习", role="owner"), "演习")]
    check(gno and gno[0].startswith("演习只给 AstrBot 管理员用"), "群主也不行（要翻别人的聊天记录）", gno)
    adm = Ev(ADMIN, text="/补回 演习 30", admin=True)
    out = [x async for x in p.cmd(adm, "演习", "30")]
    t = out[0] if out else ""
    check(t.startswith("演习（只读：不补、不发消息、不调模型）：如果最近 30 分钟") and "会补 3 个对话" in t, "AstrBot 管理员私聊：会补 3 个对话", t)
    check("它后来回过了 1 条" in t and "指令（不补） 1 条" in t and "补过了 1 条" in t, "不补的写原因：它后来回过了、指令、补过了（done 照用）", t)
    check(not plat.committed and not [c for c in plat.bot.calls if c[0].startswith("send_")] and not p.tr.held and not p.tr.deferred
          and not p.tr.owed and p.tr.tries("napcat:1201") == 0, "不派发（假队列为空）、不发消息、不占位、不记欠账、不算补过", plat.committed)
    check(not re.search(r"\d{5,}", t) and not [n for n in NAMES.values() if n in t] and p.mask.gid("7001") in t and "私聊 阿*" in t,
          "输出打码：群号 → 群#xxxx、名字只留第一个字", t)
    check("今天还能演习 19 次" in t and p.quota.used("drill", p.clock.day()) == 1, "算进当天名额（20 次）", t)
    raw = json.loads(p.state_file.read_text(encoding="utf-8")) if p.state_file.exists() else {}
    p._save(force=True)
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    check((raw.get("quota") or {}).get("n", {}).get("drill") == 1, "名额落盘（state.json 的 quota）", raw.get("quota"))
    soon = [x async for x in p.cmd(adm, "演习", "30")]
    check(soon and "离上一次不到 1 分钟" in soon[0], "两次之间不到 60 秒：被拒", soon)
    p.quota.at["drill"] -= MAIN.DRILL_EVERY + 1
    big = [x async for x in p.cmd(adm, "演习", "99999")]
    check(big and "最近 120 分钟" in big[0] and "按 120 分钟算" in big[0], "分钟数夹到「最长补多久以前的」（120）", big[0][:120] if big else big)
    p.quota.at["drill"] -= MAIN.DRILL_EVERY + 1
    zero = [x async for x in p.cmd(adm, "演习", "0")]
    check(zero and "最近 1 分钟" in zero[0] and "会补 0 个对话" in zero[0], "0 分钟夹到 1 分钟（这一分钟里没有）", zero[0][:120] if zero else zero)
    p.quota.at["drill"] -= MAIN.DRILL_EVERY + 1
    dflt = [x async for x in p.cmd(adm, "演习")]
    check(dflt and "最近 30 分钟" in dflt[0], "不给分钟：默认 30", dflt[0][:80] if dflt else dflt)
    # 群里：只列本群的
    p.quota.at["drill"] -= MAIN.DRILL_EVERY + 1
    gadm = Ev(ADMIN, scene="group", gid="7001", text="/补回 演习", admin=True, role="member")
    g = [x async for x in p.cmd(gadm, "演习", "30")]
    gt = g[0] if g else ""
    check("会补 3 个对话" in gt and p.mask.gid("7001") in gt and p.mask.gid("7002") not in gt and "私聊" not in gt.split("\n")[1]
          and "本群以外的不列" in gt, "AstrBot 管理员在群里：只列本群的（几个对话照写全部的）", gt)
    # 面板「演习」按钮（POST action {"op": "drill"}）：跟指令一样（名额、间隔一起算），看全部、照样打码
    p.quota.at["drill"] -= MAIN.DRILL_EVERY + 1

    class Req:
        def __init__(self, body):
            self.body, self.query = body, {}

        async def json(self, default=None):
            return self.body

    _mod("astrbot.api.web", request=Req({"op": "drill", "minutes": "30"}))
    try:
        r = await p.web_action()
    finally:
        sys.modules.pop("astrbot.api.web", None)
    wt = ((r or {}).get("data") or {}).get("text") or ""
    check(r.get("status") == "ok" and "会补 3 个对话" in wt and "私聊 阿*" in wt and not plat.committed and not re.search(r"\d{5,}", wt)
          and p.quota.used("drill", p.clock.day()) == 6, "面板「演习」按钮：同一套（只读、打码、算名额）", r)
    # 名额用完
    p.quota.at["drill"] -= MAIN.DRILL_EVERY + 1
    p.quota.n["drill"] = MAIN.DRILL_DAILY
    full = [x async for x in p.cmd(adm, "演习", "30")]
    check(full and "今天已经 20 次了" in full[0], "当天名额用完：被拒", full)
    # QQ 没连上：不扣次数
    p2, plat2 = await plugin()
    plat2.bot.login_fail = True
    p2._self_ids.clear()
    out2 = [x async for x in p2.cmd(Ev(ADMIN, text="/补回 演习", admin=True), "演习")]
    check(out2 and "QQ 没连上" in out2[0] and p2.quota.used("drill", p2.clock.day()) == 0, "QQ 没连上：写一声，不扣次数", out2)
    off = await plugin(conf={"enabled": False})
    o = [x async for x in off[0].cmd(Ev(ADMIN, text="/补回 演习", admin=True), "演习")]
    check(o and "「开启 鱼力max · 掉线补回」关着" in o[0] and "（先打开「显示高级项」）" in o[0] and "总开关" not in o[0]
          and off[0].quota.used("drill", off[0].clock.day()) == 0,
          "「开启 鱼力max · 掉线补回」关着：演习不了，不扣次数；写清去哪打开（它收在「显示高级项」里）", o)
    lg = "\n".join(m for _, m in LOG)
    check("演习（最近 30 分钟）：会补 3 个对话" in lg and "掉线时我找你" not in lg, "日志只写一行几个对话（不带原话）")


async def sec_m():
    print("\n[M 同类插件表：装上 / 卸掉别的插件时重算]")
    c = ctx430()
    p, plat = await plugin(c)
    check(not p._yields_now, "（准备）开机时没装别家插件")
    await p.on_loaded()
    m = len(LOG)
    c.add_star("astrbot_plugin_outputpro")
    await p.on_plugin_load(c.stars["astrbot_plugin_outputpro"])
    check([r["id"] for r in p._yields_now] == ["outputpro"] and "装了输出增强 outputpro" in logs_since(m) and p._ck_cache is None,
          "开机以后装上输出增强：重算同类插件表、写一行它会怎么影响补回、体检缓存作废", p._yields_now)
    rep = await p.checkup_report()
    check([i["status"] for i in rep["items"] if i["id"] == "yield.outputpro"] == ["warn"] and "输出增强 outputpro" in rep["peers"]["installed"],
          "体检里多一项「装了输出增强」（建议）；peers 的「装了」里有它")
    await p.on_plugin_unload(c.stars["astrbot_plugin_outputpro"])  # 卸掉的钩子来的时候它可能还在列表里
    check(not p._yields_now, "卸掉：重算，体检里不再有它", p._yields_now)
    del c.stars["astrbot_plugin_outputpro"]
    c.add_star("astrbot_plugin_fatfish_alive")
    await p.on_plugin_load(c.stars["astrbot_plugin_fatfish_alive"])
    check([r["id"] for r in p._yields_now] == ["alive"], "兄弟插件也认（活人感）", p._yields_now)
    check(Y.installed_names([SimpleNamespace(name="a_b", root_dir_name="a_b", display_name="", activated=False)]) == []
          and Y.installed_names([SimpleNamespace(name=NAME, root_dir_name=NAME, display_name="")], exclude=(NAME,)) == []
          and Y.level(Y.get("outputpro")) == "warn" and Y.level(Y.get("angel_heart")) == "ok"
          and [r["id"] for r in Y.KNOWN] == [r["id"] for r in Y.rows() if r["kind"] != "astrbot"],
          "没启用的不算、自己不算；只有输出增强标黄；「认得几个」只数插件（不算 AstrBot 自带的选项）")


def sec_n():
    print("\n[N 文件守护]")
    for f in ("core/checkup.py", "core/yields.py", "main.py", "tests/test_checkup.py"):
        check(not re.search(r"\d{6,}", (ROOT / f).read_text(encoding="utf-8")), f"{f} 里没有 6 位以上的连续数字")
    worst = base(busy_probe="", conf=CONF.parse_conf({"notify_admin": True, "react_skipped": True, "enabled": False}), admins=0,
                 raw_conf={"max_age_min": 99999, "gap_sec": "x"}, react_dead=True, astrbot="4.31.0",
                 profiles=prof(provider_settings__streaming_response=True, platform_settings__reply_with_mention=True,
                               wake_prefix=["", "/"], provider_settings__wake_prefix="chat"),
                 clock={"doctor": "认不出"}, family={"aiguard": False, "groupadmin": False}, yields=[Y.get("outputpro")],
                 store={"loaded_from": "broken"}, caps={"temp_part": False}, qq={"configured": [], "loaded": [], "ready": True})
    rep = C.report(worst, now=T0)
    blob = json.dumps(rep, ensure_ascii=False) + C.chat_text(rep) + "\n".join(t for _, t in C.log_lines(rep)) + json.dumps(C.faq_rows(), ensure_ascii=False)
    blob += C.status_line(rep) + C.status_line(rep, can_view=False)
    blob += C.drill_text(30, "", 0, [], {}, {}, [])
    hit = [x for x in E2E_PHRASES if x in blob]
    check(not hit, "体检、聊天文字、日志、常见问题、演习的字里没有 e2e / 别的单测会搜的原文", hit)
    words = [w for w in ("让路", "兜底", "熔断", "攒一攒", "「哪里不对」") if w in blob]
    check(not words, "给人看的体检、常见问题里没有词表里要换掉的词（十.4：让路、兜底、熔断……），也不再指去「哪里不对」页签", words)
    check(not EMOJI.search(blob) and not re.search(r"\d{5,}", blob.replace(str(rep["at"]), "")), "没有 emoji、除了时间戳没有 5 位以上的数字")


async def sec_o():
    print("\n[O 复查（11-27）：被拒给去路；看不了体检的人第一行不叫他去发；TTS / 对话模型 / 会话隔离 / 唤醒词那几项]")
    p, plat = await plugin()
    p.config["gap_sec"] = "abc"  # 一条建议（数字项写坏了）：第一行才有「发 /补回 体检 看」/「谁能看」那半句
    p._ck_cache = None
    dr = [x async for x in p.cmd(Ev("10006", text="/补回 演习"), "演习")]
    check(dr and dr[0].startswith("演习只给 AstrBot 管理员用") and C.ADMIN_WAY in dr[0] and "「演习」按钮" in dr[0],
          "私聊里的普通人 /补回 演习：被拒，后面带去路（填「管理员 ID」/ 面板的演习按钮）", dr)
    for k in list(p._ck_gate.at):
        p._ck_gate.at[k] -= C.CMD_EVERY + 1
    gd = [x async for x in p.cmd(Ev("10004", scene="group", gid="7011", text="/补回 体检", role="member"), "体检")]
    check(gd == [C.DENY_TEXT], "群里的普通群友被拒：照旧只回那一句（群里不教人改 AstrBot 的管理员）", gd)
    mo = [x async for x in p.cmd(Ev("10006", text="/补回"))]
    first = mo[0].splitlines()[0] if mo else ""
    check(first.startswith("体检：有 ") and C.CMD_HINT not in first and C.CMD_HINT_OTHERS in first,
          "私聊里的普通人 /补回：第一行不叫他去发 /补回 体检（发了会被拒），写谁能看、面板也有", first)
    check(C.status_line({"items": []}, can_view=False) == "体检：正常", "正常的时候：第一行就写「体检：正常」（没什么要看的，不另外指路）")
    gm = [x async for x in p.cmd(Ev("10004", scene="group", gid="7011", text="/补回", role="member"))]
    ow = [x async for x in p.cmd(Ev("10002", scene="group", gid="7011", text="/补回", role="owner"))]
    ad = [x async for x in p.cmd(Ev(ADMIN, text="/补回", admin=True))]
    check(gm and C.CMD_HINT_OTHERS in gm[0].splitlines()[0] and ow and C.CMD_HINT in ow[0].splitlines()[0]
          and ad and C.CMD_HINT in ad[0].splitlines()[0], "普通群友同样不叫他去发；群主、AstrBot 管理员照旧「发 /补回 体检 看」",
          [x.splitlines()[0] for x in gm + ow + ad])
    tts = get(base(profiles=prof(provider_tts_settings__enable=True)), "astr.tts")
    check(tts and tts[0]["status"] == "info" and "不 @、不引用" in tts[0]["title"] and tts[0]["ref"] == "astrbot:provider_tts_settings.enable"
          and "语音回复" in tts[0]["where"] and not get(base(), "astr.tts"),
          "开着语音回复（TTS）：体检多一条提示「补回那一轮不 @、不引用」（已经自动避开了）；关着没有这一项", tts)
    np_ = get(base(provider=False), "caps.provider")
    check(np_ and np_[0]["status"] == "warn" and "延后" in np_[0]["why"] and st(base(provider=True), "caps.provider") == "ok"
          and not get(base(provider=False, caps={"error_path": "4.30"}), "caps.provider") and not get(base(), "caps.provider"),
          "4.29.4 拿不到对话模型：建议（补回先延后）；拿得到：正常；4.30 / 读不了：没有这一项", np_)
    e429 = get(base(), "caps.errors")[0]
    check("没配对话模型" in e429["now"] and "先放着" in e429["now"], "报错识别那一项写明 4.29.4 这个会话没配对话模型的那一路怎么办", e429)
    iso = get(base(sessions={"checked": 3, "off": [], "isolated": True}), "core.sessions")[0]
    check("列不全" in iso["now"] and "按人" in iso["now"] and "列不全" not in get(base(), "core.sessions")[0]["now"],
          "开着会话隔离：会话开关那一项注明「按人关掉的这里列不全（补回之前会按人再查一次）」", iso)
    nm = get(base(conf=CONF.parse_conf({}), wake_words=1), "conf.names")[0]
    check(nm["status"] == "ok" and "开头" in nm["now"] and "别处提到不算" in nm["now"], "名字没填、有唤醒词：写清楚只认开头", nm)


async def sec_p():
    print("\n[P e2e（11-27）：冷启动时插件 initialize 那一次（平台还没加载）不问对话模型 —— 4.29.4 那时提供商还没初始化]")
    prov = {"v": None}  # 假的 get_using_provider_async 回什么（None = 拿不到）
    c = Ctx()  # 4.29.4 那种：没有 context.agent

    async def using(umo=None):
        return prov["v"]

    c.get_using_provider_async = using
    m0 = len(LOG)
    p, _ = await plugin(ctx=c, plats=[])  # 冷启动：插件先加载，平台还没有
    inp = await p._ck_input()
    check(inp["provider"] is None and not p._plats_ready, "平台还没加载出来：不问对话模型（provider=None，这一项不写）", inp["provider"])
    check("拿不到对话模型" not in logs_since(m0), "开机日志里没有假的「拿不到对话模型」警告", logs_since(m0)[-300:])
    p._plats_ready = True  # on_platform_loaded 来过了（4.29.4 先初始化提供商、再初始化平台）
    inp = await p._ck_input()
    check(inp["provider"] is False, "平台加载好以后照查：这时还拿不到对话模型 → False（体检照旧报建议）", inp["provider"])
    prov["v"] = object()
    inp = await p._ck_input()
    check(inp["provider"] is True, "拿得到对话模型 → True", inp["provider"])


async def main():
    sec_a()
    sec_b()
    sec_c()
    sec_d()
    sec_e()
    sec_f()
    sec_g()
    await sec_h()
    await sec_i()
    await sec_j()
    await sec_k()
    await sec_l()
    await sec_m()
    sec_n()
    await sec_o()
    await sec_p()
    t = "\n".join(m for _, m in LOG)
    raw = re.findall(r"\d{5,}", t)
    leaked = [u for u in NAMES if u in t] + [nm for nm in NAMES.values() if nm in t]
    check(not raw and not leaked and "[号]" not in t, "整个过程的日志里没有号码、没有全名", (raw[:3], leaked[:3]))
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

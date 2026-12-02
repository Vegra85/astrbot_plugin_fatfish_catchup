#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板（B9：catchup-16 + 统一做法四 + 一.2）的单测（不用装 AstrBot）：python tests/test_panel.py [插件目录 默认上一层]

  A state 默认打码（core/view.py panel_state）：JSON 里 fk.find_raw_ids 为空、测试名字只剩首字（原话、原因里提到的名字也换掉）；
    人 / 群是 人#xxxx / 群#xxxx + ref（12 个字母，Masker.reveal 认得回原号）；full=True 才有 raw_id / raw_name / raw_where；
    e2e G 段读的 outages[].kind、hooked、failed 还在；老单测读的键（status / config / deferred_text / owed_text / checkup…）都在
  B state 的内容：待补表「几点 · 多久以前 · 原因」（catchup-16 按复核缩过的）、全局故障 / 先停了；延后（原因、第一条几点、什么时候延后的）；
    欠着；最近几次每个对话的结局（补了的 units + 没补上的 later）；状态块第二行的数（brief：今天补了几次、等着补的几个）；
    「最近补回的」（recent）；最近一次掉线；演习；页脚；safe 兜底（v0.3.0 起没有体检条、今天的卡片、能力卡了：面板外壳自己画）
  C doctor_view：三.2 的结构（十.1：五级、headline、peers、faq），按 要处理 → 建议 → 提示 → 正常 → 查不了 排，时间戳换成字（没有 5 位以上的数字）
  D spend_view（十.2「花了多少」）：brief.off（默认不额外调模型）；真 CostLedger 记的补回次数、token 今天、近 7 天次数；没有价格项不估钱；
    不调模型的几样（演习、贴表情、私聊通知管理员）写在表下面；token 很多也没有长数字
  E parse_action：op 白名单 run / drill / recheck / reveal，不认识的回「不认识的操作」；drill 的分钟；reveal 的 refs 格式；full_opened
  F main.py 接线（假的 AstrBot）：四个接口只在 find_spec('astrbot.api.web') 有时才注册；state 默认打码、full=1 带原号、
    打开那一下记一条不带号码的日志「面板打开了完整号码显示」（开着的 5 分钟里不重复记，open=1 再记）；顶栏的 AstrBot 版本读
    astrbot.core.config.default.VERSION；action：不认识的 op 报错、reveal 只认发出去过的 ref、正在补的时候 run 回「正在补」、
    run 回新的 state + 这次补了谁、drill 回演习的字、recheck 10 秒里只真查一次；doctor / spend 接口
  G 页面（views/panel/index.html，静态查；v0.3.0 起用共用的面板外壳 fishkit_panel.js，统一做法十.2）：只引同目录的 fishkit_panel.js、
    跟 _fishkit/panel_shell.js 逐字节一样；没有外网的东西、不用浏览器存储、不自己发请求；调 FishPanel.mount（中文名、仓库、15 秒轮询、
    isState）；没有页签；「最有用的那一块」= 最近补回的；等着补的、最近几次、手动补一次 / 演习是折叠块；按钮只传 op / 分钟（不传号码）、
    「手动补一次」先问一句；内联脚本过语法检查（装了 node / deno 才查）
  H 文件里没有 6 位以上的数字；core/view.py 不 import fishkit
  I 面板操控（统一做法十一）：set_conf（只认白名单 CONF_PANEL、按 schema 校验、save_config 一次、不重载、审计日志、带撤销；名字 / 号码名单 /
    通知管理员 / 超范围 / 类型不对的都回一句人话）、被配置弹窗盖回去 → conf_overridden、conf_ack；doctor 每条有 ref 的都带「去改」；
    hold / unhold（马上写盘、新建实例读同一个数据目录还在 / 撤了就没了、到点的没了、夹到 72 小时、再设 = 换掉、到明早 8 点、出错的回人话、
    先不补开着时手动补先拒、体检多一条提示、日志打码）
  最后：只写自己的目录 —— F 段装过的每个假 AstrBot，data 下只有 plugin_data/<本插件>（打码的盐也在里面，没建 fatfish_common）
测试里的号码、名字都是编的（5 位以内的数，「阿木」「小橙」这类）。
"""

import asyncio
import copy
import importlib
import importlib.machinery
import json
import re
import shutil
import subprocess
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
TMP = tempfile.TemporaryDirectory(prefix="catchup-panel-")
RES, LOG = [], []
DATA = [Path(TMP.name) / "p0"]


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:900]}"))
    return bool(cond)


# ───────── 假的 AstrBot（main.py 用到的那几样；跟 test_checkup 一样）─────────
class _Logger:
    def __getattr__(self, level):
        return lambda m, *a, **k: LOG.append((level, str(m)))


class FakeSP:
    async def get_async(self, scope, scope_id, key, default=None):
        return default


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


class TextPart:
    def __init__(self, text=""):
        self.text = text

    def mark_as_temp(self):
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


class FakeEvent:
    @staticmethod
    def from_payload(p):
        return SimpleNamespace(payload=p)


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    m.__path__ = []
    m.__spec__ = importlib.machinery.ModuleSpec(name, None, is_package=True)  # importlib.util.find_spec 认得出（面板接口那一项要它）
    sys.modules[name] = m
    return m


_mod("astrbot")
_mod("astrbot.api", logger=_Logger(), AstrBotConfig=dict, sp=FakeSP())
_mod("astrbot.api.event", AstrMessageEvent=object, MessageEventResult=MessageEventResult, filter=_Filter())
_mod("astrbot.api.provider", LLMResponse=object, ProviderRequest=object)
_mod("astrbot.api.star", Context=object, Star=Star, StarTools=StarTools)
_mod("astrbot.api.message_components", Plain=Plain, At=At, Reply=Reply, Image=Image, Record=Record)
_mod("astrbot.core")
_mod("astrbot.core.agent")
_mod("astrbot.core.agent.message", TextPart=TextPart)
_mod("aiocqhttp", Event=FakeEvent)
pkg = types.ModuleType("fishpanel")
pkg.__path__ = [str(ROOT)]
sys.modules["fishpanel"] = pkg
MAIN = importlib.import_module("fishpanel.main")
fk = MAIN.fk
V = importlib.import_module("fishpanel.core.view")
N = importlib.import_module("fishpanel.core.notes")
T = importlib.import_module("fishpanel.core.track")
CK = importlib.import_module("fishpanel.core.checkup")
CONFM = importlib.import_module("fishpanel.core.conf")
MAIN.HB_SEC = 3600  # 心跳别在测试中途自己跑
MAIN.BACK_WAIT = 3600
NAME = MAIN.PLUGIN_NAME
SELF = "9999"
ADMIN = "10010"
LONG = re.compile(r"\d{5,}")
CODE_U, CODE_G = re.compile(r"^人#[a-z2-7]{4}$"), re.compile(r"^群#[a-z2-7]{4}$")
REF_U, REF_G = re.compile(r"^u:[a-z]{12}$"), re.compile(r"^g:[a-z]{12}$")
G1, G2 = "70001", "70002"
A, B, C, D, E = "10001", "20002", "30003", "40004", "50005"
NAMES = {A: "阿木", B: "小橙", C: "老王", D: "阿珍", E: "阿乐"}
DAY = 86400


def raw_ids(js):
    return fk.find_raw_ids(js)


def names_in(js):
    return [n for n in NAMES.values() if n in js]


# ═════════ 一份固定的存档（纯函数那几节用）═════════
M = fk.Masker("catchup-panel-test-salt")
NOW = 1.8e9  # 一个固定的时间戳（不写成长数字）
TZ = N.BEIJING
CONF = CONFM.parse_conf({"names": ["小鱼"]})


def unit(scene, peer, uid, n=1, end="发出"):
    u = N.unit_rec({"pid": "napcat", "scene": scene, "peer": peer, "uid": uid, "name": NAMES[uid], "lines": [1] * n}, M)
    return dict(u, end=end)


def build_tracker():
    restart = {
        "kind": "restart", "from": NOW - 3 * 3600, "to": NOW - 600, "at": NOW - 540,
        "units": [unit("private", A, A, 2), unit("group", G1, B, 1, "被清空")],
        "later": [dict(unit("group", G2, E, 1, "延后"), why="群管说了算：群管让它静音着")],
        "skipped": {"太久以前": 1, "它后来回过了": 2}, "deferred": {"群管说了算：群管让它静音着": 1},
        "notes": [N.note_rec("", "", "QQ 没连上", M), N.note_rec("group", G2, "拿不到聊天记录", M)],
    }
    restart["note"] = "；".join(x["text"] for x in restart["notes"])
    manual = {"kind": "manual", "from": NOW - 7200, "to": NOW - 60, "at": NOW - 30, "units": [], "later": [], "skipped": {}, "notes": [],
              "note": "", "owed": True}
    tr = T.Tracker({})
    tr.installed = NOW - 30 * DAY
    tr.log_outage(restart)
    tr.log_outage(manual)
    tr.failed = [
        {"scene": "group", "peer": G1, "uid": C, "name": NAMES[C], "text": "帮我查 13800 的快递，顺便问问小橙", "t": NOW - 300,
         "failed_at": NOW - 290, "umo": f"napcat:GroupMessage:{G1}", "why": "模型报错：402 欠费", "cls": "global", "keys": ["napcat:801"]},
        {"scene": "private", "peer": D, "uid": D, "name": NAMES[D], "text": "人呢", "t": NOW - 200, "failed_at": NOW - 190,
         "umo": f"napcat:FriendMessage:{D}", "why": N.PAUSE_WHY, "paused": True, "keys": ["napcat:802"]},
    ]
    tr.deferred = [
        {"scene": "group", "peer": G2, "uid": E, "name": NAMES[E], "lines": [[NOW - 900, "在吗"], [NOW - 800, "阿木说你在线，帮我看看"]],
         "why": "群管说了算：群管让它静音着", "at": NOW - 500, "t": NOW - 900, "tries": 1, "kind": "restart", "keys": ["napcat:901", "napcat:902"]},
    ]
    tr.owed = [
        {"id": "o1", "kind": "restart", "pid": "napcat", "from": NOW - 4 * 3600, "why": T.NEVER_WHY, "at": NOW - 3600, "n": 0},
        {"id": "o2", "kind": "napcat", "pid": "napcat", "scene": "group", "peer": G1, "why": T.HISTORY_WHY, "at": NOW - 1200, "n": 1},
    ]
    return tr


TR = build_tracker()
PROBE = "最近会话 ✓ · 群记录 ✓ · 私聊记录 ✓ · 断线识别 ✓ · 协议端 NapCat 4.8"
BIG = 12 * 10 ** 4 + 3456  # 一个 6 位的 token 数（运行时算：文件里不写 6 位以上的数）
REPLAYS = {"calls": 3, "fail": 1, "in": BIG, "hit": 4000, "out": 2000, "est": 0}
SUMMARY = {"error": 1, "warn": 2, "info": 3, "ok": 9, "skip": 1}


def state(full=False, **kw):
    args = dict(astrbot="4.29.4", napcat={"napcat": NOW - 30}, hooked=True, full=full, running=False, checkup=SUMMARY,
                probes=[PROBE], replays=REPLAYS, inflight=1, drill=V.drill_info(2, 20, 7 * 1440))
    args.update(kw)
    return V.panel_state(TR, CONF, NOW, TZ, VER, True, M, **args)


# ═════════ A state 默认打码 ═════════
def sec_a():
    print("[A state 默认打码；full=1 才带原号]")
    s = state()
    js = json.dumps(s, ensure_ascii=False)
    check(not raw_ids(js) and not names_in(js), "state 默认：没有 5 位以上的数字（fk.find_raw_ids 为空），测试名字只剩首字", (raw_ids(js)[:3], names_in(js)))
    check("raw_" not in js and not s["full"], "默认没有 raw_ 开头的字段（raw_id / raw_name / raw_where）")
    check("老*" in js and "阿*" in js and "小*" in js, "名字留了第一个字（看得出大概是谁）")
    check("顺便问问小*" in s["failed"][0]["text"] and s["failed"][0]["text"].startswith("帮我查 [号] 的快递")
          and s["deferred"][0]["text"] == "阿*说你在线，帮我看看",
          "原话里提到的群友名字也换成首字、长数字换成 [号]（e2e 隐私守护搜的就是名字和号码）", (s["failed"][0]["text"], s["deferred"][0]["text"]))
    check([o["kind"] for o in s["outages"]] == ["manual", "restart"] and s["hooked"] is True and isinstance(s["failed"], list) and len(s["failed"]) == 2,
          "e2e G 段读的键还在：outages[].kind（新的在前）、hooked、failed", [o["kind"] for o in s["outages"]])
    keep = ("owed", "owed_text", "version", "enabled", "config", "installed_text", "napcat", "hooked", "sess_down", "failed_sessions", "failed",
            "outages", "deferred", "deferred_text", "running", "status", "full", "checkup", "selftest", "brief", "recent", "last_outage")
    check(all(k in s for k in keep), "老的键一个不少（老单测、老页面读的）", [k for k in keep if k not in s])
    f0 = s["failed"][0]
    who, g = f0.get("who") or {}, f0.get("g") or {}
    check(CODE_U.match(who.get("show", "")) and REF_U.match(who.get("ref", "")) and who.get("name") == "老*" and CODE_G.match(g.get("show", ""))
          and REF_G.match(g.get("ref", "")), "人 / 群：编号（人#xxxx / 群#xxxx）+ ref（12 个字母）+ 首字名", f0)
    check(M.reveal(who["ref"]) == C and M.reveal(g["ref"]) == G1, "ref 是 Masker 发出去过的：reveal 认得回原号（面板「显示完整号码」的统一接口）")
    p0 = s["failed"][1]
    check(p0.get("g") is None and (p0.get("who") or {}).get("show") == M.uid(D) and p0["where"] == "私聊 阿*", "私聊那条：只有人、没有群", p0)
    sf = state(full=True)
    fj = json.dumps(sf, ensure_ascii=False)
    f1 = sf["failed"][0]
    check(sf["full"] and f1["who"]["raw_id"] == C and f1["who"]["raw_name"] == NAMES[C] and f1["g"]["raw_id"] == G1
          and f1["raw_where"] == f"群 {G1} {NAMES[C]}", "full=True：同一条里加 raw_id / raw_name / raw_where（原号、全名）", f1)
    u0 = sf["outages"][1]["units"][0]
    check(u0["raw_where"] == f"私聊 {NAMES[A]}" and u0["who"]["raw_id"] == A and f"群 {G2} 拿不到聊天记录" in sf["outages"][1].get("raw_note", "")
          and sf["deferred"][0]["raw_where"] == f"群 {G2} {NAMES[E]}" and sf["owed"][1]["raw_where"] == f"群 {G1}",
          "full：掉线记录的对话、备注，延后的、欠着的也带原号", (u0, sf["owed"][1]))
    r0 = sf["recent"][0]
    check(r0["raw_where"] == f"私聊 {NAMES[A]}" and r0["who"]["raw_id"] == A and "raw_" not in json.dumps(s["recent"], ensure_ascii=False),
          "「最近补回的」：默认打码，full 才带原号", r0)
    check(sf["failed"][0]["text"] == s["failed"][0]["text"] and "13800" not in fj,
          "full 只多给身份（号码、全名）：原话预览照样打码截短（里面的长数字不放出来）")
    check(json.dumps(sf["config"], ensure_ascii=False) == json.dumps(s["config"], ensure_ascii=False), "配置那一份：full 也一样（不补的号只放在配置里）")


# ═════════ B state 的内容 ═════════
def sec_b():
    print("\n[B state 的内容：待补 / 延后 / 欠着 / 最近几次 / 状态块的数 / 最近补回的]")
    s = state()
    f0, f1 = s["failed"]
    t300 = N.hhmm(NOW - 300, NOW, TZ)
    check(f0["t_text"] == t300 and f0["ago"] == "5 分钟前" and f0["why"] == "模型报错：402 欠费" and f0["global"] and not f0["paused"]
          and f0["failed_text"] == N.hhmm(NOW - 290, NOW, TZ),
          "待补表：几点 · 多久以前 · 原因（catchup-16 按复核缩过的那部分），全局故障标出来", f0)
    check(f1["paused"] and f1["why"] == N.PAUSE_WHY and not f1["global"], "探路失败、先停下的：标「先停了」", f1)
    d0 = s["deferred"][0]
    check(d0["why"] == "群管说了算：群管让它静音着" and d0["n"] == 2 and d0["t_text"] == N.hhmm(NOW - 900, NOW, TZ) and d0["ago"] == "15 分钟前"
          and d0["at_text"] == N.hhmm(NOW - 500, NOW, TZ) and d0["tries"] == 1 and d0["kind_name"] == "AstrBot 重启"
          and (d0.get("g") or {}).get("show") == M.gid(G2),
          "延后列表：原因、几条、第一条几点发的 · 多久以前、什么时候延后的、被并走放回来几次、原来那一次的种类", d0)
    check(s["deferred_text"] == "群管说了算：群管让它静音着 2 条", "延后汇总那一句照旧", s["deferred_text"])
    o0, o1 = s["owed"]
    check(not o0["conv"] and "AstrBot 重启那段" in o0["text"] and o0["why"] == T.NEVER_WHY and o0["at_text"] == N.hhmm(NOW - 3600, NOW, TZ)
          and o0["ago"] == "1 小时前" and o1["conv"] and o1["where"] == M.gid(G1) and o1["tries"] == 1 and (o1.get("g") or {}).get("ref"),
          "欠着：一整段的写那一段（几点起、平台、原因）；只欠一个对话的给打码的称呼；试过几次、什么时候记下的", (o0, o1))
    r = s["outages"][1]
    check(r["n_units"] == 2 and [u["end"] for u in r["units"]] == ["发出", "被清空"] and r["later"]
          and r["later"][0]["end"] == "延后" and r["later"][0]["why"] == "群管说了算：群管让它静音着" and r["later"][0]["where"] == N.mask_where("group", G2, E, NAMES[E], M),
          "最近几次：每个对话的结局（补了的 + 没补上的 later，带原因）", r)
    check(r["span_text"] == "2 小时 50 分钟" and r["skipped_text"] == "它后来回过了 2 条、太久以前 1 条" and "拿不到聊天记录" in r["note"]
          and r["deferred_text"] == "群管说了算：群管让它静音着 1 条" and r["ago"] == "9 分钟前",
          "最近几次：那段时间、没补的原因和条数、延后、备注（打码）", r)
    check(s["outages"][0]["owed"] is True and s["outages"][0]["kind_name"] == "手动补一次", "接着补欠着的那一次标出来", s["outages"][0])
    b = s["brief"]
    check(b["replays"] == 3 and b["pending"] == 2 + 1 + 2 and b["failed"] == 2 and b["deferred"] == 2 and b["owed"] == 2 and b["inflight"] == 1
          and b["pending_text"] == "模型出错没回上 2 条 · 延后 2 条 · 欠着 2 笔 · 正在补 1 个对话",
          "状态块第二行的数：今天补了几次（账本 replay 那一行）、等着补的几个（没回上的按对话算 + 延后的 + 欠着的）", b)
    b0 = V.brief_of(T.Tracker({}), replays={})
    check(b0["replays"] == 0 and b0["pending"] == 0 and b0["pending_text"] == "", "什么都没有：0 次、0 个", b0)
    rc = s["recent"]
    check([x["end"] for x in rc] == ["发出", "被清空"] and rc[0]["kind_name"] == "AstrBot 重启" and rc[0]["n"] == 2
          and rc[0]["t_text"] == N.hhmm(NOW - 540, NOW, TZ) and rc[0]["ago"] == "9 分钟前" and rc[0]["where"] == "私聊 阿*"
          and CODE_U.match((rc[0].get("who") or {}).get("show", "")),
          "「最近补回的」：每次补回交出去的那几个对话（新的在前），谁、几条、结果、什么时候、哪种（手动补的那一次没补到人：不列）", rc)
    many = T.Tracker({})
    for k in range(5):
        many.log_outage({"kind": "napcat", "from": NOW - 900, "to": NOW - 600, "at": NOW - 500 + k, "units": [unit("private", A, A), unit("private", D, D)],
                         "later": [], "skipped": {}, "notes": [], "note": ""})
    check(len(V.recent_of(many, NOW, TZ, M)) == V.RECENT_MAX == 8, "「最近补回的」最多 8 条")
    check(s["last_outage"] == "AstrBot 重启 · " + N.hhmm(NOW - 540, NOW, TZ) + " 补的 · 掉线 2 小时 50 分钟 · 补了 2 个对话",
          "最近一次掉线一句话（手动补的那一次不算掉线）", s["last_outage"])
    check(V.last_text(T.Tracker({}), NOW, TZ).startswith("还没掉过线"), "还没掉过线：照样有一句")
    check(s["checkup"] == SUMMARY and s["selftest"] == [PROBE] and not {"doctor_bar", "today", "caps", "checkup_line"} & set(s),
          "体检五级个数、协议端自检那一行（B8 的键）照旧；体检条、今天的卡片、能力卡没了（面板外壳自己读 doctor 画状态块）", sorted(s)[:40])
    check(s["drill"] == {"left": 18, "max": 20, "default": 30, "max_min": 9999, "max_text": "最多看「最长补多久以前的」那么久（7 天）"},
          "演习：今天还能几次、分钟范围（JSON 里不出现 5 位以上的数：后端照样按「最长补多久」夹）", s["drill"])
    check(s["holds"] == {"rows": [], "n": 0} and s["hold"] == {"on": False, "why": "", "until_text": ""} and s["conf_overridden"] == [],
          "十一：state 多「这一阵」（holds：现在临时生效的）、hold（先不补开着没有）、conf_overridden（面板改过又被盖回去的）；没有时都是空的",
          {k: s.get(k) for k in ("holds", "hold", "conf_overridden")})
    check(s["footer"] == "号码和群名默认打码；面板只给 AstrBot 管理员看" and s["version"] == VER and s["astrbot"] == "4.29.4" and s["on"] is True
          and s["name"] == "鱼力max · 掉线补回" and s["plugin"] == NAME, "顶栏：名字、版本、AstrBot 版本、总开关；页脚那一句", {k: s[k] for k in ("name", "version", "astrbot", "on")})
    s2 = state(last="手动补一次：补了 1 个对话（私聊 阿*（1 条））")
    check(s2["last"].startswith("手动补一次：补了 1 个对话") and s2["msg"] == s2["last"] and "last" not in s and "msg" not in s,
          "手动补完的回执（这次补了谁）单独给（d.last；同一句放进 msg，面板外壳弹一句）", s2.get("last"))
    check(V.safe({"a": BIG, "b": 1.23456, "c": f"群 {G1}", "raw_x": f"群 {G1}", "d": [BIG], f"k{G1}": 1, "e": float("nan"), "f": True})
          == {"a": "12.3万", "b": 1.235, "c": "群 [号]", "raw_x": f"群 {G1}", "d": ["12.3万"], "k[号]": 1, "e": None, "f": True},
          "safe 兜底：长数字 → [号]、≥ 1 万的数写成「12.3万」、小数留 3 位、raw_ 开头的原样")
    check(V.count(9999) == "9999" and V.count(BIG) == "12.3万" and V.kilo(0) == "0" and V.kilo(999) == "不到 1 千" and V.kilo(BIG) == "约 123 千",
          "数写给人看：「12.3万」「约 123 千」")
    sb = state(inflight=BIG, probes=[f"群 {G1} 有问题"])
    check(sb["inflight"] == "12.3万" and sb["selftest"] == ["群 [号] 有问题"] and not raw_ids(json.dumps(sb, ensure_ascii=False)),
          "state 整份过 safe：外面传进来的大数、带号码的字也兜得住", (sb["inflight"], sb["selftest"]))


# ═════════ C doctor ═════════
def sec_c():
    print("\n[C doctor_view：三.2 的结构（十.1：五级、headline、peers、faq）]")
    inp = {"version": VER, "astrbot": "4.29.4", "conf": CONFM.parse_conf({}), "raw_conf": {}, "caps": {"error_path": "4.29.4", "temp_part": True},
           "busy_probe": "", "hooked": True, "web": True, "qq": {"configured": ["napcat"], "loaded": [], "ready": True, "booting": False},
           "probes": [], "store": {"loaded_from": "ok"}, "clock": {"label": "北京时间"}, "counts": {}, "sessions": {"checked": 0, "off": []},
           "family": {}, "yields": [], "admins": 0, "wake_words": 0, "now": NOW}
    rep = CK.report(inp, now=NOW)
    d = V.doctor_view(rep, NOW + 120, TZ)
    js = json.dumps(d, ensure_ascii=False)
    st = [x["status"] for x in d["items"]]
    check(not raw_ids(js) and "at" not in d and d["at_text"] == N.hhmm(NOW, NOW, TZ) and d["ago"] == "2 分钟前",
          "时间戳换成「13:40」「2 分钟前」（JSON 里没有 5 位以上的数字）", (raw_ids(js)[:3], d.get("at_text")))
    rank = {"error": 0, "warn": 1, "info": 2, "ok": 3, "skip": 4}
    check(st == sorted(st, key=lambda x: rank[x]) and st[0] == "error" and "info" in st, "按 要处理 → 建议 → 提示 → 正常 → 查不了 排", st)
    check(d["summary"] == rep["summary"] and set(d["summary"]) == {"error", "warn", "info", "ok", "skip"} and "faq" not in d
          and d["plugin"] == NAME and d["version"] == f"v{VER}" and d["headline"].startswith("有 ")
          and isinstance(d.get("peers"), dict) and d["peers"]["installed"] == []
          and all(k in d["items"][0] for k in ("id", "group", "status", "title", "now", "why", "fix", "where", "ref", "scope")),
          "三.2 的结构（summary 五级 / items 的十个字段）+ headline + peers；没有「哪里不对」整张表了", list(d)[:12])
    fq = [x for x in d["items"] if x.get("faq")]
    check(fq and all(x["status"] in ("error", "warn") and x["faq"]["q"] in {e["symptom"] for e in CK.FAQ} for x in fq),
          "要处理 / 建议的项带 faq（README「常见问题」里那一条的症状，一字不差）", [x["id"] for x in fq])
    check("at" in rep, "原来那份（指令、日志用的）没被改")


# ═════════ D spend ═════════
def sec_d():
    print("\n[D spend_view：默认不额外调模型；补回次数、token 今天、近 7 天次数]")
    led = fk.CostLedger(None, clock=fk.Clock())
    for k, (n, tok) in enumerate([(2, BIG), (1, 3000), (0, 0), (4, 5000)]):
        for _ in range(n):
            led.record(V.FEATURE, usage={"input_other": tok, "input_cached": 100, "output": 50}, reserved=False, now=NOW - k * 3 * DAY)
    led.record(V.FEATURE, usage={"input_other": 10, "input_cached": 0, "output": 0}, reserved=False, ok=False, now=NOW)
    led.record(V.FEATURE, usage={"input_other": 10, "input_cached": 0, "output": 0}, reserved=False, now=NOW - 40 * DAY)  # 30 天以外
    today = led.day(NOW)
    days = {x: led.stats(day=x) for x in V.last_days(today, V.SPEND_DAYS)}
    sp = V.spend_view(days, today, quota={"drill": (3, 20), "react": (5, 30, True), "notify": (0, 10, False)})
    js = json.dumps(sp, ensure_ascii=False)
    r0 = sp["rows"][0]
    check(sp["brief"] == {"calls": 0, "cap": 0, "money": "", "off": True} and "不设上限" in sp["note"] and "统计" in sp["note"],
          "brief.off：状态块写「默认不额外调模型」（补回那一轮是对话模型回本来就该回的那句）；表上面一句说清 AstrBot 的「统计」页也算着", sp)
    check(len(sp["rows"]) == 1 and r0["use"] == "补回那一轮" and r0["model"] == V.CHAT_MODEL and r0["today_text"] == "3 次 / 不设上限（没回上 1 次）"
          and r0["paused"] == "" and r0["after_cap"].startswith("不设上限"),
          "一行「补回那一轮」：今天几次（含没回上的那一次）/ 不设上限，用的是这个会话的对话模型；到上限以后那一句", r0)
    check(r0["tokens_text"] == V.kilo(2 * BIG + 100 * 2 + 50 * 2 + 10) and r0["d7_text"] == "4 次" and sp["money"] == "",
          "今天的 token（一个数）、近 7 天几次；没有价格项不估钱", (r0["tokens_text"], r0["d7_text"]))
    check(sp["notes"][0] == "不调模型的几样今天：演习 3 / 20 次；没补的贴个表情 5 / 30 个；掉线后私聊告诉管理员 关着（默认）"
          and "不估钱" in sp["notes"][1], "不调模型的几样写在表下面（演习 / 贴表情开着几个 / 私聊通知管理员关着）", sp["notes"])
    check(not raw_ids(js) and not {"cols", "head", "sub", "optional", "where", "priced"} & set(sp),
          "token 很多也没有长数字；老的八列表那些字段没了（面板外壳只画四列）", raw_ids(js)[:3])
    empty = V.spend_view({}, today)
    check(empty["rows"][0]["today_text"] == "0 次 / 不设上限" and empty["rows"][0]["d7_text"] == "0 次" and "演习 0 / 0 次" in empty["notes"][0],
          "账本是空的：照样有字", empty["rows"][0])
    check(V.last_days("2026-11-27", 3) == ["2026-11-27", "2026-11-26", "2026-11-25"] and V.last_days("坏的", 3) == ["坏的"], "最近 n 天的日期")


# ═════════ E parse_action ═════════
def sec_e():
    print("\n[E parse_action：op 白名单]")
    check(V.OPS == ("run", "drill", "recheck", "reveal", "set_conf", "conf_ack", "hold", "unhold"),
          "op 白名单：run / drill / recheck / reveal + 十一的 set_conf / conf_ack / hold / unhold（单独补 / 放弃 / 预览复核砍掉了）")
    check(V.parse_action({"op": "set_conf", "key": "max_convs", "value": 7}) == {"op": "set_conf", "full": False, "key": "max_convs", "value": 7}
          and V.parse_action({"op": "set_conf", "key": "enabled", "value": False})["value"] is False
          and V.parse_action({"op": "set_conf", "value": 7}) == {"error": "没说改哪一项"}
          and V.parse_action({"op": "set_conf", "key": "max_convs"}).get("error")
          and V.parse_action({"op": "set_conf", "key": "max_convs", "value": [7]}).get("error")
          and V.parse_action({"op": "set_conf", "key": {"x": 1}, "value": 7}) == {"error": "没说改哪一项"}
          and V.parse_action({"op": "conf_ack", "key": "max_convs"}) == {"op": "conf_ack", "full": False, "key": "max_convs"},
          "set_conf / conf_ack：要有键名；值只收开 / 关、数、字（列表、字典、没给 → 报错；白名单和范围由 fishkit ConfEdit 再判）")
    h = V.parse_action({"op": "hold", "kind": "noreplay", "hours": 2, "scope": "*"})
    check(h == {"op": "hold", "full": False, "kind": "noreplay", "hours": 2, "until": None}
          and V.parse_action({"op": "hold", "kind": "noreplay", "until": "morning"})["until"] == "morning"
          and V.parse_action({"op": "hold", "kind": "noreplay", "hours": [2]}).get("error")
          and V.parse_action({"op": "unhold", "id": "noreplay|all"}) == {"op": "unhold", "full": False, "id": "noreplay|all"}
          and V.parse_action({"op": "unhold"}).get("error") and V.parse_action({"op": "unhold", "id": 3}).get("error"),
          "hold / unhold：时长（小时 / 到明早 8 点）、撤销哪一条；范围不看（只有全局）；格式不对的报错", h)
    hp = V.holds_panel({"rows": [{"id": "noreplay|all", "kind": "noreplay", "what": "先不补", "where": "所有对话", "show": "所有对话", "gk": "all",
                                  "until": int(NOW) + 7230, "until_text": "16:00", "left": 7230, "by": "面板", "at": int(NOW),
                                  "undo": {"op": "unhold", "id": "noreplay|all"}}], "n": 1})
    check(hp["n"] == 1 and hp["rows"][0]["left_min"] == 121 and "until" not in hp["rows"][0] and "at" not in hp["rows"][0]
          and hp["rows"][0]["undo"] == {"op": "unhold", "id": "noreplay|all"} and V.holds_panel(None) == {"rows": [], "n": 0}
          and not raw_ids(json.dumps(hp, ensure_ascii=False)),
          "「这一阵」那几行（holds_panel）：去掉时间戳（JSON 里没有 5 位以上的数字），还剩多久写成分钟（往上取整）", hp)
    for op in ("drop", "run_one", "preview", "", "RUN", "delete"):
        check(V.parse_action({"op": op}) == {"error": "不认识的操作"}, f"不认识的 op（{op or '空'}）→「不认识的操作」")
    check(V.parse_action([1]) == {"error": "参数不对（要一个 JSON 对象）"} and V.parse_action(None).get("error"), "不是 JSON 对象 → 报错")
    check(V.parse_action({"op": "run", "full": 1}) == {"op": "run", "full": True} and V.parse_action({"op": "recheck"}) == {"op": "recheck", "full": False},
          "run / recheck：带不带 full")
    check(V.parse_action({"op": "drill", "minutes": 45})["minutes"] == "45" and V.parse_action({"op": "drill"})["minutes"] == ""
          and V.parse_action({"op": "drill", "minutes": [1]}).get("error"), "drill：分钟数（不给 = 默认 30，后端夹范围）；给个列表 → 报错")
    ref = M.ref("u", A)
    check(V.parse_action({"op": "reveal", "refs": [ref]})["refs"] == [ref] and V.parse_action({"op": "reveal", "refs": ref})["refs"] == [ref]
          and V.parse_action({"op": "reveal", "refs": [A]}).get("error") and V.parse_action({"op": "reveal", "refs": []}).get("error")
          and V.parse_action({"op": "reveal"}).get("error"), "reveal：refs 要是编号（g: / u: + 12 个字母）的列表；传号码 / 空的 → 报错")
    check(V.full_opened(0, NOW) and V.full_opened(NOW - 10, NOW, opened=True) and not V.full_opened(NOW - 10, NOW)
          and V.full_opened(NOW - V.FULL_RELOG, NOW), "打开那一下才记日志：页面说刚打开的 / 好久没要过了才算")


# ═════════ F main.py 接线 ═════════
class Bot:
    """假 NapCat（挂得上元事件）：get_login_info / get_recent_contact / 聊天记录"""

    def __init__(self):
        self.calls, self.subs = [], []

    def subscribe(self, ev, h):
        self.subs.append((ev, h))

    def unsubscribe(self, ev, h):
        self.subs = [x for x in self.subs if x != (ev, h)]

    async def call_action(self, action, **params):
        self.calls.append((action, dict(params)))
        if action == "get_login_info":
            return {"user_id": int(SELF), "nickname": "测试鱼"}
        if action == "get_version_info":
            return {"app_name": "NapCat.Onebot", "app_version": "4.8.93"}
        if action == "get_recent_contact":
            return []
        if action in ("get_friend_msg_history", "get_group_msg_history"):
            return {"messages": []}
        return {}

    def n(self, action):
        return len([c for c in self.calls if c[0] == action])


class Plat:
    def __init__(self, pid="napcat"):
        self.pid, self.bot, self.committed = pid, Bot(), []

    def meta(self):
        return SimpleNamespace(name="aiocqhttp", id=self.pid)

    def commit_event(self, e):
        self.committed.append(e)


class MainRT:
    def active_turn(self, umo):
        return None


class Ctx:
    def __init__(self):
        self.conf = {"timezone": "Asia/Shanghai", "admins_id": [ADMIN], "wake_prefix": ["/"],
                     "platform": [{"id": "napcat", "type": "aiocqhttp", "enable": True}]}
        self.agent = SimpleNamespace(_runtimes={"astrbot": MainRT()})
        self.platform_manager = SimpleNamespace(platform_insts=[])
        self.web = []

    def get_config(self, umo=None):
        return copy.deepcopy(self.conf)

    def get_registered_star(self, name):
        return None

    def get_all_stars(self):
        return []

    def register_web_api(self, route, fn, methods, desc=""):
        self.web.append((route, fn, tuple(methods), desc))


class Req:
    def __init__(self, query=None, body=None):
        self.query, self.body = dict(query or {}), body

    async def json(self, default=None):
        return default if self.body is None else self.body


def web(query=None, body=None):
    """装上假的 astrbot.api.web（request 换成这一次的）"""
    return _mod("astrbot.api.web", request=Req(query, body))


PLUGINS = []


async def plugin(conf=None):
    DATA[0] = Path(TMP.name) / f"p{len(PLUGINS) + 1}"
    ctx = Ctx()
    plat = Plat()
    ctx.platform_manager.platform_insts = [plat]
    p = MAIN.FatfishCatchup(ctx, config=dict({"gap_sec": 1, "names": ["小鱼"]} if conf is None else conf))

    async def nap(dt):
        await asyncio.sleep(0)

    p._st_nap = nap
    await p.initialize()
    PLUGINS.append(p)
    return p, plat, ctx


def fill(p):
    """往存档里放一份带号码、带名字的记录（跟纯函数那几节同一份，用这个插件自己的 Masker 打码）"""
    t = build_tracker()
    now = time.time()
    shift = now - NOW  # 换到现在的时间（「几分钟前」照样对）
    for r in t.failed + t.deferred:
        for k in ("t", "failed_at", "at"):
            if k in r:
                r[k] += shift
        if "lines" in r:
            r["lines"] = [[x[0] + shift, x[1]] for x in r["lines"]]
    for o in t.outages:
        for k in ("from", "to", "at"):
            o[k] += shift
        o["units"] = [dict(u, where=N.where_of(u, p.mask)) for u in o["units"]]
    for e in t.owed:
        for k in ("from", "at"):
            if k in e:
                e[k] += shift
    p.tr.outages, p.tr.failed, p.tr.deferred, p.tr.owed = t.outages, t.failed, t.deferred, t.owed


async def sec_f():
    print("\n[F main.py 接线：注册、state / doctor / spend / action]")
    sys.modules.pop("astrbot.api.web", None)
    p0, _plat0, ctx0 = await plugin()
    check(not ctx0.web and not p0._web_ok, "没有 astrbot.api.web（老版本）：一个面板接口都不注册", ctx0.web)
    web()
    _mod("astrbot.core.config")
    _mod("astrbot.core.config.default", VERSION="4.29.4")
    p, plat, ctx = await plugin()
    routes = {r: m for r, _f, m, _d in ctx.web}
    base = f"/{NAME}/"
    check(routes == {base + "state": ("GET",), base + "action": ("POST",), base + "doctor": ("GET",), base + "spend": ("GET",)} and p._web_ok,
          "有 astrbot.api.web：注册 state / doctor / spend（GET）、action（POST）四个", routes)
    fill(p)
    m0 = len(LOG)
    web()
    r = await p.web_state()
    d = r.get("data") or {}
    js = json.dumps(r, ensure_ascii=False)
    check(r.get("status") == "ok" and not raw_ids(js) and not names_in(js) and "raw_" not in js,
          "GET state 默认：没有号码、名字只剩首字、没有 raw_ 字段", (raw_ids(js)[:3], names_in(js)))
    check({"restart", "manual"} <= {o.get("kind") for o in d.get("outages") or []} and d.get("hooked") is True and len(d.get("failed") or []) == 2,
          "GET state：e2e 读的 outages[].kind、hooked、failed 都在", (d.get("hooked"), [o.get("kind") for o in d.get("outages") or []]))
    check(d.get("astrbot") == "4.29.4" and d.get("version") == MAIN.VERSION and d.get("on") is True and d.get("enabled") is True
          and isinstance(d.get("checkup"), dict) and set(d["checkup"]) == {"error", "warn", "info", "ok", "skip"}
          and d.get("brief", {}).get("pending") == 5 and len(d.get("recent") or []) == 2 and d.get("drill", {}).get("max") == MAIN.DRILL_DAILY,
          "GET state：顶栏（插件版本、AstrBot 版本读 astrbot.core.config.default.VERSION）、体检五级（顺手跑过体检）、状态块的数、最近补回的、演习",
          {k: d.get(k) for k in ("astrbot", "version", "on", "brief")})
    check("面板打开了完整号码显示" not in "\n".join(x for _, x in LOG[m0:]), "没开「显示完整号码」：不记那条日志")
    web({"full": "1", "open": "1"})
    rf = await p.web_state()
    fj = json.dumps(rf, ensure_ascii=False)
    df = rf.get("data") or {}
    check(rf.get("status") == "ok" and df.get("full") and df["failed"][0]["who"]["raw_id"] == C and f"群 {G1} {NAMES[C]}" in fj,
          "GET state?full=1：同一条里带原号、全名", df["failed"][0] if df.get("failed") else df)
    lg = [x for _, x in LOG[m0:] if "完整号码" in x]
    check(len(lg) == 1 and lg[0].endswith("面板打开了完整号码显示") and not raw_ids(lg[0]), "打开那一下记一条日志「面板打开了完整号码显示」（不带号码）", lg)
    web({"full": "1"})
    await p.web_state()
    check(len([x for _, x in LOG[m0:] if "完整号码" in x]) == 1, "开着的那 5 分钟里轮询（full=1）不重复记")
    web({"full": "1", "open": "1"})
    await p.web_state()
    check(len([x for _, x in LOG[m0:] if "完整号码" in x]) == 2, "关了再开（open=1）：再记一条")

    # action
    async def act(body, query=None):
        web(query, body)
        return await p.web_action()

    for bad in ({"op": "drop"}, {"op": "run_one"}, {"op": "preview"}, {}):
        x = await act(bad)
        check(x == {"status": "error", "message": "不认识的操作"}, f"action 不认识的 op（{bad.get('op') or '没给'}）→ 报错「不认识的操作」", x)
    x = await act([1, 2])
    check(x.get("status") == "error" and "JSON" in x.get("message", ""), "action 带的不是 JSON 对象 → 报错", x)
    web()
    d = (await p.web_state())["data"]
    ref_u, ref_g = d["failed"][0]["who"]["ref"], d["failed"][0]["g"]["ref"]
    unknown = "u:" + "q" * 12
    m1 = len(LOG)
    x = await act({"op": "reveal", "refs": [ref_u, ref_g, unknown]})
    ids = (x.get("data") or {}).get("ids") or {}
    check(x.get("status") == "ok" and ids == {ref_u: C, ref_g: G1}, "reveal：发出去过的 ref 认得回原号；没发出去过的不认", x)
    check(any("面板打开了完整号码显示" in t for _, t in LOG[m1:]) and not raw_ids("\n".join(t for _, t in LOG[m1:])),
          "reveal 也记一条「面板打开了完整号码显示」（日志里不写号码）")
    x = await act({"op": "reveal", "refs": [C]})
    check(x.get("status") == "error", "reveal 传号码（不是编号）→ 报错", x)
    async with p._lock:  # 正在收集要补的（锁被占着）
        x = await asyncio.wait_for(act({"op": "run"}), 5)
    check(x == {"status": "error", "message": MAIN.RUNNING_TEXT} and MAIN.RUNNING_TEXT == "正在补，等这一次补完",
          "正在补的时候 run → 回「正在补，等这一次补完」（不排队等）", x)
    p.tr.failed = []  # 手动补会连带补模型出错的那几条（这里只看接口：没有要补的，一下就补完）
    x = await asyncio.wait_for(act({"op": "run"}), 30)
    dx = x.get("data") or {}
    check(x.get("status") == "ok" and str(dx.get("last", "")).startswith("手动补一次：补了 0 个对话") and dx.get("msg") == dx.get("last")
          and dx.get("outages") and dx["outages"][0]["kind"] == "manual" and dx.get("brief") and not raw_ids(json.dumps(x, ensure_ascii=False)),
          "run：手动补一次，回新的 state（面板外壳认 outages + brief）+ 这次补了谁（last / msg，打码）", (x.get("status"), dx.get("last")))
    x = await act({"op": "drill", "minutes": "30"})
    dt = x.get("data") or {}
    check(x.get("status") == "ok" and str(dt.get("text", "")).startswith("演习（只读：不补、不发消息、不调模型）：如果最近 30 分钟")
          and dt.get("drill", {}).get("left") == MAIN.DRILL_DAILY - 1 and not plat.committed and dt.get("msg", "").startswith("演习（只读")
          and "\n" not in dt["msg"], "drill：回演习的字（只读、算名额），不派发；msg 是头两行（面板外壳弹一句）", dt)
    n0 = plat.bot.n("get_login_info")
    x = await act({"op": "recheck"})
    dr = x.get("data") or {}
    n1, t1 = plat.bot.n("get_login_info"), p._ck_cache[0]
    x2 = await act({"op": "recheck"})
    t2 = p._ck_cache[0]
    p._ck_fresh_at -= V.RECHECK_EVERY + 1
    await asyncio.sleep(0.01)
    x3 = await act({"op": "recheck"})
    t3 = p._ck_cache[0]
    jr = json.dumps(x, ensure_ascii=False)
    check(x.get("status") == "ok" and dr.get("items") and dr.get("headline") and dr.get("summary") and "at" not in dr and not raw_ids(jr),
          "recheck：重新体检，回 doctor 的数据（带 headline，没有长数字）", list(dr)[:8])
    check(n1 == n0 + 1 and t2 == t1 and t3 > t1 and x2.get("status") == "ok" and x3.get("status") == "ok",
          "recheck：现问一次协议端（get_login_info）；10 秒里再点只给上一次的结果，过了 10 秒才真重查", (n0, n1, t1, t2, t3))
    p.config["enabled"] = False
    x = await act({"op": "run"})
    check(x.get("status") == "error" and "「开启 鱼力max · 掉线补回」关着" in x.get("message", "") and "（先打开「显示高级项」）" in x["message"]
          and "总开关" not in x["message"], "「开启」关着：run 回一句人话（不补），写清去哪打开（它在「显示高级项」里）", x)
    p.config["enabled"] = True
    # doctor / spend
    web()
    x = await p.web_doctor()
    jd = json.dumps(x, ensure_ascii=False)
    check(x.get("status") == "ok" and x["data"].get("items") and x["data"].get("headline") and "peers" in x["data"] and "faq" not in x["data"]
          and not raw_ids(jd) and not names_in(jd), "GET doctor：三.2 的结构 + headline + peers（没有「哪里不对」整张表），没有号码、没有名字", jd[:200])
    p.ledger.record(MAIN.LEDGER_FEATURE, usage={"input_other": BIG, "input_cached": 10, "output": 20}, reserved=False)
    x = await p.web_spend()
    sd = x.get("data") or {}
    js2 = json.dumps(x, ensure_ascii=False)
    check(x.get("status") == "ok" and sd.get("brief", {}).get("off") is True and sd["rows"][0]["today_text"].startswith("1 次") and not raw_ids(js2)
          and f"演习 1 / {MAIN.DRILL_DAILY} 次" in sd["notes"][0], "GET spend：默认不额外调模型；今天补了几次、演习几次（不出现长数字）",
          sd.get("rows", [{}])[0])
    sys.modules.pop("astrbot.api.web", None)
    x = await p.web_state()
    check(x.get("status") == "ok" and not x["data"].get("full"), "拿不到 request（不是面板接口在调）：当没带参数")


# ═════════ G 页面（静态查）═════════
def sec_g():
    print("\n[G 页面（views/panel/index.html + 共用的外壳 fishkit_panel.js，静态查）]")
    html = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    shell_p = ROOT / "views" / "panel" / "fishkit_panel.js"
    shell = shell_p.read_text(encoding="utf-8") if shell_p.is_file() else ""
    both = html + shell
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I)
    js = "\n".join(b for _a, b in scripts)
    ext = re.findall(r"<(?:script|link|img|iframe|source|video|audio|embed|object)\b[^>]*\b(?:src|href|data)\s*=\s*[\"']?(?:https?:)?//", both, re.I)
    check(not ext and not re.search(r"@import|@font-face|url\(\s*[\"']?(?:https?:)?//|fonts\.googleapis|fonts\.gstatic|<link\b", both, re.I),
          "没有外网的 script / link / img / 字体（离线能用，不把管理员的 IP 发出去）", ext[:3])
    srcs = re.findall(r"<script\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", html, re.I)
    check(srcs == ["fishkit_panel.js"] and shell, "index.html 只引同目录的 fishkit_panel.js（相对路径：两个版本都按带 token 的路径发页面）", srcs)
    master = ROOT.parent / "_fishkit" / "panel_shell.js"
    if master.is_file():
        check(master.read_bytes() == shell_p.read_bytes(), "fishkit_panel.js 跟 _fishkit/panel_shell.js 逐字节一样（插件里不改它）")
    else:
        print("  [没测] 旁边没有 _fishkit 主副本（单独的插件仓库里正常）")
    check(not re.search(r"https?://", html), "页面里没有网址（仓库地址由外壳写在页脚，纯文字能复制：沙箱 iframe 里链接打不开新窗口）")
    check(not re.search(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon", both), "不自己发请求：只走 AstrBot 的桥")
    check(not re.search(r"localStorage|sessionStorage|indexedDB|document\.cookie", both), "不用浏览器存储（sandbox iframe 里一碰就抛 SecurityError）")
    check("AstrBotPluginView" in shell and all(f'apiGet("{e}"' in shell for e in ("state", "doctor", "spend")) and 'apiPost("action"' in shell,
          "外壳只用两个版本都有的桥（apiGet / apiPost），state / doctor / spend / action 四个接口都用到")
    check("FishPanel.mount(" in html and 'name: "掉线补回"' in html and 'repo: "github.com/Vegra85/astrbot_plugin_fatfish_catchup"' in html
          and re.search(r"poll:\s*15\b", html) and "isState" in html and "Array.isArray(d.outages) && d.brief" in html,
          "index.html 调 FishPanel.mount：中文名、仓库地址、15 秒轮询、action 回的是新 state（认 outages + brief）")
    check(not re.search(r"data-tab=|哪里不对|>体检<|>花费<|能力卡|tabs:", html) and 'main: { title: "最近补回的"' in html
          and all(f'key: "{k}"' in html for k in ("pending", "outages", "act")) and "debug:" in html,
          "没有页签（体检 / 本插件 / 花费 / 哪里不对都没了）；「最有用的那一块」= 最近补回的；等着补的、最近几次、手动补一次 / 演习是折叠块；排查用放协议端自检")
    check("今天补了 " in html and "等着补的 " in html and "st.brief" in html, "状态块第二行：今天补了几次、等着补的几个（额外调模型那一项外壳按 spend 的 brief 自己加）")
    check("还没补过" in html and "没有等着补的" in html, "空的时候一句话（还没补过 / 没有等着补的），不画一屏的 0")
    ops = set(re.findall(r'op:\s*"([a-z_]+)"', html))
    check(ops and ops <= set(V.OPS) and {"run", "drill"} <= ops, "页面用到的 op 都在后端的白名单里（手动补一次、演习）", sorted(ops))
    bodies = re.findall(r"\{\s*op:[^}]*\}", html)
    keys = set(re.findall(r"(\w+)\s*:", " ".join(bodies)))
    check(bodies and keys <= {"op", "minutes"} and not re.search(r"data-(?:uid|qq|gid|id|ref)=", html)
          and not re.search(r"\.raw_\w+\s*[,}]", " ".join(bodies)), "按钮只传 op / 分钟（full 由外壳自己带）：不带号码（原号只在开了「显示完整号码」时显示，不拿来干活）", keys)
    check(re.search(r'P\.btn\([^)]*"手动补一次"[^;]*\{\s*op:\s*"run"\s*\}[^;]*ask:', html, re.S) and "会真补、真发消息" in html,
          "「手动补一次」先在页面里问一句（会真补、真发消息；插件页没有弹窗权限，用外壳的 ask）")
    check("演习（不发消息、不花钱）" in html and "P.once(" in html and "DRILL_MINS = [15, 30, 60, 120]" in html and 'data-min="' in html
          and 'type="number"' not in html and "onClick: onClick" in html and "op: \"drill\", minutes:" in html,
          "演习：分钟数换成 15 / 30 / 60 / 120 几个按钮（不再是数字框），按钮走外壳的 P.act，结果写在下面；还没补过时最有用的那一块里也直接放着")
    check('plugin: "astrbot_plugin_fatfish_catchup"' in html and re.search(r"holds:\s*\{", html) and "scopes: false" in html
          and 'kind: "noreplay"' in html and "noScope: true" in html and "ask: holdAsk" in html and "left_min" in html
          and "撤销只管之后的" in html and "过后也不再补" in html,
          "「这一阵」（十一.4）：只有全局（scopes: false，不画选群）、按钮「先不补」（先问一句：这段时间没回上的就不补了、撤销只管之后的）；"
          "页脚的「复制直达地址」认插件目录名")
    check("最近几次补回（" in html and "moreKey: \"outage\"" in html and "QQ 连接（NapCat）自检" in html and "被并走放回来" not in html
          and "协议端自检（QQ" not in html,
          "最近几次一次一行（点「详情」看每个对话）；「协议端自检」改叫「QQ 连接（NapCat）自检」；「被并走放回来」换成人话")
    old = re.findall(r"AstrBot\s*配置\s*→|本插件配置|插件的「开启」|总开关|AstrBot\s*面板|重启插件|点「停用」", html)
    check(not old and "「开启 鱼力max · 掉线补回」关着" in html and "先打开「显示高级项」" in html,
          "页面里没有老叫法（「开启」关着写清是哪一项、在「显示高级项」里）", old)
    check("号码和群名默认打码；面板只给 AstrBot 管理员看" in shell and "正在显示完整号码和群名，截图前记得关" in shell
          and "配置：左侧「插件」→「鱼力max · " in shell and "卡片底部的齿轮（插件配置）" in shell and "常见问题：README「常见问题」" in shell, "外壳：页脚那几句、黄条那句")
    check(html.count("<script") == 2 and "</html>" in html.strip()[-10:], "两段 <script>：一段引外壳、一段内联的本插件部分")
    with tempfile.TemporaryDirectory() as td:
        fp = Path(td) / "s0.js"
        fp.write_text(js, encoding="utf-8")
        node, deno = shutil.which("node"), shutil.which("deno")
        if node:
            r = subprocess.run([node, "--check", str(fp)], capture_output=True, text=True)
            check(r.returncode == 0, "内联脚本过 node --check", r.stderr[-400:])
        elif deno:
            chk = Path(td) / "chk.js"
            chk.write_text("try { new Function(Deno.readTextFileSync(Deno.args[0])); } catch (e) { console.error(String(e)); Deno.exit(1); }",
                           encoding="utf-8")
            r = subprocess.run([deno, "run", "--allow-read", str(chk), str(fp)], capture_output=True, text=True)
            check(r.returncode == 0, "内联脚本过语法检查（deno 代替 node --check）", r.stderr[-400:])
        else:
            print("  （没装 node / deno：跳过内联脚本的语法检查；契约检查装了 node 时会查）")


# ═════════ H 文件 ═════════
def sec_h():
    print("\n[H 文件]")
    files = [ROOT / "core" / "view.py", ROOT / "main.py", ROOT / "tests" / "test_panel.py", ROOT / "views" / "panel" / "index.html"]
    bad = [(f.name, m.group(0)) for f in files for m in re.finditer(r"\d{6,}", f.read_text(encoding="utf-8"))]
    check(not bad, "这几个文件里没有 6 位以上的数字", bad[:3])
    src = (ROOT / "core" / "view.py").read_text(encoding="utf-8")
    check(not re.search(r"^\s*(?:import fishkit|from \.\. import fishkit|from \.fk import|from \. import fk|from \.checkup import)", src, re.M),
          "core/view.py 不 import fishkit（Masker 由 main.py 传进来：test_catchup 不会顺带导入它）")


class SaveConf(dict):
    """像 AstrBot 的 AstrBotConfig：save_config() 存一次（这里只数次数）"""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.saved = 0

    def save_config(self):
        self.saved += 1


async def sec_i():
    print("\n[I 面板操控（统一做法十一）：set_conf / conf_ack（只认白名单、按 schema 校验、不重载）；hold / unhold（马上写盘、新实例读得到、"
          "到点的没了）；体检每条有 ref 的都带「去改」]")
    DATA[0] = Path(TMP.name) / f"p{len(PLUGINS) + 1}"
    ctx = Ctx()
    plat = Plat()
    ctx.platform_manager.platform_insts = [plat]
    cfg = SaveConf({"gap_sec": 1, "names": ["小鱼"]})
    web()
    p = MAIN.FatfishCatchup(ctx, config=cfg)

    async def nap(dt):
        await asyncio.sleep(0)

    p._st_nap = nap
    await p.initialize()
    PLUGINS.append(p)
    same_dir = DATA[0]

    def again():
        """重启 / 重载插件：新建一个实例读同一个数据目录（不跑 initialize：只看存档里读出来的）"""
        DATA[0] = same_dir
        return MAIN.FatfishCatchup(ctx, config=dict(cfg))

    async def act(body):
        web(None, body)
        return await p.web_action()

    m0 = len(LOG)
    boot0 = len([t for _, t in LOG if "[掉线补回] v" in t])
    x = await act({"op": "set_conf", "key": "max_convs", "value": 7})
    d = x.get("data") or {}
    check(x.get("status") == "ok" and str(d.get("msg", "")).startswith("改好了：「一次最多补几个对话」10 → 7，马上生效（不用重载插件）")
          and "别点保存" in d["msg"] and d.get("undo") == {"op": "set_conf", "key": "max_convs", "value": 10}
          and cfg["max_convs"] == 7 and cfg.saved == 1 and p._conf()["max_convs"] == 7 and isinstance(d.get("outages"), list) and d.get("brief"),
          "set_conf：白名单里的数字改好了（回执写原来是多少、带撤销），save_config 一次，插件马上按新值算；回的是新的 state", d.get("msg"))
    lg = "\n".join(t for _, t in LOG[m0:])
    check("面板里改了配置「一次最多补几个对话」：10 → 7（save_config，不用重载插件）" in lg and not raw_ids(lg)
          and len([t for _, t in LOG if "[掉线补回] v" in t]) == boot0,
          "审计：日志记了改了什么、原来是什么；插件没重载（开机那一行没再出现）", lg[-300:])
    for body, why in (({"op": "set_conf", "key": "names", "value": "小鱼"}, "不能在面板里改"),
                      ({"op": "set_conf", "key": "notify_admin", "value": True}, "不能在面板里改"),
                      ({"op": "set_conf", "key": "skip_ids", "value": "10001"}, "不能在面板里改"),
                      ({"op": "set_conf", "key": "max_convs", "value": 999}, "要在 1～50 之间"),
                      ({"op": "set_conf", "key": "max_convs", "value": 2.5}, "要填整数"),
                      ({"op": "set_conf", "key": "enabled", "value": "yes"}, "要选开或关"),
                      ({"op": "set_conf", "key": "max_convs", "value": [1]}, "这一项不能这样改"),
                      ({"op": "set_conf", "value": 1}, "没说改哪一项")):
        x = await act(body)
        check(x.get("status") == "error" and why in x.get("message", ""), f"set_conf 出错的（{body.get('key')} = {body.get('value')!r}）：回一句人话「{why}」", x)
    check(cfg["max_convs"] == 7 and cfg.saved == 1 and cfg["names"] == ["小鱼"] and "notify_admin" not in cfg and "skip_ids" not in cfg,
          "出错的那几次都没改配置、没存（名字、号码名单、通知管理员不在白名单）")
    cfg["max_convs"] = 10  # 配置弹窗先开着、后点保存：把面板改的盖回去了
    st = (await p.web_state())["data"]
    co = st.get("conf_overridden") or []
    check(len(co) == 1 and co[0]["key"] == "max_convs" and co[0]["want"] == 7 and co[0]["now"] == 10 and "at" not in co[0],
          "被开着的配置弹窗盖回去：state 的 conf_overridden 列出来（外壳顶上挂一条「再改一次 / 知道了」）", co)
    x = await act({"op": "conf_ack", "key": "max_convs"})
    check(x.get("status") == "ok" and x["data"].get("msg") == "好，这一项不再提示。" and not x["data"].get("conf_overridden"),
          "conf_ack：「知道了」以后不再提示", x.get("data", {}).get("conf_overridden"))
    # 体检的「去改」（十一.2）
    cfg["enabled"] = False
    cfg["max_age_min"] = 99999
    p._ck_cache = None
    web()
    dd = (await p.web_doctor())["data"]
    nogo = [i["id"] for i in dd["items"] if i.get("ref") and not i.get("go")]
    gos = {i["id"]: i["go"] for i in dd["items"] if i.get("go")}
    en, cl = gos.get("core.enabled") or {}, gos.get("conf.clamp.max_age_min") or {}
    links = [g for g in gos.values() if g.get("kind") == "link"]
    jd = json.dumps(dd, ensure_ascii=False)
    check(not nogo and en.get("kind") == "conf" and en.get("type") == "bool" and en.get("value") is False and "显示高级项" in en.get("where", "")
          and cl.get("kind") == "conf" and cl.get("min") == 10 and cl.get("max") == 1440 and cl.get("value") == 1440
          and links and all("hash" in g and "steps" in g for g in links) and not raw_ids(jd),
          "GET doctor：每条有 ref 的都带「去改」—— 关着的「开启」就地一个「打开」按钮，填出范围的数字就地改（框里先放最近的边界值，"
          "JSON 里照样没有长数字），别的给直达地址 + 点法", (nogo, en, cl))
    x = await act({"op": "set_conf", "key": "enabled", "value": True})
    check(x.get("status") == "ok" and cfg["enabled"] is True and p._on(), "体检那条「开启」关着：面板里点一下就开了", x.get("data", {}).get("msg"))
    del cfg["max_age_min"]
    # 「这一阵」：先不补
    m1 = len(LOG)
    x = await act({"op": "hold", "kind": "noreplay", "scope": "*", "hours": 2})
    d = x.get("data") or {}
    rows = (d.get("holds") or {}).get("rows") or []
    check(x.get("status") == "ok" and str(d.get("msg", "")).startswith("好了：所有对话先不补，到 ") and "过后也不再补" in d["msg"]
          and "手动补也先不补" in d["msg"] and d.get("undo") == {"op": "unhold", "id": "noreplay|all"}
          and len(rows) == 1 and rows[0]["where"] == "所有对话" and rows[0]["what"] == "先不补" and rows[0]["left_min"] == 120
          and "until" not in rows[0] and (d.get("hold") or {}).get("on") is True and str(d["hold"].get("why", "")).startswith("面板设了先不补（到 ")
          and not raw_ids(json.dumps(d, ensure_ascii=False)),
          "hold：所有对话先不补 2 小时（回执写到几点、这段时间里本来要补的都不补、带撤销）；「现在临时生效的」列出来，还剩 120 分钟", d.get("msg"))
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    check("noreplay|all" in (raw.get("holds") or {}), "设完马上写盘（不等 3 秒一次的存档循环：设完常常马上就要重启）", raw.get("holds"))
    p2 = again()
    check(p2._hold_now() and p2._hold_why() == p._hold_why() and p2.holds.text().startswith("临时 1 条：所有对话先不补（到 "),
          "设完立刻新建一个实例（重启 / 重载插件）读同一个数据目录：先不补还在", p2.holds.text())
    lg = "\n".join(t for _, t in LOG[m1:])
    check("这一阵：面板设了先不补" in lg and not raw_ids(lg), "设的时候记一行日志（只有「所有对话」和到几点，没有号码）", lg[-200:])
    x = await act({"op": "run"})
    check(x.get("status") == "error" and x.get("message", "").startswith("面板设了先不补（到 ") and "撤销" in x["message"] and not plat.committed,
          "先不补开着：面板的「手动补一次」先拒（说清去哪撤销）", x)
    p._ck_cache = None
    web()
    dd = (await p.web_doctor())["data"]
    hx = [i for i in dd["items"] if i["id"] == "state.hold"]
    check(hx and hx[0]["status"] == "info" and dd["summary"]["warn"] == 0 and dd["summary"]["error"] == 0,
          "体检多一条提示「这一阵有临时设置（到点自己恢复）」（不亮状态条）", hx)
    for body, why in (({"op": "hold", "kind": "nope", "hours": 1}, "不认识的操作"),
                      ({"op": "hold", "kind": "noreplay", "hours": "abc"}, "时长看不懂"),
                      ({"op": "hold", "kind": "noreplay", "hours": 0}, "时长要大于 0"),
                      ({"op": "hold", "kind": "noreplay"}, "要选多久"),
                      ({"op": "hold", "kind": "noreplay", "until": "后天"}, "到几点看不懂"),
                      ({"op": "unhold"}, "没说撤销哪一条")):
        x = await act(body)
        check(x.get("status") == "error" and why in x.get("message", ""), f"{body.get('op')} 出错的（{body}）：回一句人话「{why}」", x)
    x = await act({"op": "hold", "kind": "noreplay", "hours": 1000})
    check(x.get("status") == "ok" and "按最长 72 小时截了" in x["data"]["msg"] and "换掉了原来那条" in x["data"]["msg"]
          and (x["data"].get("holds") or {}).get("n") == 1, "时长夹到 72 小时；再设一次 = 换掉原来那条（不会叠两条）", x["data"]["msg"])
    x = await act({"op": "hold", "kind": "noreplay", "until": "morning"})
    check(x.get("status") == "ok" and ((x["data"].get("holds") or {}).get("rows") or [{}])[0].get("until_text", "").endswith("08:00"),
          "到明早 8 点（按 AstrBot 的时区）", x["data"].get("holds"))
    m2 = len(LOG)
    x = await act({"op": "unhold", "id": "noreplay|all"})
    d = x.get("data") or {}
    # （12-02）早上 8 点以后跑，「到明早 8 点」写成「到明天 08:00」（「到」后面没空格）：前缀只核到「原来到」
    check(x.get("status") == "ok" and str(d.get("msg", "")).startswith("撤销了：所有对话先不补（原来到") and "之后该补的照常补" in d["msg"]
          and not (d.get("holds") or {}).get("rows") and not (d.get("hold") or {}).get("on")
          and "这一阵：面板撤销了「先不补」" in "\n".join(t for _, t in LOG[m2:]),
          "unhold：撤销了（之后该补的照常补，已经不补了的不回头补），记一行日志", d.get("msg"))
    raw = json.loads(p.state_file.read_text(encoding="utf-8"))
    p3 = again()
    check("noreplay|all" not in (raw.get("holds") or {}) and not p3._hold_now(), "撤完也马上写盘：新实例读不到了", raw.get("holds"))
    x = await act({"op": "unhold", "id": "noreplay|all"})
    check(x.get("status") == "ok" and "已经没了" in x["data"]["msg"], "再撤一次：照实说「已经没了」", x["data"]["msg"])
    p.holds.add(MAIN.HOLD_KIND, MAIN.HOLD_GK, hours=1, show=MAIN.HOLD_SHOW, now=time.time() - 7200)  # 两小时前设的一小时：早到点了
    p._save(force=True)
    m3 = len(LOG)
    p4 = again()
    check(not p4._hold_now() and "这一阵：面板设的「先不补」到点了" in "\n".join(t for _, t in LOG[m3:]),
          "到点的：新实例读出来就没了（存的是到几点，重启照算），记一行「到点了」")
    cfg["enabled"] = False
    x = await act({"op": "hold", "kind": "noreplay", "hours": 1})
    check(x.get("status") == "error" and "「开启 鱼力max · 掉线补回」关着" in x.get("message", ""), "「开启」关着：先不补不用设（回一句）", x)
    cfg["enabled"] = True  # p2 / p3 / p4 只建了、没 initialize：没有后台任务，不用关


async def main():
    sec_a()
    sec_b()
    sec_c()
    sec_d()
    sec_e()
    await sec_f()
    sec_g()
    sec_h()
    await sec_i()
    t = "\n".join(m for _, m in LOG)
    leaked = [u for u in NAMES if u in t] + [nm for nm in NAMES.values() if nm in t]
    check(not raw_ids(t) and not leaked, "整个过程的日志里没有号码、没有全名", (raw_ids(t)[:3], leaked[:3]))
    for q in PLUGINS:
        await q.terminate()
    # 只写自己的目录（插件市场规则：插件只写 data/plugin_data/<插件名>/）：每个假 AstrBot 的 data 下只有 plugin_data/<本插件>，盐也在里面
    roots = sorted(x for x in Path(TMP.name).iterdir() if x.is_dir() and (x / "plugin_data").is_dir())
    stray = [f"{x.name}/{y.relative_to(x)}" for x in roots for y in x.iterdir() if y.name != "plugin_data"]
    stray += [f"{x.name}/plugin_data/{y.name}" for x in roots for y in (x / "plugin_data").iterdir() if y.name != MAIN.PLUGIN_NAME]
    salted = [x.name for x in roots if (x / "plugin_data" / MAIN.PLUGIN_NAME / "fishkit_mask_salt.txt").is_file()]
    check(len(roots) == len(PLUGINS) and not stray and len(salted) == len(roots),
          f"装过 {len(PLUGINS)} 次插件：data 下只有 plugin_data/{MAIN.PLUGIN_NAME}（没建 fatfish_common、没往别处写），打码的盐也在本插件目录里",
          (stray[:6], salted, [x.name for x in roots]))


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

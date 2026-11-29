#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""面板（B9：catchup-16 + 统一做法四 + 一.2）的单测（不用装 AstrBot）：python tests/test_panel.py [插件目录 默认上一层]

  A state 默认打码（core/view.py panel_state）：JSON 里 fk.find_raw_ids 为空、测试名字只剩首字（原话、原因里提到的名字也换掉）；
    人 / 群是 人#xxxx / 群#xxxx + ref（12 个字母，Masker.reveal 认得回原号）；full=True 才有 raw_id / raw_name / raw_where；
    e2e G 段读的 outages[].kind、hooked、failed 还在；老单测读的键（status / config / deferred_text / owed_text / checkup…）都在
  B state 的内容：待补表「几点 · 多久以前 · 原因」（catchup-16 按复核缩过的）、全局故障 / 先停了；延后（原因、第一条几点、什么时候延后的）；
    欠着；最近几次每个对话的结局（补了的 units + 没补上的 later）；今天的卡片；体检条（红 / 黄 / 绿 / 还没跑）；能力卡；演习；页脚；safe 兜底
  C doctor_view：三.2 的结构 +「哪里不对」，按 错误 → 警告 → 查不了 → 正常 排，时间戳换成字（没有 5 位以上的数字）
  D spend_view：写着「默认不额外调模型」；真 CostLedger 记的补回轮数、token 今天 / 7 天 / 30 天；没有价格项只显示 token；
    不调模型的几样单列（演习、贴表情、私聊通知管理员）；表头照四.5；token 很多也没有长数字
  E parse_action：op 白名单 run / drill / recheck / reveal，不认识的回「不认识的操作」；drill 的分钟；reveal 的 refs 格式；full_opened
  F main.py 接线（假的 AstrBot）：四个接口只在 find_spec('astrbot.api.web') 有时才注册；state 默认打码、full=1 带原号、
    打开那一下记一条不带号码的日志「面板打开了完整号码显示」（开着的 5 分钟里不重复记，open=1 再记）；顶栏的 AstrBot 版本读
    astrbot.core.config.default.VERSION；action：不认识的 op 报错、reveal 只认发出去过的 ref、正在补的时候 run 回「正在补」、
    run 回新的 state + 这次补了谁、drill 回演习的字、recheck 10 秒里只真查一次；doctor / spend 接口
  G 页面（views/panel/index.html，静态查）：没有外网的 script / link / img / 字体（只有 README、反馈的 <a> 链接）；不用浏览器存储；
    用 window.AstrBotPluginView；等桥 5 秒、15 秒轮询、不在前台暂停、正在填的时候不刷；「显示完整号码」默认关、5 分钟自动关、黄条；
    五个标签页（默认停在总览）；深色主题、表格横向滚动；按钮只传 op / 分钟（不传号码）；内联脚本过语法检查（装了 node / deno 才查）
  H 文件里没有 6 位以上的数字；core/view.py 不 import fishkit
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
CAPS = importlib.import_module("fishpanel.core.caps")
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
ROWS = CAPS.caps_rows({"astrbot": "4.29.4", "busy_probe": "4.29.4:_ACTIVE_AGENT_RUNNERS", "temp_part": True, "web": True,
                       "error_path": "4.29.4", "session_switch": "4.29.4"}, hooked=True)
BIG = 12 * 10 ** 4 + 3456  # 一个 6 位的 token 数（运行时算：文件里不写 6 位以上的数）
REPLAYS = {"calls": 3, "fail": 1, "in": BIG, "hit": 4000, "out": 2000, "est": 0}
SUMMARY = {"error": 1, "warn": 2, "ok": 9, "skip": 1}
FIRST = {"status": "error", "title": "补回停了：查不到会话是不是正在回"}


def state(full=False, **kw):
    args = dict(astrbot="4.29.4", napcat={"napcat": NOW - 30}, hooked=True, full=full, running=False, checkup=SUMMARY,
                checkup_line="体检：1 项错误、2 项警告（发 /补回 体检 看）", first=FIRST, probes=[PROBE], caps_rows=ROWS, replays=REPLAYS,
                inflight=1, drill=V.drill_info(2, 20, 7 * 1440))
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
            "outages", "deferred", "deferred_text", "running", "status", "full", "checkup", "checkup_line", "selftest")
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
    check(sf["failed"][0]["text"] == s["failed"][0]["text"] and "13800" not in fj,
          "full 只多给身份（号码、全名）：原话预览照样打码截短（里面的长数字不放出来）")
    check(json.dumps(sf["config"], ensure_ascii=False) == json.dumps(s["config"], ensure_ascii=False), "配置那一份：full 也一样（不补的号只放在配置里）")


# ═════════ B state 的内容 ═════════
def sec_b():
    print("\n[B state 的内容：待补 / 延后 / 欠着 / 最近几次 / 今天 / 体检条 / 能力卡]")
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
    t = s["today"]
    check(t["replays"]["text"] == "3 轮" and V.kilo(BIG + 6000) in t["replays"]["small"] and "没回上 1 轮" in t["replays"]["small"],
          "今天：补回 N 轮（对话模型；账本 replay 那一行）+ token", t["replays"])
    check(t["queue"]["text"] == "2 / 2 / 2" and "正在补 1 个对话" in t["queue"]["small"] and "模型出错等着补 2 条" in t["queue"]["small"],
          "今天：待补 / 延后 / 欠着（条 / 条 / 笔）+ 正在补几个", t["queue"])
    check(t["last"]["text"] == "AstrBot 重启" and "补了 2 个对话" in t["last"]["small"] and "掉线 2 小时 50 分钟" in t["last"]["small"],
          "今天：最近一次掉线（手动补的那一次不算掉线）", t["last"])
    check(t["meta"]["ok"] and t["meta"]["text"] == "认得出" and t["meta"]["small"] == PROBE, "今天：断线识别 + 协议端自检那一行", t["meta"])
    t2 = V.today_cards(T.Tracker({}), NOW, TZ, replays={}, hooked=False)
    check(t2["replays"]["small"] == "今天还没补过" and t2["last"]["text"] == "还没掉过线" and not t2["meta"]["ok"] and "只能靠重启时的心跳" in t2["meta"]["small"]
          and t2["queue"]["text"] == "0 / 0 / 0", "什么都没有：卡片照样有字（还没补过 / 还没掉过线 / 没挂上元事件）", t2)
    check(s["doctor_bar"] == {"level": "error", "text": "1 项错误、2 项警告：补回停了：查不到会话是不是正在回（点开看）"}, "体检条：有错误 → 红条（点开看）", s["doctor_bar"])
    check(V.doctor_bar({"error": 0, "warn": 2, "ok": 9, "skip": 0}, {"status": "warn", "title": "它的名字没填"}) == {"level": "warn", "text": "2 项警告：它的名字没填（点开看）"}
          and V.doctor_bar({"error": 0, "warn": 0, "ok": 9, "skip": 2}) == {"level": "ok", "text": "体检全过（2 项查不了，不算问题）"}
          and V.doctor_bar(None)["level"] == "unknown", "体检条：只有警告 → 黄条；全过 → 绿条；还没跑 → 灰的")
    check(s["checkup"] == SUMMARY and s["checkup_line"].startswith("体检：") and s["selftest"] == [PROBE], "体检汇总、协议端自检那一行（B8 的键）照旧")
    caps = s["caps"]
    check(caps["probes"] == [PROBE] and any(r["id"] == "caps.busy" and r["ok"] for r in caps["rows"]) and any(r["id"] == "caps.meta" for r in caps["rows"]),
          "能力卡：协议端自检 + 能力行（正在回走哪一路、元事件…）", caps["rows"][:3])
    check(s["drill"] == {"left": 18, "max": 20, "default": 30, "max_min": 9999, "max_text": "最多看「最长补多久以前的」那么久（7 天）"},
          "演习：今天还能几次、分钟范围（JSON 里不出现 5 位以上的数：后端照样按「最长补多久」夹）", s["drill"])
    check(s["footer"] == "号码和群名默认打码；面板只给 AstrBot 管理员看" and s["version"] == VER and s["astrbot"] == "4.29.4" and s["on"] is True
          and s["name"] == "鱼力max · 掉线补回" and s["plugin"] == NAME, "顶栏：名字、版本、AstrBot 版本、总开关；页脚那一句", {k: s[k] for k in ("name", "version", "astrbot", "on")})
    s2 = state(last="手动补一次：补了 1 个对话（私聊 阿*（1 条））")
    check(s2["last"].startswith("手动补一次：补了 1 个对话") and "last" not in s, "手动补完的回执（这次补了谁）单独给（d.last）", s2.get("last"))
    check(V.safe({"a": BIG, "b": 1.23456, "c": f"群 {G1}", "raw_x": f"群 {G1}", "d": [BIG], f"k{G1}": 1, "e": float("nan"), "f": True})
          == {"a": "12.3万", "b": 1.235, "c": "群 [号]", "raw_x": f"群 {G1}", "d": ["12.3万"], "k[号]": 1, "e": None, "f": True},
          "safe 兜底：长数字 → [号]、≥ 1 万的数写成「12.3万」、小数留 3 位、raw_ 开头的原样")
    check(V.count(9999) == "9999" and V.count(BIG) == "12.3万" and V.kilo(0) == "0" and V.kilo(999) == "不到 1 千" and V.kilo(BIG) == "约 123 千",
          "数写给人看：「12.3万」「约 123 千」")
    sb = state(inflight=BIG, checkup_line=f"体检：群 {G1} 有问题")
    check(sb["inflight"] == "12.3万" and sb["checkup_line"] == "体检：群 [号] 有问题" and not raw_ids(json.dumps(sb, ensure_ascii=False)),
          "state 整份过 safe：外面传进来的大数、带号码的字也兜得住", (sb["inflight"], sb["checkup_line"]))


# ═════════ C doctor ═════════
def sec_c():
    print("\n[C doctor_view：三.2 的结构 + 哪里不对]")
    inp = {"version": VER, "astrbot": "4.29.4", "conf": CONFM.parse_conf({}), "raw_conf": {}, "caps": {"error_path": "4.29.4", "temp_part": True},
           "busy_probe": "", "hooked": True, "web": True, "qq": {"configured": ["napcat"], "loaded": [], "ready": True, "booting": False},
           "probes": [], "store": {"loaded_from": "ok"}, "clock": {"label": "北京时间"}, "counts": {}, "sessions": {"checked": 0, "off": []},
           "family": {}, "yields": [], "admins": 0, "wake_words": 0, "now": NOW}
    rep = CK.report(inp, now=NOW)
    d = V.doctor_view(rep, CK.faq_rows(), NOW + 120, TZ)
    js = json.dumps(d, ensure_ascii=False)
    st = [x["status"] for x in d["items"]]
    check(not raw_ids(js) and "at" not in d and d["at_text"] == N.hhmm(NOW, NOW, TZ) and d["ago"] == "2 分钟前",
          "时间戳换成「13:40」「2 分钟前」（JSON 里没有 5 位以上的数字）", (raw_ids(js)[:3], d.get("at_text")))
    rank = {"error": 0, "warn": 1, "skip": 2, "ok": 3}
    check(st == sorted(st, key=lambda x: rank[x]) and st[0] == "error", "按 错误 → 警告 → 查不了 → 正常 排", st)
    check(d["summary"] == rep["summary"] and d["faq"] and d["faq"][0]["id"] == "nothing" and d["plugin"] == NAME and d["version"] == f"v{VER}"
          and all(k in d["items"][0] for k in ("id", "group", "status", "title", "now", "why", "fix", "where", "ref", "scope")),
          "三.2 的结构（summary / items 的十个字段）+「哪里不对」表", list(d)[:12])
    check("at" in rep, "原来那份（指令、日志用的）没被改")


# ═════════ D spend ═════════
def sec_d():
    print("\n[D spend_view：默认不额外调模型；补回轮数、token 今天 / 7 天 / 30 天]")
    led = fk.CostLedger(None, clock=fk.Clock())
    for k, (n, tok) in enumerate([(2, BIG), (1, 3000), (0, 0), (4, 5000)]):
        for _ in range(n):
            led.record(V.FEATURE, usage={"input_other": tok, "input_cached": 100, "output": 50}, reserved=False, now=NOW - k * 3 * DAY)
    led.record(V.FEATURE, usage={"input_other": 10, "input_cached": 0, "output": 0}, reserved=False, ok=False, now=NOW)
    led.record(V.FEATURE, usage={"input_other": 10, "input_cached": 0, "output": 0}, reserved=False, now=NOW - 40 * DAY)  # 30 天以外
    today = led.day(NOW)
    days = {x: led.stats(day=x) for x in V.last_days(today, V.SPEND_DAYS)}
    where = {k: CK.where_plugin(k) for k in ("max_convs", "max_lines", "model_fail", "max_age_min", "react_skipped", "notify_admin")}
    sp = V.spend_view(days, today, quota={"drill": (3, 20), "react": (5, 30, True), "notify": (0, 10, False)}, where=where, now=NOW)
    js = json.dumps(sp, ensure_ascii=False)
    r0 = sp["rows"][0]
    check(sp["head"] == "默认不额外调模型（补回用对话模型回本来就该回的那句）" and "默认不额外调模型" in js, "花费页写着「默认不额外调模型」", sp["head"])
    check(r0["today"].startswith("3 轮 / 不设上限") and r0["model"] == V.CHAT_MODEL and "没回上 1 轮" in r0["fail"] and "不熔断" in r0["fail"],
          "补回那一轮：今天几轮（含没回上的那一轮）/ 不设上限，用的是这个会话的对话模型，不熔断", r0)
    check(r0["tokens"].startswith(V.kilo(2 * BIG + 10)) and r0["usd"] == V.NO_PRICE and not sp["priced"],
          "今天的 token（输入 / 命中缓存 / 输出）；没有价格项 → 只显示 token，不估钱", r0)
    check(r0["d7"].startswith("4 轮") and r0["d30"].startswith("8 轮") and "没回上 1 轮" in r0["d30"], "7 天 / 30 天（30 天以外的不算）", (r0["d7"], r0["d30"]))
    free = sp["rows"][1:]
    check(len(free) == 3 and all(x["free"] and x["usd"] == "—（不花钱）" for x in free) and free[0]["today"] == "3 / 20" and free[1]["today"] == "5 / 30"
          and free[2]["today"] == "关着（默认）", "不调模型的几样单列：演习 / 贴表情（开着：今天几个）/ 私聊通知管理员（关着）", free)
    check(sp["cols"] == ["用途", "用哪个模型", "今天次数 / 上限", "今天 token（输入 / 命中缓存 / 输出）", "估算花费", "7 天", "30 天", "失败 / 熔断"]
          and all(x.get("after") for x in sp["rows"]), "表头照四.5；每个用途一行「到上限以后」", sp["cols"])
    check(not raw_ids(js) and sp["optional"].startswith("可选功能里会额外调模型的：没有") and sp["where"] and "本插件配置" in sp["where"][0]["where"],
          "token 很多也没有长数字；列出哪些可选功能会调模型（没有）、去哪改", raw_ids(js)[:3])
    empty = V.spend_view({}, today, now=NOW)
    check(empty["rows"][0]["d7"] == "没补过" and empty["sub"].startswith("今天还没补过") and empty["rows"][1]["today"] == "0 / 0",
          "账本是空的：照样有字", empty["rows"][0])
    check(V.last_days("2026-11-27", 3) == ["2026-11-27", "2026-11-26", "2026-11-25"] and V.last_days("坏的", 3) == ["坏的"], "最近 n 天的日期")


# ═════════ E parse_action ═════════
def sec_e():
    print("\n[E parse_action：op 白名单]")
    check(V.OPS == ("run", "drill", "recheck", "reveal"), "op 白名单：run / drill / recheck / reveal（单独补 / 放弃 / 预览复核砍掉了）")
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
    check(d.get("astrbot") == "4.29.4" and d.get("version") == MAIN.VERSION and d.get("on") is True and isinstance(d.get("checkup"), dict)
          and d["doctor_bar"]["level"] in ("error", "warn", "ok") and d.get("today") and d.get("caps", {}).get("rows") and d.get("drill", {}).get("max") == MAIN.DRILL_DAILY,
          "GET state：顶栏（插件版本、AstrBot 版本读 astrbot.core.config.default.VERSION）、体检条（顺手跑过体检）、今天、能力卡、演习", {k: d.get(k) for k in ("astrbot", "version", "on")})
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
    check(x.get("status") == "ok" and str(dx.get("last", "")).startswith("手动补一次：补了 0 个对话") and dx.get("outages")
          and dx["outages"][0]["kind"] == "manual" and not raw_ids(json.dumps(x, ensure_ascii=False)),
          "run：手动补一次，回新的 state + 这次补了谁（last，打码）", (x.get("status"), dx.get("last")))
    x = await act({"op": "drill", "minutes": "30"})
    dt = x.get("data") or {}
    check(x.get("status") == "ok" and str(dt.get("text", "")).startswith("演习（只读：不补、不发消息、不调模型）：如果最近 30 分钟")
          and dt.get("drill", {}).get("left") == MAIN.DRILL_DAILY - 1 and not plat.committed, "drill：回演习的字（只读、算名额），不派发", dt)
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
    check(x.get("status") == "ok" and dr.get("items") and dr.get("faq") and dr.get("summary") and "at" not in dr and not raw_ids(jr),
          "recheck：重新体检，回 doctor 的数据（没有长数字）", list(dr)[:8])
    check(n1 == n0 + 1 and t2 == t1 and t3 > t1 and x2.get("status") == "ok" and x3.get("status") == "ok",
          "recheck：现问一次协议端（get_login_info）；10 秒里再点只给上一次的结果，过了 10 秒才真重查", (n0, n1, t1, t2, t3))
    p.config["enabled"] = False
    x = await act({"op": "run"})
    check(x.get("status") == "error" and "总开关关着" in x.get("message", ""), "总开关关着：run 回一句人话（不补）", x)
    p.config["enabled"] = True
    # doctor / spend
    web()
    x = await p.web_doctor()
    jd = json.dumps(x, ensure_ascii=False)
    check(x.get("status") == "ok" and x["data"].get("items") and x["data"].get("faq") and not raw_ids(jd) and not names_in(jd),
          "GET doctor：三.2 的结构 +「哪里不对」，没有号码、没有名字", jd[:200])
    p.ledger.record(MAIN.LEDGER_FEATURE, usage={"input_other": BIG, "input_cached": 10, "output": 20}, reserved=False)
    x = await p.web_spend()
    sd = x.get("data") or {}
    js2 = json.dumps(x, ensure_ascii=False)
    check(x.get("status") == "ok" and sd.get("head") == V.NO_EXTRA and sd["rows"][0]["today"].startswith("1 轮") and not raw_ids(js2)
          and sd["rows"][1]["today"] == f"1 / {MAIN.DRILL_DAILY}", "GET spend：默认不额外调模型；今天补了几轮、演习几次（不出现长数字）", sd.get("rows", [{}])[0])
    sys.modules.pop("astrbot.api.web", None)
    x = await p.web_state()
    check(x.get("status") == "ok" and not x["data"].get("full"), "拿不到 request（不是面板接口在调）：当没带参数")


# ═════════ G 页面（静态查）═════════
def sec_g():
    print("\n[G 页面（views/panel/index.html，静态查）]")
    html = (ROOT / "views" / "panel" / "index.html").read_text(encoding="utf-8")
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.S | re.I)
    js = "\n".join(b for _a, b in scripts)
    ext = re.search(r"<(?:script|link|img|iframe|source|video|audio)\b[^>]*\b(?:src|href)\s*=\s*[\"']?(?:https?:)?//", html, re.I)
    check(not ext and not re.search(r"@import|@font-face|url\(\s*[\"']?(?:https?:)?//|fonts\.googleapis|fonts\.gstatic", html, re.I),
          "没有外网的 script / link / img / 字体（离线能用，不把管理员的 IP 发出去）", ext.group(0) if ext else "")
    urls = re.findall(r"https?://[^\s\"'<>)]+", html)
    anchors = re.findall(r"<a\b[^>]*\bhref=\"(https?://[^\"]+)\"", html)
    check(urls and set(urls) == set(anchors) and all(u.startswith("https://github.com/Vegra85/astrbot_plugin_fatfish_catchup") for u in urls),
          "外网地址只有页脚的 README、反馈两个 <a> 链接（本插件自己的仓库）", urls)
    check(not re.search(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon", js), "不自己发请求：只走 AstrBot 的桥")
    check(not re.search(r"localStorage|sessionStorage|indexedDB|document\.cookie", html), "不用浏览器存储（sandbox iframe 里一碰就抛 SecurityError）")
    check(len(scripts) == 1 and "window.AstrBotPluginView" in js and "window.AstrBotPluginPage" in js and re.search(r"BRIDGE_MS\s*=\s*5000", js)
          and "这个页面要在 AstrBot 的插件页面里打开" in js, "用 window.AstrBotPluginView（别名 AstrBotPluginPage 也认），等桥最多 5 秒，等不到说清楚")
    check(re.search(r"POLL_MS\s*=\s*15000", js) and "visibilityState" in js and "editing()" in js, "15 秒轮询；不在前台暂停；正在填的时候不刷")
    check(re.search(r"FULL_MS\s*=\s*5\s*\*\s*60\s*\*\s*1000", js) and re.search(r'<input type="checkbox" id="full">', html) and "截图前记得关" in html
          and "p.full = 1" in js and "p.open = 1" in js, "「显示完整号码」默认关、不存、5 分钟自动关、黄条；打开那一下带 open=1")
    tabs = re.findall(r'data-tab="(\w+)"', html)
    check(tabs == ["doctor", "home", "mine", "spend", "faq"] and re.search(r'data-tab="home" class="on"', html) and '<section id="tab-home">' in html
          and all(f'<section id="tab-{t}" hidden>' in html for t in ("doctor", "mine", "spend", "faq")),
          "五个标签页（体检 / 总览 / 本插件 / 花费 / 哪里不对），默认停在总览（不记上次停在哪）", tabs)
    check('html[data-theme="dark"]' in html and re.search(r"\.wrap\s*\{\s*overflow-x:auto", html) and "var(--bg)" in html,
          "跟着 html[data-theme=dark] 走、颜色用 CSS 变量；表格外面套横向滚动")
    check(all(f'apiGet("{e}"' in js for e in ("state", "doctor", "spend")) and 'apiPost("action"' in js
          and all(f'op: "{o}"' in js for o in ("run", "drill", "recheck")), "取数走 state / doctor / spend，按钮走 action（run / drill / recheck）")
    posts = re.findall(r"apiPost\(\"action\",\s*([^)]*)\)", js) + re.findall(r"const body = (\{[^}]*\})", js)
    keys = set(re.findall(r"(\w+)\s*:", " ".join(posts))) | set(re.findall(r"body\.(\w+)\s*=", js))
    check(posts and keys == {"op", "minutes", "full"} and not re.search(r"data-(?:uid|qq|gid|id|ref)=", html)
          and not re.search(r"(?:body|p)\.\w*raw", js), "按钮只传 op / 分钟 / full：不带号码（原号只在开了「显示完整号码」时显示，不拿来干活）", keys)
    check("手动补一次" in html and "演习（不发消息、不花钱）" in html and "重新检查" in html and "几点 · 多久以前" in html and "为什么先不补" in html
          and "欠着" in html and "能力卡" in html, "页面上有：手动补一次、演习、重新检查；待补（几点 · 多久以前）、延后（原因）、欠着、能力卡")
    check("号码和群名默认打码；面板只给 AstrBot 管理员看" in html and "github.com/Vegra85/astrbot_plugin_fatfish_catchup/issues" in html,
          "页脚：README、反馈链接，「号码和群名默认打码；面板只给 AstrBot 管理员看」")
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


async def main():
    sec_a()
    sec_b()
    sec_c()
    sec_d()
    sec_e()
    await sec_f()
    sec_g()
    sec_h()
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

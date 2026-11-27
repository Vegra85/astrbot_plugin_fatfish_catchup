#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""存档、open、记账细节、账本的单测（不用装 AstrBot）：python tests/test_store.py [插件目录 默认上一层]

  A 存档（fishkit JsonStore）：Tracker dump → state.json → 读回来一样，带 schema；顶层键跟 v0.1.0 一样（e2e 直接读写）；
    最快 3 秒写一次；存档用 update 并进去，账本那一节留着；每天第一次写之前留一份 .bak；e2e 那种直接改 hb 再写回去照样读得懂
  B v0.1.0 的存档（没有 schema、没有 open）：读得懂，迁移前在 backups 里留了一份原样的；没有 open = 全当有结果了；
    v0.1.0 写盘留下的 state.tmp 清掉
  C 坏档：不是 JSON → 改名 .broken 留着、从空开始（不跑开机补回）、health() 有字；有备份 → 用备份恢复（restored）
  D open（catchup-06）：收到了记进 open、进了模型 / 回出去了 / 被拦下 settle、心跳把两分钟前的 settle、
    存档里还在 open 的下次开机当成要重补的（照样受「补过了」「它后来回过了」「太久以前」管着）、不跑开机补回就丢掉、指令不进 open
  E 记账细节（catchup-15）：补过的 / 它回过谁按「最长补多久」留（3 天时 2.5 天前的还在）；内存里的表都有上限；
    只去掉补够两次的那几行；事件 id（同一事件两次一样、不同事件不一样）；没回上 / 空回的那几轮 600 秒清掉；
    NapCat 补的时候又闪断，一轮补完接着补（有上限）
  F 账本：补回那一轮记一笔（一轮只记一次），stats 里有轮次和 token
  G 时区：跟 AstrBot 的 timezone 走（fk.Clock）
测试里的号码、名字都是编的（5 位以内的数，「阿木」这类）。
"""

import asyncio
import importlib
import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace


class _HideAstrBot:
    """按「没装 AstrBot」测（机器上装了也藏起来：fishkit 导入时会去拿 astrbot.api 的 logger，真 AstrBot 一导入就建 data/）"""

    def find_spec(self, name, path=None, target=None):
        if name == "astrbot" or name.startswith("astrbot."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, _HideAstrBot())
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
FKW = importlib.import_module("core.fk")
fk = FKW.fk
T = importlib.import_module("core.track")
P = importlib.import_module("core.pick")
N = importlib.import_module("core.notes")
RES = []


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:700]}"))
    return bool(cond)


NOW = 1.8e9  # 一个固定的时间戳（不写成长数字）
DAY = 86400
SELF = "99999"
A = "10001"
UMO_A = f"napcat:FriendMessage:{A}"
UNIT_A = f"napcat|private|{A}"
LEGACY = {"hb", "clean", "installed", "seen", "done", "asking", "pending", "failed", "replied", "convs", "outages", "sess_down"}
TMP = tempfile.TemporaryDirectory()
BASE = Path(TMP.name)
_n = [0]


def fresh_dir():
    _n[0] += 1
    d = BASE / f"case{_n[0]}" / "plugin_data" / "astrbot_plugin_fatfish_catchup"
    d.mkdir(parents=True)
    return d


def rec(key, t, uid=A):
    return {"key": key, "keys": [key], "mid": key.partition(":")[2], "pid": "napcat", "scene": "private", "peer": uid, "uid": uid,
            "name": "阿木", "text": "在吗", "t": t, "t_req": t, "unit": f"napcat|private|{uid}", "umo": f"napcat:FriendMessage:{uid}"}


def msg(mid, uid, t, text="在吗"):
    """一条 OneBot 私聊消息（t = 时间戳）"""
    return {"post_type": "message", "message_id": mid, "time": int(t), "user_id": int(uid),
            "sender": {"user_id": int(uid), "nickname": "阿木", "card": "", "role": "member"},
            "message": [{"type": "text", "data": {"text": text}}]}


def sync(store, tr, clean=False):
    """main.py _sync 的做法：update 并进去（不整个替换）"""
    store.data.update(tr.dump(clean=clean))
    store.mark()


print("[A 存档：Tracker → JsonStore → 读回来]")
d = fresh_dir()
path = d / "state.json"
store, info = FKW.open_state(path, clock=fk.Clock())
check(info["from"] == 0 and info["loaded_from"] == "missing" and not info["health"] and not info["restored"],
      "新装：没有存档、从空的开始、体检没话说", info)
check(store.min_interval <= 3.0 and FKW.open_state(d / "other.json", min_interval=10)[0].min_interval <= 3.0,
      "最快 3 秒写一次（给大了也夹到 3：e2e 查被直接关掉时存档里的心跳在一分钟以内）", store.min_interval)
clock = [NOW]
tr = T.Tracker({}, clock=lambda: clock[0])
tr.heard("napcat:1", NOW - 10)
tr.heard("napcat:2", NOW - 5, opened=False)
tr.mark_done(["napcat:3"], NOW - 100)
tr.ask("e1", rec("napcat:4", NOW - 20))
tr.replied[UNIT_A] = NOW - 50
tr.log_outage({"kind": "restart", "from": NOW - 900, "to": NOW - 60, "at": NOW - 30, "units": [], "skipped": {}, "notes": [], "note": ""})
ledger = fk.CostLedger(store, section="ledger", clock=fk.Clock())
sync(store, tr)
check(store.save(force=True) and path.exists(), "写下去了", list(d.iterdir()))
raw = json.loads(path.read_text(encoding="utf-8"))
check(raw.get("schema") == T.SCHEMA == 2, "存档带 schema 版本号 2", raw.get("schema"))
check(LEGACY <= set(raw) and set(raw) - LEGACY == {"schema", "open", "ledger"},
      "顶层键：v0.1.0 那 12 个一个不少（e2e 直接读写 hb / done / outages / failed），只多了 schema、open、ledger", sorted(set(raw) ^ LEGACY))
store2, info2 = FKW.open_state(path, clock=fk.Clock())
tr2 = T.Tracker(store2.data, clock=lambda: NOW + 30)
check(info2["from"] == 2 and not info2["backup"] and info2["loaded_from"] == "ok", "再读：已经是新格式，不迁移、不备份", info2)
check(tr2.prev_hb == tr.hb and tr2.seen == tr.seen and tr2.done == tr.done and tr2.replied == tr.replied and tr2.outages == tr.outages,
      "读回来一样：心跳、收到过、补过、它回过谁、掉线记录", (tr2.prev_hb, tr2.seen, tr2.done))
check([p["key"] for p in tr2.pending] == ["napcat:4"] and tr2.prev_open == {"napcat:1": NOW - 10},
      "上次正在等模型回的 → 被打断的（pending）；收到了还没进模型的 → 上次的 open（指令那条不在里面）", (tr2.pending, tr2.prev_open))
tr.heard("napcat:5", NOW)
ledger.record("replay", usage={"input_other": 10, "input_cached": 0, "output": 5}, reserved=False)
sync(store, tr)
check("ledger" in store.data and store.data["ledger"] is ledger.d and ledger.stats()["by"]["replay"]["calls"] == 1,
      "存档用 update 并进去：账本那一节留着（还是同一份，接着记）", list(store.data))
store.data["别的插件版本留下的键"] = 1
sync(store, tr)
check(store.data.get("别的插件版本留下的键") == 1, "认不出的键也不动（不整个替换）")
store.save(force=True)
baks = store.backups()
check(baks and baks[0]["name"].startswith("state.bak-") and "-v" not in baks[0]["name"],
      "每天第一次写之前把旧的复制成 backups/state.bak-年月日.json", [b["name"] for b in baks])
# e2e 的做法：停掉 AstrBot 以后直接改 state.json 里的 hb 写回去（不是原子写）
raw = json.loads(path.read_text(encoding="utf-8"))
raw["hb"] = NOW - 3 * 3600
path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
tr3 = T.Tracker(FKW.open_state(path)[0].data, clock=lambda: NOW)
check(tr3.prev_hb == NOW - 3 * 3600 and T.should_boot(tr3.prev_hb, tr3.prev_clean, NOW),
      "e2e 直接改 hb 写回去：照样读得懂（3 小时前的心跳、上次没正常关 → 跑开机补回）", (tr3.prev_hb, tr3.prev_clean))
check(T.schema_of({}) == 0 and T.schema_of({"hb": 1.0}) == 1 and T.schema_of({"schema": 2}) == 2 and T.schema_of({"schema": "x"}) == 1
      and T.schema_of(None) == 0, "格式版本：空的 0、没 schema 的是 v0.1.0（1）、写坏了按 1")

print("\n[B v0.1.0 的存档]")
d = fresh_dir()
path = d / "state.json"
v1 = {"hb": NOW - 600, "clean": True, "installed": NOW - 9 * DAY, "seen": {"napcat:11": NOW - 700}, "done": {"napcat:12": [NOW - 800, 1]},
      "asking": [rec("napcat:13", NOW - 650)], "pending": [], "failed": [dict(rec("napcat:14", NOW - 900), why="模型报错")],
      "replied": {UNIT_A: NOW - 640}, "convs": {f"napcat|private|{A}": NOW - 640},
      "outages": [{"kind": "restart", "units": [{"where": "私聊 阿木", "n": 1}], "at": NOW - 5000}],
      "sess_down": {UMO_A: {"since": NOW - 900, "n": 1, "last": NOW - 900}}}
path.write_text(json.dumps(v1, ensure_ascii=False), encoding="utf-8")
(d / "state.tmp").write_text("{", encoding="utf-8")  # v0.1.0 写到一半崩溃留下的
store, info = FKW.open_state(path, clock=fk.Clock())
check(info["from"] == 1 and info["backup"].endswith("-v1.json"), "认出是 v0.1.0 的格式：迁移前先备份一份（state.bak-年月日-v1.json）", info)
bak = d / "backups" / info["backup"]
check(bak.exists() and json.loads(bak.read_text(encoding="utf-8")) == v1, "备份里是迁移前原样的那份（没有 schema）", bak.name)
check(store.data.get("schema") == 2 and store.dirty and all(store.data.get(k) == v for k, v in v1.items()),
      "迁移：只加了 schema，老的键一个没动（降回 v0.1.0 也照样读得懂）", sorted(store.data))
check(not (d / "state.tmp").exists(), "v0.1.0 写盘留下的 state.tmp 清掉了")
tr = T.Tracker(store.data, clock=lambda: NOW)
check(tr.prev_open == {} and tr.take_open() == [] and tr.seen == {"napcat:11": NOW - 700} and isinstance(tr.seen["napcat:11"], float),
      "老存档没有 open：全当有结果了（开机补回不多补）；「收到过」的值还是时间（float）", (tr.prev_open, tr.seen))
check([p["key"] for p in tr.pending] == ["napcat:13"] and tr.failed and tr.tries("napcat:12") == 1 and tr.prev_clean,
      "老存档里的被打断的、没回上的、补过的、正常关的标记都在", (tr.pending, tr.failed, tr.done))
sync(store, tr)
store.save(force=True)
raw = json.loads(path.read_text(encoding="utf-8"))
check(raw.get("schema") == 2 and LEGACY <= set(raw) and "open" in raw, "写回去：新格式，顶层键都在", sorted(raw))
check(T.Tracker({"seen": [], "done": "坏了", "asking": {}, "outages": 3, "sess_down": []}).seen == {},
      "存档里某一节类型写坏了（手改的）：当空的，插件照样起得来")

print("\n[C 坏档]")
d = fresh_dir()
path = d / "state.json"
path.write_text('{"hb": 1, "seen": {', encoding="utf-8")
store, info = FKW.open_state(path, clock=fk.Clock())
broken = list(d.glob("state.broken.*.json"))
check(info["loaded_from"] == "broken" and store.data == {} and broken, "不是 JSON：改名成 state.broken.<秒>-<随机>.json 留着，从空的开始",
      (info, [p.name for p in d.iterdir()]))
check(info["health"] and "从空的开始" in info["health"] and not info["restored"] and not info["readonly"],
      "health() 有字（给体检用）", info["health"])
tr = T.Tracker(store.data, clock=lambda: NOW)
check(tr.prev_hb == 0 and not T.should_boot(tr.prev_hb, tr.prev_clean, NOW), "从空的开始：当第一次装上，不跑开机补回（分不清哪些是故意没回的）")
store.data.update(tr.dump())
store.mark()
check(store.save(force=True) and json.loads(path.read_text(encoding="utf-8")).get("schema") == 2 and broken[0].exists(),
      "之后照常写（坏的那份还留着）")
d = fresh_dir()
path = d / "state.json"
st = fk.JsonStore(path, min_interval=3.0, clock=fk.Clock())
st.data.update(T.Tracker({}, clock=lambda: NOW).dump())
st.save(force=True)
st.save(force=True)  # 第二次写之前，第一次写的那份进了今天的备份
path.write_text("not json at all", encoding="utf-8")
store, info = FKW.open_state(path, clock=fk.Clock())
check(info["restored"] and info["loaded_from"].startswith("backup:") and "备份" in info["health"] and store.data.get("schema") == 2,
      "坏了、有备份：用最近一份好备份恢复（restored：main.py 这次不跑开机补回，备份里的「收到过 / 补过」不全）", info)
check(json.loads(path.read_text(encoding="utf-8")).get("schema") == 2, "恢复以后马上把主文件写回去")
V = importlib.import_module("core.view")
s = V.log_boot("0.2.0", True, NOW - 7200, False, False, 7200, "11:00", restored=True)
check("用的是备份" in s and "不跑开机补回" in s and "/补回 现在" in s and not fk.find_raw_ids(s),
      "开机那一行：存档用了备份 → 写明这次不跑开机补回、要补就 /补回 现在（没有长数字）", s)
check(V.log_boot("0.2.0", True, NOW - 20, True, False, 20, "13:59") == V.log_boot("0.2.0", True, NOW - 20, True, False, 20, "13:59", restored=False)
      and "热重载" in V.log_boot("0.2.0", True, NOW - 20, True, False, 20, "13:59"), "不传 restored：开机那一行跟原来一样（e2e 认的原文不变）")

print("\n[D open：收到了、还没进模型]")
tr = T.Tracker({}, clock=lambda: clock[0])
tr.heard("napcat:21", NOW)
check("napcat:21" in tr.open and "napcat:21" in tr.seen, "收到一条找它的：记进「收到过」，也记进 open")
tr.ask("e21", rec("napcat:21", NOW))
check("napcat:21" not in tr.open and "napcat:21" in tr.seen and "e21" in tr.asking, "进了模型（ask）：不再算 open（改记「正在等模型回」）")
tr.heard("napcat:22", NOW)
tr.ok("e-other", UNIT_A, NOW + 1, keys=["napcat:22"])
check("napcat:22" not in tr.open and tr.replied_after(UNIT_A, NOW), "没进模型、别的插件直接回出去了（after_sent）：也算有结果了")
tr.heard("napcat:23", NOW)
tr.asking["e23"] = rec("napcat:23", NOW)  # 没经过 ask 记上的那种（兜底：drop 自己也 settle）
tr.drop("e23")
check("napcat:23" not in tr.open and "e23" not in tr.asking, "被拦下 / 不知道结果（drop）：有结果了")
tr.heard("napcat:24", NOW)
check(tr.settle_open(NOW + T.OPEN_SETTLE - 1) == 0 and "napcat:24" in tr.open, "收到不到两分钟：还等着")
check(tr.settle_open(NOW + T.OPEN_SETTLE) == 1 and "napcat:24" not in tr.open and "napcat:24" in tr.seen,
      "心跳：两分钟还没进模型也没回出去（多半是被别的插件故意拦了）→ 算有结果了，还算「收到过」")
check(not P.wants_open("/补回") and not P.wants_open("补回 现在", ("/",), ("补回",)) and not P.wants_open("小鱼 在吗", ("/", "小鱼"))
      and P.wants_open("在吗") and not P.wants_open("在吗", command=True) and not P.wants_open("在吗", blocked=True),
      "指令（/补回、指令名开头、唤醒前缀开头、AstrBot 认出来的）、被别的插件拦下默认链路的：不进 open")
tr.heard("napcat:25", NOW, opened=P.wants_open("/补回"))
check("napcat:25" in tr.seen and "napcat:25" not in tr.open, "指令：只记「收到过」，不进 open（不然 e2e D 段重启以后会多一条要重补的）")
tr.heard("napcat:26", NOW)
tr.heard("napcat:26", NOW + 1, opened=False)
check("napcat:26" not in tr.open, "同一条后来认出是指令 / 被拦下：从 open 拿掉")
# 崩了：存档里还在 open 的，下次开机当成要重补的
tr = T.Tracker({}, clock=lambda: NOW - 100)
tr.heard("napcat:101", NOW - 100)
tr.heard("napcat:102", NOW - 90)
tr.ask("e102", rec("napcat:102", NOW - 90))
saved = json.loads(json.dumps(tr.dump()))  # 崩了：没调 terminate，存档里是最后一次勤存的
tr2 = T.Tracker(saved, clock=lambda: NOW)
check(set(tr2.prev_open) == {"napcat:101"} and not tr2.open, "读回来：上次还在 open 的单独放着（这次运行收到的另记）", tr2.prev_open)
pend = tr2.take_pending() + tr2.take_open()
check([r["key"] for r in pend] == ["napcat:102", "napcat:101"] and all(r.get("t") for r in pend) and not tr2.prev_open and tr2.dirty,
      "开机补回：被打断的 + 上次 open 的一起拿走（照 pending 的样子、带时间：算从几点开始看要用）", pend)
check(tr2.take_open() == [] and "open" in tr2.dump() and tr2.dump()["open"] == {}, "拿走了就没了（不会补两遍）")
t_from = min([saved["hb"]] + [float(r["t"]) for r in pend]) - 60
check(t_from <= NOW - 160, "从几点开始看：照样往前看到最早那条前一分钟", t_from)
redo = {k.partition(":")[2] for r in pend for k in r["keys"]}
seen = {k.partition(":")[2] for k in tr2.seen}
h = [msg(101, A, NOW - 100)]
units, sk = P.pick(h, "private", SELF, t_from, NOW, NOW, 7200, seen=seen, redo=redo)
check(len(units) == 1 and units[0]["lines"][0]["mid"] == "101", "收到了、还没进模型就崩了的那条：开机照补（以前当成「在线时收到过」永远不补）", (units, sk))
units, _ = P.pick(h, "private", SELF, t_from, NOW, NOW, 7200, seen=seen, redo=set())
check(not units, "对照：不当成要重补的话，在线时收到过的不补（就是以前漏掉的那种）")
units, sk = P.pick(h, "private", SELF, t_from, NOW, NOW, 7200, seen=seen, redo=redo, done={"101"})
check(not units and sk.get("补过了") == 1, "照样受管：补过了的不补", sk)
units, sk = P.pick(h + [msg(201, SELF, NOW - 50, "在的")], "private", SELF, t_from, NOW, NOW, 7200, seen=seen, redo=redo)
check(not units and sk.get("它后来回过了") == 1, "照样受管：它后来回过了的不补", sk)
units, sk = P.pick(h, "private", SELF, t_from, NOW, NOW, 60, seen=seen, redo=redo)
check(not units and sk.get("太久以前") == 1, "照样受管：太久以前的不补", sk)
tr3 = T.Tracker(saved, clock=lambda: NOW)
tr3.drop_prev_open()
check(tr3.take_open() == [] and tr3.dump()["open"] == {}, "不跑开机补回（热重载 / 秒重启 / 存档用了备份）：上次 open 的丢掉（宁少勿重）")
tr4 = T.Tracker(saved, clock=lambda: NOW)
tr4.ask("again", rec("napcat:101", NOW))
check(tr4.take_open() == [], "上次 open 的那条这次运行又走到了模型那一步（同一条又推过来）：也算有结果了，开机补回不再补它")
tr4 = T.Tracker(saved, clock=lambda: NOW)
tr4.heard("napcat:101", NOW)
check(tr4.take_open() == [] and "napcat:101" in tr4.open, "上次 open 的那条 NapCat 重连后又推过来了：这次运行自己接着走（记进这次的 open），开机补回不拿它")
tr5 = T.Tracker({}, clock=lambda: NOW)
for i in range(T.OPEN_MAX * 2):
    tr5.heard(f"napcat:{i}", NOW + i)
check(len(tr5.open) <= T.OPEN_MAX * 1.2 + 10 and f"napcat:{T.OPEN_MAX * 2 - 1}" in tr5.open and len(tr5.dump()["open"]) <= T.OPEN_MAX,
      f"open 有上限（{T.OPEN_MAX} 条，丢最老的）", len(tr5.open))
check("napcat:101" not in T.Tracker(saved).redo_keys(), "上次 open 的不算进平时的「要重补的」（只给开机补回：别的补回不碰它）")

print("\n[E 记账细节]")
tr = T.Tracker({}, clock=lambda: NOW)
tr.done["napcat:31"] = [NOW - 2.5 * DAY, 1]
tr.done["napcat:32"] = [NOW - 3.5 * DAY, 1]
tr.replied[UNIT_A] = NOW - 2.5 * DAY
tr.replied["napcat|private|20002"] = NOW - 3.5 * DAY
tr.prune(NOW, keep_sec=3 * DAY + 3600, max_age=3 * DAY)
check("napcat:31" in tr.done and UNIT_A in tr.replied, "「最长补多久」= 3 天：2.5 天前补过的、它回过谁都还留着（不然手动补会再补一遍）", (tr.done, tr.replied))
check("napcat:32" not in tr.done and "napcat|private|20002" not in tr.replied, "3.5 天前的（超过 3 天 + 1 小时）清掉")
tr = T.Tracker({}, clock=lambda: NOW)
tr.done["napcat:31"] = [NOW - 2.5 * DAY, 1]
tr.replied[UNIT_A] = NOW - 2.5 * DAY
tr.prune(NOW)
check("napcat:31" not in tr.done and UNIT_A not in tr.replied, "默认（最长补 2 小时）：还是留 2 天", (tr.done, tr.replied))
check(T.keep_for(3 * DAY) == 3 * DAY + 3600 and T.keep_for(7200) == T.DONE_KEEP and T.keep_for("x") == T.DONE_KEEP,
      "留多久 = max(2 天, 最长补多久 + 1 小时)")
tr = T.Tracker({}, clock=lambda: NOW)
for i in range(T.ASKING_MAX * 2):
    tr.ask(f"e{i}", rec(f"napcat:{i}", NOW + i))
    tr.conv(f"napcat|private|{i}", NOW + i)
check(len(tr.asking) <= T.ASKING_MAX * 1.2 + 10 and f"e{T.ASKING_MAX * 2 - 1}" in tr.asking, f"正在等模型回的有上限（{T.ASKING_MAX}）", len(tr.asking))
for i in range(T.CONV_MAX * 2):
    tr.conv(f"napcat|group|{i}", NOW + i)
check(len(tr.convs) <= T.CONV_MAX * 1.2 + 10, f"哪些对话有人说过话：有上限（{T.CONV_MAX}）", len(tr.convs))
for i in range(T.DONE_MAX + 2000):
    tr.mark_done([f"napcat:d{i}"], NOW + i)
check(len(tr.done) <= T.DONE_MAX * 1.2 + 10 and f"napcat:d{T.DONE_MAX + 1999}" in tr.done, f"补过的有上限（{T.DONE_MAX}，丢最老的）", len(tr.done))
for i in range(T.SESS_MAX * 2):
    tr.ask(f"f{i}", dict(rec(f"napcat:f{i}", NOW), umo=f"napcat:FriendMessage:{i}"))
    tr.fail(f"f{i}", "模型报错", NOW + i)
check(len(tr.sess_down) <= T.SESS_MAX * 1.2 + 10, f"出错的会话有上限（{T.SESS_MAX}）", len(tr.sess_down))
check(len(tr.failed) <= T.FAILED_MAX and tr.failed[-1]["key"] == f"napcat:f{T.SESS_MAX * 2 - 1}",
      f"没回上、等着补的有上限（{T.FAILED_MAX}，跟存档里存的一样多，留最近的）", len(tr.failed))
# 只去掉补够两次的那几行
tries = {"napcat:42": 2, "napcat:41": 1}.get
u = {"key": UNIT_A, "lines": [{"mid": "41", "t": 1.0, "text": "第一句", "keys": ["napcat:41"]},
                              {"mid": "42", "t": 2.0, "text": "第二句", "keys": ["napcat:42"]},
                              {"mid": "43", "t": 3.0, "text": "第三句", "keys": ["napcat:43"]}], "first": 1.0, "last": 3.0}
u2, n = P.drop_tried(u, lambda k: tries(k) or 0, T.MAX_TRIES)
check(n == 1 and [ln["text"] for ln in u2["lines"]] == ["第一句", "第三句"] and u2["first"] == 1.0 and u2["last"] == 3.0 and len(u["lines"]) == 3,
      "一个对话里有一行补够了两次：只去掉那一行，别的照补（以前整个对话都不补）", (u2, n))
u3, n3 = P.drop_tried(u, lambda k: 2, T.MAX_TRIES)
check(u3 is None and n3 == 3, "每一行都补够了：这个对话不补")
u4, n4 = P.drop_tried(u, lambda k: 0, T.MAX_TRIES)
check(u4 is u and n4 == 0, "都没补够：原样")
u5, n5 = P.drop_tried(dict(u, lines=[{"mid": "", "t": 1.0, "text": "没 id 的", "keys": []}]), lambda k: 9, T.MAX_TRIES)
check(u5 is not None and n5 == 0, "没有消息 id 的那行不算补够")


# 事件 id
class Ev:
    def __init__(self):
        self.extra = {}

    def get_extra(self, k=None, default=None):
        return self.extra.get(k, default)

    def set_extra(self, k, v):
        self.extra[k] = v


class BadEv:
    def get_extra(self, k=None, default=None):
        return None

    def set_extra(self, k, v):
        raise RuntimeError("extra 坏了")


e1, e2 = Ev(), Ev()
a, b = FKW.eid_of(e1), FKW.eid_of(e1)
check(a == b and len(a) == 32 and e1.extra.get(FKW.EID_KEY) == a, "同一个事件取两次：一样（第一次生成、记在事件上）", (a, b))
check(FKW.eid_of(e2) != a, "不同事件：不一样（不再用 id(event)：对象被回收以后地址会被新事件复用）")
check(FKW.EID_KEY != "fatfish_catchup" and e1.get_extra("fatfish_catchup") is None,
      "记的是另一个键：不会被 fishkit.event_origin 认成补回重放的那条（它只认 fatfish_catchup）")
bad = BadEv()
check(FKW.eid_of(bad) == FKW.eid_of(bad) and FKW.eid_of(bad).startswith("id"), "事件上记不上：退回 id(event)（同一个对象还是一样）")
# 没回上 / 空回的那几轮：600 秒清掉
m = T.TTLMap(cap=5)
m.put("x", True, now=NOW)
m.put("y", "事件", now=NOW + 100)
check(m.prune(NOW + 599, 600) == 0 and "x" in m and m.get("y") == "事件", "不到 600 秒：留着")
check(m.prune(NOW + 600, 600) == 1 and "x" not in m and "y" in m, "600 秒以前放进来的清掉（以前超过 200 条才清）")
check(m.pop("y") == "事件" and m.pop("y") is None and len(m) == 0, "取走就没了")
for i in range(9):
    m.put(f"k{i}", i, now=NOW + i)
check(len(m) == 5 and "k0" not in m and "k8" in m and m.keys()[0] == "k4", "有上限：超了先丢最老的", m.keys())


# NapCat 补的时候又闪断：一轮补完接着补
async def drain_cases():
    out = {}
    box = {"froms": {"napcat": 100.0}}
    ran, paused = [], []

    def take():
        f, box["froms"] = box["froms"], {}
        return f

    async def run(p, f):
        ran.append((p, f))
        if len(ran) == 1:
            box["froms"]["napcat"] = 200.0  # 补第一段的时候 NapCat 又闪断了一次

    async def pause():
        paused.append(len(ran))

    out["n"] = await T.drain(take, run, pause=pause)
    out["ran"], out["paused"], out["left"] = ran, paused, box["froms"]
    box2 = {"froms": {"napcat": 1.0}}
    ran2 = []

    def take2():
        f, box2["froms"] = box2["froms"], {}
        return f

    async def run2(p, f):
        ran2.append(f)
        box2["froms"]["napcat"] = f + 1  # 一直来回闪断

    out["n2"] = await T.drain(take2, run2, max_rounds=3)
    out["ran2"], out["left2"] = ran2, box2["froms"]
    out["n3"] = await T.drain(lambda: {"napcat": 1.0}, run2, closed=lambda: True)
    return out


r = asyncio.run(drain_cases())
check(r["n"] == 2 and r["ran"] == [("napcat", 100.0), ("napcat", 200.0)] and not r["left"],
      "补的时候又来了一段：这一轮补完接着补那一段（以前要等下次断线才补）", r)
check(r["paused"] == [1], "第二轮之前先等一下（让 QQ 把离线消息同步下来）；第一轮不等（go() 已经等过了）", r["paused"])
check(r["n2"] == 3 and r["ran2"] == [1.0, 2.0, 3.0] and r["left2"] == {"napcat": 4.0}, "一直来回闪断：最多补几轮就停，剩下的留着等下次", r)
check(r["n3"] == 0, "关掉了：一轮都不补")

print("\n[F 账本]")
d = fresh_dir()
store, _ = FKW.open_state(d / "state.json", clock=fk.Clock())
ledger = fk.CostLedger(store, section="ledger", clock=fk.Clock())
ev = Ev()
resp = SimpleNamespace(role="assistant", completion_text="好的", usage=SimpleNamespace(input_other=120, input_cached=30, output=40), raw_completion=None)
check(FKW.record_replay(ledger, ev, resp) and not FKW.record_replay(ledger, ev, resp),
      "补回那一轮记一笔；同一轮再来一次 on_llm_response（4.30 会来好几次）不重复记")
s = ledger.stats()
b = s["by"].get("replay") or {}
check(b.get("calls") == 1 and b.get("in") == 120 and b.get("hit") == 30 and b.get("out") == 40 and s["all"]["calls"] == 1,
      "stats 里有补回的轮次和 token（没命中缓存 / 命中缓存 / 输出）", s)
FKW.record_replay(ledger, Ev(), SimpleNamespace(role="err", completion_text="LLM 响应错误", usage=None, raw_completion=None), ok=False)
b = ledger.stats()["by"]["replay"]
check(b["calls"] == 2 and b["fail"] == 1 and b["est"] >= 1, "又一轮（模型报错）：次数 +1、失败 +1；拿不到 usage 按字数估（标了估）", b)
check(not FKW.record_replay(None, Ev(), resp), "没有账本：不记、不出错")
check(store.dirty and "ledger" in store.data and "今天" in ledger.summary(names={"replay": "补回"}), "记了就标脏（存档循环会写下去）；摘要能出", ledger.summary())
store.save(force=True)
again = fk.CostLedger(FKW.open_state(d / "state.json", clock=fk.Clock())[0], section="ledger", clock=fk.Clock())
check(again.stats()["by"]["replay"]["calls"] == 2, "重启以后账还在（落盘）")

print("\n[G 时区：跟 AstrBot 走]")


class Ctx:
    def __init__(self, tz, per=None, agent=False):
        self.tz, self.per = tz, per or {}
        if agent:
            self.agent = object()  # 4.30 才有 context.agent：按会话读

    def get_config(self, umo=None):
        return {"timezone": self.per.get(umo, self.tz) if umo else self.tz}


tokyo = datetime.fromtimestamp(NOW, timezone(timedelta(hours=9))).strftime("%H:%M")
bj = datetime.fromtimestamp(NOW, timezone(timedelta(hours=8))).strftime("%H:%M")
check(N.hhmm(NOW, NOW, fk.Clock(Ctx("Asia/Tokyo")).tz) == tokyo and N.hhmm(NOW, NOW, fk.Clock(Ctx("")).tz) == bj,
      "几点跟 AstrBot 配置的 timezone 走；没配 = 北京时间（不退回服务器的时区）", (tokyo, bj))
check(N.hhmm(NOW, NOW, fk.Clock(Ctx("写错了/没有这个")).tz) == bj, "时区写错了：北京时间")
ctx430 = Ctx("Asia/Shanghai", per={UMO_A: "Asia/Tokyo"}, agent=True)
ctx429 = Ctx("Asia/Shanghai", per={UMO_A: "Asia/Tokyo"})
check(N.hhmm(NOW, NOW, fk.Clock(ctx430, umo=UMO_A).tz) == tokyo and N.hhmm(NOW, NOW, fk.Clock(ctx429, umo=UMO_A).tz) == bj,
      "给模型的那段：4.30 按这个会话生效的配置，4.29.4 读默认配置（跟 AstrBot 给模型的「现在」对得上）")
check(hasattr(N, "resolve_tz") and N.resolve_tz("").utcoffset(None) == timedelta(hours=8), "core/notes.resolve_tz 留着（老代码 / 别处还能用）")

TMP.cleanup()
ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

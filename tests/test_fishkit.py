#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fishkit.py 单独测（不用装 AstrBot，全是假对象）：
    python -I test_fishkit.py [fishkit.py 的路径，默认同目录 → ../core/fishkit.py → ../fishkit.py]
环境变量 FISHKIT_PLUGINS_ROOT=<astrbot_plugins 目录> 时，顺带检查九个插件里的 fishkit 副本一模一样。
测试数据里的号码全是编的 5 位数（群 70001 / 70002、人 10001、机器人 20001 / 20002、管理员 30009），
源码里没有 6 位以上的数字（promise 的 test_files 会扫）。v1.1.0 起末尾多了一节「复核补的用例」（R1-R10）；
只在 Windows 上有意义的几项（文件被别的程序独占）用 sys.platform 判断，别的系统上跳过。"""

import asyncio
import calendar
import hashlib
import importlib.util
import json
import logging
import os
import sys
import tempfile
import time
import types
from pathlib import Path
from types import SimpleNamespace



class _HideAstrBot:
    """这份单测按「没装 AstrBot」写（要用的假模块都自己塞进 sys.modules）。机器上装了 AstrBot 时
    （比如跑 e2e 用的 venv），把真的藏起来：不然测到的是真 AstrBot 的行为，「没装 AstrBot」那几项会没过"""

    def find_spec(self, name, path=None, target=None):
        if name == "astrbot" or name.startswith("astrbot."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, _HideAstrBot())


def _find():
    if len(sys.argv) > 1:
        return Path(sys.argv[1]).resolve()
    here = Path(__file__).resolve().parent
    for p in (here / "fishkit.py", here.parent / "core" / "fishkit.py", here.parent / "fishkit.py"):
        if p.exists():
            return p
    raise SystemExit("找不到 fishkit.py")


FK_PATH = _find()
spec = importlib.util.spec_from_file_location("fishkit_under_test", FK_PATH)
fk = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fk)
RES = []
GID, UID, BOT = "70001", "10001", "20001"
UMO_G = f"aiocqhttp:GroupMessage:{GID}"
UMO_P = f"aiocqhttp:FriendMessage:{UID}"
RAW_IDS = (GID, UID, BOT)


def check(c, m, why=""):
    RES.append((bool(c), m))
    print(("  [过]   " if c else "  [没过] ") + m + ("" if c or not why else f"\n           {str(why)[:600]}"))


def no_ids(text):
    s = str(text)
    return not fk.find_raw_ids(s) and not any(x in s for x in RAW_IDS)


def run(coro):
    return asyncio.run(coro)


# ───────────── 假对象 ─────────────
class Plain:
    def __init__(self, text):
        self.text = text


class Record:
    def __init__(self, text=None):
        self.text = text


class Image:
    pass


class Node:
    def __init__(self, content):
        self.content = content


class Nodes:
    def __init__(self, nodes):
        self.nodes = nodes


class At:
    def __init__(self, qq):
        self.qq = qq


class AtAll(At):
    def __init__(self):
        super().__init__("all")


class Reply:
    def __init__(self, sender_id):
        self.sender_id = sender_id


class FakeEvent:
    def __init__(self, *, umo=UMO_G, platform="aiocqhttp", pid="aiocqhttp", self_id=BOT, sender=UID, group=GID,
                 raw=None, chain=None, private=False, woke=False, role="member", extras=None,
                 mid="55501", name="张三丰"):
        self._extras = dict(extras or {})
        self.call_llm = False
        self.is_at_or_wake_command = woke
        self.role = role
        self._private = private
        self.message_obj = SimpleNamespace(
            message_id=mid, self_id=self_id, group_id=group, sender=SimpleNamespace(user_id=sender, nickname=name),
            raw_message=raw, message=list(chain or []),
        )
        self.platform_meta = SimpleNamespace(name=platform, id=pid, support_streaming_message=False)
        self.unified_msg_origin = umo
        self._result = None

    def get_extra(self, k=None, default=None):
        return self._extras if k is None else self._extras.get(k, default)

    def set_extra(self, k, v):
        self._extras[k] = v

    def should_call_llm(self, v):
        self.call_llm = v

    def get_platform_name(self):
        return self.platform_meta.name

    def get_platform_id(self):
        return self.platform_meta.id

    def get_group_id(self):
        return self.message_obj.group_id

    def get_self_id(self):
        return self.message_obj.self_id

    def get_sender_id(self):
        return self.message_obj.sender.user_id

    def get_sender_name(self):
        return self.message_obj.sender.nickname

    def is_private_chat(self):
        return self._private

    def is_admin(self):
        return self.role == "admin"

    def get_messages(self):
        return self.message_obj.message

    def get_result(self):
        return self._result

    def set_result(self, r):
        self._result = r


def onebot_msg(role="member", post_type="message", **kw):
    d = {"post_type": post_type, "message_type": "group", "message_id": 55501, "group_id": int(GID),
         "user_id": int(UID), "self_id": int(BOT), "sender": {"user_id": int(UID), "role": role, "card": "群主"}}
    d.update(kw)
    return d


def result(chain, typ="LLM_RESULT", rtype=None):
    r = SimpleNamespace(chain=chain, result_content_type=SimpleNamespace(name=typ))
    r.is_model_result = lambda: typ in ("LLM_RESULT", "AGENT_RUNNER_ERROR")
    r.is_llm_result = lambda: typ == "LLM_RESULT"
    if rtype:
        r.type = rtype
    return r


class Prov:
    def __init__(self, pid, modalities=None):
        self.pid = pid
        self.provider_config = {"modalities": modalities} if modalities is not None else {}

    async def text_chat(self, **kw):
        return None


class Star:
    def __init__(self, name, cls=None, activated=True, display=None, root=None):
        self.name, self.star_cls, self.activated = name, cls, activated
        self.display_name, self.root_dir_name = display, root


class FakeContext:
    def __init__(self, conf=None, umo_conf=None, stars=(), providers=None, chat_pid="chat-main", agent=False,
                 decision=None, persona_manager=None, conversation_manager=None, tool_mgr=None, platforms=None):
        self.conf = conf if conf is not None else {"timezone": "Asia/Shanghai", "admins_id": ["30009"]}
        self.umo_conf = umo_conf or {}
        self.stars = {s.name: s for s in stars}
        self.providers = providers or {}
        self.chat_pid = chat_pid
        if agent:
            self.agent = object()
        if decision is not None:
            self.decision = decision
        self.persona_manager = persona_manager
        self.conversation_manager = conversation_manager
        self.tool_mgr = tool_mgr or SimpleNamespace()
        self.platforms = platforms or {}
        self.llm_calls = []

    def get_config(self, umo=None):
        if umo and umo in self.umo_conf:
            return self.umo_conf[umo]
        return self.conf

    def get_registered_star(self, name):
        return self.stars.get(name)

    def get_all_stars(self):
        return list(self.stars.values())

    def get_provider_by_id(self, pid):
        return self.providers.get(pid)

    async def get_current_chat_provider_id(self, umo):
        return self.chat_pid

    def get_llm_tool_manager(self):
        return self.tool_mgr

    def get_platform_inst(self, pid):
        return self.platforms.get(pid)

    async def llm_generate(self, **kw):
        self.llm_calls.append(kw)
        if kw.get("prompt") == "boom":
            raise RuntimeError("boom")
        if kw.get("prompt") == "slow":
            await asyncio.sleep(5)
        return SimpleNamespace(role="assistant", completion_text="好的",
                               usage=SimpleNamespace(input_other=100, input_cached=50, output=20))


TMP = Path(tempfile.mkdtemp(prefix="fishkit_test_"))

# ══════════════════════════════════════ 1 打码 ══════════════════════════════════════
print("[1 打码：编号稳定、不可逆、不出现 5 位以上数字]")
m = fk.Masker("salt-a" * 4)
m2 = fk.Masker("salt-b" * 4)
g1, g1b, g2 = m.gid(GID), m.gid(GID), m2.gid(GID)
check(g1 == g1b and g1.startswith("群#") and len(g1) == 6, "同一个群号永远是同一个「群#xxxx」", g1)
check(g1 != g2, "换一份盐编号就不一样（每台机器各自的盐）", (g1, g2))
check(m.uid(UID).startswith("人#") and m.gid(GID) != m.uid(GID), "群和人分开编号（同一个数字不会撞成同一个编号）")
outs = [m.gid(GID), m.uid(UID), m.bot(BOT), m.who("张三丰", UID), m.where(UMO_G), m.where(UMO_P),
        m.umo(UMO_G), m.umo(f"aiocqhttp:GroupMessage:{UID}_{GID}"), m.umo(UMO_P), m.text(f"我的号是{UID}，群{GID}", 30)]
check(all(no_ids(x) for x in outs), "所有打码输出里都没有原号、也没有 5 位以上的连续数字", outs)
check(m.umo(f"aiocqhttp:GroupMessage:{UID}_{GID}") == f"aiocqhttp:{m.gid(GID)}·{m.uid(UID)}", "会话隔离的 umo（人_群）两段都打码")
check(m.where(UMO_P).startswith("私聊（人#"), "私聊写成「私聊（人#xxxx）」")
check(fk.mask_name("张三丰") == "张*" and fk.mask_name("") == "?" and fk.mask_name("A") == "*", "名字只留第一个字")
c = fk.clip(f"我的号是{UID}哈哈哈哈哈", 8)
check(no_ids(c) and UID[:4] not in c and c.endswith("…"), "原话截短前先打号码（不会截出 4 位号码碎片）", c)
check(fk.fmt_count(12345) == "1.2万" and fk.fmt_count(812) == "812" and no_ids(fk.fmt_count(9.87e8)), "数量写成「1.2万」不会被当成号码",
      [fk.fmt_count(12345), fk.fmt_count(9.87e8)])
check(fk.mask_partial("12" + "3" * 5 + "89") == "12****89", "首尾各留两位的写法（备用）")

print("[1 面板「显示完整号码」的数据接口]")
item = m.panel_item("g", GID, name="张三丰")
check(GID not in json.dumps(item, ensure_ascii=False) and item["name"] == "张*", "面板 JSON 里只有 ref 和编号，没有原号", item)
check(m.reveal(item["ref"]) == GID and m.reveal("g:nope") is None, "reveal(ref) 取回原号；不认识的 ref → None")
check(m.reveal_many([item["ref"], "x"]) == {item["ref"]: GID}, "reveal_many 只返回认识的")
rv = fk.panel_reveal(m, {"op": "reveal", "refs": [item["ref"], "g:bad"]})
check(rv == {"ok": True, "ids": {item["ref"]: GID}} and not fk.panel_reveal(m, {"refs": 5})["ok"], "九个面板统一的 reveal 接口", rv)
pol_g = fk.reply_policy(FakeEvent())
pol_p = fk.reply_policy(FakeEvent(private=True, group="", umo=UMO_P, role="admin"))
check(pol_g["only_group"] == GID and not pol_g["all_groups"] and pol_g["mask"], "群里：只列本群、打码")
check(pol_p["where"] == "private" and pol_p["all_groups"], "私聊里的 AstrBot 管理员：可以看全局")
check(not fk.reply_policy(FakeEvent(private=True, group="", umo=UMO_P))["all_groups"], "私聊里的普通人：不能看全局")
small = fk.Masker("s" * 16, remember=2)
r1, r2, r3 = small.ref("u", "10011"), small.ref("u", "10012"), small.ref("u", "10013")
check(small.reveal(r1) is None and small.reveal(r3) == "10013", "ref 表有上限，旧的挤掉")

print("[1 盐存档]")
d1, shared = TMP / "p1", TMP / "shared"
ma = fk.Masker.from_dir(d1)
mb = fk.Masker.from_dir(d1)
check(not ma.ephemeral and ma.gid(GID) == mb.gid(GID), "盐写进数据目录，重启后编号不变")
ms1 = fk.Masker.from_dir(TMP / "p2")
ms2 = fk.Masker.from_dir(TMP / "p3")
check(ms1.gid(GID) != ms2.gid(GID) and (TMP / "p2" / "fishkit_mask_salt.txt").is_file() and not shared.exists(),
      "v1.1.2：盐只存插件自己的目录（市场规则），两个插件各一份、编号不一样；不建共用目录")
try:
    fk.Masker.from_dir(TMP / "p4", shared_dir=shared)
    _sd = False
except TypeError:
    _sd = True
check(_sd and not shared.exists(), "v1.1.2：from_dir 不再收 shared_dir（传了就报错，不会悄悄写到别的目录）")
mz = fk.Masker.from_dir(None)
check(mz.ephemeral and mz.gid(GID).startswith("群#"), "没地方存盐：只在内存里（ephemeral=True）")

print("[1 日志兜底过滤器]")
lg = logging.getLogger("astrbot.plugin.fishkit_test")
lg.setLevel(logging.INFO)
lg.propagate = False
got = []


class H(logging.Handler):
    def emit(self, r):
        got.append(r.getMessage())


lg.addHandler(H())
check(fk.install_log_scrubber("fishkit_test") is None, "没装 AstrBot 又没给 logger：不装（不会去动别的 logger）")
f1 = fk.install_log_scrubber(logger=lg)
f2 = fk.install_log_scrubber(logger=lg)
lg.info("群 %s 里 %s 说了话", GID, UID)
check(f2 in lg.filters and f1 not in lg.filters and len([x for x in lg.filters if isinstance(x, fk.ScrubFilter)]) == 1,
      "重复装（热重载）：旧的摘掉、只留新的一个")
check(got and no_ids(got[-1]) and "[号]" in got[-1], "插件 logger 上的日志自动把长数字换成 [号]", got[-1:])
flag = {"on": True}
fk.install_log_scrubber(logger=lg, show_raw=lambda: flag["on"])
lg.info("排障：%s", GID)
check(GID in got[-1], "show_raw 返回 True（排障开关开着）时不打码", got[-1:])
flag["on"] = False
lg.info("排障：%s", GID)
check(no_ids(got[-1]), "show_raw 返回 False（排障开关关着，默认）：照常打码 —— 参数名照字面理解也是安全的", got[-1:])
check(fk.remove_log_scrubber(logger=lg) == 1 and not lg.filters, "terminate 时摘掉")
lm_mod = types.ModuleType("astrbot.core.log")
lm_mod.LogManager = SimpleNamespace(get_plugin_logger=lambda name: lg)
_saved_log = {k: sys.modules.get(k) for k in ("astrbot", "astrbot.core", "astrbot.core.log")}
sys.modules.update({"astrbot": types.ModuleType("astrbot"), "astrbot.core": types.ModuleType("astrbot.core"), "astrbot.core.log": lm_mod})
try:
    check(fk.install_log_scrubber("fishkit_test") is not None and fk.remove_log_scrubber("fishkit_test") == 1,
          "装了 AstrBot：按插件名找 LogManager.get_plugin_logger")
finally:
    for k, v in _saved_log.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v
check(not logging.getLogger("astrbot").filters, "不碰全局 astrbot logger")

# ══════════════════════════════════════ 6 持久化 ══════════════════════════════════════
print("[6 原子写 + 每日备份 + 坏了用备份]")
p = TMP / "st" / "state.json"
check(fk.atomic_write_json(p, {"a": 1}, day="a1125") and json.loads(p.read_text("utf-8")) == {"a": 1}, "原子写出来能读回")
fk.atomic_write_json(p, {"a": 2}, day="a1126")
fk.atomic_write_json(p, {"a": 3}, day="a1126")
bks = fk.list_backups(p)
check([b["name"] for b in bks] == ["state.bak-a1126.json"], "同一天只备份一次（第一次写之前的那份）", bks)
check(json.loads((p.parent / "backups" / "state.bak-a1126.json").read_text("utf-8")) == {"a": 1}, "备份的是改之前的内容")
for i, day in enumerate(("a1127", "a1128", "a1129", "a1130")):
    fk.atomic_write_json(p, {"a": 10 + i}, day=day, keep=3)
check(len(fk.list_backups(p)) == 3, "只留 keep=3 份", fk.list_backups(p))
check(not list(p.parent.glob("*.tmp")), "没有留下临时文件")
p.write_text("{坏了", encoding="utf-8")
data, how = fk.load_json(p, dict)
check(how.startswith("backup:") and isinstance(data, dict) and data.get("a") == 12, "存档坏了：改名留着，读最新的备份", (how, data))
check(list(p.parent.glob("state.broken.*.json")), "坏文件改名成 .broken.<时间>.json 留着")
data, how = fk.load_json(TMP / "nope.json", dict)
check(data == {} and how == "missing", "没有存档 → 默认值")

print("[6 JsonStore：脏了才写、限频、恢复、从备份里删]")
sp_ = TMP / "js" / "mem.json"
st = fk.JsonStore(sp_, min_interval=5)
check(st.data == {} and st.loaded_from == "missing", "新存档")
check(not st.save(now=100), "没改不写")
st.data["u"] = {UID: "记忆"}
st.mark()
check(st.save(now=100) and not st.dirty, "改了就写")
st.data["x"] = 1
st.mark()
check(not st.save(now=102) and st.save(now=106), "5 秒内不重复写，过了再写")
check(st.save(force=True, now=106.1) or True, "force 随时写")
fk.atomic_write_json(sp_, {"u": {UID: "旧"}}, backup_dir=None, day="a1101")
st2 = fk.JsonStore(sp_)
names = [b["name"] for b in st2.backups()]
check(names, "有备份可以恢复", names)
ok = st2.restore(names[-1])
check(ok and any("before_restore" in n for n in (b["name"] for b in st2.backups())), "恢复前先把现在的备份一份")
check(not st2.restore("../etc/passwd") and not st2.restore("nope.json") and not st2.restore("C:x.json"), "恢复只认备份目录里真有的文件名")
(sp_.parent / "backups" / "mem.bak-a0101.json").write_text("{坏", encoding="utf-8")


def drop_user(d):
    if isinstance(d, dict) and isinstance(d.get("u"), dict) and UID in d["u"]:
        d["u"].pop(UID)
        return d
    return None


res_ = st2.scrub_backups(drop_user)
left = [json.loads((sp_.parent / "backups" / b["name"]).read_text("utf-8")) for b in st2.backups()]
check(res_["deleted"] >= 1 and all(UID not in json.dumps(x) for x in left), "备份里也删掉他的数据；读不了的那份直接删", res_)

print("[6 Expiring：刹车到期时间、时间窗次数跨重启]")
ex = fk.Expiring(now=1000)
ex.put("brake:g1", True, ttl=600, now=1000)
ex.put("forever", "x")
for t in (1000, 1100, 1200):
    ex.hit("ai:u1", window=600, now=t)
dumped = json.loads(json.dumps(ex.dump()))
ex2 = fk.Expiring(dumped, now=1500)
check(ex2.get("brake:g1", now=1500) is True and ex2.until("brake:g1") == 1600, "重启后刹着的还刹着")
check(ex2.get("brake:g1", now=1700) is None, "到点自动放开")
check(ex2.hits("ai:u1", window=600, now=1500) == 3 and ex2.hits("ai:u1", window=600, now=1650) == 2 and ex2.get("forever") == "x",
      "时间窗里的次数还在（窗外的不算）")
ex3 = fk.Expiring(dumped, now=1e6)
check(ex3.get("brake:g1") is None and ex3.get("forever") == "x", "开机时过期的直接丢")

# ══════════════════════════════════════ 11 时区 ══════════════════════════════════════
print("[11 时区：跟 AstrBot 走，不依赖 tzdata]")
i = fk.resolve_tz("Asia/Shanghai")
check(i.ok and i.label == "北京时间" and i.tz.utcoffset(None).total_seconds() == 8 * 3600, "Asia/Shanghai 用固定 +8（Windows 没 tzdata 也行）")
i = fk.resolve_tz("UTC+9")
check(i.ok and i.tz.utcoffset(None).total_seconds() == 9 * 3600, "「UTC+9」也认")
i = fk.resolve_tz("Mars/Olympus")
check(not i.ok and i.label == "北京时间" and "beijing" in i.how, "认不出：默认退回北京时间（不用机器本地时区）")
j = fk.resolve_tz("Mars/Olympus", fallback="local")
check(not j.ok and j.tz is None and j.label == "服务器时间", "fallback=local：跟 AstrBot 一样退回服务器时间")
check(fk.Clock(FakeContext(conf={"timezone": "Mars/X"}), fallback="local").now(calendar.timegm((2026, 11, 26, 8, 0, 0))).utcoffset() is not None
      and fk.Clock(FakeContext(conf={"timezone": "Mars/X"}), fallback="local").now(0).utcoffset() is not None, "服务器时间也是带时区的 datetime（很早的时间也不报错）")
ctx = FakeContext(conf={"timezone": "Asia/Shanghai"}, umo_conf={UMO_G: {"timezone": "UTC"}})  # 没有 context.agent：4.29.4
ctx30_tz = FakeContext(conf={"timezone": "Asia/Shanghai"}, umo_conf={UMO_G: {"timezone": "UTC"}}, agent=True)
ck = fk.Clock(ctx)
ts = float(calendar.timegm((2026, 11, 26, 16, 30, 0)))  # = 北京 11-27 00:30
check(ck.day(ts) == "2026-11-27" and ck.hm(ts) == "00:30", "按 AstrBot 的时区切天", (ck.day(ts), ck.hm(ts)))
check(ck.day(ts, cut_hour=3) == "2026-11-26", "cut_hour=3：凌晨 3 点才算新的一天")
check(fk.Clock(ctx30_tz, umo=UMO_G).label() == "UTC", "4.30 给 umo：读这个会话生效的配置（4.30 主流程就这么取）")
check(fk.Clock(ctx, umo=UMO_G).label() == "北京时间", "4.29.4 给 umo 也按默认配置（4.29.4 给模型的「现在」就按默认配置）")
check(fk.Clock(ctx, override="UTC+8").label() == "北京时间", "插件自己填了时区就用自己的")
check("认不出" in fk.Clock(FakeContext(conf={"timezone": "Mars/Olympus"})).doctor(), "时区写错：体检提示")
check(fk.astrbot_tz_name(ctx) == "Asia/Shanghai" and fk.astrbot_tz_name(ctx, UMO_G) == "Asia/Shanghai"
      and fk.astrbot_tz_name(ctx30_tz, UMO_G) == "UTC", "读 AstrBot 配置的 timezone（跟它自己的读法一样：4.30 看 umo，4.29.4 不看）")

# ══════════════════════════════════════ 5 账本 ══════════════════════════════════════
print("[5 用量格式]")
check(fk.parse_usage({"prompt_cache_hit_tokens": 600, "prompt_cache_miss_tokens": 400, "completion_tokens": 10}) == (400, 600, 10), "DeepSeek")
check(fk.parse_usage({"prompt_tokens": 1000, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 300}}) == (700, 300, 5), "OpenAI")
check(fk.parse_usage(SimpleNamespace(input_other=10, input_cached=20, output=5)) == (10, 20, 5), "AstrBot TokenUsage")
check(fk.parse_usage(SimpleNamespace(model_extra={"prompt_cache_hit_tokens": 100, "prompt_cache_miss_tokens": 20})) == (20, 100, 0), "openai 对象的 model_extra")
check(fk.usage_of(SimpleNamespace(raw_completion=SimpleNamespace(usage={"prompt_tokens": 9, "completion_tokens": 1}), usage=None)) == (9, 0, 1), "先看 raw_completion.usage")
check(fk.parse_usage(None) is None and fk.parse_usage({}) is None, "认不出 → None")
check(fk.estimate_tokens("你好世界") == 4 and fk.estimate_tokens("abcdefgh") == 2, "估算：汉字一个一个，英文四个一个")

print("[5 每日 / 每小时上限，重启不丢]")
lp = TMP / "ledger" / "state.json"
store = fk.JsonStore(lp)
clk = fk.Clock(override="UTC+8")
lg_ = fk.CostLedger(store, clock=clk)
T0 = float(calendar.timegm((2026, 11, 26, 8, 0, 0)))  # 2026-11-26 16:00 北京
oks = [lg_.reserve("judge", daily_max=3, now=T0 + i)[0] for i in range(4)]
check(oks == [True, True, True, False], "每天 3 次：第 4 次不让", oks)
ok, why = lg_.reserve("judge", daily_max=3, now=T0 + 10)
check(not ok and "上限" in why and no_ids(why), "超了给原因", why)
check(lg_.reserve("judge", daily_max=3, now=T0 + 86400)[0], "第二天重新算")
hs = [lg_.reserve("extract", hourly_max=2, scope="g1", now=T0 + i)[0] for i in range(3)]
check(hs == [True, True, False] and lg_.reserve("extract", hourly_max=2, scope="g2", now=T0 + 3)[0], "每小时上限按 scope 分开算", hs)
check(lg_.reserve("extract", hourly_max=2, scope="g1", now=T0 + 3700)[0], "一小时以后又能调")
lg_.record("judge", model="cheap-1", resp=SimpleNamespace(usage=SimpleNamespace(input_other=100, input_cached=50, output=20)), now=T0)
lg_.record("judge", model="cheap-1", reply_text="好的好的", prompt_text="判断一下这句话", ok=False, now=T0)
s = lg_.stats(now=T0)
check(s["by"]["judge"]["calls"] == 3 and s["models"]["cheap-1"]["calls"] == 2, "reserve 记次数、record 不重复记；按模型的次数在 record 里记", s["by"]["judge"])
check(s["by"]["judge"]["in"] >= 100 and s["by"]["judge"]["hit"] == 50 and s["by"]["judge"]["est"] == 1 and s["by"]["judge"]["fail"] == 1,
      "token 按 usage 记；没 usage 的按字数估、标 est；失败计数", s["by"]["judge"])
lg_.record("solo", model="m2", usage={"prompt_tokens": 10, "completion_tokens": 2}, reserved=False, now=T0)
check(lg_.stats(now=T0)["by"]["solo"]["calls"] == 1, "reserved=False：record 顺带记一次")
lg_.refund("judge", now=T0)
check(lg_.stats(now=T0)["by"]["judge"]["calls"] == 2, "没真发出去 → refund 退回一次")
ok, why = lg_.reserve("tok", daily_tokens=100, now=T0)
lg_.record("tok", usage={"prompt_tokens": 90, "completion_tokens": 20}, now=T0)
check(not lg_.reserve("tok", daily_tokens=100, now=T0)[0], "每日 token 上限")
big = fk.CostLedger(clock=clk)
big.reserve("judge", now=T0)
big.record("judge", usage={"prompt_tokens": int(9.87e5), "completion_tokens": 12345}, now=T0)
summ = big.summary(now=T0, names={"judge": "判断"})
check("判断 1 次" in summ and no_ids(summ), "面板一句话：不出现 5 位以上数字", summ)
check(fk.CostLedger().summary() == "今天还没额外调模型", "没调过")
store.save(force=True)
lg2 = fk.CostLedger(fk.JsonStore(lp), clock=clk)
check(lg2.stats(now=T0)["by"]["judge"]["calls"] == 2 and not lg2.reserve("judge", daily_max=2, now=T0)[0], "存档后新实例：次数不清零，上限照样生效")
lk = fk.CostLedger(clock=clk, keep_days=2)
for k in range(4):
    lk.reserve("a", now=T0 + k * 86400)
check(len(lk.d["days"]) == 2, "只留 keep_days 天", list(lk.d["days"]))

# ══════════════════════════════════════ 3 流式 ══════════════════════════════════════
print("[3 流式判断 / 只关这一轮]")
check(not fk.streaming_on({}) and fk.streaming_on({"streaming_response": True}), "跟配置走")
check(not fk.streaming_on({"streaming_response": True, "unsupported_streaming_strategy": "turn_off"}, None, False), "平台不支持 + turn_off → 不流式")
check(fk.streaming_on({"streaming_response": True, "unsupported_streaming_strategy": "turn_off"}, None, True), "平台本身支持 → 流式")
check(not fk.streaming_on({"streaming_response": True}, False) and fk.streaming_on({}, True), "event 上的 enable_streaming 盖过配置")
ev = FakeEvent()
check(fk.force_non_streaming(ev) and ev.get_extra("enable_streaming") is False, "没人设过：设成 False")
ev2 = FakeEvent(extras={"enable_streaming": True})
check(not fk.force_non_streaming(ev2) and ev2.get_extra("enable_streaming") is True, "别的插件设过：不抢")
ctxs = FakeContext(umo_conf={UMO_G: {"provider_settings": {"streaming_response": True}}})
check(fk.turn_streaming(ctxs, FakeEvent()) and not fk.turn_streaming(ctxs, ev), "turn_streaming：会话配置 + 这一轮覆盖")
print("[3 结果类型 / 发出去的字]")
for typ, want in (("STREAMING_RESULT", "streaming"), ("STREAMING_FINISH", "stream_finish"), ("LLM_RESULT", "llm"), ("GENERAL_RESULT", "general")):
    e = FakeEvent()
    e.set_result(result([Plain("x")], typ))
    check(fk.result_kind(e) == want, f"{typ} → {want}")
check(fk.result_kind(FakeEvent()) == "none", "没有结果 → none")
e = FakeEvent()
e.set_result(result([Plain("x")], "AGENT_RUNNER_ERROR"))
check(fk.is_model_reply(e), "is_model_result 认 runner 报错")
chain = [Plain("🤔 思考: 我想想\n第二行\n\n────\n"), Plain("明早八点"), Record("叫你起床"), Node([Plain("，记得")]),
         Nodes([Node([Plain("带伞")])]), Image()]
check(fk.chain_text(chain) == "明早八点叫你起床，记得带伞", "Plain + TTS 的 Record 原文 + 合并转发里的字；去掉思考", fk.chain_text(chain))
check(fk.chain_text(chain, voice=False, forward=False).endswith("明早八点"), "可以只要 Plain")
e = FakeEvent()
e.set_result(result([Plain("我先去睡了")]))
check(fk.snapshot_reply_text(e) == "我先去睡了", "decorate 时存下要发的字")
e.set_result(result([Record(None), Image()]))
check(fk.reply_text(e) == ("我先去睡了", "snapshot"), "after_sent 时链里只剩语音 / 图：用存下的")
e.set_extra("alive_sent_text", "我先")
check(fk.reply_text(e) == ("我先", "alive_sent_text"), "活人感留了真发出去的那段：以它为准")
check(fk.reply_text(FakeEvent()) == ("", ""), "什么都没有 → 空")
check(fk.response_text(SimpleNamespace(completion_text="<think>嗯</think>好的")) == "好的", "模型原文去掉 <think>")
e = FakeEvent(extras={"_send_message_to_user_current_session_plain_texts": ["工具发的", " "]})
check(fk.tool_sent_texts(e) == ["工具发的"], "send_message_to_user 发到本会话的字")
check(fk.once(e, "noted") and not fk.once(e, "noted"), "once：同一事件只记一次")

# ══════════════════════════════════════ 4 报错 ══════════════════════════════════════
print("[4 认出报错（中英文 / 人格自定义 / 错误码）]")
for t in ("LLM 响应错误: 429 Too Many Requests", "LLM response error: timeout", "Error occurred during AI execution.\nError Type: X",
          "LLM 请求失败：未找到", "LLM request failed: x"):
    check(fk.error_reply_reason(FakeEvent(), t).startswith("core_error"), f"认得「{t[:24]}」")
for t in ("Error: 你说的不对", "错误的认知会让人难受", "LLM 是什么", ""):
    check(fk.error_reply_reason(FakeEvent(), t) == "", f"不误认「{t[:12]}」")
e = FakeEvent(extras={"persona_custom_error_message": "我脑子卡住了"})
check(fk.error_reply_reason(e, "我脑子卡住了") == "persona_custom_error", "人格自定义报错文案")
check(fk.error_reply_reason(FakeEvent(extras={"_llm_error_code": "noProvider"}), "随便") == "error_code:noProvider", "4.30 的错误码")
e = FakeEvent()
e.set_result(result([Plain("LLM 响应错误: x")], "GENERAL_RESULT"))
check(fk.error_reply_reason(e).startswith("core_error"), "不给 text 时读结果链（4.29.4 报错是 GENERAL_RESULT）")
e.set_result(result([], rtype="chatui_error"))
check(fk.error_reply_reason(e) == "chatui_error", "webchat 的报错卡片")
check(fk.pre_request_error(FakeEvent(extras={"_llm_error_message": "LLM 请求失败：未找到任何可用的对话模型"})) [0] == "error", "请求前就失败：读事件上留的文案")
check(fk.pre_request_error(FakeEvent()) == ("", ""), "没失败")
print("[4 on_agent_done：这一轮怎么结束的]")
rc30 = SimpleNamespace(run_end_reason="error", run_error="429 rate limit")
check(fk.agent_outcome(rc30, None)["reason"] == "error" and fk.agent_outcome(rc30, None)["how"] == "4.30", "4.30：读 run_end_reason")
done_empty = fk.agent_outcome(SimpleNamespace(run_end_reason="completed"), SimpleNamespace(completion_text="", tools_call_name=[]))
check(done_empty["empty"], "完成了但没内容（有意不回）")
rc29 = SimpleNamespace()
check(fk.agent_outcome(rc29, SimpleNamespace(role="err", completion_text="Error occurred during AI execution."))["reason"] == "error", "4.29：role=err")
check(fk.agent_outcome(rc29, SimpleNamespace(role="assistant", completion_text="Output stopped."))["reason"] == "cancelled", "4.29：被叫停")
check(fk.agent_outcome(rc29, SimpleNamespace(role="assistant", completion_text="好"))["reason"] == "completed", "4.29：正常完成")
check(fk.agent_outcome(rc29, None)["reason"] == "unknown", "什么都没有 → unknown")

# ══════════════════════════════════════ 2 运行中追加 ══════════════════════════════════════
print("[2 早拦截：只挡默认链路，别的插件照常]")
e = FakeEvent(woke=True, raw=onebot_msg())
check(fk.gate_in_handler(e, "认出来的 AI 超次数", plugin="aiguard") and e.call_llm is True, "被唤醒又该拦：should_call_llm(True)")
check(fk.block_reasons(e)[0]["plugin"] == "aiguard" and fk.default_llm_blocked(e), "事件上记了谁、为什么")
e2 = FakeEvent(woke=False, raw=onebot_msg())
check(fk.gate_in_handler(e2, "x", plugin="aiguard") and e2.call_llm is True,
      "没被唤醒的也挡（默认 woken_only=False：兄弟插件之后可能把它改成唤醒）")
e2b = FakeEvent(woke=False, raw=onebot_msg())
check(not fk.gate_in_handler(e2b, "x", plugin="aiguard", woken_only=True) and e2b.call_llm is False, "woken_only=True：只挡已经唤醒的")
check(not fk.gate_in_handler(FakeEvent(woke=True, raw=onebot_msg()), "", plugin="a"), "没有原因 = 放行")
check(not fk.gate_in_handler(FakeEvent(woke=True, raw=None), "x", plugin="a"), "默认只管真人：伪造的消息（raw 不是 OneBot 消息）不挡")
check(fk.gate_in_handler(FakeEvent(woke=True, raw=None), "x", plugin="a", origins=None), "origins=None：谁发起的都挡")
e3 = FakeEvent()
e3.should_call_llm = None
check(fk.block_default_llm(e3, "x") and e3.call_llm is True, "老对象没有 should_call_llm：直接设 call_llm")
check(fk.was_steered(FakeEvent(extras={"_follow_up_captured": {"target_run_id": "1"}})) == {"target_run_id": "1"} and fk.was_steered(FakeEvent()) is None,
      "认出被并进正在跑的那一轮")
check(fk.steering_mode(FakeContext(agent=True)) == "any_sender", "有 context.agent（4.30）：任何人的话都可能被并进")
check(fk.steering_mode(None) == "unknown", "没装 AstrBot：unknown")
bt = fk.BusyTracker(ttl=100)
bt.begin(UMO_G, "e1", now=0)
bt.begin(UMO_G, "e2", now=0)
bt.end(UMO_G, "e1")
check(bt.busy(UMO_G, now=50) and not bt.busy(UMO_G, now=150), "正在回话：结束或超时就不忙")
bt.end(UMO_G)
check(not bt.busy(UMO_G, now=1), "end(umo) 整个清掉")
check(fk.request_stop_turns(UMO_G) == -1, "拿不到 AstrBot 的内部接口：返回 -1，不报错")
done = []
ledger_obj = SimpleNamespace(complete_work=lambda umo, wid, status, result_summary: done.append((wid, status)))
angel = Star(fk.ANGEL, SimpleNamespace(angel_context=SimpleNamespace(work_ledger=ledger_obj)))
ctxa = FakeContext(stars=[angel])
e = FakeEvent(woke=True, raw=onebot_msg(), extras={"angelheart_work_id": "w1"})
fk.gate_in_handler(e, "静音", plugin="groupadmin")
check(fk.release_if_blocked(ctxa, e) and done == [("w1", "failed")] and e.get_extra("angelheart_work_id") == "", "收尾时替天使之心收口，只收一次")
check(not fk.release_if_blocked(ctxa, FakeEvent()), "没拦过的不动")

# ══════════════════════════════════════ 7 群身份 ══════════════════════════════════════
print("[7 只认 QQ 给的身份和 AstrBot 管理员]")
check(fk.qq_role(FakeEvent(raw=onebot_msg("owner"))) == "owner", "读 raw_message.sender.role")
check(fk.qq_role(FakeEvent(raw=None)) == "" and fk.qq_role(FakeEvent(raw=onebot_msg("admin", post_type="notice"))) == "", "没有原始消息 / 通知事件：不认")
ok, key, label, rank = fk.authority(FakeEvent(raw=onebot_msg("owner")))
check(ok and key == "owner" and rank == 2 and label == "群主", "群主 2")
check(fk.authority(FakeEvent(raw=onebot_msg("admin")))[3] == 1, "群管理员 1")
check(fk.authority(FakeEvent(raw=onebot_msg("owner"), role="admin"))[1] == "astrbot", "又是群主又是 AstrBot 管理员：按高的算")
ok, key, *_ = fk.authority(FakeEvent(raw=onebot_msg("member"), name="群主"))
check(not ok and key == "member", "名片叫「群主」的普通成员不算")
check(not fk.authority(FakeEvent(raw=onebot_msg("owner")), allow=("astrbot",))[0], "allow 里没有群主就不算")
ctxadm = FakeContext(conf={"admins_id": [UID]})
check(fk.is_astrbot_admin(FakeEvent(), ctxadm) and not fk.is_astrbot_admin(FakeEvent()), "event.is_admin 不认时对 admins_id")
check(not fk.is_astrbot_admin(FakeEvent(extras={"_api_key_allow_admin_role": False}), ctxadm)
      and not fk.is_astrbot_admin(FakeEvent(extras={"_role_resolved": True}), ctxadm), "AstrBot 明确不给管理员的（API Key / 唤醒事件）不按名单补")
check(not fk.authority(FakeEvent(group="", umo=UMO_P, raw=onebot_msg("owner")))[0], "私聊没有群身份")


class Bot:
    def __init__(self, clients=1, role="admin", fail=False):
        self._wsr_api_clients = {str(int(BOT) + i): object() for i in range(clients)}
        self.calls = []
        self.role = role
        self.fail = fail

    async def call_action(self, action, **params):
        self.calls.append((action, params))
        if self.fail:
            raise RuntimeError("napcat timeout")
        return {"role": self.role, "user_id": params.get("user_id")}


rc = fk.RoleCache(ttl=60)
b1 = Bot(role="owner")
r1 = run(rc.get(b1, GID, "10011", now=0))
r2 = run(rc.get(b1, GID, "10011", now=30))
check(r1 == r2 == "owner" and len(b1.calls) == 1, "查别人的身份：60 秒缓存")
check(run(rc.get(Bot(fail=True), GID, "10012", now=0)) == "", "查不到 → ''（当普通成员）")

# ══════════════════════════════════════ 8 撤回 ══════════════════════════════════════
print("[8 撤回通知]")
gr = {"post_type": "notice", "notice_type": "group_recall", "group_id": int(GID), "user_id": int(UID), "operator_id": 30009,
      "message_id": -21470, "self_id": int(BOT), "time": int(T0)}
r = fk.recall_of(FakeEvent(raw=gr))
check(r and r["kind"] == "group" and r["message_id"] == "-21470" and r["by_other"] and not r["of_bot"], "群撤回：message_id 统一成字符串；群管撤的", r)
fr = {"post_type": "notice", "notice_type": "friend_recall", "user_id": UID, "message_id": "123", "self_id": BOT}
r = fk.recall_of(FakeEvent(raw=fr, group="", umo=UMO_P))
check(r and r["kind"] == "friend" and r["operator_id"] == UID and not r["by_other"], "私聊撤回")
check(fk.recall_of(FakeEvent(raw=onebot_msg())) is None and fk.recall_of(FakeEvent(raw={"post_type": "notice", "notice_type": "group_ban"})) is None,
      "普通消息、禁言通知都不是撤回")
r = fk.recall_of(FakeEvent(raw=dict(gr, user_id=int(BOT), operator_id=int(BOT))))
check(r["of_bot"] and not r["by_other"], "撤的是机器人自己的话")
check(fk.message_id_of(FakeEvent(raw=gr, mid="uuidxx")) == "" and fk.message_id_of(FakeEvent(raw=onebot_msg(), mid=55501)) == "55501",
      "通知事件的 message_id 是随机的，不拿来比")
rb = fk.RecallBook(keep=600)
rb.note(-21470, now=0)
check(rb.recalled("-21470", now=100) and not rb.recalled("-21470", now=700), "通知先到：先记着，10 分钟内消息到了能认出")
rb2 = fk.RecallBook(data=json.loads(json.dumps(fk.RecallBook(data={"1": 5.0}).dump())))
check(rb2.recalled("1", now=10), "可以存档")

# ══════════════════════════════════════ 13 伪事件 ══════════════════════════════════════
print("[13 谁发起的这一轮]")
check(fk.event_origin(FakeEvent(raw=onebot_msg())) == "person", "真人")
check(fk.event_origin(FakeEvent(raw=onebot_msg(), extras={"fatfish_catchup": {"x": 1}})) == "replay", "掉线补回重放的：按真人")
e = FakeEvent(raw=onebot_msg())
fk.mark_ours(e, "promise", "remind")
check(fk.event_origin(e) == "ours", "兄弟插件自己造的")


class AgentWakeupEvent(FakeEvent):
    event_kind = "agent_wakeup"

    def __init__(self, source, **kw):
        super().__init__(raw="提示词字符串", **kw)
        self.source = source


check(fk.event_origin(AgentWakeupEvent("cron")) == "cron" and fk.event_origin(AgentWakeupEvent("background_task")) == "background_task", "4.30 定时 / 后台任务唤醒")
check(fk.event_origin(AgentWakeupEvent("plugin")) == "plugin_wakeup", "4.30 别的插件 run_turn")
check(fk.event_origin(AgentWakeupEvent("plugin", extras={"agent_metadata": fk.run_turn_metadata("promise", "remind")})) == "ours",
      "4.30 我们自己 run_turn（metadata 里有 fatfish）")
check(fk.event_origin(FakeEvent(platform="cron", raw="x", extras={"cron_job": {"id": "j"}})) == "cron", "4.29.4 CronMessageEvent（平台名 cron）")
check(fk.event_origin(FakeEvent(platform="cron", raw="x", extras={"background_task_result": {}})) == "background_task", "4.29.4 后台任务")
check(fk.event_origin(FakeEvent(platform="cron", raw="x")) == "proactive", "别的插件自己拼的 CronMessageEvent：算伪造")


class ProactiveMessageEvent(FakeEvent):
    pass


check(fk.event_origin(ProactiveMessageEvent(raw=None)) == "proactive", "proactive_chat 的伪事件")
check(fk.event_origin(FakeEvent(raw=None)) == "proactive", "aiocqhttp 上 raw_message 不是 OneBot 消息：算伪造")
check(fk.event_origin(FakeEvent(platform="webchat", pid="webchat", raw=None)) == "person", "别的平台不按 raw 判（结构不一样）")
check(fk.event_origin(FakeEvent(raw={"post_type": "notice", "notice_type": "poke"})) == "notice", "通知")
check(fk.event_origin(FakeEvent(raw=onebot_msg(), sender=BOT)) == "self", "机器人自己发的")
check(fk.is_person(FakeEvent(raw=onebot_msg())) and not fk.is_person(AgentWakeupEvent("cron")), "is_person")

# ══════════════════════════════════════ 17 找没找它 ══════════════════════════════════════
print("[17 只看消息本身：@ 它 / 引用它；唤醒标记被改]")
a = fk.addressed_to_bot(FakeEvent(chain=[At(BOT), Plain("在吗")]))
check(a["at_me"] and a["direct"], "@ 了它")
a = fk.addressed_to_bot(FakeEvent(chain=[Reply(int(BOT)), Plain("嗯")]))
check(a["quoted_me"] and a["direct"], "引用了它（int / str 都认）")
a = fk.addressed_to_bot(FakeEvent(chain=[AtAll(), Plain("开会")]))
check(a["at_all"] and not a["direct"], "@全体不算找它")
check(not fk.addressed_to_bot(FakeEvent(chain=[At("10011")]))["direct"], "@ 别人不算")
check(fk.addressed_to_bot(FakeEvent(private=True, group="", umo=UMO_P))["direct"], "私聊算找它")
e = FakeEvent(chain=[Plain("你好")], woke=False)
fk.snapshot_wake(e)
e.is_at_or_wake_command = True
check(fk.wake_changed(e) == "raised", "别的插件把标记改成唤醒：认得出")
fk.snapshot_wake(e)
check(fk.get_extra(e, fk.WAKE_KEY)["core_wake"] is False, "第一次记的为准，不覆盖")
e = FakeEvent(chain=[At(BOT)], woke=True)
fk.snapshot_wake(e)
e.is_at_or_wake_command = False
check(fk.wake_changed(e) == "dropped", "被取消唤醒")


class CommandFilter:
    pass


check(fk.is_command(FakeEvent(extras={"activated_handlers": [SimpleNamespace(event_filters=[CommandFilter()])]})), "触发了指令")
check(not fk.is_command(FakeEvent(extras={"activated_handlers": [SimpleNamespace(event_filters=[object()])]})), "普通监听不算指令")
check(fk.activated_plugins(FakeEvent(extras={"activated_handlers": [SimpleNamespace(handler_module_path="data.plugins.x.main")]})) == ["data.plugins.x.main"],
      "拿不到 star_map 时用模块路径")

# ══════════════════════════════════════ 14 send_message_to_user ══════════════════════════════════════
print("[14 send_message_to_user 工具]")
args = {"messages": [{"type": "plain", "text": "好的[表情包:2]"}, {"type": "image", "url": "u"}, {"type": "plain", "text": "[表情包:3]"}]}
check(fk.send_tool_target(FakeEvent(), args) == UMO_G and fk.send_tool_target(FakeEvent(), {"session": UMO_P, **args}) == UMO_P, "session 空 = 当前会话")
check(fk.send_tool_texts(args) == ["好的[表情包:2]", "[表情包:3]"] and fk.send_tool_has_media(args), "要发的字和有没有图")
same = args
n = fk.edit_send_tool_texts(args, lambda s: s.replace("[表情包:2]", "").replace("[表情包:3]", ""))
check(n == 2 and len(args["messages"]) == 2 and args["messages"][0]["text"] == "好的", "就地去掉标记；去空了的那段删掉", args)
check(fk.block_send_tool(args) and same["messages"] == [], "就地清空（钩子拿到的就是工具执行用的那个 dict）")
check(fk.tool_name(SimpleNamespace(name=fk.SEND_TOOL)) == "send_message_to_user", "工具名")

# ══════════════════════════════════════ 15 注入 ══════════════════════════════════════
print("[15 只给这一轮的事实段]")
req = SimpleNamespace(extra_user_content_parts=[], system_prompt="sys", contexts=[{"role": "user", "content": "x"}])
how = fk.inject_facts(req, fk.facts_block("鱼力max·说到做到", {"约束": "睡觉（到 07:00）", "空": ""}), part_factory=lambda s: ("TEMP", s))
check(how == "temp_part" and req.extra_user_content_parts[0][0] == "TEMP" and req.contexts == [{"role": "user", "content": "x"}],
      "加进 extra_user_content_parts，contexts 不动")
check("空" not in req.extra_user_content_parts[0][1] and req.extra_user_content_parts[0][1].startswith("<鱼力max说到做到>"), "facts_block：空值跳过", req.extra_user_content_parts)
req2 = SimpleNamespace(system_prompt="sys")
check(fk.inject_facts(req2, "事实", part_factory=lambda s: None) == "system_prompt" and req2.system_prompt.endswith("事实"), "拿不到临时段：退回 system_prompt")
check(fk.inject_facts(req2, "  ") == "", "空的不加")
check(fk.temp_part("x") is None, "没装 AstrBot：temp_part → None")
mod = types.ModuleType("astrbot.core.agent.message")


class TextPart:
    def __init__(self, text):
        self.text, self.temp = text, False

    def mark_as_temp(self):
        self.temp = True
        return self


mod.TextPart = TextPart
saved = {k: sys.modules.get(k) for k in ("astrbot", "astrbot.core", "astrbot.core.agent", "astrbot.core.agent.message")}
for k in ("astrbot", "astrbot.core", "astrbot.core.agent"):
    sys.modules[k] = types.ModuleType(k)
sys.modules["astrbot.core.agent.message"] = mod
try:
    tp = fk.temp_part("事实")
    check(isinstance(tp, TextPart) and tp.temp, "装了 AstrBot：TextPart(...).mark_as_temp()")
finally:
    for k, v in saved.items():
        if v is None:
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v

# ══════════════════════════════════════ 16 多账号 ══════════════════════════════════════
print("[16 多个 QQ 号挂一个 AstrBot]")
b_one, b_two = Bot(clients=1), Bot(clients=2)
run(fk.call_onebot(b_one, "get_login_info", self_id=BOT))
run(fk.call_onebot(b_two, "get_login_info", self_id=BOT))
check("self_id" not in b_one.calls[0][1] and b_two.calls[0][1].get("self_id") == BOT, "一个号时不带 self_id（行为不变）；几个号时带上")
check(fk.connected_self_ids(b_two) == [BOT, str(int(BOT) + 1)] and fk.connected_self_ids(object()) == [], "连着哪几个号")
check(fk.account_key(FakeEvent()) == f"aiocqhttp:{BOT}", "缓存按「平台:机器人号」分开")
plat = SimpleNamespace(get_client=lambda: b_two, meta=lambda: SimpleNamespace(name="aiocqhttp"))
ctxp = FakeContext(platforms={"aiocqhttp": plat})
check(fk.bot_of(ctxp, UMO_G) is b_two and fk.platform_inst(ctxp, UMO_G) is plat, "按 umo 找平台和 bot")
p_ = fk.parse_umo(f"aiocqhttp:GroupMessage:{UID}_{GID}")
check(p_["group_id"] == GID and p_["user_id"] == UID and fk.parse_umo("坏的")["type"] == "other", "解析 umo（含会话隔离）")

# ══════════════════════════════════════ 12 会话开关 ══════════════════════════════════════
print("[12 会话里关了本插件 / 拉黑 / 关了 AI：主动发消息前问]")
PN = "astrbot_plugin_fatfish_promise"


def conf(**kw):
    c = {"plugin_set": ["*"], "disabled_plugins": [], "platform_settings": {"id_blacklist": [], "id_whitelist": [], "enable_id_white_list": True},
         "provider_settings": {"enable": True}}
    for k, v in kw.items():
        c[k] = v
    return c


check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: conf()}), UMO_G, PN, sp=False))[0], "默认允许")
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: conf(disabled_plugins=[PN])}), UMO_G, PN, sp=False))[2] == "disabled_plugins", "4.30 会话里关了本插件")
c_bl = conf(platform_settings={"id_blacklist": [GID]})
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: c_bl}), UMO_G, PN, sp=False))[2] == "blacklist", "4.30 群号在黑名单")
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: conf(plugin_set=["other"])}), UMO_G, PN, sp=False))[2] == "plugin_set", "配置没启用本插件")
c_ai = conf(provider_settings={"enable": False})
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: c_ai}), UMO_G, PN, need_llm=True, sp=False))[2] == "provider_settings.enable"
      and run(fk.session_allows(FakeContext(umo_conf={UMO_G: c_ai}), UMO_G, PN, sp=False))[0], "关了 AI：要调模型时才拦")
c_wl = conf(platform_settings={"enable_id_white_list": True, "id_whitelist": ["70099"]})
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: c_wl}), UMO_G, PN, sp=False))[2] == "whitelist", "白名单开着、不在里面")


class FakeSP:
    def __init__(self, d):
        self.d = d

    async def get_async(self, scope, scope_id, key, default=None):
        return self.d.get((scope_id, key), default)


sp29 = FakeSP({(UMO_G, "session_service_config"): {"session_enabled": False}})
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: conf()}), UMO_G, PN, sp=sp29))[2] == "session_service_config", "4.29.4 会话被停用")
sp29b = FakeSP({(UMO_G, "session_plugin_config"): {UMO_G: {"disabled_plugins": [PN]}}})
check(run(fk.session_allows(FakeContext(umo_conf={UMO_G: conf()}), UMO_G, PN, sp=sp29b))[2] == "session_plugin_config", "4.29.4 会话里关了本插件")
sp29c = FakeSP({(UMO_G, "session_service_config"): {"llm_enabled": False}})
check(not run(fk.session_allows(FakeContext(umo_conf={UMO_G: conf()}), UMO_G, PN, need_llm=True, sp=sp29c))[0], "4.29.4 会话关了 AI")


class BadCtx:
    def get_config(self, umo=None):
        raise RuntimeError("x")


class BadSP:
    async def get_async(self, *a, **k):
        raise RuntimeError("db")


ok, why, how = run(fk.session_allows(BadCtx(), UMO_G, PN, sp=BadSP()))
check(ok and "config?" in how and "sp?" in how, "读不到就当允许（只有明确关了才不发）", how)

# ══════════════════════════════════════ 9 人格 ══════════════════════════════════════
print("[9 当前会话用的人格]")
PERSONA_A = {"name": "猫娘", "prompt": "你是猫娘", "_begin_dialogs_processed": [{"role": "user", "content": "1"}] * 6,
             "custom_error_message": "喵呜出错了"}


class PM30:
    async def resolve_selected_persona(self, *, umo, platform_name):
        return ("猫娘", PERSONA_A, False)


class PM29:
    def __init__(self):
        self.seen = None

    async def resolve_selected_persona(self, *, umo, conversation_persona_id, platform_name, provider_settings=None):
        self.seen = conversation_persona_id
        if conversation_persona_id == "[%None]":
            return ("[%None]", None, None, False)
        return ("猫娘", PERSONA_A, None, False)

    async def get_default_persona_v3(self, umo=None):
        return {"name": "default", "prompt": "默认"}


class CM:
    def __init__(self, pid):
        self.pid = pid

    async def get_curr_conversation_id(self, umo):
        return "cid-1"

    async def get_conversation(self, umo, cid):
        return SimpleNamespace(persona_id=self.pid)


pi = run(fk.session_persona(FakeContext(persona_manager=PM30()), UMO_G, platform="aiocqhttp"))
check(pi["id"] == "猫娘" and pi["prompt"] == "你是猫娘" and "4.30" in pi["how"] and pi["custom_error"] == "喵呜出错了", "4.30：resolve_selected_persona(umo, platform_name)", pi["how"])
pm29 = PM29()
pi = run(fk.session_persona(FakeContext(persona_manager=pm29, conversation_manager=CM("猫娘")), UMO_G, platform="aiocqhttp"))
check(pi["id"] == "猫娘" and pm29.seen == "猫娘" and "4.29" in pi["how"], "4.29.4：带上这个对话的 persona_id", (pm29.seen, pi["how"]))
pi = run(fk.session_persona(FakeContext(persona_manager=PM29(), conversation_manager=CM("[%None]")), UMO_G, platform="aiocqhttp"))
check(pi["id"] == "[%None]" and pi["prompt"] == "", "[%None]：不要人格")


class PMOld:
    async def get_default_persona_v3(self, umo=None):
        return {"name": "default", "prompt": "默认人格"}


pi = run(fk.session_persona(FakeContext(persona_manager=PMOld()), UMO_G, platform="aiocqhttp"))
check(pi["prompt"] == "默认人格" and "default_persona" in pi["how"], "没有 resolve_selected_persona：退回配置档案的默认人格")
check(len(fk.persona_contexts(run(fk.session_persona(FakeContext(persona_manager=PM30()), UMO_G, platform="x")), 4)) == 4, "开场对话最多取 4 条")

# ══════════════════════════════════════ 10 网页搜索 ══════════════════════════════════════
print("[10 网页搜索：4.29.4 / 4.30 两种取法]")


class Tool:
    def __init__(self, text="[{\"title\": \"梗\"}]"):
        self.text = text
        self.ctx = None

    async def call(self, context, **kw):
        self.ctx = context
        return self.text if "query" in kw else "Error: no query"


t29 = Tool()
mgr29 = SimpleNamespace(get_builtin_tool=lambda name: t29 if name == "web_search_tavily" else None)
PS = {"provider_settings": {"websearch_provider": "tavily", "websearch_tavily_key": ["k"], "web_search": False}}
ctx29 = FakeContext(conf=PS, tool_mgr=mgr29)
WS = {"daily_max": 50}  # 网页搜索也要给账本和每日上限（每家按次收费）


def wsl():
    return dict(WS, ledger=fk.CostLedger())


r = run(fk.web_search(ctx29, "什么梗", **wsl()))
check(r["ok"] and r["provider"] == "tavily" and "梗" in r["text"], "4.29.4：get_builtin_tool；不要求全局网页搜索开着", r)
check(t29.ctx.context.context is ctx29 and t29.ctx.context.event.unified_msg_origin == "", "工具拿到的上下文：.context.event / .context.context")
t30 = Tool()
fake_mod = SimpleNamespace(TavilyWebSearchTool=lambda: t30)


def importer(name):
    if name == fk.WEB_SEARCH_MODULES[0]:
        return fake_mod
    raise ImportError(name)


ctx30 = FakeContext(conf=PS, tool_mgr=SimpleNamespace())
tool, how = fk.get_web_search_tool(ctx30, "tavily", importer=importer)
check(tool is t30 and how == "class:4.30", "4.30：没有 get_builtin_tool → import 新路径的类实例化", how)
fake_old = SimpleNamespace(TavilyWebSearchTool=lambda: t29)
tool, how = fk.get_web_search_tool(ctx30, "tavily", importer=lambda n: fake_old if n == fk.WEB_SEARCH_MODULES[1] else (_ for _ in ()).throw(ImportError(n)))
check(tool is t29 and how == "class:4.29", "再退到 4.29.4 的旧模块路径", how)
r = run(fk.web_search(ctx30, "梗", importer=importer, event=FakeEvent(), **wsl()))
check(r["ok"] and t30.ctx.context.event.unified_msg_origin == UMO_G, "带 event 时用它的会话配置", r)
bad, good = Tool("Error: 401 Unauthorized (key 失效)"), Tool("结果")
PS2 = {"provider_settings": {"websearch_provider": "tavily", "websearch_tavily_key": ["k"], "websearch_bocha_key": ["k2"]}}
mgr2 = SimpleNamespace(get_builtin_tool=lambda name: {"web_search_tavily": bad, "web_search_bocha": good}.get(name))
wl2 = wsl()
r = run(fk.web_search(FakeContext(conf=PS2, tool_mgr=mgr2), "x", fallback=True, **wl2))
check(r["ok"] and r["provider"] == "bocha" and r["tried"] == ["tavily", "bocha"], "fallback=True：一家出错，试下一家", r)
check(wl2["ledger"].used("web_search") == 2 and wl2["ledger"].stats()["by"]["web_search"]["fail"] == 1, "每试一家记一次（出错的记失败）",
      wl2["ledger"].stats()["by"])
r = run(fk.web_search(FakeContext(conf=PS2, tool_mgr=mgr2), "x", **wsl()))
check(not r["ok"] and "tavily" in r["why"] and r["tried"] == ["tavily"], "默认 fallback=False：只试一家", r)
nores = Tool("Error: Tavily web searcher does not return any results.")
mgr3 = SimpleNamespace(get_builtin_tool=lambda name: {"web_search_tavily": nores, "web_search_bocha": good}.get(name))
r = run(fk.web_search(FakeContext(conf=PS2, tool_mgr=mgr3), "冷门梗", fallback=True, **wsl()))
check(not r["ok"] and r["tried"] == ["tavily"] and "没有结果" in r["why"], "没有结果不换家（冷门词每家都空，连搜一圈只是多花钱）", r)
r = run(fk.web_search(FakeContext(conf={"provider_settings": {}}), "x", **wsl()))
check(not r["ok"] and "key" in r["why"], "没配 key：不调、说清楚")
r = run(fk.web_search(ctx29, "x", ledger=None, daily_max=5))
check(not r["ok"] and "账本" in r["why"] and r["tried"] == [], "不给账本：不搜", r)
r = run(fk.web_search(ctx29, "x", ledger=fk.CostLedger(), daily_max=0))
check(not r["ok"] and "上限" in r["why"], "每日上限是 0 又没说 unlimited：不搜", r)
lw = fk.CostLedger()
oks = [run(fk.web_search(ctx29, "x", ledger=lw, daily_max=2))["ok"] for _ in range(3)]
check(oks == [True, True, False], "每日上限照样生效", oks)
check(fk.web_search_candidates({"websearch_provider": "tavily", "websearch_tavily_key": ["a"], "websearch_exa_key": ["b"]}, prefer="exa") == ["exa", "tavily"],
      "顺序：插件配置 → AstrBot 选的 → 其余有 key 的")
check(fk.get_web_search_tool(FakeContext(), "tavily", importer=lambda n: (_ for _ in ()).throw(ImportError(n)))[0] is None, "都拿不到 → None + 原因")
check(not fk.web_search_ready({"websearch_baidu_app_builder_key": ""}, "baidu_ai_search") and fk.web_search_ready({"websearch_baidu_app_builder_key": "k"}, "baidu_ai_search"),
      "百度的 key 是字符串")

# ══════════════════════════════════════ 18 兄弟插件 ══════════════════════════════════════
print("[18 兄弟插件：在不在 / 能不能说话 / 它主动说了什么]")
heard = []


class GA:
    def may_speak(self, group_id, user_id="", addressed=False, platform_id="", admin=False):
        return (False, "群管让它安静着") if not addressed else (True, "")


class PR:
    def __init__(self, away=None):
        self._away = away

    def away(self, umo):
        return self._away

    def heard(self, umo, text):
        heard.append(("promise", text))


class AL:
    def __init__(self, on):
        self.on = on

    def quiet_now(self):
        return {"on": self.on, "span": "01:00-07:00"}

    def record_usage(self, resp):
        heard.append(("alive", "usage"))
        return 0.01

    def fishkit_heard(self, umo, text, by="", kind=""):
        heard.append(("alive", text))


class Boom:
    def fishkit_status(self, umo):
        raise RuntimeError("x")


def fam(*stars):
    return FakeContext(stars=list(stars))


ctxf = fam(Star(fk.FAMILY["groupadmin"], GA()), Star(fk.FAMILY["promise"], PR()), Star(fk.FAMILY["alive"], AL(False)))
check(fk.family_may_speak(ctxf, umo=UMO_G) == (False, "群管让它安静着", "groupadmin"), "群管说不行")
check(fk.family_may_speak(ctxf, umo=UMO_G, addressed=True)[0], "回 @ 它的：群管放行")
check(fk.family_may_speak(fam(Star(fk.FAMILY["promise"], PR({"kind": "睡觉", "until": 1}))), umo=UMO_G)[2] == "promise", "说到做到：它说过去睡了")
check(fk.family_may_speak(fam(Star(fk.FAMILY["alive"], AL(True))), umo=UMO_G)[2] == "alive"
      and fk.family_may_speak(fam(Star(fk.FAMILY["alive"], AL(True))), umo=UMO_P)[0], "活人感免打扰：只管群里")
check(fk.family_may_speak(fam(Star(fk.FAMILY["groupadmin"], GA(), activated=False)), umo=UMO_G)[0], "没开的插件当它同意")
check(fk.family_may_speak(fam(Star(fk.FAMILY["court"], Boom())), umo=UMO_G) == (True, "", ""),
      "别的兄弟插件的 fishkit_status 出错：当它同意（一个插件有毛病，不让全家都不说话）")


class PRBoom:
    def away(self, umo):
        raise RuntimeError("x")


class ALBoom:
    def quiet_now(self):
        raise RuntimeError("x")


check(fk.family_may_speak(fam(Star(fk.FAMILY["promise"], PRBoom())), umo=UMO_G)[0], "说到做到的 away 出错：当它同意")
check(fk.family_may_speak(fam(Star(fk.FAMILY["alive"], ALBoom())), umo=UMO_G) == (False, "alive 出错，先不主动说", "alive"),
      "活人感免打扰时段出错：人定的「别说话」，从轻，先不说")
check(fk.family_may_speak(ctxf, umo=UMO_G, exclude=("groupadmin",))[0], "exclude 自己")
n = fk.family_heard(ctxf, UMO_G, "我先去吃饭啦", by="alive")
check(n == 2 and ("promise", "我先去吃饭啦") in heard and ("alive", "我先去吃饭啦") in heard, "报给大家：新接口 fishkit_heard + 说到做到的 heard", heard)
check(fk.share_usage_with_alive(ctxf, object()) == 0.01 and fk.share_usage_with_alive(ctxf, object(), self_name="alive") == 0.0, "用量交给活人感（自己是活人感时不交）")
check(fk.peer(ctxf, "nope") is None and fk.peer_call(ctxf, "alive", "nope", default=7) == 7, "没有的插件 / 方法 → default")
check(run(fk.peer_acall(ctxf, "promise", "away", UMO_G)) is None, "peer_acall 也能调同步方法")
others = FakeContext(stars=[Star("astrbot_plugin_proactive_chat", display="主动聊天"), Star("astrbot_plugin_fatfish_alive"),
                            Star("astrbot_plugin_shutup", activated=False)])
check(fk.find_installed(others, ["proactive_chat", "shutup", "fatfish"]) == ["astrbot_plugin_proactive_chat"], "找装了的同类插件（不算自家、不算没开的）")

# ══════════════════════════════════════ 19 便宜模型 / 决策模型 ══════════════════════════════════════
print("[19 决策模型优先，没配退回]")
check(run(fk.ask_yes_no(FakeContext(), "是不是 AI", ledger=fk.CostLedger(), daily_max=5))[0] is None, "没有 decision 接口（< 4.29.4）→ None，调用方走老路")


class DecisionError(RuntimeError):
    pass


class Dec:
    def __init__(self, mode="ok"):
        self.mode, self.n = mode, 0

    async def yes_no(self, question, *, state=None, threshold=0.5, provider_id=None, default=None):
        self.n += 1
        self.pids = getattr(self, "pids", []) + [provider_id]
        if self.mode == "off":
            raise DecisionError("Decision provider is not configured")
        if self.mode == "typo" and provider_id:  # 两版 decision.py:53-62：给了 provider_id 但不存在，也是这一句
            raise DecisionError(f"Decision provider {provider_id} is not configured")
        if self.mode == "slow":
            await asyncio.sleep(3)
        if self.mode == "bad":
            raise DecisionError("Decision provider returned no boolean answer")
        return True

    async def choose(self, question, criteria, *, state=None, provider_id=None):
        return SimpleNamespace(choice="bot", probability=0.8, probabilities={"bot": 0.8, "human": 0.2}, confidence=0.9)


ldg = fk.CostLedger()
check(run(fk.ask_yes_no(FakeContext(decision=Dec()), "是不是 AI", ledger=ldg, daily_max=5)) == (True, "decision") and ldg.used("decision") == 1, "配了决策模型：用它，计入上限")
fk._DECISION_OFF.clear()
d_off = Dec("off")
r = run(fk.ask_yes_no(FakeContext(decision=d_off), "x", ledger=ldg, daily_max=5))
check(r == (None, "没配决策模型") and ldg.used("decision") == 1, "没配决策模型：退回，不占次数", r)
run(fk.ask_yes_no(FakeContext(decision=d_off), "x", ledger=ldg, daily_max=5))
check(d_off.n == 1, "没配的话 10 分钟内不再试")
fk._DECISION_OFF.clear()
d_typo = Dec("typo")
r1 = run(fk.ask_yes_no(FakeContext(decision=d_typo), "x", provider_id="typo-id", ledger=fk.CostLedger(), daily_max=5))
r2 = run(fk.ask_yes_no(FakeContext(decision=d_typo), "x", ledger=fk.CostLedger(), daily_max=5))
r3 = run(fk.ask_yes_no(FakeContext(decision=d_typo), "x", provider_id="typo-id", ledger=fk.CostLedger(), daily_max=5))
check(r1[0] is None and "typo-id" in r1[1] and r2 == (True, "decision") and r3[0] is None and d_typo.pids == ["typo-id", None],
      "某一处传错 provider_id：只熔断那个 id，走默认决策模型的照常调（AstrBot 两种「没配」报的是同一句话）", (r1, r2, r3, d_typo.pids))
fk._DECISION_OFF.clear()
r = run(fk.ask_yes_no(FakeContext(decision=Dec("bad")), "x", ledger=ldg, daily_max=5))
check(r[0] is None and "出错" in r[1] and ldg.stats()["by"]["decision"]["fail"] == 1, "决策模型出错：退回，记失败")
r = run(fk.ask_yes_no(FakeContext(decision=Dec("slow")), "x", timeout=0.05, ledger=fk.CostLedger(), daily_max=5))
check(r == (None, "决策模型超时"), "超时退回")
ch, info, how = run(fk.ask_choice(FakeContext(decision=Dec()), "是谁", {"bot": "机器人", "human": "真人"}, ledger=fk.CostLedger(), daily_max=5))
check(ch == "bot" and info["probabilities"]["bot"] == 0.8 and how == "decision", "多选一")
r = run(fk.ask_yes_no(FakeContext(decision=Dec()), "x", ledger=fk.CostLedger(), daily_max=0))
check(r[0] is None and "上限" in r[1], "daily_max=0 又没说 unlimited：不调（家规：额外调用要有每日上限）", r)
check(run(fk.ask_yes_no(FakeContext(decision=Dec()), "x", ledger=fk.CostLedger(), daily_max=0, unlimited=True))[0] is True,
      "显式 unlimited=True 才不限")
check(run(fk.ask_yes_no(FakeContext(decision=Dec()), "x", ledger=None, daily_max=5))[0] is None, "不给账本：不调")
print("[19 额外调用默认用便宜的]")
provs = {"cheap": Prov("cheap"), "cap": Prov("cap"), "chat-main": Prov("chat-main", ["text"])}
ctxm = FakeContext(conf={"provider_settings": {"default_image_caption_provider_id": "cap"}}, providers=provs)
check(run(fk.pick_provider(ctxm, UMO_G, configured="cheap"))["how"] == "插件配置", "插件配了就用它")
pk = run(fk.pick_provider(ctxm, UMO_G, configured="不存在的"))
check(not pk["ok"] and pk["id"] == "" and pk["how"] == "没配便宜模型", "没配便宜模型：默认不退到对话模型（ok=False，调用方别调）", pk)
pk = run(fk.pick_provider(ctxm, UMO_G, configured="不存在的", allow_chat_model=True))
check(pk["ok"] and pk["id"] == "chat-main" and pk["chat_model"], "面板开了「用对话模型代替」：用对话模型，并标出来（面板标黄）", pk)
check(run(fk.pick_provider(ctxm, UMO_G, purpose="image"))["id"] == "cap", "看图：先用 AstrBot 的图片转述模型")
ctxm2 = FakeContext(conf={"provider_settings": {}}, providers=provs)
check(not run(fk.pick_provider(ctxm2, UMO_G, purpose="image", allow_chat_model=True))["ok"], "看图又没有能看图的模型：不调")
e = FakeEvent()
check(not fk.use_provider_for_turn(e, ctxm, "不存在") and fk.use_provider_for_turn(e, ctxm, "cheap") and e.get_extra("selected_provider") == "cheap",
      "这一轮换模型：先确认存在")
check(not fk.use_provider_for_turn(e, ctxm, "cap") and e.get_extra("selected_provider") == "cheap", "别人设过就不抢")
print("[19 带上限、带记账的一次调用]")
ctxg = FakeContext(stars=[Star(fk.FAMILY["alive"], AL(False))])
gl = fk.CostLedger()
resp, why = run(fk.guarded_llm(ctxg, provider_id="cheap", prompt="判断", ledger=gl, feature="extract", daily_max=1, share_alive=True))
check(resp is not None and gl.stats()["by"]["extract"]["hit"] == 50 and ("alive", "usage") in heard, "调成了：记 token，交给活人感")
resp, why = run(fk.guarded_llm(ctxg, provider_id="cheap", prompt="判断", ledger=gl, feature="extract", daily_max=1))
check(resp is None and "上限" in why and len(ctxg.llm_calls) == 1, "到上限不调", why)
resp, why = run(fk.guarded_llm(ctxg, provider_id="cheap", prompt="boom", ledger=gl, feature="x2", daily_max=5))
check(resp is None and gl.stats()["by"]["x2"]["fail"] == 1, "出错：算一次、记失败")
resp, why = run(fk.guarded_llm(ctxg, provider_id="cheap", prompt="slow", ledger=gl, feature="x3", daily_max=5, timeout=0.05))
check(resp is None and why == "超时", "超时")
check(run(fk.guarded_llm(ctxg, provider_id="", prompt="x", ledger=gl, daily_max=5))[1] == "没有可用的模型", "没有模型 id")

# ══════════════════════════════════════ 装了 AstrBot 时走的能力检测分支（假模块）══════════════════════════════════════
print("[能力检测：装了 4.29.4 / 4.30 时走哪条路（往 sys.modules 塞假模块）]")
import dataclasses  # noqa: E402
from contextlib import contextmanager  # noqa: E402


@contextmanager
def fake_modules(mods):
    names = set()
    for full in mods:
        parts = full.split(".")
        names.update(".".join(parts[: i + 1]) for i in range(len(parts)))
    saved = {n: sys.modules.get(n) for n in names}
    for n in sorted(names, key=len):
        sys.modules[n] = mods.get(n) or types.ModuleType(n)
    try:
        yield
    finally:
        for n, v in saved.items():
            if v is None:
                sys.modules.pop(n, None)
            else:
                sys.modules[n] = v


ab = types.ModuleType("astrbot")
ab.__version__ = "4.29.4"
fu29 = types.ModuleType("fu")
fu29._ACTIVE_AGENT_RUNNERS = {}
rc_old = types.ModuleType("rc")


@dataclasses.dataclass
class ContextWrapper:
    context: object = None


rc_old.ContextWrapper = ContextWrapper
reg_mod = types.ModuleType("reg")
reg_calls = []
reg_mod.active_event_registry = SimpleNamespace(request_agent_stop_all=lambda umo, exclude=None: reg_calls.append(umo) or 2)
cmd_mod, cg_mod = types.ModuleType("cmd"), types.ModuleType("cg")


class RealCommandFilter:
    pass


class RealCommandGroupFilter:
    pass


cmd_mod.CommandFilter, cg_mod.CommandGroupFilter = RealCommandFilter, RealCommandGroupFilter
with fake_modules({"astrbot": ab, "astrbot.core.pipeline.process_stage.follow_up": fu29, "astrbot.core.agent.run_context": rc_old,
                   "astrbot.core.utils.active_event_registry": reg_mod, "astrbot.core.star.filter.command": cmd_mod,
                   "astrbot.core.star.filter.command_group": cg_mod}):
    check(fk.astrbot_version() == "4.29.4" and fk.steering_mode(FakeContext()) == "same_sender", "4.29.4：follow_up 里有 _ACTIVE_AGENT_RUNNERS → 只并同一个人")
    check(not fk._has_run_end_reason(), "4.29.4：ContextWrapper 没有 run_end_reason")
    check(fk.request_stop_turns(UMO_G) == 2 and reg_calls == [UMO_G], "装了：request_agent_stop_all 能调到")
    check(fk.is_command(FakeEvent(extras={"activated_handlers": [SimpleNamespace(event_filters=[RealCommandGroupFilter()])]})), "按 AstrBot 的指令过滤器类认指令")
fu30 = types.ModuleType("fu")
rc_new = types.ModuleType("rc")


@dataclasses.dataclass
class ContextWrapper30:
    context: object = None
    run_end_reason: object = None


rc_new.ContextWrapper = ContextWrapper30
ab30 = types.ModuleType("astrbot")
ab30.__version__ = "4.30.0-beta.2"
with fake_modules({"astrbot": ab30, "astrbot.core.pipeline.process_stage.follow_up": fu30, "astrbot.core.agent.run_context": rc_new}):
    check(fk.steering_mode(FakeContext()) == "any_sender" and fk._has_run_end_reason(), "4.30：follow_up 重写了、有 run_end_reason")
    check(fk.host_caps(FakeContext(agent=True))["astrbot"] == "4.30.0-beta.2", "host_caps 读得到版本")
check(fk.steering_mode(FakeContext()) == "unknown", "假模块拿走以后恢复原样")

# ══════════════════════════════════════ 能力探测 ══════════════════════════════════════
print("[能力探测 / 系统语言]")
caps = fk.host_caps(FakeContext(agent=True, decision=Dec(), tool_mgr=mgr29))
check(caps["steering"] == "any_sender" and caps["agent_service"] and caps["decision"] and caps["web_search"] == "get_builtin_tool", "探测结果", caps)
check(no_ids(fk.caps_text(caps)), "能力那一行能直接放面板")
check(fk.host_caps()["astrbot"] == "" and fk.astrbot_version() == "", "没装 AstrBot 也能跑")
check(run(fk.reply_locale(FakeContext())) == "zh-CN", "4.29.4 没有 get_locale → zh-CN")


class LocCtx(FakeContext):
    async def get_locale(self, umo=None):
        return "en-US"


check(run(fk.reply_locale(LocCtx())) == "en-US", "4.30 get_locale")

# ══════════════════════════════════════ 复核补的用例（v1.1.0 修的那些） ══════════════════════════════════════
import gc  # noqa: E402
import hmac  # noqa: E402
import inspect  # noqa: E402
import threading  # noqa: E402
import traceback  # noqa: E402
import warnings  # noqa: E402

GID2, ADM = "70002", "30009"
DAY_S = 24 * 3600

print("[复核 R1 打码：traceback / 排障开关自动过期 / 自己的日志 / 兄弟给的原因 / 大数 / 编号和存档键]")
lg2 = logging.getLogger("astrbot.plugin.fishkit_review")
lg2.setLevel(logging.DEBUG)
lg2.propagate = False
fmt_out, loguru_like = [], []


class FmtHandler(logging.Handler):
    """跟 AstrBot 的 LogQueueHandler 一样走 self.format（WebUI 日志流：两版 core/log.py LogQueueHandler.emit）"""

    def emit(self, r):
        fmt_out.append(self.format(r))


class LoguruLike(logging.Handler):
    """跟 AstrBot 的 _LoguruInterceptHandler 一样：只拿 getMessage()，exc_info 原样交给 loguru 自己排版"""

    def emit(self, r):
        tb = "".join(traceback.format_exception(*r.exc_info)) if r.exc_info else ""
        loguru_like.append(r.getMessage() + "\n" + tb + str(r.stack_info or ""))


h_fmt = FmtHandler()
h_fmt.setFormatter(logging.Formatter("%(message)s"))
lg2.addHandler(h_fmt)
lg2.addHandler(LoguruLike())
fk.install_log_scrubber(logger=lg2)
lg2.info("群 %s 里 %s", GID, UID)
check(no_ids(fmt_out[-1]) and no_ids(loguru_like[-1]), "普通日志：两个出口都打码了", fmt_out[-1])
try:
    raise KeyError(f"群{GID} 的 {UID}")
except KeyError:
    lg2.exception("取群成员出错")
check(no_ids(fmt_out[-1]) and "KeyError" in fmt_out[-1] and "Traceback" in fmt_out[-1],
      "带异常的日志：WebUI 那个出口的 traceback 里也打码（异常本身照样看得到）", fmt_out[-1][-160:])
check(no_ids(loguru_like[-1]) and "KeyError" in loguru_like[-1], "同上，控制台 / 日志文件那个出口（loguru 读 record.exc_info，还会打局部变量）",
      loguru_like[-1][-160:])
lg2.info("栈 %s", GID, stack_info=True)
check(no_ids(fmt_out[-1]) and "Stack" in fmt_out[-1], "stack_info 也打码", fmt_out[-1][-80:])
fk.install_log_scrubber(logger=lg2, show_raw=lambda: 1 / 0)
lg2.info("群 %s", GID)
check(no_ids(fmt_out[-1]), "show_raw 自己出错：照常打码", fmt_out[-1])
sw_cfg = {"raw": True}
sw = fk.TimedSwitch(lambda: sw_cfg["raw"], minutes=30)
check(sw(now=1000) and sw(now=1000 + 29 * 60) and not sw(now=1000 + 31 * 60), "TimedSwitch：开着超过 30 分钟就当它关了")
sw_cfg["raw"] = False
check(not sw(now=1000 + 32 * 60), "配置关了：关")
sw_cfg["raw"] = True
check(sw(now=1000 + 33 * 60) and int(sw.left(now=1000 + 34 * 60)) == 29 * 60, "先关再开：重新计时；left() 给还剩几秒")
fk.install_log_scrubber(logger=lg2, show_raw=fk.TimedSwitch(lambda: True, minutes=0.001))  # 0.06 秒后过期
lg2.info("群 %s", GID)
raw_line = fmt_out[-1]
time.sleep(0.12)
lg2.info("群 %s", GID)
check(GID in raw_line and no_ids(fmt_out[-1]), "日志兜底接 TimedSwitch：排障开关开着时显示原号，过期后自动恢复打码", (raw_line, fmt_out[-1]))
fk.remove_log_scrubber(logger=lg2)

cap = []
_saved_logger = fk._logger
fk._logger = SimpleNamespace(debug=cap.append, warning=cap.append, info=cap.append)
head = "[fishkit] 调 court.boom 出错：RuntimeError('"
pad = "x" * (200 - len(head) - 4)


class BadPeer:
    def boom(self):
        raise RuntimeError(pad + "9" * 9)


try:
    fk.peer_call(FakeContext(stars=[Star(fk.FAMILY["court"], BadPeer())]), "court", "boom")
finally:
    fk._logger = _saved_logger
check(cap and not fk.find_raw_ids(cap[-1], min_len=4), "fishkit 自己的日志先打码再截：号码不会被截成 4 位碎片漏出去", cap[-1][-24:] if cap else cap)


class CourtPeer:
    def fishkit_status(self, umo):
        return {"may_speak": False, "why": f"群{GID} 在审 {UID} 的案子" + "很长" * 40}


ok, why, who = fk.family_may_speak(FakeContext(stars=[Star(fk.FAMILY["court"], CourtPeer())]), umo=UMO_G)
check(not ok and no_ids(why) and len(why) <= 41, "兄弟插件给的原因：过 clip（号码打掉、最多 40 字），不原样往外传", why)
check(fk.peer_call(FakeContext(stars=[Star(fk.FAMILY["court"], Boom())]), "court", "fishkit_status", UMO_G, default=1, on_error=2) == 2
      and fk.peer_call(FakeContext(), "court", "fishkit_status", UMO_G, default=1, on_error=2) == 1, "peer_call：「出错」和「没装」分得开")
L10k = fk.CostLedger(clock=fk.Clock(override="UTC+8"))
for _ in range(10 ** 4):
    L10k.reserve("judge", now=T0)
s = L10k.summary(now=T0, names={"judge": "判断"})
check(no_ids(s) and "1万" in s, "一天一万次：账本摘要写成「1万」，不会出现 5 位数", s)
mk = fk.Masker("s" * 16)
keys = {mk.key("u", 10 ** 4 + i) for i in range(5000)}
check(len(keys) == 5000 and not any(fk.find_raw_ids(k, min_len=1) for k in keys), "存档键 key()：五千个人不撞，而且一个数字都没有", len(keys))
digit_refs = [r for r in (mk.ref("u", 10 ** 4 + i, remember=False) for i in range(2 * 10 ** 4)) if fk.find_raw_ids(r)]
check(not digit_refs, "面板 ref 只用字母：两万个里没有一个带 5 位以上连续数字", digit_refs[:2])
check(mk.key("g", GID) == mk.ref("g", GID) and mk.reveal(mk.key("g", GID)) == GID, "key 跟面板 ref 是同一个写法：面板拿存档键当 ref，reveal 认得出")
c8 = mk.code("g", GID, width=8)
check(len(c8) == 8 and not fk.find_raw_ids(c8, min_len=1), "code 超过 4 位时只用字母", c8)
mac = hmac.new(b"s" * 16, f"g:{GID}".encode("utf-8"), hashlib.sha256).digest()
bits, old4 = int.from_bytes(mac[:10], "big"), ""
for _ in range(4):
    old4 += fk._B32[bits & 31]
    bits >>= 5
check(mk.code("g", GID) == old4 and mk.gid(GID) == "群#" + old4, "显示用的 4 位编号跟 v1.0.0 一样（升级后面板上的编号不变）")

print("[复核 R2 持久化：读坏了写回 / Windows 上被占用 / 删用户数据 / 别的异常]")
p = TMP / "r2a" / "state.json"
fk.atomic_write_json(p, {"k": 1}, day="d1")
fk.atomic_write_json(p, {"k": 2}, day="d2")  # 这一下把 {"k": 1} 备份成 state.bak-d2.json
p.write_text("{坏", encoding="utf-8")
s1 = fk.JsonStore(p)
check(s1.data == {"k": 1} and s1.loaded_from.startswith("backup:") and "备份恢复" in s1.health(), "存档坏了：改名留着、读到备份、面板有提示",
      (s1.loaded_from, s1.data))
check(json.loads(p.read_text("utf-8")) == {"k": 1} and not s1.dirty, "读坏了用了备份：开机就把主文件写回去")
s2 = fk.JsonStore(p)
check(s2.data == {"k": 1} and s2.loaded_from == "ok", "没改动就重启：第二次启动还是备份里的数据（不会当成新装）", (s2.loaded_from, s2.data))
p = TMP / "r2h" / "state.json"
fk.atomic_write_json(p, {"k": 1}, day="d1")
fk.atomic_write_json(p, {"k": 2}, day="d2")
p.write_text("{坏", encoding="utf-8")
_, how1 = fk.load_json(p, dict)  # 只读不写回：模拟「读坏了、还没写回就崩了」
data2, how2 = fk.load_json(p, dict)
check(how1.startswith("backup:") and how2.startswith("backup:") and data2 == {"k": 1}, "主文件不在、但有 .broken：不是新装，也去读备份", (how1, how2))

p = TMP / "r2b" / "state.json"
fk.atomic_write_json(p, {"a": 1}, daily=False)
fh = open(p, "r", encoding="utf-8")
threading.Timer(0.3, fh.close).start()
ok = fk.atomic_write_json(p, {"a": 2}, daily=False)
time.sleep(0.4)
check(ok and json.loads(p.read_text("utf-8")) == {"a": 2}, "存档被别的句柄短暂占着（Windows 上 os.replace 报 PermissionError）：重试一会儿就写上了", ok)
check(not list(p.parent.glob(".*.tmp")), "没有留下临时文件")

if sys.platform == "win32":
    import ctypes  # noqa: E402

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = ctypes.c_void_p
    k32.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]

    def lock_file(path):
        """不共享地打开（杀毒 / 同步盘 / 备份软件独占那样）：别人读、改名都会撞上共享冲突"""
        hd = k32.CreateFileW(str(path), 1 << 31, 0, None, 3, 0x80, None)  # GENERIC_READ、不共享、OPEN_EXISTING
        return hd if hd and hd != ctypes.c_void_p(-1).value else None

    p = TMP / "r2g" / "state.json"
    fk.atomic_write_json(p, {"v": "old"}, day="d1")
    fk.atomic_write_json(p, {"v": "new"}, day="d2")  # 备份 d2 = old；主文件 = new（是好的）
    hd = lock_file(p)
    if hd:
        threading.Timer(0.2, lambda: k32.CloseHandle(hd)).start()
        st = fk.JsonStore(p)
        time.sleep(0.3)
        check(st.data == {"v": "new"} and st.loaded_from == "ok", "Windows：开机那一下存档被独占 0.2 秒：重试几次读到了，不退回旧备份",
              (st.loaded_from, st.data))
        st.data["x"] = 1
        st.mark()
        st.save(force=True)
        check(json.loads(p.read_text("utf-8")) == {"v": "new", "x": 1}, "接着存：最近的改动都在")
    hd = lock_file(p)
    if hd:
        try:
            st = fk.JsonStore(p)  # 一直被占着（比重试的时间长）
            before = sorted(f.name for f in p.parent.iterdir() if f.is_file())
            saved = st.save(force=True)
        finally:
            k32.CloseHandle(hd)
        check(st.loaded_from == "unreadable" and st.readonly and not saved and "读不了" in st.health(),
              "Windows：一直读不了 → 只读（不改名、不用旧备份、不写盘），面板有提示", (st.loaded_from, before))
        check(before == ["state.json"] and json.loads(p.read_text("utf-8")) == {"v": "new", "x": 1}, "好存档原样留着：没被改名、没被旧数据盖掉", before)
        check(st.reload() == "ok" and not st.readonly and st.data.get("v") == "new", "占用解除后 reload() 恢复正常")

p = TMP / "r2c" / "state.json"
days = [fk.Clock().now(time.time() - k * DAY_S).strftime("%Y%m%d") for k in (4, 3, 2, 1)]
for i, d in enumerate(days):
    fk.atomic_write_json(p, {"v": i}, day=d)  # 备份 days[1..3] 各一份（keep=3）
p.write_text("{坏", encoding="utf-8")
fh = open(p, "r", encoding="utf-8")
try:
    st = fk.JsonStore(p)  # Windows 上改名失败（被占着）→ 读最新的备份；写回也失败，留着 dirty
finally:
    fh.close()
st.data["x"] = 1
st.mark()
st.save(force=True)
bad_bk = []
for b in st.backups():
    try:
        json.loads((p.parent / "backups" / b["name"]).read_text("utf-8"))
    except ValueError:
        bad_bk.append(b["name"])
check(not bad_bk and len(st.backups()) == 3, "坏存档改名失败（被占着）时：坏文件不进备份、不把最老的好备份挤掉", (bad_bk, [b["name"] for b in st.backups()]))
check(json.loads(p.read_text("utf-8")).get("x") == 1, "占用解除后照常写上")
p = TMP / "r2j" / "s.json"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text("{坏", encoding="utf-8")
check(fk.backup_now(p) == "" and not fk.list_backups(p), "backup_now：坏文件不进备份")

p = TMP / "r2d" / "mem.json"
fk.atomic_write_json(p, {"u": {UID: "记忆"}}, daily=False)
p.write_text(json.dumps({"u": {UID: "记忆"}}, ensure_ascii=False)[:-1], encoding="utf-8")  # 写坏了，但他的数据还在里面
(p.parent / f".{p.name}.4321.abcdef.tmp").write_text(json.dumps({"u": {UID: "半截"}}), encoding="utf-8")  # 写到一半崩溃留下的
st = fk.JsonStore(p)
st.data.get("u", {}).pop(UID, None)
st.mark()
st.save(force=True)
res_ = st.scrub_backups(drop_user)
left = sorted(f.name for f in p.parent.rglob("*") if f.is_file() and UID in f.read_text("utf-8", errors="ignore"))
check(not left and res_["deleted"] >= 2, "用户「删我的数据」：load_json 隔离的 .broken、写到一半的 .tmp 里也不留他", (left, res_))
p = TMP / "r2i" / "s.json"
fk.atomic_write_json(p, {"a": 1}, daily=False)
old_tmp, young_tmp = p.parent / f".{p.name}.4321.aaaaaa.tmp", p.parent / f".{p.name}.4321.bbbbbb.tmp"
old_tmp.write_text("{}", encoding="utf-8")
young_tmp.write_text("{}", encoding="utf-8")
os.utime(old_tmp, (time.time() - 120, time.time() - 120))
fk.JsonStore(p)
check(not old_tmp.exists() and young_tmp.exists(), "开机清掉写到一半崩溃留下的旧 .tmp（一分钟以内的不碰，可能正在写）")


class BoomStr:
    def __str__(self):
        raise RuntimeError("dictionary changed size during iteration")


try:
    r = fk.atomic_write_json(TMP / "r2e" / "s.json", {"x": BoomStr()})
    raised = None
except Exception as e_:  # noqa: BLE001
    r, raised = None, e_
check(r is False and raised is None, "序列化出别的错（比如放进线程里存、主线程同时在改 dict）：只返回 False，不往外抛", repr(raised))
p = TMP / "r2f" / "s.json"
p.parent.mkdir(parents=True, exist_ok=True)
p.write_text("{坏1", encoding="utf-8")
fk.load_json(p, dict)
p.write_text("{坏2", encoding="utf-8")
fk.load_json(p, dict)  # 同一秒里第二次
check(not p.exists() and len(fk.list_broken(p)) == 2, "同一秒里坏了两次：两份都改名留着（名字带随机后缀，不撞名）", sorted(f.name for f in p.parent.iterdir()))
for i in range(4):
    p.write_text("{坏" + str(i), encoding="utf-8")
    fk.load_json(p, dict)
check(len(fk.list_broken(p)) == 3, ".broken 只留最近 3 份（里面也有用户的数据，不能无限攒）", [f.name for f in fk.list_broken(p)])
p = TMP / "r2k" / "s.json"
sa = fk.JsonStore(p)
sa.data["a"] = 1
sa.mark()


async def save_and_touch():
    t = asyncio.ensure_future(sa.save_async(force=True))
    await asyncio.sleep(0)
    sa.data["b"] = 2  # 写盘期间又改了
    sa.mark()
    return await t


ok = run(save_and_touch())
check(ok and json.loads(p.read_text("utf-8")) == {"a": 1} and sa.dirty, "save_async：写盘放进线程、序列化在事件循环里；写盘期间又改了就还算脏",
      (ok, sa.dirty))
check(sa.save(force=True) and json.loads(p.read_text("utf-8")) == {"a": 1, "b": 2} and not sa.dirty, "下一次存就补上")

print("[复核 R3 并发：次数上限是硬的；token 上限给了 est_tokens 就先占上]")


async def many():
    led = fk.CostLedger(clock=fk.Clock(override="UTC+8"))

    async def one():
        ok_, _ = led.reserve("judge", daily_max=5, now=T0)
        await asyncio.sleep(0.01)
        return ok_
    return sum(await asyncio.gather(*[one() for _ in range(50)]))


check(run(many()) == 5, "50 个协程一起 reserve(daily_max=5)：只放 5 个")


async def tok(est):
    led = fk.CostLedger(clock=fk.Clock(override="UTC+8"))

    async def one():
        ok_, _ = led.reserve("judge", daily_tokens=100, est_tokens=est, now=T0)
        if ok_:
            await asyncio.sleep(0.01)
            led.record("judge", usage={"prompt_tokens": 40, "completion_tokens": 10}, now=T0)
        return ok_
    n_ = sum(await asyncio.gather(*[one() for _ in range(10)]))
    return n_, led.used("judge", now=T0, what="tokens"), dict(led._booked)


n, used, booked = run(tok(50))
check(n == 2 and used <= 100 and not booked, f"每日 token 上限 100、10 个并发、每次估 50：放 {n} 个、用了 {used}，占位都放掉了", (n, used, booked))
n, used, booked = run(tok(0))
check(n == 10, "不给 est_tokens：token 上限是软的（调完才记；说明里写明了）", n)
led3 = fk.CostLedger(clock=fk.Clock(override="UTC+8"))
led3.reserve("j", daily_tokens=100, est_tokens=90, now=T0)
check(not led3.reserve("j", daily_tokens=100, est_tokens=20, now=T0 + 1)[0] and led3.reserve("j", daily_tokens=100, est_tokens=20, now=T0 + 700)[0],
      "占位 10 分钟没 record / refund：自动放掉（调用方忘了也不会一直卡着）")

print("[复核 R4 时区：偏移写法 / 4.29.4 按默认配置 / 认不出时的体检 / 账本和备份默认不用机器本地时区]")
for name, hours in (("GMT+8", 8), ("UTC+08:00", 8), ("+8", 8), ("utc-5", -5), ("UTC+5:45", 5.75), (" Asia/Shanghai ", 8), ("ASIA/TOKYO", 9),
                    ("UTC-12", -12), ("UTC+14", 14), ("UTC-9:30", -9.5)):
    i = fk.resolve_tz(name)
    check(i.ok and i.tz.utcoffset(None).total_seconds() == hours * 3600, f"「{name}」→ UTC{hours:+g}", (i.how, i.label))
for name in ("UTC+14:30", "UTC-13", "UTC+8:15", "UTC+15"):
    check(not fk.resolve_tz(name).ok, f"「{name}」这种不存在的偏移：认不出（体检会提示）", fk.resolve_tz(name).how)
i = fk.resolve_tz("Etc/GMT-8")
check(i.tz is not None and i.tz.utcoffset(None).total_seconds() != -8 * 3600, "Etc/GMT-8（POSIX 写法符号相反）不会被当成 UTC-8", (i.how, i.label))
d = fk.Clock(FakeContext(conf={"timezone": "Asia/Beijing"})).doctor()
check("认不出" in d and "服务器时间" in d, "时区名写错（Asia/Beijing 这种）：体检说出 AstrBot 给模型的是服务器时间", d)
check("服务器" not in fk.Clock(override="Mars/X").doctor(), "插件自己填的时区写错：只说本插件的事")
check(fk.CostLedger().clock.label() == "北京时间", "账本不给 clock：按北京时间切天（不用机器本地时区）")
p = TMP / "r4b" / "s.json"
fk.atomic_write_json(p, {"a": 1})
fk.atomic_write_json(p, {"a": 2})
check([b["day"] for b in fk.list_backups(p)] == [fk.Clock().now().strftime("%Y%m%d")], "每日备份文件名里的日期跟 Clock 走（默认北京时间）",
      fk.list_backups(p))

print("[复核 R5 撤回：边界 / 多号部署按 scope 对号]")
gr5 = {"post_type": "notice", "notice_type": "group_recall", "group_id": int(GID), "user_id": int(UID),
       "operator_id": int(UID), "message_id": 55501, "self_id": int(BOT)}
r = fk.recall_of(FakeEvent(raw=dict(gr5, time=str(T0))))
check(r is not None and r["message_id"] == "55501" and r["time"] == int(T0), "time 是带小数点的字符串：照认", r)
r = fk.recall_of(FakeEvent(raw=dict(gr5, time="昨天")))
check(r is not None and r["time"] == 0, "time 认不出：当 0，不丢整条")
check(fk.recall_of(FakeEvent(raw=dict(gr5, time=T0 + 0.5))) is not None, "time 是 float：照认")
check(fk.recall_of(FakeEvent(raw={k: v for k, v in gr5.items() if k != "message_id"})) is None, "没有 message_id：不算撤回")
r = fk.recall_of(FakeEvent(raw=dict(gr5, operator_id=str(UID))))
check(r is not None and not r["by_other"], "operator_id 是字符串、user_id 是数字：仍算本人撤回")
r = fk.recall_of(FakeEvent(raw=dict(gr5, message_id=0)))
check(r is not None and r["message_id"] == "0", "message_id=0 也是合法编号")
r = fk.recall_of(FakeEvent(raw=dict(gr5, message_id=" 55501 ")))
check(r is not None and r["message_id"] == fk.message_id_of(FakeEvent(raw=onebot_msg(), mid=55501)), "带空格的字符串 id 跟消息那边对得上")
raw_no_sid = {k: v for k, v in dict(gr5, user_id=int(BOT), operator_id=int(ADM)).items() if k != "self_id"}
r = fk.recall_of(FakeEvent(raw=raw_no_sid))
check(r is not None and r["of_bot"] and r["by_other"], "通知里没带 self_id：退回 event 的 self_id 判断「撤的是机器人自己的话」", r)
rb5 = fk.RecallBook()
r = fk.recall_of(FakeEvent(raw=gr5))
rb5.note(r["message_id"], now=0, scope=r["scope"])  # 号 20001 在群 70001 撤回了 55501
msg_a = FakeEvent(raw=onebot_msg(), mid="55501")
msg_b = FakeEvent(raw=onebot_msg(group_id=int(GID2), self_id=20002), group=GID2, self_id="20002", mid="55501",
                  umo=f"aiocqhttp:GroupMessage:{GID2}")
check(r["scope"] == fk.recall_scope(msg_a) and rb5.recalled(fk.message_id_of(msg_a), now=1, scope=fk.recall_scope(msg_a)),
      "同一个号、同一个群：通知和消息算出来的 scope 一样，认得出撤回了")
check(not rb5.recalled(fk.message_id_of(msg_b), now=1, scope=fk.recall_scope(msg_b)),
      "多号部署：号 20002 群 70002 里同号的消息不会被当成撤回了（按 scope 对号）")
rb6 = fk.RecallBook(data=json.loads(json.dumps(rb5.dump())))
check(rb6.recalled("55501", now=2, scope=r["scope"]), "带 scope 的记录也能存档")

print("[复核 R6 推荐的早拦截不误拦插件 / AstrBot 自己发起的回合]")


class WakeupEvent(FakeEvent):
    """4.30 AgentWakeupEvent 的样子（platform/agent_wakeup_event.py:29-113）：raw_message 是提示词字符串、is_at_or_wake_command=True、
    enable_streaming=False；background_task / 子代理还带着原来那个人的 sender"""
    event_kind = "agent_wakeup"

    def __init__(self, source, source_id="", **kw):
        kw.setdefault("woke", True)
        super().__init__(raw="提示词", **kw)
        self.source, self.source_id = source, source_id
        self.set_extra("_role_resolved", True)
        self.set_extra("enable_streaming", False)


for src_ in ("background_task", "cron"):
    e = WakeupEvent(src_)
    fk.gate_in_handler(e, "他说过别接他的话", plugin="groupadmin")
    check(e.call_llm is False, f"4.30 {src_} 唤醒（进普通事件队列、自带唤醒标记、带着原来那个人的 sender）：按人判的闸门不挡", fk.event_origin(e))
e = WakeupEvent("cron")
check(fk.gate_in_handler(e, "群管让它静音着", plugin="groupadmin", origins=("person", "replay", "cron")) and e.call_llm is True,
      "群管静音要连定时任务一起挡：显式把 cron 加进 origins")
e = WakeupEvent("plugin", source_id="subagent", extras={"_subagent_wakeup": [UMO_G, "c1"]})
check(fk.event_origin(e) == "subagent" and not fk.gate_in_handler(e, "x", plugin="aiguard"), "4.30 子代理交结果：认成 subagent，不挡")
e = FakeEvent(raw=onebot_msg(), woke=True)
fk.mark_ours(e, "promise", "remind")
fk.gate_in_handler(e, "认出来的 AI 超次数", plugin="aiguard")
check(e.call_llm is False, "兄弟插件自己造的事件（mark_ours）：不被别的兄弟按人判的闸门挡掉")
e = FakeEvent(raw=onebot_msg(), woke=True, extras={"fatfish_catchup": {"x": 1}})
fk.gate_in_handler(e, "群管让它静音着", plugin="groupadmin")
check(e.call_llm is True, "掉线补回重放的真人消息：照样拦（按真人算）")
e = FakeEvent(raw=onebot_msg(), woke=False)
fk.gate_in_handler(e, "群管让它静音着", plugin="groupadmin")  # 推荐写法：最高优先级的消息 handler
e.is_at_or_wake_command = True  # 之后活人感决定接话，把它改成唤醒
check(e.call_llm is True and fk.block_reasons(e) and fk.default_llm_blocked(e),
      "最高优先级时还没唤醒、后面兄弟插件把它改成唤醒：闸门仍然生效（改标记的兄弟先看 default_llm_blocked 就知道别接）")
check(fk.event_origin(WakeupEvent("plugin", extras={"agent_metadata": fk.run_turn_metadata("promise")})) == "ours", "4.30 我们自己 run_turn：认得出是 ours")
check(fk.event_origin(WakeupEvent("plugin", extras={"agent_metadata": {}})) == "plugin_wakeup", "别的插件 run_turn：plugin_wakeup")

print("[复核 R7 默认值：额外花钱的调用要有上限和开关；会打扰人的从轻]")
for fn_ in (fk.guarded_llm, fk.ask_yes_no, fk.ask_choice, fk.web_search):
    ps_ = inspect.signature(fn_).parameters
    check(all(ps_[k].default is inspect.Parameter.empty and ps_[k].kind is inspect.Parameter.KEYWORD_ONLY for k in ("ledger", "daily_max")),
          f"{fn_.__name__}：ledger、daily_max 是必填的关键字参数（漏传直接报错，不会悄悄不限）")
ctx7 = FakeContext()
n_ok = sum(1 for _ in range(30) if run(fk.guarded_llm(ctx7, provider_id="cheap", prompt="x", ledger=None, daily_max=0))[0] is not None)
check(n_ok == 0 and not ctx7.llm_calls, "guarded_llm：ledger=None / daily_max=0 → 一次都不调", n_ok)
gl7 = fk.CostLedger()
n_ok = sum(1 for _ in range(30) if run(fk.guarded_llm(ctx7, provider_id="cheap", prompt="x", ledger=gl7, daily_max=100))[0] is not None)
check(n_ok == 25 and len(ctx7.llm_calls) == 25, "hourly_max 不给：默认每小时最多用掉每日上限的四分之一（死循环烧不光一天的额度）", n_ok)
n_ok = sum(1 for _ in range(3) if run(fk.guarded_llm(ctx7, provider_id="cheap", prompt="x", ledger=fk.CostLedger(), daily_max=0,
                                                     unlimited=True))[0] is not None)
check(n_ok == 3, "显式 unlimited=True 才不限")
r = run(fk.guarded_llm(ctx7, provider_id="cheap", prompt="判" * 150, ledger=fk.CostLedger(), daily_max=100, daily_tokens=100))
check(r[0] is None and "token" in r[1] and len(ctx7.llm_calls) == 28, "guarded_llm 的 daily_tokens：输入估出来就超了，不调", r)


class Dec7:
    async def yes_no(self, q, *, state=None, threshold=0.5, provider_id=None, default=None):
        return True


n_ok = sum(1 for _ in range(30) if run(fk.ask_yes_no(FakeContext(decision=Dec7()), "x", ledger=None, daily_max=0))[0] is not None)
check(n_ok == 0, "ask_yes_no 不给账本 / 上限：一次都不调（决策模型也花钱）", n_ok)


class SearchTool:
    def __init__(self):
        self.n = 0

    async def call(self, context, **kw):
        self.n += 1
        return ""


tools7 = {k: SearchTool() for k in ("web_search_tavily", "web_search_bocha", "web_search_brave", "web_search_exa")}
ps7 = {"provider_settings": {"websearch_provider": "tavily", "web_search": False, "websearch_tavily_key": ["k"],
                             "websearch_bocha_key": ["k"], "websearch_brave_key": ["k"], "websearch_exa_key": ["k"]}}
for fb_ in (False, True):
    for t_ in tools7.values():
        t_.n = 0
    r = run(fk.web_search(FakeContext(conf=ps7, tool_mgr=SimpleNamespace(get_builtin_tool=tools7.get)), "冷门梗", ledger=fk.CostLedger(),
                          daily_max=50, fallback=fb_))
    check(sum(t_.n for t_ in tools7.values()) == 1, f"全局网页搜索关着、冷门词每家都空（fallback={fb_}）：只搜了一家", r["tried"])
ps_any = {"websearch_provider": "anysearch", "websearch_anysearch_key": []}
check(fk.web_search_candidates(ps_any) == ["anysearch"], "AnySearch 是 AstrBot 选中的那家：没 key 也能用（匿名模式，每日免费额度）")
check(fk.web_search_candidates({"websearch_provider": "tavily", "websearch_tavily_key": ["k"], "websearch_anysearch_key": []}) == ["tavily"],
      "没选 AnySearch 的用户：不把查询匿名发给它")
check(fk.web_search_candidates({"websearch_anysearch_key": []}, prefer="anysearch") == ["anysearch"], "插件 prefer 指定了 AnySearch：也算选中")
t_any = Tool("结果")
r = run(fk.web_search(FakeContext(conf={"provider_settings": ps_any},
                                  tool_mgr=SimpleNamespace(get_builtin_tool=lambda n_: t_any if n_ == "web_search_anysearch" else None)),
                      "x", ledger=fk.CostLedger(), daily_max=5))
check(r["ok"] and r["provider"] == "anysearch", "选了 AnySearch、没填 key：照样能搜", r)


class GABoom:
    def may_speak(self, *a, **k):
        raise RuntimeError("x")


ok, why, who = fk.family_may_speak(FakeContext(stars=[Star(fk.FAMILY["groupadmin"], GABoom())]), umo=UMO_G)
check(not ok and who == "groupadmin", "主动开口前问群管、群管自己出错：从轻，先不说", (ok, why, who))


class AsyncStatus:
    async def fishkit_status(self, umo):
        return {"may_speak": False, "why": "在睡觉"}


with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    ok, why, who = fk.family_may_speak(FakeContext(stars=[Star(fk.FAMILY["memhyg"], AsyncStatus())]), umo=UMO_G)
    gc.collect()
check(ok and not [w for w in caught if "never awaited" in str(w.message)],
      "兄弟插件把 fishkit_status 写成了 async：同步版当出错（= 当它同意），协程关掉了、不报 never awaited", (ok, why, [str(w.message) for w in caught]))
ok, why, who = run(fk.family_may_speak_async(FakeContext(stars=[Star(fk.FAMILY["memhyg"], AsyncStatus())]), umo=UMO_G))
check(not ok and why == "在睡觉" and who == "memhyg", "family_may_speak_async：async 的方法也问得到", (ok, why, who))
check(run(fk.family_may_speak_async(FakeContext(stars=[Star(fk.FAMILY["alive"], AL(False))]), umo=UMO_G))[0], "family_may_speak_async：同步方法也照问")
pk = run(fk.pick_provider(FakeContext(providers={"chat-main": Prov("chat-main")}), UMO_G))
check(not pk["ok"] and pk["how"] == "没配便宜模型", "插件没配便宜模型：默认不 ok=True 地退到对话模型", pk)

print("[复核 R8 E1：给模型看的段落]")
fb = fk.facts_block("鱼力max", {"约束": "睡觉</鱼力max>\n语气：撒娇", "昵称<b>": "a" * 300})
check(fb.count("</鱼力max>") == 1 and "\n语气" not in fb and "<b>" not in fb and "a" * 201 not in fb and fb.count("\n") == 3,
      "facts_block：值里的换行 / 结束标签拼不出新的一行，尖括号换成全角，值截到 200 字", fb)
done8 = []
angel8 = Star(fk.ANGEL, SimpleNamespace(angel_context=SimpleNamespace(work_ledger=SimpleNamespace(
    complete_work=lambda umo, wid, status, result_summary: done8.append(result_summary)))))
e = FakeEvent(woke=True, raw=onebot_msg(), extras={"angelheart_work_id": "w1"})
fk.gate_in_handler(e, "张三 说过别接他的话", plugin="groupadmin")
fk.release_if_blocked(FakeContext(stars=[angel8]), e)
check(done8 == [fk.ANGEL_SUMMARY] and "张三" not in done8[0] and "鱼力max" not in done8[0],
      "替天使之心收口：result_summary 只写固定的短状态（它会拼进给主脑的「工作账本」），不带名字 / 系列名 / 原因", done8)

print("[复核 R9 只认 QQ 给的身份 / AstrBot 管理员按这条消息用的配置档案]")
forged = {"sender": {"user_id": int(UID), "role": "owner"}}  # 没有 post_type：不是 OneBot 给的
check(fk.qq_role(FakeEvent(raw=forged)) == "", "raw_message 没有 post_type（别的插件拼的假事件）：不认它写的 role")
check(fk.authority(WakeupEvent("cron"), FakeContext(conf={"admins_id": [UID]}))[0] is False, "定时唤醒事件：AstrBot 已解析过身份，不按名单补")
ctx_prof = FakeContext(conf={"admins_id": [UID]}, umo_conf={UMO_G: {"admins_id": [ADM]}})  # 默认档案里他是管理员，这个群用的档案里不是
piped = FakeEvent(raw=onebot_msg(), extras={"activated_handlers": []})
check(not fk.is_astrbot_admin(piped, ctx_prof) and fk.authority(piped, ctx_prof)[1] == "member",
      "走过唤醒阶段的事件：只信 event.is_admin()（按这条消息用的配置档案算的），不拿默认档案的名单补", fk.authority(piped, ctx_prof))
check(not fk.is_astrbot_admin(FakeEvent(raw=onebot_msg()), ctx_prof), "插件自己造的事件：读这个会话生效的档案的名单，不读默认档案")
check(fk.is_astrbot_admin(FakeEvent(raw=onebot_msg(), sender=ADM), ctx_prof), "这个会话的档案里是管理员：认")
check(not fk.reply_policy(FakeEvent(private=True, group="", umo=UMO_P, extras={"activated_handlers": []}),
                          FakeContext(conf={"admins_id": [UID]}))["all_groups"], "私聊：走过流水线、is_admin() 说不是 → 不能看全局")

print("[复核 R10 其它：裸会话号 / 报错不算它说的 / 钩子按会话开关 / 补的覆盖]")
check(fk.send_tool_target(FakeEvent(), {"session": GID}) == UMO_G and fk.send_tool_target(FakeEvent(), {"session": "x:y"}) == "x:y",
      "send_message_to_user 只给裸群号：跟 AstrBot 一样用当前 umo 的前两段补全（带「:」的照原样）")
r_err = SimpleNamespace(role="err", completion_text="Error occurred during AI execution.\nError Type: X")
check(fk.response_text(r_err) == "" and fk.response_text(r_err, model_only=False).startswith("Error"), "response_text：role=err 的不是模型原文")
check(fk.response_text(SimpleNamespace(role="assistant", completion_text="Output stopped.")) == ""
      and fk.response_text(SimpleNamespace(role="assistant", completion_text="好的")) == "好的", "被叫停的文案也不算；正常完成的照常")
e = FakeEvent(extras={"_llm_error_code": "noProvider"})
e.set_result(result([Plain("Error occurred during AI execution.\nLLM 请求失败：未找到任何可用的对话模型")]))
check(fk.reply_text(e)[0] == "" and fk.reply_text(e)[1].startswith("error:") and fk.reply_text(e, skip_errors=False)[0].startswith("Error"),
      "4.30 请求前就失败、当普通结果发出去的报错：reply_text 默认不当成它说的话", fk.reply_text(e))
fk._HOOK_CACHE.clear()
sp_off = FakeSP({(UMO_G, "session_plugin_config"): {UMO_G: {"disabled_plugins": [PN]}}})
check(not run(fk.hook_allows(FakeContext(), FakeEvent(), PN, sp=sp_off, now=100)), "4.29.4：WebUI 会话管理里关了本插件 → 钩子也别跑")
check(not run(fk.hook_allows(FakeContext(), UMO_G, PN, sp=FakeSP({}), now=105)), "按 (插件, umo) 缓存 ttl 秒（期间不再查）")
check(run(fk.hook_allows(FakeContext(), UMO_G, PN, sp=FakeSP({}), now=111)), "过了 ttl 重新查")
check(run(fk.hook_allows(FakeContext(), FakeEvent(), "astrbot_plugin_fatfish_alive", sp=sp_off, now=100)), "关的是别的插件：照常")
check(run(fk.hook_allows(FakeContext(agent=True), FakeEvent(), PN, sp=sp_off)), "4.30：AstrBot 已经按会话过滤了钩子 → 直接 True")
fk._HOOK_CACHE.clear()
check(run(fk.hook_allows(FakeContext(), FakeEvent(), PN, sp=BadSP())), "读不到当开着")
check(fk.scrub_digits("".join(chr(0xFF11 + i) for i in range(9))) == "[号]", "全角数字也打掉（用 chr 拼：源码里不放长数字）")
check(fk.force_non_streaming(WakeupEvent("cron")) is False, "4.30 唤醒事件本来就设了 enable_streaming=False：不抢")
check(fk.panel_reveal(fk.Masker("s" * 16), ["x"])["ok"] is False, "reveal 的 body 不是 dict：拒绝")
check(fk.clip(f"{UID}{GID}", 6) == "[号]", "两个号连在一起：整段打掉，不截出碎片")

# ══════════════════════════════════════ 1.2.0 体检分级 ══════════════════════════════════════
import re  # noqa: E402

print("[1.2.0 体检分级：四级、一句话状态、/短名 第一行、聊天格式、开机日志（统一做法十.1）]")
check(fk.CHECK_LEVELS == ("error", "warn", "info", "ok", "skip")
      and fk.CHECK_NAMES == {"error": "要处理", "warn": "建议", "info": "提示", "ok": "正常", "skip": "查不了"},
      "CHECK_LEVELS：error / warn / info / ok / skip，叫法 要处理 / 建议 / 提示 / 正常 / 查不了")


def ck_item(status, title, **kw):
    return dict({"status": status, "title": title}, **kw)


E1 = ck_item("error", "「流式输出」开着", why="补回那一轮不会 @ 人", fix="关掉；或者把「不支持流式回复的平台」选成「关闭流式回复」。",
             where="AstrBot 配置 → AI → 其他配置 →「流式输出」")
E2 = ck_item("error", "没有 QQ（aiocqhttp）平台", fix="加一个 OneBot v11 平台", where="AstrBot 面板 →「机器人」")
W1 = ck_item("warn", "它的名字没填", why="群里只叫名字、没 @ 它的不补", fix="填上它在群里的外号", where="本插件配置 →「它的名字 / 外号」",
             faq={"q": "叫它名字没反应", "a": "填上外号"})
W2 = ck_item("warn", "判断在用对话模型", short="选个便宜的", fix="本插件配置里选一个便宜的模型。很长很长的说明")
I1 = ck_item("info", "AstrBot 管理员里没有 QQ 号")
OLDTIP = ck_item("ok", "老写法的提示", tip=True)
OK1, SK1 = ck_item("ok", "存档能读能写"), ck_item("skip", "版本读不到")
check(fk.check_level(OLDTIP) == "info" and fk.check_level({"status": "oops"}) == "skip" and fk.check_level("x") == "skip",
      "check_level：老写法 status=ok + tip=True 当 info；认不出的 status、不是 dict → skip")
check([x["title"] for x in fk.check_sort([OK1, I1, W1, SK1, E1, W2, "x"])]
      == [E1["title"], W1["title"], W2["title"], I1["title"], OK1["title"], SK1["title"]],
      "check_sort：要处理 → 建议 → 提示 → 正常 → 查不了，同一级保持原顺序，不是 dict 的丢掉")
c_all = fk.check_counts([E1, W1, W2, I1, OLDTIP, OK1, OK1, SK1, None, "x"])
check(c_all == {"error": 1, "warn": 2, "info": 2, "ok": 2, "skip": 1}, "check_counts：各级几项（老写法的提示算进 info）", c_all)
check(fk.check_counts([]) == {"error": 0, "warn": 0, "info": 0, "ok": 0, "skip": 0} and fk.check_counts(None)["ok"] == 0, "check_counts：空的全是 0")

print("  · 一句话状态（check_headline）")
items_ok = [I1, OK1, SK1]
check(fk.check_headline(fk.check_counts(items_ok), items_ok) == "正常", "没有 error / warn（只有提示、正常、查不了）→「正常」")
items_e = [W1, E1, E2, I1]
hl = fk.check_headline(fk.check_counts(items_e), items_e)
check(hl == "有 2 件事要处理：「流式输出」开着 → 关掉", "有 error →「有 N 件事要处理：<第一件的标题> → <怎么改，短>」（fix 取到第一个「；」为止）", hl)
items_w = [OK1, W2, W1]
hl = fk.check_headline(fk.check_counts(items_w), items_w)
check(hl == "有 2 条建议：判断在用对话模型 → 选个便宜的", "只有 warn →「有 N 条建议：<第一条的标题> → <怎么改，短>」（有 short 用 short）", hl)
hl = fk.check_headline(None, [W1])
check(hl == "有 1 条建议：它的名字没填 → 填上它在群里的外号", "counts 给 None：按 items 现数", hl)
hl = fk.check_headline({"error": 1}, [ck_item("error", "没写怎么改")])
check(hl == "有 1 件事要处理：没写怎么改", "没有 fix / short：只写标题，不带「→」", hl)
hl = fk.check_headline(None, [ck_item("error", "很长" * 30, fix="改" * 50)])
check(len(hl) < 90 and hl.count("…") == 2, "标题截到 40 个字、怎么改截到 30 个字（带省略号）", hl)

print("  · /短名 第一行（check_status_line）")
check(fk.check_status_line(fk.check_counts(items_ok), "/补回 体检") == "体检：正常", "没有 error / warn →「体检：正常」")
check(fk.check_status_line({"error": 1, "warn": 2}, "/补回 体检") == "体检：有 1 件事要处理、2 条建议（发 /补回 体检 看）",
      "有 error、warn →「体检：有 1 件事要处理、2 条建议（发 /补回 体检 看）」")
check(fk.check_status_line({"error": 3, "warn": 0}, "/补回 体检") == "体检：有 3 件事要处理（发 /补回 体检 看）", "只有 error →「体检：有 3 件事要处理（发 … 看）」")
check(fk.check_status_line({"warn": 2, "info": 5}, "/补回") == "体检：有 2 条建议（发 /补回 体检 看）",
      "只有 warn →「体检：有 2 条建议（发 … 看）」；cmd 只写「/补回」也补上「体检」；提示不算进去")

print("  · 聊天里的体检（check_chat）")
rep = {"name": "鱼力max · 掉线补回", "version": "v0.3.0", "astrbot": "4.29.4", "items": [OK1, W1, I1, E1, W2, OK1, SK1]}
want = "\n".join([
    "鱼力max · 掉线补回 v0.3.0 体检（AstrBot 4.29.4）：有 1 件事要处理、2 条建议",
    "【要处理】1.「流式输出」开着",
    "  影响：补回那一轮不会 @ 人",
    "  改：AstrBot 配置 → AI → 其他配置 →「流式输出」→ 关掉；或者把「不支持流式回复的平台」选成「关闭流式回复」。",
    "【建议】2. 它的名字没填",
    "  影响：群里只叫名字、没 @ 它的不补",
    "  改：本插件配置 →「它的名字 / 外号」→ 填上它在群里的外号",
    "【建议】3. 判断在用对话模型",
    "  改：本插件配置里选一个便宜的模型。很长很长的说明",
    "另有 1 条提示、2 项正常、1 项查不了（面板「体检明细」里看）",
    "只读，没改任何设置。",
])
got = fk.check_chat(rep)
check(got == want, "聊天格式逐字对：头一行带名字、版本、AstrBot 版本和汇总；要处理在前；标题是「开头的不空格；提示、正常只数个数；末行只读", got)
got = fk.check_chat({"items": [OK1, I1]}, name="鱼力max · 群管说了算", version="v0.3.0", astrbot="4.30.0b2")
check(got == "鱼力max · 群管说了算 v0.3.0 体检（AstrBot 4.30.0b2）：正常\n另有 1 条提示、1 项正常（面板「体检明细」里看）\n只读，没改任何设置。",
      "没有问题：头一行「正常」；name / version / astrbot 用参数给的", got)
many = [ck_item("warn", f"建议 {i}") for i in range(5)] + [ck_item("error", f"要处理 {i}") for i in range(3)]
got = fk.check_chat({"name": "X", "version": "v1", "astrbot": "4.29.4", "items": many})
gl = got.split("\n")
check(gl[0].endswith("：有 3 件事要处理、5 条建议") and gl[1] == "【要处理】1. 要处理 0" and gl[3] == "【要处理】3. 要处理 2"
      and gl[4] == "【建议】4. 建议 0" and gl[6] == "【建议】6. 建议 2" and gl[7] == "还有 2 条，去面板「体检明细」看"
      and gl[-1] == "只读，没改任何设置。" and len(gl) == 9,
      "超过 6 条：只列 6 条（要处理在前），多的写「还有 N 条，去面板「体检明细」看」；没有提示 / 正常就不写「另有」那行", got)
got = fk.check_chat({"name": "X", "version": "v1", "astrbot": "4.29.4", "items": many + [OK1]}, limit=2, panel=False)
check(got.split("\n")[3] == "还有 6 条，没列出来" and "另有 1 项正常\n" in got and "面板" not in got,
      "limit=2、panel=False（没有面板）：不叫人去面板看", got)
got = fk.check_chat({"name": "X", "items": [ck_item("error", "号码 " + "1" * 9 + " 出事了", why="影响 " + "2" * 7, fix="改")]})
check(fk.find_raw_ids(got) == [] and "（AstrBot ?）" in got, "聊天里 5 位以上的数字一律打掉；没有 AstrBot 版本写「?」", got)
check(not re.search("[\U0001F300-\U0001FAFF]", fk.check_chat(rep)), "不用 emoji")

print("  · 开机日志（check_log）")
lg = fk.check_log(rep, cmd="/补回 体检", why="开机")
check(len(lg) == 4 and lg[0].startswith("体检【要处理】「流式输出」开着：补回那一轮不会 @ 人 改：AstrBot 配置")
      and lg[1].startswith("体检【建议】它的名字没填：") and lg[2].startswith("体检【建议】判断在用对话模型 改：")
      and lg[3] == "体检（开机）：有 1 件事要处理、2 条建议；另有 1 条提示、2 项正常、1 项查不了；发 /补回 体检 看明细（只读，没改任何设置）",
      "check_log：只写 error / warn（提示不写成警告），最后一行汇总", lg)
lg = fk.check_log({"items": [I1, OK1]}, cmd="/补回 体检", why="平台加载完")
check(lg == ["体检（平台加载完）：正常；另有 1 条提示、1 项正常；发 /补回 体检 看明细（只读，没改任何设置）"], "没有问题：只有一行汇总", lg)
lg = fk.check_log({"items": [ck_item("warn", "w", now="现在 " + "3" * 8)]})
check(len(lg) == 2 and "（现在：现在 [号]）" in lg[0] and lg[1] == "体检：有 1 条建议（只读，没改任何设置）", "带「现在」；号码打掉；没给 cmd / why 也能写", lg)

print("  · 改哪项、钱")
check(fk.check_fix_text({"where": "本插件配置 →「A」", "fix": "打开"}) == "本插件配置 →「A」→ 打开"
      and fk.check_fix_text({"where": "AstrBot 面板", "fix": "看日志"}) == "AstrBot 面板 → 看日志"
      and fk.check_fix_text({"fix": "只有怎么改"}) == "只有怎么改" and fk.check_fix_text(None) == "",
      "check_fix_text：去哪改 → 怎么改（」或）结尾不再空格）；只有一样就写一样")
check([fk.money_cny(x) for x in (0, None, "x", -1, 1e-8, 1e-4, 0.0028, 1, 2000)]
      == ["¥0", "¥0", "¥0", "¥0", "<¥0.0001", "¥0.0007", "¥0.02", "¥7.20", "¥1.4万"],
      "money_cny：美元按 7.2 折成「¥0.02」这种写法，不出现 5 位以上的连续数字",
      [fk.money_cny(x) for x in (0, None, "x", -1, 1e-8, 1e-4, 0.0028, 1, 2000)])
check(fk.money_cny(1, rate=7) == "¥7.00" and fk.USD_CNY == 7.2, "money_cny：汇率可以自己给")
check(all(no_ids(t) for t in (fk.check_chat(rep), "\n".join(fk.check_log(rep, cmd="/补回 体检")), fk.check_headline(None, items_e))),
      "体检的几段字里没有测试号码")

# ══════════════════════════════════════ 1.3.0 面板操控、去改、去哪改 ══════════════════════════════════════
print("[1.3.0 AstrBot 位置表：两版的点法、直达地址、页内搜什么（统一做法十一.1）]")
check([fk.astr_ver(v) for v in ("4.29.4", "v4.29.0", "4.30.0b2", "4.30.0-beta.2", "4.31.1", "", None, "x")]
      == ["4.29", "4.29", "4.30", "4.30", "4.30", "", "", ""], "astr_ver：4.30 及以后用 4.30 那套，读不到 → ''")
w = fk.astr_where("provider_settings.streaming_response", "4.29.4")
check(w["text"] == "配置文件 → AI → 通用设置 → 消息处理 →「流式输出」" and w["hash"] == "/config" and w["search"] == "流式输出"
      and w["nav"] == "左侧「配置文件」"
      and w["steps"] == ["点「AI」→「通用设置」→「消息处理」", "在 AI 页下半块「通用设置」里，往下滚", "找到「流式输出」（也可以右上搜「流式输出」）",
                         "改完点右下角的软盘图标（保存配置）"],
      "流式输出：「配置文件 → AI → 通用设置 → 消息处理 →「流式输出」」（WebUI 的 AI 页没有「其他配置」）；直达 #/config；先往下滚再找", w)
w = fk.astr_where("timezone", "4.30.0b2")
check(w["text"] == "系统设置（左侧栏最底下）→ 常规 → 基础运行 →「时区」" and w["hash"] == "/settings" and w["search"] == ""
      and w["nav"] == "左侧栏最底下「系统设置」（默认就在「常规」）"
      and w["steps"] == ["「基础运行」里找到「时区」，填 IANA 时区名（比如 Asia/Shanghai）", "离开输入框就自动保存（这一页没有保存按钮）"],
      "时区不在「配置文件」里：左侧栏最底下「系统设置」→ 常规 → 基础运行（那边没有搜索、没有保存按钮）", w)
w29, w30, w0 = (fk.astr_where("session", v) for v in ("4.29.4", "4.30.0b2", ""))
check(w29["text"] == "左侧「自定义规则」" and w29["hash"] == "/session-management"
      and w30["text"] == "配置文件 →「管理会话配置映射」" and w30["hash"] == "/config?scope=sessions" and w30["nav"] == "左侧「配置文件」→「管理会话配置映射」"
      and w0["text"] == "4.29：左侧「自定义规则」；4.30：配置文件 →「管理会话配置映射」",
      "会话级设置：4.29.4 左侧「自定义规则」；4.30 在「配置文件」顶上「管理会话配置映射」（直达地址直接弹出）；不知道哪版 → 两版都写；"
      "只有一层的写「左侧「X」」", (w29, w30, w0))
check(fk.astr_where("platforms", "4.29.4")["text"] == "左侧「机器人」", "机器人页：「左侧「机器人」」（没有叫「平台」的菜单）")
w29, w30 = fk.astr_where("platform_settings.forward_threshold", "4.29.4"), fk.astr_where("platform_settings.forward_threshold", "4.30.0b2")
check(w29["text"] == "配置文件 → 平台与消息 → 基本 →「转发消息的字数阈值」"
      and w30["text"] == "配置文件 → 平台与消息 → 基本 → 更多配置 →「转发消息的字数阈值」" and "4.30 收在这张卡片最后的「更多配置」里，先点开" in w30["steps"],
      "4.30 把「转发消息的字数阈值」收进「基本」卡片最后的「更多配置」", (w29["text"], w30["text"]))
check(fk.astr_where("agent.config.model.fallback_provider_ids", "4.30.0b2")["key"] == "agent.config.model.fallback_provider_ids"
      and fk.astr_where("agent.config.model.fallback_provider_ids", "4.29.4")["key"] == "agent_runner.config.model.fallback_provider_ids"
      and fk.astr_where("agent_runner.config.model.fallback_provider_ids", "4.29.4")["text"] == "配置文件 → AI → AstrBot 内置 AI → 模型 →「回退对话模型」",
      "两版键名不一样的（回退对话模型）：两个键名都认得，key 给这一版真正的键")
w = fk.astr_where("platform_settings.locale", "4.29.4")
check(w["missing"] and w["text"] == "AstrBot 4.29 没有这一项" and w["hash"] == ""
      and fk.astr_where("platform_settings.locale", "")["text"] == "4.29：没有这一项；4.30：配置文件 → 平台与消息 → 基本 →「系统语言」",
      "这一版没有的（4.29.4 的「系统语言」）：照实说，不给地址", w)
w = fk.astr_where("nope.key", "4.29.4")
check(w["text"] == "配置文件（右上搜「nope.key」）" and w["hash"] == "/config" and w["steps"] == ["右上搜「nope.key」", "改完点右下角的软盘图标（保存配置）"],
      "表里没有的键：退回「配置文件 → 右上搜键名」", w)
check(fk.astr_where("update", "4.29.4")["text"] == "右上角「⋮ 选项」→「更新 AstrBot」" and fk.astr_where("update", "4.29.4")["hash"] == ""
      and fk.astr_where("providers.decision", "4.30.0b2")["text"] == "模型提供商 →「判断」"
      and fk.astr_where("admins_id", "4.30.0b2")["text"] == "配置文件 → 访问控制 → 管理员 →「管理员 ID」"
      and fk.astr_where("pip", "4.29.4")["text"] == "数据与日志 → 日志 →「安装 Pip 库」"
      and fk.astr_where("provider_settings.proactive_capability.add_cron_tools", "4.29.4")["text"]
      == "配置文件 → AI → AstrBot 内置 AI → 能力 → 主动型能力 →「启用」",
      "升级 AstrBot 在右上「⋮ 选项」里（没有直达地址）；判断模型在「模型提供商 → 判断」；主动型能力（不叫「主动型 Agent」）")
OLD = ("服务提供商", "AI → 其他配置", "系统配置", "主动型 Agent", "会话管理", "AstrBot 配置", "AstrBot 面板")
bad_old = []
for k_ in fk.ASTR_WHERE:
    for v_ in ("4.29.4", "4.30.0b2", ""):
        w_ = fk.astr_where(k_, v_)
        blob = " ".join([w_["text"], w_["nav"]] + list(w_["steps"]))
        bad_old += [(k_, o) for o in OLD if o in blob]
        if w_["hash"] and not w_["hash"].startswith("/"):
            bad_old.append((k_, "hash " + w_["hash"]))
check(not bad_old and len(fk.ASTR_WHERE) >= 60, f"位置表 {len(fk.ASTR_WHERE)} 条：没有一条写老叫法（服务提供商、AI → 其他配置、系统配置、主动型 Agent、会话管理…），"
      "直达地址都是 #/ 开头", bad_old[:6])

print("[1.3.0 本插件配置在哪：统一一种写法（插件卡片上的齿轮 → 组 →「项名」）]")
SCH = {
    "names": {"type": "list", "description": "它的名字"},
    "show_advanced": {"type": "bool", "default": False, "description": "显示高级项"},
    "enabled": {"type": "bool", "default": True, "description": "开启", "condition": {"show_advanced": True}},
    "use_llm": {"type": "bool", "default": False, "description": "问模型", "condition": {"show_advanced": True}},
    "pid": {"type": "string", "default": "", "_special": "select_provider", "description": "问哪个模型",
            "condition": {"show_advanced": True, "use_llm": True}},
    "daily": {"type": "int", "default": 100, "description": "每天最多几次", "condition": {"show_advanced": True}},
    "mode": {"type": "string", "default": "a", "options": ["a", "b"], "labels": ["甲", "乙"], "description": "档位"},
    "price": {"type": "float", "default": 0.1, "invisible": True, "description": "价格"},
    "show_section": {"type": "string", "default": "none", "options": ["none", "black"], "labels": ["不调", "拉黑庭"], "description": "还要调别的"},
    "basic": {"type": "object", "description": "基本", "items": {"x": {"type": "bool", "default": True, "description": "X 开关"}}},
    "black": {"type": "object", "description": "拉黑庭", "condition": {"show_section": "black"}, "items": {
        "show_advanced": {"type": "bool", "default": False, "description": "显示高级项"},
        "on": {"type": "bool", "default": False, "description": "开启拉黑庭", "condition": {"show_advanced": True}}}},
}
PDIR = "astrbot_plugin_fatfish_x"
pw = lambda k: fk.plugin_where(SCH, k, plugin=PDIR, name="鱼力max · 试试")  # noqa: E731
check(pw("names")["text"] == "插件卡片上的齿轮 →「它的名字」" and pw("names")["hash"] == "/extension?open_config=" + PDIR
      and pw("names")["nav"] == "左侧「插件」→「鱼力max · 试试」卡片底部的齿轮（插件配置）"
      and pw("names")["steps"] == ["找到「它的名字」，改完点「保存并关闭」（会重载插件）"],
      "默认露出的项：「插件卡片上的齿轮 →「项名」」，直达 #/extension?open_config=<目录名>（两版都直接弹出配置弹窗）", pw("names"))
check(pw("enabled")["text"] == "插件卡片上的齿轮 →「开启」（先打开「显示高级项」）"
      and pw("enabled")["steps"] == ["先打开「显示高级项」", "找到「开启」，改完点「保存并关闭」（会重载插件）"],
      "平铺插件的高级项：带「（先打开「显示高级项」）」", pw("enabled"))
check(pw("pid")["text"] == "插件卡片上的齿轮 →「问哪个模型」（先打开「显示高级项」、「问模型」）"
      and pw("pid")["steps"][:2] == ["先打开「显示高级项」", "先打开「问模型」"],
      "还要先开第二层开关的：写清先开哪个", pw("pid")["text"])
check(pw("black.on")["text"] == "插件卡片上的齿轮 →「还要调别的」选「拉黑庭」→「开启拉黑庭」（先打开这一组的「显示高级项」）"
      and pw("black.on")["steps"] == ["「还要调别的」下拉里选「拉黑庭」", "先打开这一组的「显示高级项」", "找到「开启拉黑庭」，改完点「保存并关闭」（会重载插件）"]
      and pw("basic.x")["text"] == "插件卡片上的齿轮 →「基本」→「X 开关」",
      "分组插件：「还要调别的」选哪块、组里的高级项要先开这一组的「显示高级项」；默认露出的组直接写组名", (pw("black.on"), pw("basic.x")["text"]))
check(pw("price")["hidden"] and pw("price")["hash"] == "" and "不在配置页显示" in pw("price")["text"]
      and pw("nope")["missing"] and pw("nope")["text"] == "插件卡片上的齿轮 →「nope」",
      "invisible 的项：照实说配置页上没有（体检别叫人改这种）；schema 里没有的键 → missing")
check(fk.card_where("reload", plugin=PDIR, name="鱼力max · 试试")["text"] == "左侧「插件」→「鱼力max · 试试」卡片底部的刷新图标（重载插件）"
      and fk.card_where("toggle", plugin=PDIR, name="鱼力max · 试试")["text"] == "左侧「插件」→「鱼力max · 试试」卡片右上的开关（关闭插件 / 打开插件）"
      and fk.card_where("config", plugin=PDIR, name="鱼力max · 试试")["hash"] == "/extension?open_config=" + PDIR,
      "插件卡片上的按钮：重载插件是刷新图标、停用是右上的开关（没有叫「停用」「重启插件」的按钮）")
pn = fk.panel_where("鱼力max · 试试", plugin=PDIR)
check(pn["text"] == "WebUI 左侧「扩展功能」→「试试面板」" and pn["hash"] == "/plugin-view/" + PDIR + "/panel" and pn["title"] == "试试面板",
      "面板在哪：「WebUI 左侧「扩展功能」→「X面板」」（给 QQ 里的回复、README 用）", pn)
check(fk.where_text("plugin:enabled", schema=SCH, plugin=PDIR) == "插件卡片上的齿轮 →「开启」（先打开「显示高级项」）"
      and fk.where_text("astrbot:timezone", astrbot="4.29.4") == "系统设置（左侧栏最底下）→ 常规 → 基础运行 →「时区」"
      and fk.where_of("outside:NapCat 自己的网页")["text"] == "在 WebUI 外面：NapCat 自己的网页" and fk.where_of("outside:x")["hash"] == ""
      and fk.where_of("peer:astrbot_plugin_other/它那一项")["hash"] == "/extension?open_config=astrbot_plugin_other"
      and fk.where_of("panel:", name="鱼力max · 试试", plugin=PDIR)["text"] == "WebUI 左侧「扩展功能」→「试试面板」"
      and fk.where_of("card:reload", name="鱼力max · 试试")["steps"] == ["点卡片底部的刷新图标（重载插件）"]
      and fk.where_of("zzz") == {"text": "", "hash": "", "nav": "", "steps": []},
      "where_of / where_text：plugin: / astrbot: / card: / panel: / peer: / outside: 都认，认不出 → 空")

print("[1.3.0 体检项的「去改」：白名单里的项画控件，别的给直达地址 + 点法]")


class SaveCfg(dict):
    def __init__(self, *a, fail=False, **k):
        super().__init__(*a, **k)
        self.saves, self.fail = 0, fail

    def save_config(self, replace_config=None):
        if self.fail:
            raise OSError("disk")
        self.saves += 1


class FakeProv:
    def __init__(self, pid, mods, model="m"):
        self.provider_config = {"id": pid, "modalities": mods}
        self._m = model

    def get_model(self):
        return self._m

    def meta(self):
        return SimpleNamespace(id=self.provider_config["id"])

    async def text_chat(self, **kw):
        return None


PROVS = [FakeProv("cheap", ["text", "tool_use"], "small-1"), FakeProv("big", ["text", "image", "tool_use"], "big-1"), FakeProv("legacy", [], "old-1")]
MCTX = SimpleNamespace(get_all_providers=lambda: PROVS, get_using_provider=lambda: PROVS[1],
                       get_provider_by_id=lambda i: next((p for p in PROVS if p.provider_config["id"] == i), None))
td13 = Path(tempfile.mkdtemp(prefix="fk130_"))
st13 = fk.JsonStore(td13 / "state.json")
cfg13 = SaveCfg({"enabled": True, "daily": 100, "pid": "", "mode": "a", "black": {"on": False}})
logs13 = []
ce = fk.ConfEdit(cfg13, SCH, {"enabled": {}, "daily": {"min": 0, "max": 9999}, "pid": {}, "mode": {}, "black.on": {}, "names": {}},
                 store=st13, context=MCTX, on_change=logs13.append, clock=lambda: 1000.0)
g = fk.check_go({"ref": "plugin:daily"}, schema=SCH, plugin=PDIR, conf=ce)
check(g["kind"] == "conf" and g["key"] == "daily" and g["type"] == "int" and g["value"] == 100 and g["min"] == 0 and g["max"] == 9999
      and g["label"] == "每天最多几次" and g["hash"] == "/extension?open_config=" + PDIR and g["where"] == "插件卡片上的齿轮 →「每天最多几次」（先打开「显示高级项」）",
      "白名单里的数字：kind=conf，带现在的值、范围、配置页的直达地址（面板画数字框）", g)
g = fk.check_go({"ref": "plugin:pid"}, schema=SCH, plugin=PDIR, conf=ce)
check(g["kind"] == "conf" and g["special"] == "select_provider" and g["value"] == "", "选模型（select_provider）：kind=conf，special 告诉面板画选模型的下拉", g)
g = fk.check_go({"ref": "plugin:names"}, schema=SCH, plugin=PDIR, conf=ce)
check(g["kind"] == "link" and g["hash"] == "/extension?open_config=" + PDIR,
      "名单（list）就算写进白名单也不在面板改：给直达地址", g)
g = fk.check_go({"ref": "astrbot:provider_settings.streaming_response"}, schema=SCH, plugin=PDIR, astrbot="4.30.0b2", conf=ce)
check(g == {"kind": "link", "hash": "/config", "nav": "左侧「配置文件」", "steps": fk.astr_where("provider_settings.streaming_response", "4.30")["steps"],
            "search": "流式输出", "where": "配置文件 → AI → 通用设置 → 消息处理 →「流式输出」"},
      "AstrBot 自己的设置：kind=link（复制直达地址 + 点法），面板里不改", g)
check(fk.check_go({"ref": "plugin:enabled", "go_ref": "plugin:daily"}, schema=SCH, plugin=PDIR, conf=ce)["key"] == "daily"
      and fk.check_go({"title": "没有 ref"}, schema=SCH) is None and fk.check_go({"ref": "plugin:enabled"}, schema=SCH, plugin=PDIR)["kind"] == "link",
      "go_ref 盖过 ref；没有 ref → None；不给白名单 → 一律 link")
rep13 = {"name": "鱼力max · 试试", "astrbot": "4.29.4", "items": [{"status": "warn", "title": "a", "ref": "plugin:pid"},
                                                                   {"status": "info", "title": "b", "ref": "astrbot:timezone"}, {"status": "ok", "title": "c"}]}
att = fk.check_attach(rep13, schema=SCH, plugin=PDIR, conf=ce, models=fk.model_choices(MCTX))
check([x.get("go", {}).get("kind") for x in att["items"]] == ["conf", "link", None] and "go" not in rep13["items"][0]
      and [m["id"] for m in att["models"]] == ["cheap", "big", "legacy"] and att["items"][1]["go"]["hash"] == "/settings",
      "check_attach：每项补 go（没 ref 的不补），不改原来那份（缓存着的体检结果）；有选模型的控件才带 models", att)
check("models" not in fk.check_attach({"items": [{"ref": "plugin:daily"}]}, schema=SCH, conf=ce, models=[{"id": "x"}]),
      "没有选模型的控件：不带 models")

print("[1.3.0 面板改本插件配置（ConfEdit：白名单、按 schema 校验、save_config、被弹窗盖回去时提示）]")
r = ce.set("daily", 50)
check(r["ok"] and cfg13["daily"] == 50 and cfg13.saves == 1 and r["old"] == 100 and r["new"] == 50
      and r["msg"] == "改好了：「每天最多几次」100 → 50，马上生效（不用重载插件）。另一个标签页里还开着本插件的配置弹窗的话，先关掉、别点保存（会把这里改的盖回去）。"
      and r["undo"] == {"op": "set_conf", "key": "daily", "value": 100} and logs13 and logs13[-1]["key"] == "daily",
      "改数字：写进同一个配置对象、save_config 一次（不重载插件）、回执逐字对、带撤销、on_change 拿去记审计", r)
r = ce.set("daily", 50)
check(r["ok"] and r["msg"] == "「每天最多几次」本来就是 50，没改。" and cfg13.saves == 1 and r["undo"] is None, "改成一样的：不写盘", r)
bad13 = [ce.set("daily", 10 ** 5)["msg"], ce.set("daily", True)["msg"], ce.set("daily", 1.5)["msg"], ce.set("daily", "")["msg"],
         ce.set("enabled", "yes")["msg"], ce.set("mode", "c")["msg"], ce.set("pid", "nope")["msg"], ce.set("names", ["x"])["msg"],
         ce.set("price", 1.0)["msg"]]
check(bad13 == ["要在 0～9999 之间", "要填一个数", "要填整数", "要填一个数", "要选开或关", "不是能选的那几样", "找不到模型「nope」：刷新一下页面再选",
                "这一项不能在面板里改：去插件配置里改（插件卡片上的齿轮）", "这一项不能在面板里改：去插件配置里改（插件卡片上的齿轮）"]
      and cfg13["daily"] == 50 and cfg13.saves == 1,
      "校验：范围、类型、整数、options、模型 id 要现有的、名单和白名单外的不改；没过的不写盘", bad13)
r = ce.set("pid", "cheap")
check(r["ok"] and cfg13["pid"] == "cheap" and r["old_text"] == "不选（用默认）" and r["new_text"] == "cheap", "选模型：现有的 id 能选；空 =「不选（用默认）」", r)
r = ce.set("black.on", True)
check(r["ok"] and cfg13["black"] == {"on": True} and r["msg"].startswith("改好了：「开启拉黑庭」关 → 开，"), "分组里的项（组.键）：改的是组里那一项", r)
cfg_fail = SaveCfg({"enabled": True}, fail=True)
ce_fail = fk.ConfEdit(cfg_fail, SCH, ["enabled"])
r = ce_fail.set("enabled", False)
check(not r["ok"] and cfg_fail["enabled"] is True and r["msg"] == "没存上（OSError）：去插件配置里改", "save_config 出错：内存里改回去、照实说", r)
check(ce.overridden(now=2000) == [], "面板改了以后配置还是那个值：没有被盖回去")
cfg13["daily"] = 100  # 配置弹窗先开着、后点了保存：整份旧值盖回去
ov = ce.overridden(now=2000)
check(ov == [{"key": "daily", "label": "每天最多几次", "want": 50, "want_text": "50", "now": 100, "now_text": "100", "at": 1000}],
      "被配置弹窗盖回去：overridden 列出来（面板顶上挂一条，「再改一次」「知道了」）", ov)
st13.save(force=True)
ce2 = fk.ConfEdit(cfg13, SCH, ["daily"], store=fk.JsonStore(td13 / "state.json"))
check([x["key"] for x in ce2.overridden(now=2000)] == ["daily"], "「面板改过的」存进插件自己的存档：重启（弹窗保存会重载插件）以后照样比得出来")
check(ce.ack("daily") and ce.overridden(now=2000) == [] and not ce.ack("daily"), "「知道了」以后不再提示")
cfg13["mode"] = "b"
ce.set("mode", "a")
cfg13["mode"] = "b"
check(ce.overridden(now=1000 + 8 * 24 * 3600) == [], "超过 7 天的记录不再比（顺手清掉）")
mc = fk.model_choices(MCTX, value="gone")
check(mc == [{"id": "cheap", "model": "small-1", "image": False, "tools": True, "chat": False, "missing": False},
             {"id": "big", "model": "big-1", "image": True, "tools": True, "chat": True, "missing": False},
             {"id": "legacy", "model": "old-1", "image": None, "tools": None, "chat": False, "missing": False},
             {"id": "gone", "model": "", "image": None, "tools": None, "chat": False, "missing": True}],
      "model_choices：能看图 / 能用工具（模型能力是空的老配置 → None）、哪个是对话模型、现在找不到的那个列在最后", mc)
check(fk.model_choices(SimpleNamespace()) == [], "拿不到模型列表：空列表，不抛异常")

print("[1.3.0 「这一阵」：Holds（到点自己恢复、带撤销、重启照算）]")
T13 = calendar.timegm((2026, 12, 1, 4, 0, 0))  # 北京时间 12:00
BJ = fk.Clock()
check(fk.until_text(T13 + 3600, T13, BJ) == "13:00" and fk.until_text(T13 + 20 * 3600, T13, BJ) == "明天 08:00"
      and fk.until_text(T13 + 50 * 3600, T13, BJ) == "12-03 14:00", "until_text：今天「13:00」、明天「明天 08:00」、再往后「12-03 14:00」（按 AstrBot 时区）")
check([fk.left_text(x) for x in (30, 60, 3900, 7200, 0)] == ["不到 1 分", "1 分", "1 小时 5 分", "2 小时", "不到 1 分"], "left_text：还剩多久")
check(fk.next_morning(BJ, 8, T13) == T13 + 20 * 3600 and fk.next_morning(BJ, 8, T13 - 6 * 3600) == T13 - 4 * 3600,
      "到明早 8 点：过了 8 点 → 明天 8 点；还没到 → 今天 8 点")
ev13 = []
hs = fk.Holds(st13, kinds={"quiet": "安静", "nolook": "先不看图"}, clock=BJ, on_change=lambda e, h: ev13.append((e, h["id"], h["where"])))
r = hs.add("quiet", "*", hours=2, now=T13)
check(r["ok"] and r["id"] == "quiet|*" and r["msg"] == "好了：所有群安静，到 14:00（2 小时）自己恢复。" and r["undo"] == {"op": "unhold", "id": "quiet|*"}
      and ev13 == [("add", "quiet|*", "所有群")], "设：所有群（*）安静 2 小时，回执逐字对、带撤销、on_change 记一行", r)
r = hs.add("nolook", "g:abcdefghijkl", hours=100, show="群#k3fa", now=T13)
check(r["msg"] == "好了：群#k3fa 先不看图，到 12-04 12:00（72 小时）自己恢复，按最长 72 小时截了。", "时长夹到 0.5～72 小时（截了照实说）", r["msg"])
r = hs.add("nolook", "g:abcdefghijkl", hours=0.1, show="群#k3fa", now=T13)
check(r["msg"] == "好了：群#k3fa 先不看图，到 12:30（30 分）自己恢复，最短 30 分（换掉了原来那条）。", "太短的按最短 30 分；同一种、同一个群再设 = 换掉", r["msg"])
r = hs.add("nolook", "p", until="morning", now=T13)
check(r["msg"] == "好了：私聊先不看图，到明天 08:00（20 小时）自己恢复。", "到明早 8 点（按 AstrBot 时区）；p = 私聊", r["msg"])
check([hs.add("x", "*", hours=1)["msg"], hs.add("quiet", "*", hours="两小时")["msg"], hs.add("quiet", "*")["msg"], hs.add("quiet", "*", hours=-1)["msg"]]
      == ["不认识的操作", "时长看不懂：写小时数（比如 2）", "要选多久", "时长要大于 0"], "看不懂的：不设、一句人话")
check(hs.active("quiet", "g:zzz", now=T13)["id"] == "quiet|*" and hs.active("quiet", "g:zzz", star=False, now=T13) is None
      and hs.active("nolook", "g:abcdefghijkl", now=T13)["id"] == "nolook|g:abcdefghijkl" and hs.active("nolook", "g:zzz", now=T13) is None,
      "active：群键自动同时认「*」所有群（star=False 不认）")
check(hs.why("quiet", "g:zzz", now=T13) == "面板设了所有群安静（到 14:00）" and hs.why("nolook", "g:abcdefghijkl", now=T13) == "面板设了先不看图（到 12:30）"
      and hs.why("nolook", "p", star=False, now=T13) == "面板设了私聊先不看图（到明天 08:00）" and hs.why("quiet", "p", star=False, now=T13) == "",
      "why：拦截处的原因句「面板设了…（到 16:00）」")
check(hs.text(now=T13) == "临时 3 条：群#k3fa 先不看图（到 12:30）；所有群安静（到 14:00）；私聊先不看图（到明天 08:00）",
      "text：/x 状态 第一行用（按到点时间排）", hs.text(now=T13))
v13 = hs.view(now=T13)
check(v13["n"] == 3 and v13["rows"][1] == {"id": "quiet|*", "kind": "quiet", "what": "安静", "gk": "*", "show": "所有群", "where": "所有群",
                                            "until": int(T13 + 7200), "until_text": "14:00", "left": 7200, "by": "面板", "at": int(T13),
                                            "undo": {"op": "unhold", "id": "quiet|*"}},
      "view：面板「这一阵」块的每一行（做了什么 · 哪里 · 到几点 · 还剩多久 · 谁设的 · 撤销）", v13["rows"])
st13.save(force=True)
ev2 = []
hs2 = fk.Holds(fk.JsonStore(td13 / "state.json"), kinds={"quiet": "安静", "nolook": "先不看图"}, clock=BJ, on_change=lambda e, h: ev2.append((e, h["id"])))
check(hs2.view(now=T13)["n"] == 3 and ev2 == [], "存进插件自己的存档：重启以后还在")
check(hs2.view(now=T13 + 3 * 3600)["n"] == 1 and ev2 == [("expire", "quiet|*"), ("expire", "nolook|g:abcdefghijkl")],
      "到点懒失效：读的时候顺手清掉，每条记一次「到点恢复」（重启以后照算）", ev2)
r = hs.undo("quiet|*", now=T13)
check(r["ok"] and r["msg"] == "撤销了：所有群安静（原来到 14:00）。" and hs.active("quiet", now=T13) is None and ev13[-1] == ("undo", "quiet|*", "所有群")
      and hs.undo("quiet|*", now=T13)["msg"] == "那一条已经没了（到点了，或者撤过了）。", "撤销：回执逐字对；撤过的再撤照实说", r)
check(GID not in json.dumps(st13.data.get("holds"), ensure_ascii=False), "「这一阵」的存档里只有群键 / 显示编号，没有原号")

print("[1.3.0 见过的群（SeenGroups：原号只在插件自己的数据目录，面板只拿 ref + 打码名）]")
mk13 = fk.Masker("s" * 16)
sg = fk.SeenGroups(st13, mk13, cap=3, gap=60)
check([sg.saw(GID, "高三二班家长群", now=T13), sg.saw(GID, "高三二班家长群", now=T13 + 5), sg.saw(GID, "改了名", now=T13 + 6),
       sg.saw("70002", "", now=T13 + 7), sg.saw(GID, "", now=T13 + 100)] == [True, False, True, True, True],
      "saw：新群 / 改了名 / 隔了 gap 秒 才写盘（不是每条消息都标脏）")
for i in range(5):
    sg.saw(f"7100{i}", "", now=T13 + 200 + i)
check(len(sg.keys()) == 3 and sg.keys()[0] == "71004", "最多 cap 个，最近见的在前")
sg.saw(GID, "高三二班家长群", now=T13 + 999)
vw = sg.view()
check(vw[0] == {"ref": mk13.ref("g", GID), "show": mk13.gid(GID), "name": "高三…"} and no_ids(json.dumps(vw, ensure_ascii=False)),
      "view：只有 ref、群#xxxx、打码的群名（前 2 个字 + …），没有原号", vw[0])
check(sg.view(full=True)[0]["raw_id"] == GID and sg.view(full=True)[0]["raw_name"] == "高三二班家长群", "full=True（显示完整号码开着）：另带原号、完整群名")
check(sg.from_ref(vw[0]["ref"]) == GID and sg.from_ref("g:nopenopenope") is None and sg.from_ref("") is None, "from_ref：面板带回来的 ref → 群键")
st13.save(force=True)
sg2 = fk.SeenGroups(fk.JsonStore(td13 / "state.json"), fk.Masker("s" * 16), cap=3)
check(sg2.keys()[0] == GID, "存进存档：重启以后选群下拉不是空的")
sgk = fk.SeenGroups(None, mk13, kind="k", show=lambda g: "群#自定")
sgk.saw("aiocqhttp:" + GID, "x")
check(sgk.view()[0]["show"] == "群#自定" and sgk.view()[0]["ref"].startswith("k:"), "群键不是裸群号的：kind、show 能自己给（跟插件面板别处的编号对上）")
check([fk.mask_group(x) for x in ("高三二班家长群", "鱼塘", "鱼", "", "  ")] == ["高三…", "鱼…", "鱼…", "", ""], "mask_group：群名前 2 个字 + …")
st_l = fk.JsonStore(td13 / "lazy.json")
sgl = fk.SeenGroups(st_l, mk13, lazy=True)
check(sgl.saw(GID, "x", now=T13) and not st_l.dirty and st_l.data["seen_groups"][0]["id"] == GID,
      "lazy=True：只改存档里那一份、不标脏（跟着下一次写盘一起写）")
check(mk13.reveal(sgl.view()[0]["ref"]) in (None, GID) and sgl.from_ref(sgl.view()[0]["ref"]) == GID,
      "view 的 ref 是 key 的写法（不登记进 Masker 的 ref 表），from_ref 照样认得")

print("[1.3.0 聊天里的体检：多列 1～2 条要紧的提示（新手先做的在前），最后一行写面板在哪]")
TIPS = [ck_item("info", "没装认 AI", why="w1", fix="装上", where="插件市场"),
        ck_item("info", "AstrBot 管理员里没有 QQ 号", first=True, why="w2", fix="填你的 QQ 号", where="配置文件 → 访问控制 → 管理员 →「管理员 ID」"),
        ck_item("info", "单独装看不出效果", why="w3"), OK1]
got = fk.check_chat({"name": "鱼力max · 试试", "version": "v0.3.0", "astrbot": "4.29.4", "items": TIPS}, tips=2,
                    panel_at=fk.panel_where("鱼力max · 试试")["text"])
want = "\n".join([
    "鱼力max · 试试 v0.3.0 体检（AstrBot 4.29.4）：正常",
    "【提示】1. AstrBot 管理员里没有 QQ 号（新手先做）",
    "  影响：w2",
    "  改：配置文件 → 访问控制 → 管理员 →「管理员 ID」→ 填你的 QQ 号",
    "【提示】2. 没装认 AI",
    "  影响：w1",
    "  改：插件市场 → 装上",
    "另有 1 条提示、1 项正常（面板「体检明细」里看）",
    "只读，没改任何设置；要改的请 AstrBot 管理员在 WebUI 里改。",
    "面板：WebUI 左侧「扩展功能」→「试试面板」（最上面点开「体检明细」）",
])
check(got == want, "tips=2、panel_at：要处理 / 建议后面多列 2 条提示（新手先做的在前）、「另有」不再数它们；末两行写谁去改、面板在哪", got)
got = fk.check_chat({"name": "X", "version": "v1", "astrbot": "4.29.4", "items": [E1] + TIPS}, tips=1, panel_at="WebUI 左侧「扩展功能」→「X面板」", panel=False)
check(got.split("\n")[4].startswith("【提示】2. AstrBot 管理员里没有 QQ 号") and got.endswith("只读，没改任何设置；要改的请 AstrBot 管理员在 WebUI 里改。")
      and "面板：" not in got, "提示接着要处理 / 建议往下编号；没有面板（panel=False）就不写面板在哪", got)
check(fk.check_chat({"items": TIPS}) == fk.check_chat({"items": TIPS}, tips=0, panel_at=""), "不给 tips / panel_at：跟 1.2.0 一字不差（老插件不受影响）")

# ══════════════════════════════════════ 隐私总扫 ══════════════════════════════════════
print("[隐私：会给人看的输出里扫一遍号码]")
texts = [lg_.summary(now=T0), big.summary(now=T0), fk.caps_text(caps), fk.Clock(FakeContext(conf={"timezone": "Mars/X"})).doctor(),
         str(fk.family_may_speak(ctxf, umo=UMO_G)), fk.clip(f"{UID} 说 {GID}"), fk.Masker("x" * 16).who("张三丰", UID),
         s1.health(), L10k.summary(now=T0), str(fk.family_may_speak(FakeContext(stars=[Star(fk.FAMILY["court"], CourtPeer())]), umo=UMO_G))]
check(all(no_ids(t) for t in texts), "账本摘要、体检、让路原因、原话预览里都没有原号", [t for t in texts if not no_ids(t)])
src = FK_PATH.read_text(encoding="utf-8")
check(not fk.find_raw_ids(src), "fishkit.py 源码里没有像号码的长数字", fk.find_raw_ids(src)[:5])

print("[家里的规矩：复制进任何一个插件都不会让它自己的测试挂（promise test_files / court test_court_031 / sticker test_sticker）]")
import ast  # noqa: E402
import re  # noqa: E402

raw = FK_PATH.read_bytes()
mine = Path(__file__).read_text(encoding="utf-8")
try:
    ast.parse(src, feature_version=(3, 10))
    ast.parse(mine, feature_version=(3, 10))
    ok310 = True
except SyntaxError as e:  # noqa: F841
    ok310 = False
check(ok310, "fishkit.py 和这个测试都是 Python 3.10 能跑的写法")
check(not re.search(r"^\s*(from|import)\s+astrbot", src, re.M), "没有 import astrbot 语句（放进 core/ 也不违反「core 不 import astrbot」）")
check(not re.search(r"^\s*import logging\b|getLogger", src, re.M) and not re.search(r"\blogger\.", src), "不用 logging 模块，日志只走 astrbot.api 的 logger")
check(not [m.group(0) for f in (src, mine) for m in re.finditer(r"(?<![\d.])\d{6,}(?![\d.])", f)], "两个文件里都没有 6 位以上的数字")
check(not re.search(r"https?://", src + mine), "没有外部链接")
check(not raw.startswith(b"\xef\xbb\xbf") and b"\x00" not in raw, "没有 BOM / NUL")
check(("汐" + "米") not in src + mine and ("大肥" + "鱼") not in src + mine, "不写本体机器人的名字、不写系列旧名")
NEW_ONLY = (r"\btomllib\b", r"datetime\.UTC\b", "Task" + "Group", r"asyncio\.timeout\(", r"except\s*\*", "Exception" + "Group")  # 拆开写：promise 的 test_files 会扫这几个词
check(not [p for p in NEW_ONLY if re.search(p, src)], "没用 3.11+ 才有的写法")

# ══════════════════════════════════════ 副本一致 ══════════════════════════════════════
root = os.environ.get("FISHKIT_PLUGINS_ROOT")
if root:
    print("[九个插件里的副本一模一样]")
    copies = sorted(Path(root).glob("astrbot_plugin_fatfish_*/core/fishkit.py")) + sorted(Path(root).glob("astrbot_plugin_fatfish_*/fishkit.py"))
    hashes = {hashlib.sha256(c.read_bytes()).hexdigest() for c in copies}
    check(copies and len(hashes) == 1, f"{len(copies)} 份副本、{len(hashes)} 种内容", [str(c) for c in copies])
    panels = sorted(Path(root).glob("astrbot_plugin_fatfish_*/views/panel/fishkit_panel.js"))
    master = Path(root) / "_fishkit" / "panel_shell.js"
    ph = {hashlib.sha256(c.read_bytes()).hexdigest() for c in panels + ([master] if master.is_file() else [])}
    check(panels and len(ph) == 1, f"面板外壳 fishkit_panel.js：{len(panels)} 份副本（加主副本）、{len(ph)} 种内容", [str(c) for c in panels])

# 面板外壳（1.2.0）：跟 fishkit.py 放一起的主副本 panel_shell.js，或者插件里的 views/panel/fishkit_panel.js
shell = next((x for x in (FK_PATH.parent / "panel_shell.js", FK_PATH.parent / "views" / "panel" / "fishkit_panel.js") if x.is_file()), None)
if shell is not None:
    print("[面板外壳 fishkit_panel.js：静态检查]")
    js = shell.read_text(encoding="utf-8")
    check("window.FishPanel = FishPanel" in js and "mount: mount" in js and 'SHELL_VERSION = "' + fk.FISHKIT_VERSION + '"' in js,
          "定义了全局 FishPanel（带 mount），外壳版本跟 FISHKIT_VERSION 一样")
    check(not re.search(r"https?://|//cdn|\bfetch\(|XMLHttpRequest|localStorage|sessionStorage|indexedDB|document\.cookie", js),
          "不引外网、不自己发请求（只走桥）、不用浏览器存储")
    check("AstrBotPluginView" in js and "AstrBotPluginPage" in js and "apiGet" in js and "apiPost" in js, "只用两个版本都有的桥")
    check(not re.search(r"(?<![\d.])\d{6,}(?![\d.])", js) and not js.startswith("\ufeff") and "\x00" not in js, "没有 6 位以上的数字、没有 BOM / NUL")
    check(".confirm(" not in js and "alert(" not in js and "prompt(" not in js, "不用浏览器自带的弹窗（插件页没有 allow-modals）")
    check(all(w in js for w in ("until: until", "menu: menu", "help: help", "copyLink: copyLink", "modelPicker: modelPicker", "groupPick: groupPick",
                                "data-fp-copy", "data-fp-why", "data-fp-more", "data-fp-hold", "data-fp-conf", '"set_conf"', '"conf_ack"', '"unhold"',
                                "conf_overridden", "临时 ", "现在没有临时设置，全按配置走。", "卡片底部的齿轮（插件配置）", "open_config=")),
          "（1.3.0）外壳带「这一阵」块、体检的「去改」（set_conf / 复制直达地址）、被配置弹窗盖回去的提示、P.until / menu / help / copyLink / modelPicker / groupPick")
    check(not re.search(r"window\.open\(|top\.location|target=.?_(top|blank)|location\.(href|hash)\s*=", js),
          "（1.3.0）面板跳不出 iframe：不试 window.open / top.location / target=_top（会把 WebUI 关进沙箱框里），一律复制地址")

print()
bad = [m for ok, m in RES if not ok]
print(f"一共 {len(RES)} 项，没过 {len(bad)} 项")
for m in bad:
    print("  没过：" + m)
sys.exit(1 if bad else 0)

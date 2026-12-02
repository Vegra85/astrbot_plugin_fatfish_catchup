# -*- coding: utf-8 -*-
"""fishkit —— 鱼力max 插件共用的小工具（单文件；每个插件各放一份，不互相 import）

放法：复制进插件包根目录（跟 main.py 放一起：<插件>/fishkit.py），`from . import fishkit as fk`。
      九份副本必须逐字节一样（单测比 FISHKIT_VERSION 和文件哈希）。
依赖：只用标准库 + AstrBot。AstrBot 的东西一律经 _astr()（importlib 按名字懒加载）拿，try 包住 ——
      装不上 AstrBot（单元测试、AstrBot 挪了内部路径）也能导入；能力检测失败就退回旧做法，不抛到插件里。
      照家里的规矩：文件里没有「import astrbot」语句、不用 logging 模块（日志只走 astrbot.api 的 logger），
      Python 3.10 语法，没有 6 位以上的数字（promise tests/test_files.py、court tests/test_court_031.py 会扫）。
不做：不调模型（除非插件显式调 guarded_llm / ask_yes_no / ask_choice / web_search）、不发消息、不改别的插件的配置、不碰 AstrBot 全局日志。
      这几个额外花钱的调用一律要给账本（ledger）和每日上限（daily_max），不给就不调（家规：任何额外的模型调用都要有每日上限和开关）。

docstring 里的「4.29.4: 文件:行」「4.30: 文件:行」是逐条在两份源码里核对过的位置：
  4.29.4 = AstrBot v4.29.4 正式版；4.30 = AstrBot v4.30.0-beta.2。路径相对仓库里的 astrbot/；
  省略了 core/ 的（pipeline/… agent/… provider/… platform/…）都在 astrbot/core/ 下，aiocqhttp_* 在 core/platform/sources/aiocqhttp/。
  只有一版有的东西写「4.30 才有」「4.29.4 才有」，函数里先做能力检测再用。

按差距编号分节（编号见 docs：1 打码 2 运行中追加 3 流式/TTS 4 报错识别 5 账本 6 持久化 7 群身份 8 撤回
9 人格 10 网页搜索 11 时区 12 会话开关 13 伪事件 14 send_message_to_user 15 注入 16 多账号 17 唤醒标记
18 兄弟插件 19 便宜模型）。1.2.0 在文件末尾加了「体检分级」一节（统一做法十.1、十.6）；1.3.0 再加「面板操控、去改、去哪改」一节
（统一做法十一：AstrBot 位置表、本插件配置在哪、体检的「去改」、面板改配置、选模型、「这一阵」、见过的群），check_chat 多两个可选参数，
前面的函数没动。
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import inspect
import json
import os
import re
import secrets
import shutil
import time
import traceback
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

FISHKIT_VERSION = "1.3.0"
_UNSET = object()


def _astr(module, attr=None):
    """按名字懒加载 AstrBot 的模块 / 属性；没装、挪了位置、出错 → None（调用方据此退回旧做法）"""
    try:
        m = importlib.import_module(module)
        return getattr(m, attr) if attr else m
    except Exception:  # noqa: BLE001
        return None


class _Quiet:
    """没装 AstrBot 时的日志：什么都不做（单测里不需要日志）"""

    def __getattr__(self, name):
        return lambda *a, **k: None


# astrbot.api 的 logger 按调用模块路由到插件专属 logger（fishkit 在哪个插件包里，日志就记在哪个插件名下）：
# 4.29.4: api/__init__.py:22-68 | 4.30: 同文件 :22-68。调用模块还没登记进 star_map 时会落到全局的 astrbot logger（4.29.4 :46-57），
# 那里没有插件装的兜底过滤器 —— 所以 fishkit 自己的日志一律经 _log 先打码再截。
_logger = _astr("astrbot.api", "logger") or _Quiet()


def _log(level, text, n=200) -> None:
    """fishkit 自己打的日志：先打码、再截到 n 个字（clip）。先截再打会把号码截成 4 位碎片，兜底过滤器只认 5 位以上，就漏了"""
    try:
        getattr(_logger, level)(clip(text, n))
    except Exception:  # noqa: BLE001  日志出错不能影响插件
        pass


# ════════════════════════════ 通用小工具 ════════════════════════════
def _g(obj, name, default=None):
    try:
        return getattr(obj, name, default)
    except Exception:  # noqa: BLE001  属性是 property 且抛错
        return default


def get_extra(event, key, default=None):
    """event.get_extra，出错 / 没有 → default。
    4.29.4: core/platform/astr_message_event.py:296-300 | 4.30: 同文件 :350-354"""
    try:
        v = event.get_extra(key)
    except Exception:  # noqa: BLE001
        return default
    return default if v is None else v


def set_extra(event, key, value) -> bool:
    """event.set_extra，出错返回 False。4.29.4: astr_message_event.py:292-294 | 4.30: :346-348"""
    try:
        event.set_extra(key, value)
        return True
    except Exception:  # noqa: BLE001
        return False


def once(event, name) -> bool:
    """同一个事件上只做一次（比如「流式那一轮在 on_llm_response 记过了，after_message_sent 别再记」）→ True = 第一次"""
    key = "fishkit_once:" + str(name)
    if get_extra(event, key):
        return False
    set_extra(event, key, True)
    return True


def norm_id(x) -> str:
    """号码 / 消息 id 统一成去掉空白的字符串（OneBot 有时给 int、有时给 str）；None → ''"""
    if x is None:
        return ""
    if isinstance(x, float) and x.is_integer():
        x = int(x)
    return str(x).strip()


def raw_message(event):
    """event.message_obj.raw_message（aiocqhttp 上是 OneBot 原始事件 dict）；拿不到 → None。
    4.29.4 / 4.30: core/platform/sources/aiocqhttp/aiocqhttp_platform_adapter.py:165（request）、:188（notice）、:423（message），两版同一行"""
    return _g(_g(event, "message_obj"), "raw_message")


def _is_map(x) -> bool:
    return hasattr(x, "get") and hasattr(x, "keys")


def platform_name(event) -> str:
    """平台类型名（aiocqhttp / webchat / cron…）。4.29.4: astr_message_event.py:178-183 | 4.30: :196-201"""
    try:
        return str(event.get_platform_name() or "")
    except Exception:  # noqa: BLE001
        return ""


def platform_id(event) -> str:
    """平台实例 id（同类型可以有好几个）。4.29.4: astr_message_event.py:185-190 | 4.30: :203-208"""
    try:
        return str(event.get_platform_id() or "")
    except Exception:  # noqa: BLE001
        return ""


def umo_of(event) -> str:
    """unified_msg_origin。4.29.4: astr_message_event.py:157-160 | 4.30: :175-178"""
    try:
        return str(event.unified_msg_origin or "")
    except Exception:  # noqa: BLE001
        return ""


def parse_umo(umo) -> dict:
    """「平台id:GroupMessage:群号」/「平台id:GroupMessage:QQ号_群号」（开了会话隔离）/「平台id:FriendMessage:QQ号」
    → {"platform_id", "type": "group"/"private"/"other", "session_id", "group_id", "user_id"}；看不懂 → 各项空。
    格式：4.29.4 core/platform/message_session.py:18-27；隔离的会话 id：4.29.4 core/event_bus.py:27（aiocqhttp: 发送人_群号）
    | 4.30 core/event_bus.py:31；aiocqhttp 发群消息时取「_」后面那段：两版 aiocqhttp_platform_adapter.py:116"""
    out = {"platform_id": "", "type": "other", "session_id": "", "group_id": "", "user_id": ""}
    parts = str(umo or "").split(":", 2)
    if len(parts) != 3:
        return out
    pid, mt, sid = parts
    out.update(platform_id=pid, session_id=sid)
    if mt == "GroupMessage":
        out["type"] = "group"
        if "_" in sid:
            uid, _, gid = sid.rpartition("_")
            out.update(group_id=gid, user_id=uid)
        else:
            out["group_id"] = sid
    elif mt == "FriendMessage":
        out.update(type="private", user_id=sid)
    return out


def group_id_of(event) -> str:
    """群号；不是群消息 → ''。先看 message_obj.group_id，拿不到再从 umo 里解析（4.30 定时唤醒没有 group_id）。
    4.29.4: astr_message_event.py:265-267 | 4.30: :319-321"""
    try:
        gid = norm_id(event.get_group_id())
    except Exception:  # noqa: BLE001
        gid = ""
    return gid or parse_umo(umo_of(event))["group_id"]


def sender_id_of(event) -> str:
    """4.29.4: astr_message_event.py:273-278 | 4.30: :327-332"""
    try:
        return norm_id(event.get_sender_id())
    except Exception:  # noqa: BLE001
        return ""


# ════════════════════════════ 1 隐私打码 ════════════════════════════
_DIGITS = re.compile(r"\d{5,}")
_WS = re.compile(r"\s+")
_AZ = "abcdefghijklmnopqrstuvwxyz"
_B32 = _AZ + "".join(map(str, range(2, 8)))  # 这样写：源码里不出现长数字（promise 的 test_files 会扫）


def scrub_digits(text, repl="[号]", min_len=5) -> str:
    """把 5 位以上的连续数字（QQ 号、群号、手机号…）换掉。日志、面板、导出、群里的回执都过一遍。
    数量用 fmt_count 写成「1.2万」就不会被误伤。"""
    s = str(text or "")
    if min_len == 5:
        return _DIGITS.sub(repl, s)
    return re.sub(r"\d{%d,}" % int(min_len), repl, s)


def find_raw_ids(text, min_len=5) -> list:
    """测试用：文本里还剩哪些 5 位以上的连续数字（应当是 []）"""
    return re.findall(r"\d{%d,}" % int(min_len), str(text or ""))


def clip(text, n=20, ell="…") -> str:
    """原话预览：压掉空白、长数字先打掉（先截再打会把号码截成 4 位漏出去）、再截到 n 个字"""
    s = scrub_digits(_WS.sub(" ", str(text or "")).strip())
    if n and len(s) > n:
        s = s[:n] + ell
    return s


def mask_name(name, keep=1) -> str:
    """名字只留前 keep 个字：「张三丰」→「张*」；空 → 「?」；名字里的长数字也打掉"""
    s = _WS.sub("", str(name or ""))
    if not s:
        return "?"
    if len(s) <= keep:
        return "*"
    return scrub_digits(s[:keep]) + "*"


def mask_partial(value, head=2, tail=2) -> str:
    """号码首尾各留几位：九位号 →「12****89」这种（会露 4 位，面板想要「看得出是谁」时才用；默认用 Masker 的编号）"""
    s = norm_id(value)
    if len(s) <= head + tail + 1:
        return "*" * max(1, len(s))
    return s[:head] + "*" * min(4, len(s) - head - tail) + s[-tail:]


def fmt_count(n) -> str:
    """数量写给人看、又不出现 5 位以上的连续数字：812 / 3.4千 / 1.2万 / 3.1亿"""
    try:
        x = float(n)
    except (TypeError, ValueError):
        return "?"
    sign, x = ("-" if x < 0 else ""), abs(x)
    if x < 1000:
        return f"{sign}{int(round(x))}"
    for unit, size in (("亿", 1e8), ("万", 1e4), ("千", 1e3)):
        if x >= size:
            v = x / size
            return f"{sign}{v:.1f}{unit}".replace(".0" + unit, unit)
    return f"{sign}{int(x)}"


class Masker:
    """群号 / QQ 号 → 稳定的短编号（加盐 HMAC，不可逆；同一个号永远同一个编号，日志和面板能对上）。

    差距 1（alive-03 seememe-16 aiguard-13 sticker-08 memhyg-05 promise-14 court-12 groupadmin-09 catchup-04）。
    - 显示用的编号（gid / uid / bot）：base32 小写字母+数字（2-7），4 位，只有 4 位所以不会出现 5 位连续数字。
      4 位只有 20 bit，五千个人里会有十几对撞车 —— **只给人看，别拿来当存档键、账本 scope、每人上限的键**。
    - 存档键 / scope 用 key(kind, 号)：12 个字母（约 56 bit，不撞），只用字母，永远没有数字；面板的 ref 也是同一种写法。
      code(kind, 号, width) 的 width 超过 4 时也改用纯字母。
    - 盐是每台机器随机生成、只存在插件自己的数据目录（from_dir）。v1.1.2 起不再有 shared_dir：
      AstrBot 插件市场要求插件只写 data/plugin_data/<插件名>/，所以同一个群在各插件里的编号不一样（只影响显示）。
    - 面板「显示完整号码」：后端只给编号和 ref；用户点开时前端 POST ref，后端用 reveal(ref) 取回原号返回，
      不写日志、不落盘（ref 表只在内存里，有上限；重启后要刷新页面）。
    """

    LABEL = {"g": "群", "u": "人", "b": "号"}

    def __init__(self, salt=None, *, width=4, ref_width=12, remember=2000):
        if isinstance(salt, str):
            salt = salt.encode("utf-8")
        self.ephemeral = not salt
        self.salt = salt or secrets.token_bytes(16)
        self.width = int(width)
        self.ref_width = int(ref_width)
        self._refs: OrderedDict[str, str] = OrderedDict()
        self._cap = int(remember)

    @classmethod
    def from_dir(cls, data_dir=None, *, filename="fishkit_mask_salt.txt", **kw) -> "Masker":
        """读 / 建盐文件：只用插件自己的数据目录（市场规则：插件只写 data/plugin_data/<插件名>/）；
        写不了 → 只在内存里（重启后编号会变）"""
        for d in (data_dir,):
            if not d:
                continue
            p = Path(d) / filename
            try:
                if p.exists():
                    s = p.read_text(encoding="utf-8").strip()
                    if len(s) >= 16:
                        return cls(s, **kw)
                p.parent.mkdir(parents=True, exist_ok=True)
                s = secrets.token_hex(16)
                atomic_write_text(p, s)
                return cls(s, **kw)
            except Exception:  # noqa: BLE001  目录不可写：试下一个
                continue
        return cls(None, **kw)

    def _digest(self, kind, value, alphabet=_B32, n=16) -> str:
        """加盐 HMAC 的前 80 bit，按 alphabet 写成 n 个字（base32 最多 16 个，纯字母最多 17 个）"""
        mac = hmac.new(self.salt, f"{kind}:{norm_id(value)}".encode("utf-8"), hashlib.sha256).digest()
        bits, base, out = int.from_bytes(mac[:10], "big"), len(alphabet), []
        for _ in range(int(n)):
            bits, r = divmod(bits, base)
            out.append(alphabet[r])
        return "".join(out)

    def code(self, kind, value, width=None) -> str:
        """显示用的短编号；width 超过 4 时只用字母（base32 的 2-7 连起来可能凑出 5 位数字）"""
        w = int(width or self.width)
        return self._digest(kind, value, _B32 if w <= 4 else _AZ, w)

    def key(self, kind, value) -> str:
        """存档键 / 账本 scope / 每人上限的键：「g:」+12 个字母，跟面板 ref 是同一个写法（存档里只有它，没有原号；
        面板直接拿它当 ref，用户点「显示完整号码」时 reveal 认得出 —— 前提是这次运行里 gid / uid / panel_item 见过这个号）"""
        return self.ref(kind, value, remember=False)

    def ref(self, kind, value, *, remember=True) -> str:
        """给面板按钮用的引用（12 个字母，不撞、没有数字）；remember=True 时登记，reveal(ref) 能取回原号"""
        r = f"{kind}:{self._digest(kind, value, _AZ, self.ref_width)}"
        if remember and norm_id(value):
            self._refs[r] = norm_id(value)
            self._refs.move_to_end(r)
            while len(self._refs) > self._cap:
                self._refs.popitem(last=False)
        return r

    def gid(self, group_id, *, remember=True) -> str:
        """群号 → 「群#k3fa」；空 → 「群#?」"""
        if not norm_id(group_id):
            return "群#?"
        if remember:
            self.ref("g", group_id)
        return "群#" + self.code("g", group_id)

    def uid(self, user_id, *, remember=True) -> str:
        """QQ 号 → 「人#9c1e」"""
        if not norm_id(user_id):
            return "人#?"
        if remember:
            self.ref("u", user_id)
        return "人#" + self.code("u", user_id)

    def bot(self, self_id) -> str:
        """机器人自己的号（多账号时区分是哪个号）→ 「号#xxxx」"""
        return ("号#" + self.code("b", self_id)) if norm_id(self_id) else "号#?"

    @staticmethod
    def name(name) -> str:
        return mask_name(name)

    def who(self, name, user_id) -> str:
        """「阿*（人#9c1e）」；没名字 → 「人#9c1e」"""
        n = _WS.sub("", str(name or ""))
        u = self.uid(user_id)
        return f"{mask_name(n)}（{u}）" if n else u

    def where(self, umo=None, *, group_id=None, user_id=None) -> str:
        """场合：「群#k3fa」/「私聊（人#9c1e）」；给 umo 或者直接给号"""
        if umo:
            p = parse_umo(umo)
            group_id = group_id or p["group_id"]
            user_id = user_id or p["user_id"]
            if p["type"] == "private":
                return f"私聊（{self.uid(user_id)}）"
        if norm_id(group_id):
            return self.gid(group_id)
        if norm_id(user_id):
            return f"私聊（{self.uid(user_id)}）"
        return "?"

    def umo(self, umo) -> str:
        """umo 打码：「aiocqhttp:群#k3fa」「aiocqhttp:群#k3fa·人#9c1e」（隔离会话）「aiocqhttp:私聊·人#9c1e」"""
        p = parse_umo(umo)
        if not p["platform_id"]:
            return scrub_digits(umo)
        pid = scrub_digits(p["platform_id"])
        if p["type"] == "group":
            s = f"{pid}:{self.gid(p['group_id'])}"
            return s + (f"·{self.uid(p['user_id'])}" if p["user_id"] else "")
        if p["type"] == "private":
            return f"{pid}:私聊·{self.uid(p['user_id'])}"
        return f"{pid}:{scrub_digits(p['session_id'])}"

    @staticmethod
    def text(s, n=20) -> str:
        return clip(s, n)

    def panel_item(self, kind, value, *, name=None) -> dict:
        """面板 JSON 里的一项：{"ref", "show", "name"}；kind = "g" 群 / "u" 人。原号不出现在 JSON 里"""
        show = self.gid(value) if kind == "g" else self.uid(value) if kind == "u" else self.bot(value)
        out = {"ref": self.ref(kind, value), "show": show}
        if name is not None:
            out["name"] = mask_name(name)
        return out

    def reveal(self, ref):
        """面板「显示完整号码」：ref → 原号；不认识的 ref → None。调用方别把返回值写进日志"""
        return self._refs.get(str(ref or ""))

    def reveal_many(self, refs) -> dict:
        return {r: v for r in (refs or ()) if (v := self.reveal(r)) is not None}


def panel_reveal(masker, body, *, limit=50) -> dict:
    """九个面板统一的「显示完整号码」接口：POST {"op": "reveal", "refs": [ref, …]} → {"ok": True, "ids": {ref: 原号}}。
    面板接口本身要登录 WebUI 才能调（register_web_api 的鉴权）；这里只认 Masker 发出去过的 ref，一次最多 limit 个，不写日志"""
    refs = body.get("refs") if isinstance(body, dict) else None
    if isinstance(refs, str):
        refs = [refs]
    if not isinstance(refs, list):
        return {"ok": False, "ids": {}, "why": "refs 要是列表"}
    return {"ok": True, "ids": masker.reveal_many([str(r) for r in refs[: int(limit)]])}


def reply_policy(event, context=None) -> dict:
    """指令回复该露多少（aiguard-13 catchup-04 promise-14）：
    群里 → 只列本群的记录（only_group=群号）、一律打码；私聊里的 AstrBot 管理员 → 可以看全局（all_groups=True），默认照样打码，
    要不要给管理员看原号由插件自己的配置决定（建议默认关）"""
    gid = group_id_of(event)
    private = False
    try:
        private = bool(event.is_private_chat())
    except Exception:  # noqa: BLE001
        private = not gid
    admin = is_astrbot_admin(event, context)
    return {"where": "private" if private else "group", "only_group": "" if private else gid,
            "all_groups": bool(private and admin), "mask": True}


class ScrubFilter:
    """装在插件专属 logger 上的日志兜底：消息、异常的 traceback、stack_info 里 5 位以上的连续数字都换成 [号]
    （防漏网，不替代逐处打码）。
    带异常的日志（exc_info=True、记 exception 的写法）：AstrBot 的两个日志出口都会自己另排一份异常文本 ——
      转给 loguru 时带 exception=record.exc_info（4.29.4 core/log.py:236-239 | 4.30 :246-249；loguru 的 sink 没关 diagnose，
      traceback 里还会打出局部变量的值：群号、QQ 号、原话）；WebUI 日志流用 Formatter.format(record) 把 traceback 接在后面
      （4.29.4 core/log.py:321-322 | 4.30 :331-332）。所以这里先用 traceback 排好、跟消息拼在一起打码，写回 record.msg，
      再把 exc_info / exc_text / stack_info 清掉：两个出口都只剩打过码的这一份，loguru 也没有局部变量可打了。
    show_raw：返回 True 时（排障）不打码；None = 永远打码。参数名照字面理解也是安全的：别把「排障开关」接到一个叫 enabled 的参数上。
    标准库的 Logger.addFilter 接受任何带 filter(record) 方法的对象，所以不用继承、也不用 import 日志模块（家里的规矩）"""

    name = "fishkit_scrub"

    def __init__(self, repl="[号]", show_raw: Callable[[], bool] | None = None):
        self.repl = repl
        self.show_raw = show_raw

    def _raw_now(self) -> bool:
        try:
            return bool(self.show_raw()) if self.show_raw is not None else False
        except Exception:  # noqa: BLE001  开关自己出错 → 照常打码
            return False

    @staticmethod
    def _exc_text(record) -> str:
        ei = getattr(record, "exc_info", None)
        if isinstance(ei, tuple) and len(ei) == 3 and ei[0] is not None:
            try:
                return "".join(traceback.format_exception(*ei)).rstrip("\n")
            except Exception:  # noqa: BLE001  排不了版：只留异常类名，宁可少也不漏
                return f"{getattr(ei[0], '__name__', '异常')}: [异常文本没法排版]"
        et = getattr(record, "exc_text", None)
        return str(et).rstrip("\n") if et else ""

    def filter(self, record) -> bool:
        if self._raw_now():
            return True
        try:
            msg = record.getMessage()
            extra = [t for t in (self._exc_text(record), str(getattr(record, "stack_info", None) or "")) if t]
            full = "\n".join([msg] + extra)
            new = scrub_digits(full, self.repl)
            if extra or new != msg:
                record.msg, record.args = new, ()
                record.exc_info = record.exc_text = record.stack_info = None
        except Exception:  # noqa: BLE001  日志过滤出错也不能吞日志
            pass
        return True


class TimedSwitch:
    """会自己过期的开关（「排障显示原号」这种）：read() 从关变开时开始计时，开着超过 minutes 分钟就当它关了，
    直到配置先关再开才重新计时。不改插件配置本身（重启插件会重新计时）。用法：
        self._raw = fk.TimedSwitch(lambda: self.cfg.get("排障显示原号", False), minutes=30)
        fk.install_log_scrubber(logger=self.logger, show_raw=self._raw)"""

    def __init__(self, read: Callable[[], Any], minutes=30.0):
        self.read = read
        self.minutes = float(minutes)
        self.since = None  # 这次打开的时刻；None = 关着

    def __call__(self, now=None) -> bool:
        return self.left(now) > 0

    def left(self, now=None) -> float:
        """还剩几秒（面板写「排障中，还剩 N 分钟」）；关着 / 已经过期 → 0"""
        try:
            on = bool(self.read())
        except Exception:  # noqa: BLE001
            on = False
        now = time.time() if now is None else float(now)
        if not on:
            self.since = None
            return 0.0
        if self.since is None:
            self.since = now
        return max(0.0, self.minutes * 60 - (now - self.since))


def _plugin_logger(plugin_name):
    """本插件专属的 logger：AstrBot 的 LogManager.get_plugin_logger（名字前缀 astrbot.plugin.）。
    4.29.4: core/log.py:36、:579-599 | 4.30: core/log.py:36、:589-609；插件里也可以直接用 self.logger（两版 core/star/base.py:39-40）"""
    lm = _astr("astrbot.core.log", "LogManager")
    fn = _g(lm, "get_plugin_logger", None)
    try:
        return fn(str(plugin_name)) if callable(fn) and plugin_name else None
    except Exception:  # noqa: BLE001
        return None


def install_log_scrubber(plugin_name=None, *, logger=None, show_raw=None):
    """给本插件专属的 logger 装 ScrubFilter（推荐直接传 logger=self.logger）；已经装过的（包括热重载前旧实例装的）先摘掉再装，
    保证只有一个、而且 show_raw 回调是新实例的。→ 装上的 filter / None。
    show_raw：返回 True 才不打码（排障）。推荐接 TimedSwitch（开着超过 30 分钟自动当关了）；不给 = 永远打码。
    astrbot.api 的 logger 按调用模块路由到同一个 logger（两版 api/__init__.py:22-68），所以插件里打的日志都会过这一层。
    只动本插件的 logger，不碰全局「astrbot」logger（别的插件的日志不受影响）。AstrBot 自己打的日志（比如「Prepare to send - 名字/号」）管不到"""
    lg = logger if logger is not None else _plugin_logger(plugin_name)
    if lg is None:
        return None
    remove_log_scrubber(logger=lg)
    f = ScrubFilter(show_raw=show_raw)
    try:
        lg.addFilter(f)
    except Exception:  # noqa: BLE001
        return None
    return f


def remove_log_scrubber(plugin_name=None, *, logger=None) -> int:
    """插件 terminate 时摘掉（热重载会新建实例，不摘会越装越多）→ 摘了几个"""
    lg = logger if logger is not None else _plugin_logger(plugin_name)
    if lg is None:
        return 0
    n = 0
    for f in list(getattr(lg, "filters", []) or []):
        if getattr(f, "name", "") == "fishkit_scrub":
            lg.removeFilter(f)
            n += 1
    return n


# ════════════════════════════ 6 持久化 ════════════════════════════
_IS_WIN = os.name == "nt"


def _retry_os(fn, *, tries=10, delay=0.08):
    """Windows 上文件被别的句柄短暂占着（杀毒扫描、编辑器、同步盘、另一个线程在读）时，os.replace / 改名 / 删除报
    PermissionError（WinError 5 / 32），句柄一放就好：等 delay 秒再试，最多 tries 次（默认约 0.8 秒）。
    别的系统、别的错误不重试，原样抛"""
    n = max(1, int(tries))
    for i in range(n):
        try:
            return fn()
        except PermissionError:
            if not _IS_WIN or i >= n - 1:
                raise
            time.sleep(delay)


def _unlink(f) -> bool:
    try:
        _retry_os(Path(f).unlink, tries=5)
        return True
    except OSError:
        return False


def _tmp_files(path) -> list:
    """atomic_write_text 写到一半崩溃留下的临时文件：「.<名>.<pid>.<随机>.tmp」"""
    p = Path(path)
    try:
        return [f for f in p.parent.glob(f".{p.name}.*.tmp") if f.is_file()]
    except OSError:
        return []


def atomic_write_text(path, text, encoding="utf-8") -> None:
    """先写同目录的临时文件、flush + fsync，再 os.replace（同一个盘上是原子的）；失败抛异常、旧文件不动、临时文件清掉。
    Windows 上目标被别的句柄短暂占着时 os.replace 报 PermissionError：等一下再试（_retry_os，约 0.8 秒），
    免得 terminate 里那唯一一次 save(force=True) 正好撞上杀毒扫描就丢了最后一段改动"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        with open(tmp, "w", encoding=encoding, newline="\n") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        _retry_os(lambda: os.replace(tmp, p))
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass


def _backup_dir(path, backup_dir=None) -> Path:
    return Path(backup_dir) if backup_dir else Path(path).parent / "backups"


def _bak_name(path, day, tag="") -> str:
    """「state.bak-年月日[-tag].json」：带 .bak- 分隔，别的存档（比如 state-extra.json）的备份不会被认成这份的"""
    p = Path(path)
    t = re.sub(r"[^A-Za-z0-9_]+", "", str(tag or ""))
    return f"{p.stem}.bak-{day}" + (f"-{t}" if t else "") + p.suffix


def list_backups(path, backup_dir=None) -> list:
    """这个存档的备份 → [{"name", "t", "size"}]，新的在前（按名字里的日期）"""
    p, bd = Path(path), _backup_dir(path, backup_dir)
    out = []
    try:
        for f in bd.glob(p.stem + ".bak-*" + p.suffix):
            st = f.stat()
            day = f.name[len(p.stem) + 5: len(f.name) - len(p.suffix)].split("-", 1)[0]
            out.append({"name": f.name, "day": day, "t": int(st.st_mtime), "size": int(st.st_size)})
    except OSError:
        return []
    out.sort(key=lambda x: (x["day"], x["t"], x["name"]), reverse=True)
    return out


def _prune_backups(path, backup_dir, keep) -> None:
    for b in list_backups(path, backup_dir)[max(0, int(keep)):]:
        try:
            (_backup_dir(path, backup_dir) / b["name"]).unlink()
        except OSError:
            pass


def _today(clock=None) -> str:
    """备份文件名里的日期「年月日」：跟 clock 走；不给 = Clock()（AstrBot 时区读不到时按北京时间，不用机器本地时区）"""
    return (clock if clock is not None else Clock()).now().strftime("%Y%m%d")


def _json_state(path) -> str:
    """现在这份存档：ok / bad（读得出来、但不是 JSON）/ locked（读不了，多半被别的程序占着）/ missing"""
    try:
        json.loads(Path(path).read_text(encoding="utf-8-sig"))
        return "ok"
    except FileNotFoundError:
        return "missing"
    except ValueError:  # 含 UnicodeDecodeError
        return "bad"
    except OSError:
        return "locked"


def _copy_backup(p, backup_dir, day, tag, keep) -> str:
    bd = _backup_dir(p, backup_dir)
    name = _bak_name(p, day, tag)
    try:
        bd.mkdir(parents=True, exist_ok=True)
        shutil.copy2(p, bd / name)
    except OSError:
        return ""
    _prune_backups(p, backup_dir, keep)
    return name


def backup_now(path, tag="", *, backup_dir=None, keep=3, day=None, clock=None) -> str:
    """把现在的存档复制一份：「名字.bak-年月日[-tag].json」→ 文件名。版本迁移前、恢复前都先调一次。
    没有存档、存档本身是坏的（不是 JSON）、读不了 → ''：坏文件绝不进备份轮转（不然会把最老的那份好备份挤掉）"""
    p = Path(path)
    if _json_state(p) != "ok":
        return ""
    return _copy_backup(p, backup_dir, day or _today(clock), tag, keep)


def list_broken(path) -> list:
    """load_json 隔离出来的坏存档「名字.broken.<秒>-<随机>.json」→ [Path]，新的在前"""
    p = Path(path)
    try:
        fs = [f for f in p.parent.glob(f"{p.stem}.broken.*{p.suffix}") if f.is_file()]
    except OSError:
        return []

    def mtime(f):
        try:
            return f.stat().st_mtime
        except OSError:
            return 0.0

    return sorted(fs, key=lambda f: (mtime(f), f.name), reverse=True)


def _quarantine(p, *, copy=False, keep=3) -> str:
    """坏存档改名（copy=True 时复制）成「名字.broken.<秒>-<随机>.json」留着 → 新名字 / ''（没成）。
    名字带随机后缀：同一秒里坏两次也不撞名（Windows 上改名到已有的文件会报错，坏文件就留在原位了）。
    只留最近 keep 份 .broken（里面也有用户的数据，不能无限攒）"""
    dst = p.with_name(f"{p.stem}.broken.{int(time.time())}-{secrets.token_hex(2)}{p.suffix}")
    try:
        if copy:
            shutil.copy2(p, dst)
        else:
            _retry_os(lambda: os.replace(p, dst))
    except OSError:
        return ""
    for old in list_broken(p)[max(1, int(keep)):]:
        _unlink(old)
    return dst.name


def _dump_json(data, indent=None) -> tuple:
    """→ (文字, '') / (None, 错误类名)。序列化出任何错都不往外抛（比如放进线程里存、主线程同时在改 dict 会抛 RuntimeError）"""
    try:
        return json.dumps(data, ensure_ascii=False, indent=indent, default=str), ""
    except Exception as e:  # noqa: BLE001
        return None, type(e).__name__


def _write_json_text(p, text, *, backup_dir=None, keep=3, daily=True, day=None, clock=None, keep_broken=3) -> bool:
    """写已经序列化好的 JSON：每天第一次写之前先备份旧文件（旧文件是坏的就隔离成 .broken，不进备份；读不了就这次先不备份）"""
    p = Path(p)
    if daily and keep and p.exists():
        day = day or _today(clock)
        if not (_backup_dir(p, backup_dir) / _bak_name(p, day)).exists():
            st = _json_state(p)
            if st == "ok":
                _copy_backup(p, backup_dir, day, "", keep)
            elif st == "bad":
                _quarantine(p, copy=True, keep=keep_broken)
    try:
        atomic_write_text(p, text)
        return True
    except OSError as e:
        _log("warning", f"[fishkit] 存档写盘失败：{e!r}")
        return False


def atomic_write_json(path, data, *, backup_dir=None, keep=3, daily=True, indent=None, day=None, clock=None, keep_broken=3) -> bool:
    """原子写 JSON + 每天第一次写之前把旧文件备份一份（保留 keep 份）→ 写成没有。差距 6（aiguard-11 memhyg-10 memhyg-11 court-C3 catchup-C2）。
    「每天」按 clock 算（默认 Clock()：不用机器本地时区）；day 可以直接给（测试用）"""
    text, err = _dump_json(data, indent)
    if text is None:
        _log("warning", f"[fishkit] 存档序列化失败（没写）：{err}")
        return False
    return _write_json_text(Path(path), text, backup_dir=backup_dir, keep=keep, daily=daily, day=day, clock=clock,
                            keep_broken=keep_broken)


def load_json(path, default=None, *, backup_dir=None, quarantine=True, tries=5, delay=0.15, keep_broken=3) -> tuple:
    """读 JSON → (数据, 怎么来的)：
      ok           读到了
      missing      没有存档（新装）→ default
      backup:<名>  存档坏了（内容不是 JSON）→ 改名成「名字.broken.<秒>-<随机>.json」留着（最多 keep_broken 份），用最新的那份好备份；
                   主文件不在、但同目录有 .broken 文件（上次读坏了、还没写回就崩了）→ 也用最新的备份，不当成新装
                   （要真的从头来，得把 backups/ 和 .broken 一起删掉）
      broken       坏了、备份也都读不了 → default
      unreadable   文件在、但读不了（Windows 上被杀毒 / 同步盘 / 备份软件独占，句柄耗尽…）：先重试 tries 次、每次等 delay 秒，
                   还不行就返回 default —— 不改名、不用旧备份（JsonStore 据此只读，不会拿旧数据把好存档盖掉）"""
    p = Path(path)

    def fresh():
        return default() if callable(default) else (json.loads(json.dumps(default)) if default is not None else None)

    def from_backups():
        for b in list_backups(p, backup_dir):
            try:
                return json.loads((_backup_dir(p, backup_dir) / b["name"]).read_text(encoding="utf-8-sig")), "backup:" + b["name"]
            except (OSError, ValueError):
                continue
        return None

    def missing():
        got = from_backups() if list_broken(p) else None
        return got if got is not None else (fresh(), "missing")

    if not p.exists():
        return missing()
    n = max(1, int(tries))
    for i in range(n):
        try:
            return json.loads(p.read_text(encoding="utf-8-sig")), "ok"
        except ValueError:  # 含 UnicodeDecodeError：内容坏了
            break
        except FileNotFoundError:
            return missing()
        except OSError:
            if i >= n - 1:
                return fresh(), "unreadable"
            time.sleep(delay)
    if quarantine:
        _quarantine(p, keep=keep_broken)
    got = from_backups()
    return got if got is not None else (fresh(), "broken")


class JsonStore:
    """一个 JSON 存档：脏了才写、最快 min_interval 秒写一次、原子写 + 每日备份、读坏了自动用备份。

    用法：st = JsonStore(data_dir / "state.json"); st.data["x"] = 1; st.mark(); st.save()（存档循环里调）；
          terminate 里 st.save(force=True)。save 只在事件循环线程里调；要把写盘放进线程，用 await st.save_async()。
    开机时：
    - 读坏了、用了备份（loaded_from = "backup:…"）→ 马上把主文件写回去。不写回的话，这次没改东西又没走到 terminate
      （崩溃、被强杀）时，下次开机主文件不在、当成新装，之后每日备份把空存档转进去，三天后好备份就被挤光了。
    - 读不了（loaded_from = "unreadable"，文件被别的程序独占）→ 只读：save 不写、返回 False（不拿默认的空数据把好存档盖掉）；
      health() 给面板一句提示；占用解除后调 reload()（或者重启插件）。
    - 写到一半崩溃留下的 .tmp：清掉一分钟以前的。"""

    def __init__(self, path, default=dict, *, keep_backups=3, min_interval=5.0, backup_dir=None, clock=None, keep_broken=3):
        self.path = Path(path)
        self.default = default
        self.keep = int(keep_backups)
        self.min_interval = float(min_interval)
        self.backup_dir = backup_dir
        self.clock = clock
        self.keep_broken = int(keep_broken)
        self.dirty = False
        self.readonly = False
        self._ver = 0
        self._last = 0.0
        self.clean_tmp()
        self._load(tries=34)  # 开机这一次多等一会儿（约 5 秒）：杀毒 / 同步盘刚好独占着时，尽量别进只读

    def _load(self, tries=5) -> None:
        self.data, self.loaded_from = load_json(self.path, self.default, backup_dir=self.backup_dir, keep_broken=self.keep_broken,
                                                tries=tries)
        if not isinstance(self.data, dict) and self.default is dict:
            self.data, self.loaded_from = {}, "broken"
        self.readonly = self.loaded_from == "unreadable"
        self.dirty = False
        if self.loaded_from.startswith("backup:"):
            self.mark()
            self.save(force=True)  # 写不成（还被占着）就留着 dirty，存档循环下次再写

    def reload(self) -> str:
        """重新读一遍 → loaded_from。只读状态下文件不再被占着了就能恢复；没存的改动会丢（只在只读、或者确实要放弃改动时调）"""
        self._load()
        return self.loaded_from

    def health(self) -> str:
        """面板一句话：'' = 正常"""
        lf = str(self.loaded_from or "")
        if self.readonly:
            return "存档读不了（多半被杀毒 / 同步盘 / 备份软件占着），这次运行不写盘；占用解除后重载插件（插件卡片底部的刷新图标）或重启 AstrBot"
        if lf.startswith("backup:"):
            return f"存档坏了，已用备份恢复（{lf[7:]}），坏的那份改名成 .broken 留着"
        if lf == "broken":
            return "存档坏了、备份也读不了，从空的开始；坏的那份改名成 .broken 留着"
        return ""

    def mark(self) -> None:
        self.dirty = True
        self._ver += 1

    def _due(self, force, now) -> bool:
        return not self.readonly and (force or (self.dirty and now - self._last >= self.min_interval))

    def _done(self, ok, ver, now) -> bool:
        if ok:
            self._last = now
            if self._ver == ver:  # 写盘期间又改了（save_async）就还算脏
                self.dirty = False
        return ok

    def save(self, force=False, now=None) -> bool:
        """脏了才写、最快 min_interval 秒一次；force 随时写。只读状态 → 不写，返回 False"""
        now = time.time() if now is None else float(now)
        if not self._due(force, now):
            return False
        ver = self._ver
        ok = atomic_write_json(self.path, self.data, backup_dir=self.backup_dir, keep=self.keep, clock=self.clock,
                               keep_broken=self.keep_broken)
        return self._done(ok, ver, now)

    async def save_async(self, force=False, now=None) -> bool:
        """同 save，但写盘（每日备份、fsync、os.replace，Windows 上可能卡几十毫秒）放进线程。
        序列化仍在事件循环里先做完（dumps 成字符串），所以别的协程同时改 data 也不会出「dictionary changed size during iteration」"""
        now = time.time() if now is None else float(now)
        if not self._due(force, now):
            return False
        ver = self._ver
        text, err = _dump_json(self.data)
        if text is None:
            _log("warning", f"[fishkit] 存档序列化失败（没写）：{err}")
            return False
        ok = await asyncio.to_thread(_write_json_text, self.path, text, backup_dir=self.backup_dir, keep=self.keep,
                                     clock=self.clock, keep_broken=self.keep_broken)
        return self._done(ok, ver, now)

    def backups(self) -> list:
        return list_backups(self.path, self.backup_dir)

    def backup_now(self, tag="") -> str:
        return backup_now(self.path, tag, backup_dir=self.backup_dir, keep=self.keep + 2, clock=self.clock)

    def restore(self, name) -> bool:
        """面板「恢复到这一份」（要二次确认）：先把内存里的写下去、把现在盘上的备份一份，再换成那份。
        只读状态下也能恢复（这是用户明确选的），但不会先把内存里的默认空数据写下去"""
        name = str(name or "")
        if name not in [b["name"] for b in self.backups()]:  # 只认备份目录里真有的那几个文件名（防路径穿越 / 盘符）
            return False
        src = _backup_dir(self.path, self.backup_dir) / name
        try:
            data = json.loads(src.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return False
        if not self.readonly:
            self.save(force=True)
        self.backup_now("before_restore")
        self.readonly = False
        self.data = data
        self.mark()
        return self.save(force=True)

    def clean_tmp(self, older_than=60.0) -> int:
        """写到一半崩溃留下的「.<名>.<pid>.<随机>.tmp」：清掉 older_than 秒以前的（别碰正在写的）→ 清了几个"""
        n = 0
        for f in _tmp_files(self.path):
            try:
                old = time.time() - f.stat().st_mtime >= float(older_than)
            except OSError:
                continue
            if old and _unlink(f):
                n += 1
        return n

    def scrub_backups(self, fn: Callable[[Any], Any]) -> dict:
        """用户「删我的数据」时，主存档以外还留着他数据的文件也要处理（memhyg-11）：fn(数据) → 新数据 / None（不用改）。
        - backups/ 里的每日备份、load_json 隔离出来的 .broken 文件：能改就改；读不了或改不了的直接删
          （宁可少一份备份，也不留他的数据；.broken 本来就是坏的，多半读不出来 → 删）
        - 写到一半崩溃留下的 .tmp：直接删
        → {"changed", "deleted"}"""
        out = {"changed": 0, "deleted": 0}
        bd = _backup_dir(self.path, self.backup_dir)
        for f in [bd / b["name"] for b in self.backups()] + list_broken(self.path):
            try:
                new = fn(json.loads(f.read_text(encoding="utf-8-sig")))
                if new is not None:
                    atomic_write_text(f, json.dumps(new, ensure_ascii=False, default=str))
                    out["changed"] += 1
            except Exception:  # noqa: BLE001
                if _unlink(f):
                    out["deleted"] += 1
        for f in _tmp_files(self.path):
            if _unlink(f):
                out["deleted"] += 1
        return out


class Expiring:
    """跨重启要记住、但会过期的小状态（刹车到几点、时间窗里的次数）：全用 Unix 秒，重启前后直接比较。
    放进 JsonStore：store.data["rt"] = exp.dump()；开机 Expiring(store.data.get("rt"))（过期的自动丢）。"""

    def __init__(self, data=None, now=None):
        self.d: dict = {}
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict) and "v" in v:
                    self.d[str(k)] = {"v": v.get("v"), "until": float(v.get("until") or 0)}
                elif isinstance(v, list):
                    self.d[str(k)] = {"hits": [float(t) for t in v if isinstance(t, (int, float))]}
        self.prune(now)

    def put(self, key, value=True, *, ttl=None, until=None, now=None) -> None:
        now = time.time() if now is None else float(now)
        u = float(until) if until is not None else (now + float(ttl) if ttl is not None else 0.0)
        self.d[str(key)] = {"v": value, "until": u}

    def get(self, key, default=None, now=None):
        e = self.d.get(str(key))
        if not e or "v" not in e:
            return default
        now = time.time() if now is None else float(now)
        if e["until"] and e["until"] <= now:
            self.d.pop(str(key), None)
            return default
        return e["v"]

    def until(self, key) -> float:
        e = self.d.get(str(key)) or {}
        return float(e.get("until") or 0.0)

    def drop(self, key) -> None:
        self.d.pop(str(key), None)

    def hit(self, key, *, window, now=None, cap=500) -> int:
        """时间窗计数：记一次，返回窗内一共几次"""
        now = time.time() if now is None else float(now)
        e = self.d.setdefault(str(key), {"hits": []})
        hs = [t for t in e.get("hits", []) if now - t < window]
        hs.append(now)
        e["hits"] = hs[-int(cap):]
        return len(e["hits"])

    def hits(self, key, *, window, now=None) -> int:
        now = time.time() if now is None else float(now)
        return sum(1 for t in (self.d.get(str(key)) or {}).get("hits", []) if now - t < window)

    def prune(self, now=None, max_window=7 * 24 * 3600) -> int:
        now = time.time() if now is None else float(now)
        n = 0
        for k in list(self.d):
            e = self.d[k]
            if "v" in e and e["until"] and e["until"] <= now:
                del self.d[k]
                n += 1
            elif "hits" in e:
                e["hits"] = [t for t in e["hits"] if now - t < max_window]
                if not e["hits"]:
                    del self.d[k]
                    n += 1
        return n

    def dump(self) -> dict:
        return {k: (v["hits"] if "hits" in v else {"v": v["v"], "until": v["until"]}) for k, v in self.d.items()}


# ════════════════════════════ 11 时区 ════════════════════════════
FIXED_TZ = {
    "asia/shanghai": 8, "asia/chongqing": 8, "asia/chungking": 8, "asia/harbin": 8, "asia/urumqi": 8, "prc": 8,
    "asia/hong_kong": 8, "asia/macau": 8, "asia/taipei": 8, "asia/singapore": 8,
    "asia/tokyo": 9, "asia/seoul": 9, "utc": 0, "gmt": 0, "etc/utc": 0, "etc/gmt": 0,
}
BEIJING = timezone(timedelta(hours=8), "北京时间")
_OFFSET = re.compile(r"^(?:utc|gmt)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$")


def core_tz_ok(name) -> bool:
    """AstrBot 自己读这个时区会不会成功（它直接 ZoneInfo(name)，失败就打 error 改用机器本地时区）。
    4.29.4: core/astr_main_agent.py:1015-1022（时区取默认配置 get_config().get("timezone")：internal.py:158、astr_main_agent.py:1083）
    4.30: core/agent_input.py:106-113（时区取这个会话生效配置的 timezone：astr_agent_runtime/main_agent/config.py:141）"""
    s = str(name or "").strip()
    if not s:
        return False
    try:
        from zoneinfo import ZoneInfo

        ZoneInfo(s)
        return True
    except Exception:  # noqa: BLE001
        return False


def resolve_tz(name, *, fallback="beijing") -> SimpleNamespace:
    """时区名 → (tz, label, ok, how)。常见名字（北京时间等）直接用固定偏移，不依赖 tzdata（Windows 上常常没有）；
    「UTC+8」这种也认（只认真实存在的偏移：-12:00 到 +14:00，分钟只能是 00 / 30 / 45；「UTC+14:30」这种算认不出）；
    别的去问 zoneinfo；都不行 → fallback：
      "beijing" = 北京时间（默认；规矩是「不用机器本地时区」，也是 groupadmin / alive / promise 现在的做法）
      "local"   = 跟 AstrBot 一样退回机器本地时区（AstrBot 自己读不了时区时给模型的「现在」就是它，两边对得上）
    tz=None 表示机器本地时区。只在时区名写错 / 冷门名字又没装 tzdata 时才会走到 fallback，Clock.doctor() 会提示"""
    s = str(name or "").strip()
    k = s.lower().replace(" ", "")
    m = _OFFSET.match(k) if s and k not in FIXED_TZ else None
    if not s:
        ok, how = False, "empty"
    elif k in FIXED_TZ:
        off = FIXED_TZ[k]
        if off == 8:
            return SimpleNamespace(tz=BEIJING, label="北京时间", ok=True, how="fixed")
        return SimpleNamespace(tz=timezone(timedelta(hours=off), s), label=s, ok=True, how="fixed")
    elif m:
        h, mi = int(m.group(2)), int(m.group(3) or 0)
        off = timedelta(hours=h, minutes=mi) * (1 if m.group(1) == "+" else -1)
        if mi not in (0, 30, 45) or not timedelta(hours=-12) <= off <= timedelta(hours=14):
            ok, how = False, "bad_offset"
        elif off == timedelta(hours=8):
            return SimpleNamespace(tz=BEIJING, label="北京时间", ok=True, how="offset")
        else:
            label = f"UTC{m.group(1)}{h}" + (f":{mi:02d}" if mi else "")
            return SimpleNamespace(tz=timezone(off, label), label=label, ok=True, how="offset")
    else:
        try:
            from zoneinfo import ZoneInfo

            return SimpleNamespace(tz=ZoneInfo(s), label=s, ok=True, how="zoneinfo")
        except Exception:  # noqa: BLE001  没装 tzdata / 写错
            ok, how = False, "invalid"
    if fallback == "beijing":
        return SimpleNamespace(tz=BEIJING, label="北京时间", ok=ok, how=how + "->beijing")
    return SimpleNamespace(tz=None, label="服务器时间", ok=ok, how=how + "->local")


def astrbot_tz_name(context, umo=None) -> str:
    """AstrBot 给模型「现在」用的 timezone（默认 Asia/Shanghai：4.29.4 core/config/default.py:319 | 4.30 :310），跟它自己的读法一样：
    4.30（有 context.agent）给 umo 时读这个会话生效的配置（astr_agent_runtime/main_agent/config.py:141）；
    4.29.4 一律读默认配置（internal.py:158 取 get_config().get("timezone")、astr_main_agent.py:1081-1083），给了 umo 也不看 ——
    多个配置档案、时区不一样时两版结果不同。读不到再读默认配置。get_config：4.29.4 core/star/context.py:648-663 | 4.30 :666-681"""
    umo = umo if (umo and _g(context, "agent", None) is not None) else None
    for u in ((umo,) if umo else ()) + (None,):
        try:
            cfg = context.get_config(umo=u) if u else context.get_config()
            name = str((cfg or {}).get("timezone") or "").strip()
            if name:
                return name
        except Exception:  # noqa: BLE001
            continue
    return ""


class Clock:
    """跟 AstrBot timezone 走的钟（差距 11：memhyg-07 court-C4 groupadmin-10）。配置改了下次调用自动换（按名字缓存）。
    override：插件自己的时区配置（留空 = 跟 AstrBot）。fallback 见 resolve_tz。
    umo：跟 AstrBot 给模型的「现在」对齐 —— 4.30 读这个会话生效的配置，4.29.4 不看 umo、读默认配置（见 astrbot_tz_name）。
    Clock()（不给 context）= 北京时间：账本、备份文件名的「今天」默认都用它，不用机器本地时区。"""

    def __init__(self, context=None, *, override="", fallback="beijing", umo=None):
        self.context = context
        self.override = override
        self.fallback = fallback
        self.umo = umo
        self._cache = (None, None)

    def name(self) -> str:
        if str(self.override or "").strip():
            return str(self.override).strip()
        return astrbot_tz_name(self.context, self.umo) if self.context is not None else ""

    def info(self) -> SimpleNamespace:
        n = self.name()
        if self._cache[0] != (n, self.fallback):
            self._cache = ((n, self.fallback), resolve_tz(n, fallback=self.fallback))
        return self._cache[1]

    @property
    def tz(self):
        return self.info().tz

    def now(self, ts=None) -> datetime:
        ts = time.time() if ts is None else float(ts)
        tz = self.tz
        if tz is not None:
            return datetime.fromtimestamp(ts, tz)
        try:  # 服务器时间：从 UTC 转本地（Windows 上 naive 的 fromtimestamp(...).astimezone() 遇到很早的时间会报错）
            return datetime.fromtimestamp(ts, timezone.utc).astimezone()
        except (OSError, OverflowError, ValueError):
            return datetime.fromtimestamp(ts, timezone.utc)

    def day(self, ts=None, *, cut_hour=0) -> str:
        """「2026-11-26」；cut_hour=3 表示凌晨 3 点才算新的一天（court 的删除门槛）"""
        d = self.now(ts) - timedelta(hours=int(cut_hour or 0))
        return d.strftime("%Y-%m-%d")

    def hm(self, ts=None) -> str:
        return self.now(ts).strftime("%H:%M")

    def label(self) -> str:
        return self.info().label

    def doctor(self) -> str:
        """体检一句话：时区没生效 / 跟 AstrBot 自己的读法不一致 → 提示；没问题 → ''"""
        n, i = self.name(), self.info()
        if not n:
            return f"AstrBot 没配时区：按{i.label}算"
        if not i.ok:
            s = f"时区「{n}」认不出（多半是写错或没装 tzdata）：本插件按{i.label}算"
            if not str(self.override or "").strip() and not core_tz_ok(n):
                s += "；AstrBot 自己也读不了它，给模型的「现在」是服务器时间，两边可能差几个小时"
            return s
        if not str(self.override or "").strip() and i.how != "zoneinfo" and not core_tz_ok(n):
            return f"时区「{n}」本插件按{i.label}算；AstrBot 自己读不了它（没装 tzdata），给模型的「现在」是服务器时间，两边可能差几个小时"
        return ""


# ════════════════════════════ 5 花费账本 ════════════════════════════
def _uget(o, k):
    if o is None:
        return None
    if isinstance(o, dict):
        return o.get(k)
    v = _g(o, k)
    if v is None:
        extra = _g(o, "model_extra")  # openai 的 pydantic 对象：DeepSeek 多给的字段在这里
        if isinstance(extra, dict):
            v = extra.get(k)
    return v


def _uint(v) -> int:
    try:
        return max(0, int(v or 0))
    except (TypeError, ValueError):
        return 0


def parse_usage(u):
    """一次调用的用量 → (输入没命中缓存, 输入命中缓存, 输出)；认不出 → None（跟活人感 core/budget.py 的 parse_usage 一致）。
    认得：DeepSeek（prompt_cache_hit/miss_tokens）、OpenAI（prompt_tokens + prompt_tokens_details.cached_tokens）、
    AstrBot 的 TokenUsage（input_other / input_cached / output：4.29.4 core/provider/entities.py:422-431 | 4.30 :421-430）"""
    if u is None:
        return None
    hit, miss = _uget(u, "prompt_cache_hit_tokens"), _uget(u, "prompt_cache_miss_tokens")
    if hit is not None or miss is not None:
        hit = _uint(hit)
        miss = _uint(miss) if miss is not None else max(0, _uint(_uget(u, "prompt_tokens")) - hit)
        return miss, hit, _uint(_uget(u, "completion_tokens"))
    if _uget(u, "prompt_tokens") is not None or _uget(u, "completion_tokens") is not None:
        prompt = _uint(_uget(u, "prompt_tokens"))
        cached = min(prompt, _uint(_uget(_uget(u, "prompt_tokens_details"), "cached_tokens")))
        return prompt - cached, cached, _uint(_uget(u, "completion_tokens"))
    if any(_uget(u, k) is not None for k in ("input_other", "input_cached", "output")):
        return _uint(_uget(u, "input_other")), _uint(_uget(u, "input_cached")), _uint(_uget(u, "output"))
    return None


def usage_of(resp):
    """LLMResponse → (没命中, 命中, 输出) / None。先看 raw_completion.usage（DeepSeek 的命中数在原始返回里），再看 resp.usage。
    LLMResponse.raw_completion / usage：4.29.4 core/provider/entities.py:472、:485 | 4.30 :471、:484"""
    return parse_usage(_g(_g(resp, "raw_completion"), "usage")) or parse_usage(_g(resp, "usage"))


_HAN = chr(0x4E00) + "-" + chr(0x9FFF)  # 汉字区间（用 chr 拼，源码里不放生僻字符）
_CJK = re.compile("[%s-%s%s-%s%s-%s]" % (chr(0x3000), chr(0x9FFF), chr(0xAC00), chr(0xD7AF), chr(0xFF00), chr(0xFFEF)))


def estimate_tokens(text) -> int:
    """拿不到 usage 时粗估：汉字一个算一个 token，其他字符四个算一个（只用来看个数量级，记账时标「估」）"""
    s = str(text or "")
    if not s:
        return 0
    cjk = len(_CJK.findall(s))
    return cjk + max(0, (len(s) - cjk + 3) // 4)


def _bucket():
    return {"calls": 0, "fail": 0, "in": 0, "hit": 0, "out": 0, "est": 0}


class CostLedger:
    """花费账本（差距 5：aiguard-10 memhyg-14 promise-07 court-23 groupadmin-12 sticker-12 alive-C4）。
    按天（跟 AstrBot 时区）× 功能 × 模型记次数和 token，存进 JsonStore 的一节，重启不丢；
    带每日 / 每小时次数上限和每日 token 上限（0 = 不限）。

    正确的用法（防 sticker-12 那种并发超额）：
        ok, why = ledger.reserve("judge", daily_max=300)   # 同步的「查 + 记」，中间没有 await，asyncio 里是原子的
        if not ok: return  # 今天用完了
        resp = await context.llm_generate(...)              # 失败也算一次（已经记了 calls）
        ledger.record("judge", model=pid, resp=resp)        # 补上 token（拿不到 usage 就按字数估）
    请求没真发出去（比如还没调就发现没配 key）→ ledger.refund("judge")。
    次数上限是硬的（并发也不超）；daily_tokens 要调完才知道用了多少，不给 est_tokens 时是软上限（并发时多放几个），
    给了 est_tokens 就先按估算占上。clock 不给 = Clock()（北京时间，不用机器本地时区）。"""

    def __init__(self, store=None, *, section="ledger", keep_days=35, clock=None, max_scopes=300):
        self.store = store
        self.section = section
        self.keep_days = int(keep_days)
        self.clock = clock if clock is not None else Clock()
        self.max_scopes = int(max_scopes)
        self._booked: dict = {}  # 功能 → [(时刻, 哪天, 估的 token)]：reserve(est_tokens=…) 先占上，record / refund 放掉；只在内存里
        root = store.data if store is not None else {}
        d = root.get(section) if isinstance(root, dict) else None
        if not isinstance(d, dict) or not isinstance(d.get("days"), dict):
            d = {"v": 1, "days": {}, "win": {}}
            if isinstance(root, dict):
                root[section] = d
        d.setdefault("win", {})
        self.d = d

    def _mark(self):
        if self.store is not None:
            self.store.mark()

    def day(self, now=None) -> str:
        return self.clock.day(now)

    def _pending(self, name, day, now) -> int:
        """还没 record 的占位一共多少 token（10 分钟没 record / refund 的当调用方忘了，自动放掉）"""
        lst = [b for b in self._booked.get(name, []) if now - b[0] < 600]
        if lst:
            self._booked[name] = lst
        else:
            self._booked.pop(name, None)
        return sum(b[2] for b in lst if b[1] == day)

    def _release(self, name) -> None:
        lst = self._booked.get(name)
        if lst:
            lst.pop(0)  # 先来先放（同一个功能里的估算差不多，放哪一份都行）
            if not lst:
                self._booked.pop(name, None)

    def _day(self, now=None) -> dict:
        k = self.day(now)
        days = self.d["days"]
        if k not in days:
            days[k] = {"all": _bucket(), "by": {}, "models": {}, "scopes": {}}
            self.prune()
        return days[k]

    def prune(self) -> None:
        """只留最近 keep_days 天（日期字符串按字典序就是时间序）"""
        days = sorted(self.d["days"])
        for k in days[: max(0, len(days) - self.keep_days)]:
            self.d["days"].pop(k, None)

    def used(self, feature=None, *, now=None, what="calls") -> int:
        day = self.d["days"].get(self.day(now)) or {}
        b = (day.get("by") or {}).get(feature) if feature else day.get("all")
        if not b:
            return 0
        if what == "tokens":
            return int(b.get("in", 0)) + int(b.get("hit", 0)) + int(b.get("out", 0))
        return int(b.get(what, 0))

    def reserve(self, feature, *, daily_max=0, hourly_max=0, daily_tokens=0, est_tokens=0, scope="", now=None) -> tuple:
        """要调模型之前：没超就先记一次 → (True, "")；超了 → (False, 原因)。daily_max / hourly_max / daily_tokens = 0 表示不限。
        daily_tokens 只按已经 record 的量判（软上限）；给了 est_tokens（这次估计用多少）就先按估算占上：
        已用 + 还没 record 的占位 + 这次 > daily_tokens 就不让，record / refund 时放掉一份占位"""
        now = time.time() if now is None else float(now)
        name = str(feature)
        if daily_max and self.used(name, now=now) >= int(daily_max):
            return False, f"「{name}」今天已经调了 {fmt_count(daily_max)} 次（上限）"
        est = _uint(est_tokens)
        if daily_tokens:
            booked = self.used(name, now=now, what="tokens") + self._pending(name, self.day(now), now)
            if booked >= int(daily_tokens) or (est and booked + est > int(daily_tokens)):
                return False, f"「{name}」今天已经用了约 {fmt_count(daily_tokens)} token（上限）"
        wk = f"{name}|{scope}"
        win = [t for t in self.d["win"].get(wk, []) if now - t < 3600]
        if hourly_max and len(win) >= int(hourly_max):
            self.d["win"][wk] = win
            return False, f"「{name}」最近一小时已经调了 {fmt_count(len(win))} 次（上限）"
        if est and daily_tokens:
            self._booked.setdefault(name, []).append((now, self.day(now), est))
        win.append(now)
        self.d["win"][wk] = win[-max(50, int(hourly_max or 0) * 2):]
        if len(self.d["win"]) > 2000:
            self.d["win"] = {k: v for k, v in self.d["win"].items() if v and now - v[-1] < 3600}
        day = self._day(now)
        for b in (day["all"], day["by"].setdefault(name, _bucket())):
            b["calls"] += 1
        if scope:
            sc = day["scopes"]
            if scope in sc or len(sc) < self.max_scopes:
                sc.setdefault(scope, {"calls": 0, "tok": 0})["calls"] += 1
        self._mark()
        return True, ""

    def refund(self, feature, *, now=None, scope="") -> None:
        """reserve 了、但请求没真发出去 → 退回这一次（不退时间窗；有 est_tokens 占位的放掉一份）"""
        self._release(str(feature))
        day = self._day(now)
        for b in (day["all"], day["by"].get(str(feature))):
            if b and b["calls"] > 0:
                b["calls"] -= 1
        if scope and scope in day["scopes"] and day["scopes"][scope]["calls"] > 0:
            day["scopes"][scope]["calls"] -= 1
        self._mark()

    def record(self, feature, *, model="", resp=None, usage=None, prompt_text=None, reply_text=None,
               ok=True, reserved=True, scope="", now=None) -> dict:
        """记 token：usage 优先（resp / usage 都认），没有就按字数估（标 est）。reserved=False 时顺带记一次调用；
        reserved=True 时放掉 reserve(est_tokens=…) 的一份占位"""
        name = str(feature)
        if reserved:
            self._release(name)
        u = parse_usage(usage) if usage is not None else (usage_of(resp) if resp is not None else None)
        est = 0
        if u is None:
            if reply_text is None and resp is not None:
                reply_text = _g(resp, "completion_text") or ""
            u = (estimate_tokens(prompt_text), 0, estimate_tokens(reply_text))
            est = 1 if any(u) else 0
        day = self._day(now)
        b_all, b_feat = day["all"], day["by"].setdefault(name, _bucket())
        b_model = day["models"].setdefault(str(model), _bucket()) if model else None
        if not reserved:  # reserve 已经给「全部」和「功能」记过次数了；按模型的次数只在这里记
            b_all["calls"] += 1
            b_feat["calls"] += 1
        if b_model is not None:
            b_model["calls"] += 1
        for b in (b_all, b_feat, b_model):
            if b is None:
                continue
            if not ok:
                b["fail"] += 1
            b["in"] += u[0]
            b["hit"] += u[1]
            b["out"] += u[2]
            b["est"] += est
        if scope:
            sc = day["scopes"]
            if scope in sc or len(sc) < self.max_scopes:
                e = sc.setdefault(scope, {"calls": 0, "tok": 0})
                if not reserved:
                    e["calls"] += 1
                e["tok"] += sum(u)
        self._mark()
        return {"in": u[0], "hit": u[1], "out": u[2], "est": bool(est)}

    def stats(self, *, now=None, day=None) -> dict:
        d = self.d["days"].get(day or self.day(now)) or {"all": _bucket(), "by": {}, "models": {}, "scopes": {}}
        return json.loads(json.dumps(d))

    def summary(self, *, now=None, names: dict | None = None) -> str:
        """「今天：判断 12 次 · 约 3.4千 token（缓存 40%）」；没调过 → 「今天还没额外调模型」。
        次数、token、失败数都用 fmt_count（一天一万次写成「1万」），不会出现 5 位以上的数字"""
        s = self.stats(now=now)
        a = s["all"]
        if not a["calls"]:
            return "今天还没额外调模型"
        tok = a["in"] + a["hit"] + a["out"]
        parts = [
            f"{clip((names or {}).get(k, k), 20)} {fmt_count(v['calls'])} 次"
            for k, v in sorted(s["by"].items(), key=lambda kv: -kv[1]["calls"])
            if v.get("calls")
        ]
        cache = (a["hit"] / (a["in"] + a["hit"])) if (a["in"] + a["hit"]) else 0
        text = f"今天：{'、'.join(parts)} · 约 {fmt_count(tok)} token"
        if cache >= 0.01:
            text += f"（缓存 {int(cache * 100)}%）"
        if a["est"]:
            text += "（含估算）"
        if a["fail"]:
            text += f" · 失败 {fmt_count(a['fail'])} 次"
        return text


def _spend_gate(ledger, daily_max, unlimited=False) -> str:
    """额外花钱的调用（guarded_llm / ask_yes_no / ask_choice / web_search）先过这一关 → '' = 可以调；否则是不调的原因。
    家规：任何额外的模型调用都要有每日上限和开关。所以账本必须给（不给就没法限、也没法记），每日上限必须是正数；
    真要不限，得显式传 unlimited=True（每个调用点照样挂插件自己的开关，新功能默认关）"""
    if ledger is None or not callable(_g(ledger, "reserve", None)):
        return "没给账本（ledger），不调"
    if _uint(daily_max) <= 0 and not unlimited:
        return "没设每日上限，不调（真要不限得显式传 unlimited=True）"
    return ""


def _default_hourly(daily_max, hourly_max) -> int:
    """hourly_max 不给（None）时：每日上限的四分之一、至少 5 次（一个死循环不至于几分钟就把一天的额度烧光）；
    给 0 = 不按小时限；每日上限是 0（unlimited）时也不按小时限"""
    if hourly_max is not None:
        return _uint(hourly_max)
    d = _uint(daily_max)
    return max(5, d // 4) if d else 0


# ════════════════════════════ 3 流式 / TTS / 文转图 / 合并转发 ════════════════════════════
def streaming_on(provider_settings, override=None, platform_streams=False) -> bool:
    """这一轮 AstrBot 会不会流式输出（照它自己的判断）：
    配置 provider_settings.streaming_response（4.29.4 core/config/default.py:161 | 4.30 :167）
    → 这一轮 event 上的 enable_streaming 覆盖（4.29.4 pipeline/process_stage/method/agent_sub_stages/internal.py:174-177 | 4.30 同文件 :127-130、:142-145）
    → 平台不支持流式又选了 turn_off 就按普通的一次发（4.29.4 internal.py:302-305 | 4.30 internal.py:166-169；
      unsupported_streaming_strategy 默认 realtime_segmenting：4.29.4 default.py:172 | 4.30 :178；aiocqhttp 不支持流式：两版 aiocqhttp_platform_adapter.py:33、:52）"""
    ps = provider_settings if isinstance(provider_settings, dict) or _is_map(provider_settings) else {}
    on = _truthy(ps.get("streaming_response"), False)
    if override is not None:
        on = bool(override)
    if not on:
        return False
    if str(ps.get("unsupported_streaming_strategy") or "realtime_segmenting") == "turn_off" and not platform_streams:
        return False
    return True


def _truthy(v, default=False) -> bool:
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "开")


def turn_streaming(context, event) -> bool:
    """这一轮会不会流式（读这个会话生效的配置 + event 上的覆盖 + 平台能力）。流式时：
    - on_decorating_result 对 STREAMING_RESULT 完全不跑，对 STREAMING_FINISH 跑但字早已发出（两版 pipeline/result_decorate/stage.py:134-137、:165-170、:192-193）
    - after_message_sent 不来（两版 pipeline/respond/stage.py:204-206、:241-309 return；触发点 4.29.4 :406 | 4.30 :408）"""
    try:
        ps = (context.get_config(umo=umo_of(event)) or {}).get("provider_settings") or {}
    except Exception:  # noqa: BLE001
        ps = {}
    try:
        override = event.get_extra("enable_streaming")
    except Exception:  # noqa: BLE001
        override = None
    meta = _g(event, "platform_meta")
    return streaming_on(ps, override, bool(_g(meta, "support_streaming_message", False)))


def force_non_streaming(event, *, only_if_unset=True) -> bool:
    """这一轮不走流式（只改这一轮，不改用户的全局设置）→ True = 设上了。
    时机：4.29.4 在 agent 阶段一开始就读（internal.py:174-177，早于 on_waiting_llm_request 的 :226），
          所以必须在消息监听（event_message_type handler）里设；4.30 在等待钩子之后还会再读一次（internal.py:142-145）。
    only_if_unset：别的插件已经设过（True 或 False）就不抢。AstrBot 自己的唤醒事件本来就设了 False（4.30 platform/agent_wakeup_event.py:113）"""
    if only_if_unset:
        try:
            if event.get_extra("enable_streaming") is not None:
                return False
        except Exception:  # noqa: BLE001
            return False
    return set_extra(event, "enable_streaming", False)


RESULT_KINDS = {
    "STREAMING_RESULT": "streaming", "STREAMING_FINISH": "stream_finish", "LLM_RESULT": "llm",
    "AGENT_RUNNER_ERROR": "agent_error", "GENERAL_RESULT": "general",
}


def result_kind(event) -> str:
    """要发的结果是什么：streaming / stream_finish / llm / agent_error / general / none。
    ResultContentType：两版 core/message/message_event_result.py:208-219"""
    try:
        res = event.get_result()
    except Exception:  # noqa: BLE001
        return "none"
    if res is None:
        return "none"
    typ = _g(res, "result_content_type")
    return RESULT_KINDS.get(str(_g(typ, "name", typ)), "general")


def is_model_reply(event) -> bool:
    """这条结果是不是模型生成的（含 runner 报错）。is_model_result：两版 message_event_result.py:279-284；没有就退回 is_llm_result（:275-277）"""
    try:
        res = event.get_result()
        if res is None:
            return False
        fn = _g(res, "is_model_result") or _g(res, "is_llm_result")
        return bool(fn()) if callable(fn) else False
    except Exception:  # noqa: BLE001
        return False


_REASONING_HEAD = re.compile(r"^\s*🤔\s*(?:思考|Thinking)\s*[:：].*?\n\n─{2,}\n", re.S)
_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)


def chain_text(chain, *, voice=True, forward=True, skip_reasoning=True) -> str:
    """消息链里的字：Plain；TTS 换成的 Record 带的原文（4.29.4 result_decorate/stage.py:352-355）；合并转发 Node / Nodes 里的字；
    去掉 AstrBot 插在最前面的「🤔 思考: …────」（两版 i18n / result_decorate 插在 decorate 钩子之后：4.30 core/i18n.py:13、:30）。
    只按类名认组件（core/message/components.py 里 Plain / Record / Node / Nodes：4.29.4 :134、:270、:796-803、:850-852 |
    4.30 :137、:314、:840、:894），不 import AstrBot"""
    parts = []
    for c in chain or ():
        n = type(c).__name__
        if n == "Plain":
            parts.append(str(_g(c, "text", "") or ""))
        elif n == "Record" and voice:
            parts.append(str(_g(c, "text", "") or ""))
        elif n == "Node" and forward:
            parts.append(chain_text(_g(c, "content", None) or [], voice=voice, forward=forward, skip_reasoning=False))
        elif n == "Nodes" and forward:
            parts.extend(
                chain_text(_g(nd, "content", None) or [], voice=voice, forward=forward, skip_reasoning=False)
                for nd in (_g(c, "nodes", None) or [])
            )
    s = "".join(parts)
    if skip_reasoning:
        s = _REASONING_HEAD.sub("", s, count=1)
    return s.strip()


REPLY_TEXT_KEY = "fishkit_reply_text"
REPLY_TEXTS_KEY = "fishkit_reply_texts"


def snapshot_reply_text(event) -> str:
    """在 on_decorating_result（尽量高优先级）里调：把模型这一条回复的纯文字存到事件上。
    AstrBot 在所有 decorate 钩子之后才做 TTS / 文转图 / 合并转发 / 插思考（两版 result_decorate/stage.py:192 以后），
    到 after_message_sent 时链里可能只剩 Record / Image / Node（promise-C1）。分段发送时每段各调一次，都攒进 REPLY_TEXTS_KEY。
    get_result：4.29.4 astr_message_event.py:449-451 | 4.30 :503-505"""
    try:
        res = event.get_result()
    except Exception:  # noqa: BLE001
        return ""
    text = chain_text(_g(res, "chain", None) or [])
    if text:
        set_extra(event, REPLY_TEXT_KEY, text)
        lst = get_extra(event, REPLY_TEXTS_KEY, None)
        lst = list(lst) if isinstance(lst, list) else []
        if not lst or lst[-1] != text:
            lst.append(text)
            set_extra(event, REPLY_TEXTS_KEY, lst[-20:])
    return text


def reply_text(event, *, skip_errors=True) -> tuple:
    """after_message_sent 里取「机器人这一轮说了什么」→ (字, 来源)：
    活人感留的 alive_sent_text（刹车后只算真发出去的）→ snapshot_reply_text 存的 → 现在链里的字。
    skip_errors=True（默认）：这一条其实是 AstrBot 的报错（error_reply_reason 认得出）→ ("", "error:<原因>")，别记成它说过的话。
    4.30 上请求前就失败的那几种（没配模型、选的模型不存在…）也会当普通结果发出去、触发 after_message_sent（见 pre_request_error）"""
    t, src = "", ""
    v = get_extra(event, "alive_sent_text", None)
    if isinstance(v, str) and v.strip():
        t, src = v.strip(), "alive_sent_text"
    else:
        v = get_extra(event, REPLY_TEXT_KEY, None)
        if isinstance(v, str) and v.strip():
            t, src = v.strip(), "snapshot"
        else:
            try:
                res = event.get_result()
            except Exception:  # noqa: BLE001
                res = None
            v = chain_text(_g(res, "chain", None) or [])
            if v:
                t, src = v, "chain"
    if t and skip_errors:
        why = error_reply_reason(event, t)
        if why:
            return "", "error:" + why
    return t, src


def response_text(resp, *, model_only=True) -> str:
    """LLMResponse 的正文（去掉 <think>）。只有正常完成时才是模型原文 —— 两版都会把 AstrBot 自己的文案包成 LLMResponse
    交给 on_llm_response / on_agent_done：
      报错：role="err"、正文「Error occurred during AI execution.」开头（4.29.4 astr_agent_run_util.py:341-348 →
            astr_agent_hooks.py:23-41，4.29.4 的 on_agent_done 还会顺带派发 on_llm_response；
            4.30 agent/runners/tool_loop_agent_runner.py:1354-1358 设成 final_llm_resp → _finish_run :236-263）
      被叫停：role=assistant、正文「Output stopped.」（4.29.4 tool_loop_agent_runner.py:1584-1594 | 4.30 :2054-2058）
    model_only=True（默认）时这两种（还有 ERROR_HEADS 开头的）返回 ''：用它「记背景」的插件不会把报错 / 叫停文案记成机器人说过的话；
    on_agent_done 里再配合 agent_outcome 的 reason 用。流式、TTS 都不影响它；但之后可能被别的插件改写或拦下没发 ——
    只适合「记背景」，别当成「它真说了」。
    completion_text：4.29.4 core/provider/entities.py:546 | 4.30 :545；on_llm_response 在 4.29.4 只在 agent 结束时来一次
    （astr_agent_hooks.py:23-41），4.30 在每次「不带工具调用的回复」时来（agent/runners/tool_loop_agent_runner.py:193-232；
    有运行中追加时同一轮里会来好几次，要按事件去重）"""
    if model_only and str(_g(resp, "role", "") or "") == "err":
        return ""
    t = _THINK.sub("", str(_g(resp, "completion_text", "") or "")).strip()
    if model_only and (t == INTERRUPTED_TEXT or core_error_head(t)):
        return ""
    return t


def tool_sent_texts(event) -> list:
    """这一轮模型用 send_message_to_user 发到「当前会话」的字（AstrBot 自己记的，用来跟最终回复去重）。
    4.29.4: core/tools/message_tools.py:349-362 | 4.30: core/astr_agent_runtime/tools/message_tools.py:358-371
    最终回复跟它一样时 respond 阶段直接 return、after_message_sent 不来（两版 respond/stage.py:213-235）"""
    v = get_extra(event, "_send_message_to_user_current_session_plain_texts", None)
    return [str(x) for x in v if str(x).strip()] if isinstance(v, list) else []


# ════════════════════════════ 4 认出「模型出错、这一轮没回上」 ════════════════════════════
ERROR_HEADS = (
    "LLM 响应错误:", "LLM 响应错误：",             # 4.29.4 agent/runners/tool_loop_agent_runner.py:913-915 | 4.30 core/i18n.py:11
    "LLM response error:",                           # 4.30 core/i18n.py:28（系统语言 en-US）
    "Error occurred during AI execution.",           # 4.29.4 astr_agent_run_util.py:269、:336 | 4.30 agent_output.py:181、astr_agent_runtime/runner.py:352、:395、:422
    "Error occurred while processing agent request",  # 4.29.4 internal.py:488（event.send 直发，钩子拦不到） | 4.30 internal.py:247
    "LLM 请求失败：", "LLM request failed:",          # 两版 core/llm_error_messages.py（requestFailed / noProvider…）
    "Ошибка запроса к LLM:", "LLM リクエストに失敗しました",
    "All chat models failed:",                       # 4.29.4 tool_loop_agent_runner.py:651 | 4.30 :899（被包在上面的报错里）
)


def core_error_head(text) -> str:
    """文字是不是 AstrBot 自己的报错文案 → 命中的开头 / ''"""
    s = str(text or "").lstrip()
    for h in ERROR_HEADS:
        if s.startswith(h):
            return h
    return ""


def error_reply_reason(event, text=None) -> str:
    """on_decorating_result 里判断「要发的这条是不是报错」→ 原因 / ''（不是报错）：
    - _llm_error_code：4.30 才有（core/llm_error_messages.py:47、:50-63，请求前就失败的那几种）；4.29.4 没有这个键
    - 人格自定义报错文案（event extra persona_custom_error_message：两版 core/persona_error_reply.py:6、:37-47；
      4.29.4 astr_main_agent.py:600-602 | 4.30 astr_agent_runtime/main_agent/persona.py:117-119 写上）
    - AstrBot 的报错开头（ERROR_HEADS，中英文系统语言都认）
    - 4.30 webchat 的 chatui_error 卡片（agent_output.py:183-199）
    注意：4.29.4 的 provider 报错结果是 GENERAL_RESULT（astr_agent_run_util.py:276-285），4.30 是 LLM_RESULT（internal.py:213-219），
    所以别只认 is_llm_result；4.30 请求前就失败的那几种也会以 LLM_RESULT 走到这里（见 pre_request_error）。
    流式时报错直接进流（4.29.4 astr_agent_run_util.py:256-270），这里看不到"""
    code = get_extra(event, "_llm_error_code", None)
    if code:
        return f"error_code:{code}"
    if text is None:
        try:
            res = event.get_result()
        except Exception:  # noqa: BLE001
            res = None
        if res is not None and str(_g(res, "type", "") or "") == "chatui_error":
            return "chatui_error"
        text = chain_text(_g(res, "chain", None) or [])
    t = str(text or "").strip()
    if not t:
        return ""
    custom = get_extra(event, "persona_custom_error_message", None)
    if isinstance(custom, str) and custom.strip() and t == custom.strip():
        return "persona_custom_error"
    h = core_error_head(t)
    return f"core_error:{h}" if h else ""


def pre_request_error(event) -> tuple:
    """请求还没发出去就失败了（没配模型、选的模型不存在、provider 被拦、requestFailed）→ (代码, 文案)；没有 → ("", "")。
    两版走的路不一样：
    - 4.29.4：AstrBot 用 event.send 直发（internal.py:162-165、:274-280、:299），decorate / after_message_sent 都看不到。
    - 4.30：选模型发生在这一轮的后台任务里，失败后变成 FAILED 的结果（main_agent/builder.py:119-124 → main_session.py:148-162
      → session.py:102 → agent/runtime.py:383-412，code=execution_failed → agent_output.py:172-199），由 present_turn 当普通结果交出去：
      非流式时是一条 LLM_RESULT，正文「Error occurred during AI execution.」换行再接「LLM 请求失败：…」（webchat 是 chatui_error 卡片），
      会过 on_decorating_result、真的发出去、也会触发 after_message_sent（internal.py:209-221 → respond/stage.py:408）；
      流式时混在流里。internal.py:239-264 只接 process() 里同步抛出的异常。
    所以在 after_message_sent 里记「它说了什么」之前先过 error_reply_reason（reply_text 默认已经过了；靠 _llm_error_code 和
    ERROR_HEADS 认得出这一条）。事件上留的 extra 两版都能事后读，持有事件的后台任务（比如 catchup 等结果的循环）用这个函数：
    _llm_error_message 两版都有（4.29.4 core/astr_main_agent.py:146、:258-270 | 4.30 core/llm_error_messages.py:46、:50-63），
    _llm_error_code 4.30 才有（:47）"""
    msg = get_extra(event, "_llm_error_message", "")
    code = get_extra(event, "_llm_error_code", "")
    if not msg and not code:
        return "", ""
    return str(code or "error"), clip(msg, 80)


INTERRUPTED_TEXT = "Output stopped."  # 4.29.4 agent/runners/tool_loop_agent_runner.py:118 | 4.30 :140


def agent_outcome(run_context, response=None, event=None) -> dict:
    """on_agent_done(event, run_context, response) 里调：这一轮怎么结束的 →
    {"reason": completed/error/cancelled/max_steps/unknown, "error": 文字, "empty": 完成了但没内容, "how": 4.30/4.29}
    4.30：run_context.run_end_reason / run_error（agent/run_context.py:19-24；_finish_run 只调一次 on_agent_done：
          tool_loop_agent_runner.py:236-263；钩子分发 astr_agent_runtime/hooks.py:66-73）
    4.29.4：没有 run_end_reason。on_agent_done 只在正常完成（tool_loop_agent_runner.py:183-207）、被叫停（:1570-1596，正文是
          「Output stopped.」）和异常（astr_agent_run_util.py:340-349，role=err）时来；provider 报错（:906-921）根本不来 ——
          所以 4.29.4 上「没回上」还得靠 error_reply_reason 在 decorate 里认、再加超时兜底"""
    reason = _g(run_context, "run_end_reason")
    if reason:
        err = str(_g(run_context, "run_error") or "")
        how = "4.30"
    else:
        how = "4.29"
        role = str(_g(response, "role", "") or "")
        text = str(_g(response, "completion_text", "") or "")
        if response is None:
            reason, err = "unknown", ""
        elif role == "err":
            reason, err = "error", text
        elif text.strip() == INTERRUPTED_TEXT or (event is not None and get_extra(event, "agent_user_aborted", False)):
            reason, err = "cancelled", ""
        else:
            reason, err = "completed", ""
    text = response_text(response) if response is not None else ""
    tools = _g(response, "tools_call_name", None) or []
    empty = reason == "completed" and not text and not tools
    return {"reason": str(reason), "error": clip(err, 60), "empty": bool(empty), "how": how}


# ════════════════════════════ 2 运行中追加（steering）与早拦截 ════════════════════════════
BLOCK_KEY = "fishkit_block"
PERSON_ORIGINS = ("person", "replay")  # 按真人算的回合（event_origin，见 13）


def block_default_llm(event, why="", *, plugin="") -> bool:
    """在消息监听阶段（@filter.event_message_type，高优先级）调：只挡 AstrBot 默认的叫模型链路 —— 包括 4.30 的「运行中追加」
    （追加发生在 agent 阶段、早于 on_waiting_llm_request，只放在等待钩子里的闸门管不到）。不 stop_event：别的插件照常收到这条。
    should_call_llm(True) = 禁止默认链路（名字反直觉）：4.29.4 core/platform/astr_message_event.py:442-447 | 4.30 :496-501；
    process 阶段按 call_llm 决定走不走 agent：4.29.4 pipeline/process_stage/stage.py:63-73 | 4.30 :142-152。
    插件自己 request_llm 的那条路（provider_request）不受它影响，那条路还要靠 on_waiting_llm_request 的闸门。
    → True = 挡上了；同时在事件上记 fishkit_block（谁、为什么），收尾 handler 看到它就替天使之心收口（release_angel）"""
    try:
        event.should_call_llm(True)
    except Exception:  # noqa: BLE001
        try:
            event.call_llm = True
        except Exception:  # noqa: BLE001
            return False
    lst = get_extra(event, BLOCK_KEY, None)
    lst = list(lst) if isinstance(lst, list) else []
    lst.append({"plugin": str(plugin), "why": str(why)[:80]})
    set_extra(event, BLOCK_KEY, lst)
    return True


def block_reasons(event) -> list:
    v = get_extra(event, BLOCK_KEY, None)
    return list(v) if isinstance(v, list) else []


def gate_in_handler(event, why, *, plugin, woken_only=False, origins=PERSON_ORIGINS) -> bool:
    """推荐的早拦截写法（差距 2：alive-01 aiguard-03 groupadmin-02 catchup-01）：
        @filter.event_message_type(ALL, priority=高)
        async def on_msg(self, event):
            why = self._verdict(event)          # 跟等待钩子共用一份「没有副作用」的判断
            fk.gate_in_handler(event, why, plugin=NAME)
    why 为空 = 放行。
    origins（默认 PERSON_ORIGINS：真人，含 catchup 重放的真人消息）：闸门只管真人。按人判的理由（「他说过别接他的话」、
      AI 超次数、省 token）不该挡 AstrBot 自己和兄弟插件发起的回合：4.30 的定时任务、后台任务结果唤醒进普通事件队列、
      走完整流水线（core/agent_wakeup.py:56-70 → event_bus.py:59-101），AgentWakeupEvent 自带 is_at_or_wake_command=True
      （platform/agent_wakeup_event.py:108），所以每个插件的 event_message_type(ALL) 都会看到它；background_task 唤醒还复制了
      当初触发任务那个人的 sender（:80-84；astr_agent_runtime/tool_executor.py:494-515），子代理交结果也一样
      （astr_agent_runtime/subagents/delivery.py:260-290）—— 被挡了，后台任务的结果就再也送不出去，也不会重试。兄弟插件 mark_ours 造的事件
      在造之前已经问过 family_may_speak，也不该被别的兄弟按人判掉。
      按群 / 按会话判的理由（群管静音）要连别的插件伪造的主动消息（proactive）、定时任务一起挡，显式传 origins=None（全挡）
      或 ("person", "replay", "proactive", "cron")；代价是静音期间到的后台任务结果直接丢了（不会排队等解除）。
    woken_only（默认 False）：理由非空就挡，不管现在醒没醒。最高优先级的 handler 跑的时候兄弟插件还没改唤醒标记 ——
      活人感接话（rhythm 的 _trigger）、群管、gather 会在更低的优先级里把 is_at_or_wake_command 改成 True；只挡「已唤醒」的话，
      这些后改的就漏了：process 阶段照走默认链路，4.30 还会在等待钩子之前把它并进正在跑的那一轮（agent_sub_stages/internal.py:101-122）。
      两版 core 里只有 process 阶段读 call_llm（4.29.4 process_stage/stage.py:69 | 4.30 :148），给没唤醒的消息设上对 AstrBot 本体没有副作用。
      会改唤醒标记的兄弟插件，改之前先看 default_llm_blocked(event)：被挡了就别接、也别记「接了一轮」。
    → True = 这条的默认链路被挡了。别的插件 handler 照常跑；记得再挂一个最低优先级的收尾 handler 调 release_if_blocked"""
    if not why:
        return False
    if origins and event_origin(event) not in origins:
        return False
    if woken_only and not bool(_g(event, "is_at_or_wake_command", False)):
        return False
    return block_default_llm(event, why, plugin=plugin)


def release_if_blocked(context, event) -> bool:
    """最低优先级的消息 handler 里调：这一轮被（我们）早拦了 → 替天使之心收口（它在自己的 handler 里登记，比我们晚）。
    给天使之心的只是一个固定的短状态（release_angel），拦的原因不给它"""
    reasons = block_reasons(event)
    if not reasons:
        return False
    return release_angel(context, event, str(reasons[0].get("why", "")))


def default_llm_blocked(event) -> bool:
    """有人（我们或别的插件）已经禁止了默认链路。call_llm：4.29.4 astr_message_event.py:145 | 4.30 :163。
    会把 is_at_or_wake_command 改成唤醒的插件（活人感接话、群管…）改之前先看它：True 就别接这一轮"""
    return bool(_g(event, "call_llm", False))


def was_steered(event):
    """这条消息被 AstrBot 并进了正在跑的那一轮 → {"target_run_id"…}；没有 → None。
    两版都在被并进、而且被消费时设这个键：4.29.4 internal.py:201-213 | 4.30 internal.py:110-121（内部键，以后可能改名 → 退回超时判断）"""
    v = get_extra(event, "_follow_up_captured", None)
    return v if v else None


def steering_mode(context=None) -> str:
    """这个 AstrBot 的「运行中追加」规则：
    "same_sender"：4.29.4 —— 只有同一个人、而且在工具循环里才会被并进（process_stage/follow_up.py:176-193，比发送人）
    "any_sender"：4.30 —— 同一个 UMO 里任何人的唤醒消息，只要权限、send_to_user、plugins_name 一样就并进，还会打断正在生成的回复
                  （agent/runtime.py:291-314 只比 umo / permissions / send_to_user / plugins_name；changelogs/v4.30.0-beta.2.md）
    "unknown"：都没认出来"""
    if context is not None and _g(context, "agent") is not None:  # 4.30 core/star/context.py:188
        return "any_sender"
    fu = _astr("astrbot.core.pipeline.process_stage.follow_up")
    if fu is None:
        return "unknown"
    return "same_sender" if hasattr(fu, "_ACTIVE_AGENT_RUNNERS") else "any_sender"  # 4.29.4 follow_up.py:12


class BusyTracker:
    """「这个会话机器人正在回话」：on_agent_begin 记上、on_agent_done / after_message_sent 清掉，超时自动算结束
    （4.29.4 报错那一轮 on_agent_done 不来）。给 4.30 的接话路径用：正在回 → 这句先不接，免得被并进去打断重说（alive-01）。
    钩子：on_agent_begin(event, run_context) / on_agent_done(event, run_context, response)：
    4.29.4 core/astr_agent_hooks.py:14-41 | 4.30 core/astr_agent_runtime/hooks.py:33-73"""

    def __init__(self, ttl=180.0):
        self.ttl = float(ttl)
        self._d: dict = {}

    def begin(self, umo, token=None, now=None) -> None:
        now = time.time() if now is None else float(now)
        self._d.setdefault(str(umo), {})[str(token if token is not None else "_")] = now
        if len(self._d) > 2000:
            self.prune(now)

    def end(self, umo, token=None) -> None:
        d = self._d.get(str(umo))
        if not d:
            return
        if token is None:
            self._d.pop(str(umo), None)
        else:
            d.pop(str(token), None)
            if not d:
                self._d.pop(str(umo), None)

    def busy(self, umo, now=None) -> bool:
        now = time.time() if now is None else float(now)
        d = self._d.get(str(umo)) or {}
        return any(now - t < self.ttl for t in d.values())

    def prune(self, now=None) -> None:
        now = time.time() if now is None else float(now)
        for u in list(self._d):
            self._d[u] = {k: t for k, t in self._d[u].items() if now - t < self.ttl}
            if not self._d[u]:
                del self._d[u]


def request_stop_turns(umo, *, exclude=None) -> int:
    """请求停下这个会话里正在跑的 agent（不 stop_event，后面的历史保存照常）→ 收到请求的事件数；拿不到接口 → -1。
    active_event_registry.request_agent_stop_all：4.29.4 core/utils/active_event_registry.py:151-189 | 4.30 :163-212（内部模块）。
    注意：它也会取消这个会话里的后台工具任务（两版都是），只在「群管刚让它闭嘴」这种明确要停的时候用；默认别调"""
    reg = _astr("astrbot.core.utils.active_event_registry", "active_event_registry")
    try:
        return int(reg.request_agent_stop_all(str(umo), exclude=exclude)) if reg is not None else -1
    except Exception:  # noqa: BLE001
        return -1


ANGEL = "astrbot_plugin_angel_heart"
ANGEL_SUMMARY = "已拦下"


def release_angel(context, event, why="") -> bool:
    """跟天使之心一起装：我们拦下一轮之前替它把「处理中」记成结束（调法跟各插件现有的 core/angel.py 一样，搬进来方便一起用）。
    result_summary 只写固定的短状态 ANGEL_SUMMARY：天使之心会把它拼进给主脑的「工作账本」（它的 core/work_ledger.py:192-197、:231-237），
    按 E1 和隐私规矩，给模型看的不带名字、系列名、自由文本原因；why 只进本插件自己的日志（打码后）"""
    wid = str(get_extra(event, "angelheart_work_id", "") or "")
    if not wid:
        return False
    md = _star(context, ANGEL)
    if md is None:
        return False
    try:
        ledger = _g(_g(_g(md, "star_cls"), "angel_context"), "work_ledger")
        if ledger is None or not hasattr(ledger, "complete_work"):
            return False
        ledger.complete_work(umo_of(event), wid, status="failed", result_summary=ANGEL_SUMMARY)
    except Exception:  # noqa: BLE001
        return False
    set_extra(event, "angelheart_work_id", "")
    if why:
        _log("debug", f"[fishkit] 替天使之心收口：{why}", 80)
    return True


# ════════════════════════════ 7 QQ 群身份 / 管理员 ════════════════════════════
ROLE_RANK = {"astrbot": 3, "owner": 2, "admin": 1, "member": 0, "": 0}
ROLE_LABEL = {"astrbot": "AstrBot 管理员", "owner": "群主", "admin": "群管理员", "member": "群友", "": "群友"}


def qq_role(event) -> str:
    """QQ 给的群身份 owner / admin / member；不是 aiocqhttp 群消息 / 没带 → ''。
    只读 OneBot 原始消息里的 sender.role（NapCat 每条群消息都带；AstrBot 没映射：两版 aiocqhttp_platform_adapter.py:210-214 只取了名片 / 昵称，
    原始事件挂在 raw_message：:423）。改群名片冒充没用。
    只认 post_type 是 message / message_sent 的原始事件：没有 post_type 的 dict 不是 OneBot 给的（别的插件拼的假事件），它写的 role 不算"""
    raw = raw_message(event)
    if not _is_map(raw):
        return ""
    try:
        if raw.get("post_type") not in ("message", "message_sent"):
            return ""
        role = str((raw.get("sender") or {}).get("role") or "").lower()
    except Exception:  # noqa: BLE001
        return ""
    return role if role in ("owner", "admin", "member") else ""


def is_astrbot_admin(event, context=None) -> bool:
    """AstrBot 管理员（is_admin：4.29.4 astr_message_event.py:338-340 | 4.30 :392-394）。
    走过唤醒阶段的事件（extra 里有 activated_handlers：4.29.4 pipeline/waking_check/stage.py:264 | 4.30 :316，哪怕是空列表）：
      直接信 event.is_admin()，不按名单补。唤醒阶段按「这条消息被路由到的那个配置档案」的 admins_id 设 role
      （4.29.4 :100-107 | 4.30 :107-118；按 umo 选档案：4.29.4 core/event_bus.py:61-73），而 role 默认就是 "member"
      （4.29.4 astr_message_event.py:94 | 4.30 :109）—— 拿默认档案的名单补，会把「在当前档案里只是普通成员」的人认成管理员。
    没进流水线、插件自己造的事件：才对名单，读这个会话生效的配置 context.get_config(umo=…) 的 admins_id（不是默认档案）。
    AstrBot 明确不给管理员身份的（API Key 调用 _api_key_allow_admin_role=False；4.30 唤醒事件 _role_resolved）一律不补"""
    try:
        if event.is_admin():
            return True
    except Exception:  # noqa: BLE001
        pass
    if context is None or get_extra(event, "activated_handlers", None) is not None:
        return False
    if get_extra(event, "_api_key_allow_admin_role", None) is False or get_extra(event, "_role_resolved", False):
        return False
    umo = umo_of(event)
    try:
        cfg = context.get_config(umo=umo) if umo else context.get_config()
        admins = [str(x).strip() for x in ((cfg or {}).get("admins_id") or [])]
    except Exception:  # noqa: BLE001
        return False
    sid = sender_id_of(event)
    return bool(sid) and sid in admins


def authority(event, context=None, *, allow=("astrbot", "owner", "admin")) -> tuple:
    """这个人能不能管 → (能不能, 身份键, 身份名, 高低)。只认 QQ 给的群身份和 AstrBot 管理员，说「我是管理」不算。
    又是群主又是 AstrBot 管理员的按高的算（AstrBot 管理员 3 > 群主 2 > 群管理员 1）。私聊没有群身份"""
    best = ""
    if "astrbot" in allow and is_astrbot_admin(event, context):
        best = "astrbot"
    else:
        r = qq_role(event) if group_id_of(event) else ""
        if r in allow:
            best = r
    if best:
        return True, best, ROLE_LABEL[best], ROLE_RANK[best]
    r = qq_role(event)
    return False, r or "member", ROLE_LABEL.get(r, "群友"), 0


class RoleCache:
    """查「别人」在群里的身份（立案对象、被撤回的人）：OneBot get_group_member_info，带缓存；失败 → ''（当普通成员）。
    AstrBot 自己也这样调（补 @ 的昵称：两版 aiocqhttp_platform_adapter.py:353-360）"""

    def __init__(self, ttl=60.0, cap=3000):
        self.ttl = float(ttl)
        self.cap = int(cap)
        self._d: dict = {}

    async def get(self, bot, group_id, user_id, *, self_id=None, no_cache=False, timeout=5.0, now=None) -> str:
        key = (norm_id(self_id), norm_id(group_id), norm_id(user_id))
        t = time.time() if now is None else float(now)
        hit = self._d.get(key)
        if hit and not no_cache and t - hit[0] < self.ttl:
            return hit[1]
        try:
            d = await call_onebot(
                bot, "get_group_member_info", self_id=self_id, timeout=timeout,
                group_id=_as_int(group_id), user_id=_as_int(user_id), no_cache=bool(no_cache),
            )
            role = str((d or {}).get("role") or "").lower()
            role = role if role in ("owner", "admin", "member") else ""
        except Exception:  # noqa: BLE001
            return hit[1] if hit else ""
        if len(self._d) >= self.cap:
            self._d.clear()
        self._d[key] = (t, role)
        return role


def _as_int(x):
    s = norm_id(x)
    return int(s) if s.isdigit() else s


# ════════════════════════════ 8 撤回 ════════════════════════════
RECALL_TYPES = ("group_recall", "friend_recall")


def notice_of(event):
    """QQ 通知事件（撤回 / 禁言 / 戳一戳…，不是有人说话）→ 原始 dict；不是 → None。
    aiocqhttp 把 notice 也变成普通事件进流水线（GROUP/FRIEND_MESSAGE、message_str 空、message_id 随机）：
    两版 aiocqhttp_platform_adapter.py:75-83（on_notice）、:168-196（_convert_handle_notice_event，raw_message = 原始事件 :188）"""
    raw = raw_message(event)
    try:
        if _is_map(raw) and raw.get("post_type") == "notice":
            return raw
    except Exception:  # noqa: BLE001
        pass
    return None


def recall_scope(event, group_id=None) -> str:
    """撤回记录按什么范围对号：「平台id:机器人号|g:群号」/「平台id:机器人号|p」（私聊）。
    多号部署时每个 NapCat 各自编 message_id（int32 短号），A 号群里撤回的那个号可能正好等于 B 号群里另一条消息的号；
    同一个号里 message_id 不重复，再带上群号更稳。消息事件和撤回通知算出来的一样（group_id 不给时用事件的群号）"""
    gid = norm_id(group_id) if group_id is not None else group_id_of(event)
    return f"{account_key(event)}|" + (f"g:{gid}" if gid else "p")


def recall_of(event):
    """撤回通知 → {"kind": group/friend, "message_id", "group_id", "user_id"(那条是谁发的), "operator_id"(谁撤的),
    "self_id", "time", "of_bot"(撤的是机器人自己的话), "by_other"(被别人撤，比如群管), "scope"(给 RecallBook 用)}；不是撤回 → None。
    message_id 统一成字符串（OneBot 有 int / str 两种），跟 message_id_of(event) 是同一套编号（两版 aiocqhttp_platform_adapter.py:228）。
    通知里没带 self_id 时用事件的 self_id；time 写成带小数点的字符串也认（认不出当 0，不丢整条）"""
    raw = notice_of(event)
    if raw is None:
        return None
    try:
        nt = raw.get("notice_type")
        if nt not in RECALL_TYPES:
            return None
        mid = norm_id(raw.get("message_id"))
        if not mid:
            return None
        uid = norm_id(raw.get("user_id"))
        op = norm_id(raw.get("operator_id")) or uid
        sid = norm_id(raw.get("self_id")) or self_id_of(event)
        gid = norm_id(raw.get("group_id")) if nt == "group_recall" else ""
        try:
            t = int(float(raw.get("time") or 0))
        except (TypeError, ValueError, OverflowError):
            t = 0
        return {
            "kind": "group" if nt == "group_recall" else "friend",
            "message_id": mid,
            "group_id": gid,
            "user_id": uid,
            "operator_id": op,
            "self_id": sid,
            "time": t,
            "of_bot": bool(uid and uid == sid),
            "by_other": bool(op and op != uid),
            "scope": recall_scope(event, gid),
        }
    except Exception:  # noqa: BLE001
        return None


def message_id_of(event) -> str:
    """消息 id（字符串）。通知事件的 message_id 是随机 uuid（:190），别拿它比"""
    if notice_of(event) is not None:
        return ""
    return norm_id(_g(_g(event, "message_obj"), "message_id"))


class RecallBook:
    """记「哪些消息被撤回了」（通知可能比消息先到：先记着，消息到了一查就知道），默认记 10 分钟；可存档。
    scope：多号部署时必须给 —— 记的时候用 recall_of 返回的 r["scope"]，查的时候用 recall_scope(消息事件)；
    不给的话只按 message_id 记，B 号群里同号的另一条消息会被当成「已撤回」（memhyg 删记忆、catchup 不补、sticker 不学）"""

    def __init__(self, keep=600.0, cap=3000, data=None):
        self.keep = float(keep)
        self.cap = int(cap)
        self._d: dict = {}
        if isinstance(data, dict):
            self._d = {str(k): float(v) for k, v in data.items() if isinstance(v, (int, float))}

    @staticmethod
    def _key(message_id, scope="") -> str:
        mid = norm_id(message_id)
        return (f"{scope}|{mid}" if scope else mid) if mid else ""

    def note(self, message_id, now=None, *, scope="") -> None:
        k = self._key(message_id, scope)
        if not k:
            return
        now = time.time() if now is None else float(now)
        if len(self._d) >= self.cap:
            self.prune(now)
            if len(self._d) >= self.cap:
                for old in sorted(self._d, key=self._d.get)[: self.cap // 4]:
                    self._d.pop(old, None)
        self._d[k] = now

    def recalled(self, message_id, now=None, *, scope="") -> bool:
        k = self._key(message_id, scope)
        if not k or k not in self._d:
            return False
        now = time.time() if now is None else float(now)
        if now - self._d[k] > self.keep:
            self._d.pop(k, None)
            return False
        return True

    def prune(self, now=None) -> None:
        now = time.time() if now is None else float(now)
        self._d = {k: t for k, t in self._d.items() if now - t <= self.keep}

    def dump(self) -> dict:
        return dict(self._d)


# ════════════════════════════ 13 伪事件 / 谁发起的回合 ════════════════════════════
ORIGIN_KEY = "fishkit_origin"  # PERSON_ORIGINS（真人 + 重放）定义在 2 节，gate_in_handler 的默认值要用


def mark_ours(event, plugin, kind="") -> bool:
    """我们自己造的事件（create_event / commit_event）打上标记，兄弟插件据此「别误拦也别误认」"""
    return set_extra(event, ORIGIN_KEY, {"plugin": str(plugin), "kind": str(kind)})


def run_turn_metadata(plugin, kind="", **extra) -> dict:
    """4.30 ctx.agent.run_turn(metadata=…) 用：唤醒事件上会出现在 extra 'agent_metadata'（4.30 core/agent_service.py:369-371、:425-428）"""
    d = {"plugin": str(plugin), "kind": str(kind)}
    d.update({k: v for k, v in extra.items() if isinstance(v, (str, int, float, bool)) or v is None})
    return {"fatfish": d}


def event_origin(event) -> str:
    """这条事件是谁发起的（差距 13：promise-01 groupadmin-15）：
    person          真人发的消息
    replay          我们的掉线补回重放的真人消息（extra fatfish_catchup）——按真人算
    ours            兄弟插件自己发起的（extra fishkit_origin，或 4.30 run_turn 的 agent_metadata 里有 fatfish）
    cron            AstrBot 定时任务：4.30 AgentWakeupEvent.source == "cron"（platform/agent_wakeup_event.py:26-32、:66-71）；
                    4.29.4 CronMessageEvent（平台名 "cron"，extras 带 cron_job / cron_payload：cron/events.py:31-35、cron/manager.py:449-469）
    background_task 后台工具任务回来唤醒：4.30 source == "background_task"；4.29.4 CronMessageEvent + extras background_task_result（astr_agent_tool_exec.py:571-583）
    subagent        4.30 子代理把结果交回主会话：也是 source == "plugin"，但 source_id == "subagent"、extra 带 _subagent_wakeup
                    （astr_agent_runtime/subagents/delivery.py:260-271）—— 不是别的插件发起的，单独归一类
    plugin_wakeup   4.30 别的插件 ctx.agent.run_turn 发起（source == "plugin"，core/agent_service.py:271-343）
    proactive       别的插件伪造的「消息」（proactive_chat 的 ProactiveMessageEvent、raw_message=None 的合成事件、自己拼的 CronMessageEvent）
    notice / request  QQ 通知、加好友加群请求
    self            机器人自己发的（发送人 == self_id）
    注意：4.29.4 的定时任务直接 build_main_agent（cron/manager.py:478-590），不经过 on_waiting_llm_request / on_llm_request，
          只有 agent 钩子（on_using_llm_tool 等）会来。4.30 的 cron / background_task 唤醒进普通事件队列、走完整流水线
          （core/agent_wakeup.py:56-70 → event_bus.py:59-101：各插件的消息 handler、等待钩子都会来）；
          ctx.agent.run_turn 不进事件队列，只经过 admission 里的等待钩子（agent_service.py:482-512），消息 handler 看不到它"""
    raw = raw_message(event)
    if _is_map(raw):
        try:
            pt = raw.get("post_type")
            if pt == "notice":
                return "notice"
            if pt == "request":
                return "request"
        except Exception:  # noqa: BLE001
            pass
    if get_extra(event, "fatfish_catchup", None):
        return "replay"
    if get_extra(event, ORIGIN_KEY, None):
        return "ours"
    if str(_g(event, "event_kind", "message") or "message") == "agent_wakeup":  # 4.30 astr_message_event.py:82 / agent_wakeup_event.py:32
        src = str(_g(event, "source", "") or "")
        if src == "plugin":
            if str(_g(event, "source_id", "") or "") == "subagent" or get_extra(event, "_subagent_wakeup", None):
                return "subagent"
            meta = get_extra(event, "agent_metadata", None)
            return "ours" if isinstance(meta, dict) and meta.get("fatfish") else "plugin_wakeup"
        return src if src in ("cron", "background_task") else "plugin_wakeup"
    cls = type(event).__name__
    if platform_name(event) == "cron" or cls == "CronMessageEvent":
        if get_extra(event, "background_task_result", None) is not None:
            return "background_task"
        if get_extra(event, "cron_job", None) is not None or get_extra(event, "cron_payload", None) is not None:
            return "cron"
        return "proactive"
    if "proactive" in cls.lower():
        return "proactive"
    mid = norm_id(_g(_g(event, "message_obj"), "message_id"))
    if mid.lower().startswith("proactive"):
        return "proactive"
    for k in ("conversa_proactive", "is_proactive", "proactive"):
        if get_extra(event, k, None):
            return "proactive"
    sid, uid = norm_id(_g(_g(event, "message_obj"), "self_id")), sender_id_of(event)
    if sid and uid and sid == uid:
        return "self"
    if platform_name(event) == "aiocqhttp":
        try:
            if not (_is_map(raw) and raw.get("post_type") in ("message", "message_sent")):
                return "proactive"
        except Exception:  # noqa: BLE001
            return "proactive"
    return "person"


def is_person(event) -> bool:
    return event_origin(event) in PERSON_ORIGINS


# ════════════════════════════ 17 「找没找它」与唤醒标记被改 ════════════════════════════
WAKE_KEY = "fishkit_wake"


def self_id_of(event) -> str:
    """机器人自己的号。4.29.4 astr_message_event.py:269-271 | 4.30 :323-325（4.30 定时唤醒没有 self_id）"""
    try:
        sid = norm_id(event.get_self_id())
    except Exception:  # noqa: BLE001
        sid = ""
    return sid or norm_id(_g(_g(event, "message_obj"), "self_id"))


def addressed_to_bot(event) -> dict:
    """只看消息本身：{"at_me", "quoted_me", "at_all", "private", "direct"}。direct = @ 了它或者引用了它（私聊也算），
    @全体、唤醒前缀、别的插件改的 is_at_or_wake_command 都不算（aiguard-C1）。
    跟 AstrBot 唤醒判断的对应：两版 pipeline/waking_check/stage.py（4.29.4 :136-151 | 4.30 :152-167）；
    get_messages / is_private_chat：4.29.4 astr_message_event.py:232、:330 | 4.30 :250、:384"""
    sid = self_id_of(event)
    out = {"at_me": False, "quoted_me": False, "at_all": False, "private": False, "direct": False}
    try:
        out["private"] = bool(event.is_private_chat())
    except Exception:  # noqa: BLE001
        pass
    try:
        chain = event.get_messages() or []
    except Exception:  # noqa: BLE001
        chain = []
    for c in chain:
        n = type(c).__name__
        if n == "AtAll":
            out["at_all"] = True
        elif n == "At":
            q = norm_id(_g(c, "qq", ""))
            if q == "all":
                out["at_all"] = True
            elif sid and q == sid:
                out["at_me"] = True
        elif n == "Reply":
            if sid and norm_id(_g(c, "sender_id", "")) == sid:
                out["quoted_me"] = True
    out["direct"] = out["at_me"] or out["quoted_me"] or out["private"]
    return out


def snapshot_wake(event) -> dict:
    """最早的时候记一份「AstrBot 自己判的唤醒 + 消息本身找没找它」（第一次调用为准，之后不覆盖）。
    放在 CustomFilter 里调最稳（唤醒阶段先算完 is_at_or_wake_command 再跑各 handler 的 filter：
    4.29.4 waking_check/stage.py:110-160 → :180 起跑 filter | 4.30 :120-176 → :216 起）；或者放进最高优先级的消息监听"""
    v = get_extra(event, WAKE_KEY, None)
    if isinstance(v, dict):
        return v
    d = addressed_to_bot(event)
    d["core_wake"] = bool(_g(event, "is_at_or_wake_command", False))
    set_extra(event, WAKE_KEY, d)
    return d


def wake_changed(event) -> str:
    """跟最早那份比，is_at_or_wake_command 被别的插件改了没有：'' / "raised"（被改成唤醒）/ "dropped"（被取消唤醒）。
    is_at_or_wake_command 是普通属性、谁都能改：4.29.4 astr_message_event.py:98 | 4.30 :113"""
    v = get_extra(event, WAKE_KEY, None)
    if not isinstance(v, dict):
        return ""
    now = bool(_g(event, "is_at_or_wake_command", False))
    if now == bool(v.get("core_wake")):
        return ""
    return "raised" if now else "dropped"


def is_command(event) -> bool:
    """这条消息触发了某个插件注册的指令（CommandFilter / CommandGroupFilter：两版 core/star/filter/command.py:31|32、
    command_group.py:14|15；activated_handlers 在唤醒阶段写进 extra：4.29.4 waking_check/stage.py:264 | 4.30 :316）"""
    kinds = tuple(
        k for k in (_astr("astrbot.core.star.filter.command", "CommandFilter"),
                    _astr("astrbot.core.star.filter.command_group", "CommandGroupFilter"))
        if isinstance(k, type)
    ) or None
    for h in get_extra(event, "activated_handlers", None) or []:
        for f in _g(h, "event_filters", None) or []:
            if (kinds and isinstance(f, kinds)) or type(f).__name__ in ("CommandFilter", "CommandGroupFilter"):
                return True
    return False


def activated_plugins(event) -> list:
    """这条消息激活了哪些插件的 handler（日志里写「清掉了谁的直接回复」用）。star_map：两版 core/star/star.py:10"""
    star_map = _astr("astrbot.core.star.star", "star_map")
    if not hasattr(star_map, "get"):
        star_map = {}
    out = []
    for h in get_extra(event, "activated_handlers", None) or []:
        md = star_map.get(_g(h, "handler_module_path", ""))
        name = _g(md, "name", None) or str(_g(h, "handler_module_path", "") or "?")
        if name not in out:
            out.append(name)
    return out


# ════════════════════════════ 14 send_message_to_user 工具 ════════════════════════════
SEND_TOOL = "send_message_to_user"


def tool_name(tool) -> str:
    return str(_g(tool, "name", "") or "")


def send_tool_target(event, tool_args) -> str:
    """这次 send_message_to_user 发到哪个会话（session 为空 = 当前会话），写成完整的 umo，可以直接跟 umo_of(event) 比。
    跟 AstrBot 一样补全裸会话号：不含「:」（模型只给了群号 / QQ 号）时，用当前 umo 的前两段（平台 id、消息类型）补成完整 umo
    （4.29.4 core/tools/message_tools.py:311-337 | 4.30 core/astr_agent_runtime/tools/message_tools.py:309-335）。
    注意 AstrBot 的权限检查在补全之前（两版 :215-221，session 跟当前会话字面不同就要 AstrBot 管理员）：
    非管理员给裸会话号会被拒、什么都不发；管理员给的才真按补全后的会话发"""
    s = ""
    if isinstance(tool_args, dict):
        s = str(tool_args.get("session") or "").strip()
    cur = umo_of(event)
    if not s:
        return cur
    if ":" not in s:
        parts = cur.split(":", 2)
        if len(parts) == 3 and parts[0] and parts[1]:
            return f"{parts[0]}:{parts[1]}:{s}"
    return s


def send_tool_texts(tool_args) -> list:
    """工具参数里要发的字（messages 里 type=plain 的 text）"""
    out = []
    msgs = tool_args.get("messages") if isinstance(tool_args, dict) else None
    for m in msgs if isinstance(msgs, list) else []:
        if isinstance(m, dict) and str(m.get("type", "")).lower() == "plain":
            t = str(m.get("text", "") or "").strip()
            if t:
                out.append(t)
    return out


def send_tool_has_media(tool_args) -> bool:
    msgs = tool_args.get("messages") if isinstance(tool_args, dict) else None
    return any(
        isinstance(m, dict) and str(m.get("type", "")).lower() in ("image", "record", "video", "file")
        for m in (msgs if isinstance(msgs, list) else [])
    )


def block_send_tool(tool_args) -> bool:
    """在 @filter.on_using_llm_tool 里调：清空要发的内容 → 工具回模型「messages parameter is empty or invalid」，什么都不发。
    钩子拿到的 dict 就是随后交给工具执行的那一个（4.29.4 agent/runners/tool_loop_agent_runner.py:1280-1292 用 **valid_params |
    4.30 :1782-1792 直接传 dict）；钩子分发：4.29.4 core/astr_agent_hooks.py:43-54 | 4.30 astr_agent_runtime/hooks.py:75-87。
    工具本身不经过 decorate / respond（两版 message_tools.py:340-366 | :349-375 直接 context.send_message）。
    已知限制：模型收到报错后可能换个说法再调一次 —— 每次调都会被拦"""
    if not isinstance(tool_args, dict):
        return False
    tool_args["messages"] = []
    return True


def edit_send_tool_texts(tool_args, fn: Callable[[str], str]) -> int:
    """就地改工具要发的每段字（比如去掉 [表情包:2] 这种标记）；改空了的那段删掉 → 改了几段"""
    msgs = tool_args.get("messages") if isinstance(tool_args, dict) else None
    if not isinstance(msgs, list):
        return 0
    n, keep = 0, []
    for m in msgs:
        if isinstance(m, dict) and str(m.get("type", "")).lower() == "plain":
            old = str(m.get("text", "") or "")
            new = str(fn(old) or "")
            if new != old:
                n += 1
            if not new.strip():
                continue
            m["text"] = new
        keep.append(m)
    msgs[:] = keep
    return n


# ════════════════════════════ 15 on_llm_request 注入（只给这一轮） ════════════════════════════
def temp_part(text):
    """只给这一轮的段落：TextPart(text).mark_as_temp()；拿不到 → None。
    两版 core/agent/message.py：TextPart（4.29.4 :80 | 4.30 :83）、mark_as_temp（4.29.4 :68-70 | 4.30 :67-73）。
    「只给这一轮」指下一轮不会再喂给模型；落不落盘两版不一样：
      4.29.4 保存历史时直接丢掉带 _no_save 的段（core/agent/message.py:343-357），真的不存；
      4.30 的 mark_as_temp 只是恢复上下文时排除它，带 _no_save 标记的段仍会写进对话事件日志（数据库：message.py:283-311
      dump_messages(include_temporary=True)；astr_agent_runtime/history.py:100-102）—— 所以这里只放打过码的值"""
    cls = _astr("astrbot.core.agent.message", "TextPart")
    try:
        return cls(text=str(text)).mark_as_temp() if cls is not None else None
    except Exception:  # noqa: BLE001
        return None


def inject_facts(req, text, *, part_factory: Callable[[str], Any] | None = None) -> str:
    """在 @filter.on_llm_request 里给这一轮加一段「事实 / 状态」→ 用的办法：temp_part / system_prompt / ''（没加上）。
    - 优先 req.extra_user_content_parts + mark_as_temp（两版 core/provider/entities.py:203|204）：下一轮不会再喂给模型，
      但 4.30 仍会记在对话事件日志里（见 temp_part）—— 只放打过码的值（Masker 的编号、mask_name、clip）
    - 退路：追加到 req.system_prompt（不进对话记录）
    - 绝不改 req.contexts：4.30 起 on_llm_request 前后的 contexts 差异会以 origin=plugin 写进事件溯源的历史
      （4.30 astr_agent_runtime/main_agent/builder.py:224-241 ConversationHistoryObserver），下一轮还在
    E1：只写事实 / 状态，不写示范句、口头禅、语气指令（用 facts_block 拼）"""
    s = str(text or "").strip()
    if not s:
        return ""
    part = (part_factory or temp_part)(s)
    parts = _g(req, "extra_user_content_parts", None)
    if part is not None and isinstance(parts, list):
        parts.append(part)
        return "temp_part"
    try:
        req.system_prompt = (str(_g(req, "system_prompt", "") or "") + "\n" + s).strip("\n")
        return "system_prompt"
    except Exception:  # noqa: BLE001
        return ""


_FULL_LT, _FULL_GT = chr(0xFF1C), chr(0xFF1E)  # 全角尖括号（用 chr 拼，源码里不放生僻字符）


def _fact_clean(s, n) -> str:
    """一条事实压成一行：空白（含换行）换成一个空格，尖括号换成全角（拼不出 <tag> / </tag>），截到 n 个字"""
    t = _WS.sub(" ", str(s)).strip().replace("<", _FULL_LT).replace(">", _FULL_GT)
    return t[:n] + "…" if n and len(t) > n else t


def facts_block(tag, facts) -> str:
    """把事实拼成一段：
    <tag>
    键：值
    </tag>
    facts 是 dict 或 (键, 值) 列表；值为空的跳过。只放事实，不放台词（E1）。
    键和值都可能是用户能控制的（群友昵称、引用的原话）：一律压成一行、尖括号换成全角、键截到 40 字、值截到 200 字 ——
    值里带换行或结束标签，也拼不出块里新的一行（比如「语气：撒娇」），事实段不会变成指令（提示注入口）"""
    items = facts.items() if isinstance(facts, dict) else (facts or [])
    lines = []
    for k, v in items:
        if v in (None, "", [], {}):
            continue
        k2, v2 = _fact_clean(k, 40), _fact_clean(v, 200)
        if k2 and v2:
            lines.append(f"{k2}：{v2}")
    if not lines:
        return ""
    t = re.sub(r"[^\w-]", "", str(tag)) or "fatfish"  # \w 在 Python 3 里本来就包括汉字
    return f"<{t}>\n" + "\n".join(lines) + f"\n</{t}>"


# ════════════════════════════ 16 多个 QQ 号 / self_id ════════════════════════════
def account_key(event=None, *, platform=None, self_id=None) -> str:
    """「平台id:机器人号」：多号部署时缓存、计数、昵称都按这个分开存（groupadmin-21）"""
    pid = platform if platform is not None else platform_id(event)
    sid = self_id if self_id is not None else (self_id_of(event) if event is not None else "")
    return f"{pid}:{norm_id(sid)}"


def connected_self_ids(bot) -> list:
    """这个 aiocqhttp 适配器上连着哪几个号（反向 WebSocket 的连接表，aiocqhttp 库的私有属性 _wsr_api_clients；
    AstrBot 自己也这么读：两版 aiocqhttp_platform_adapter.py:453）；拿不到 → []"""
    d = _g(bot, "_wsr_api_clients", None)
    try:
        return [norm_id(k) for k in d.keys()] if hasattr(d, "keys") else []
    except Exception:  # noqa: BLE001
        return []


async def call_onebot(bot, action, *, self_id=None, timeout=10.0, **params):
    """bot.call_action 的包装：带超时；一个适配器连着好几个号时才带 self_id（路由到对的号；单号用户行为跟以前一样）。
    依据是 AstrBot 自己的 aiocqhttp 适配器：只要知道 self_id，调 call_action 和 send_*_msg 时一律带上
    （两版 aiocqhttp_platform_adapter.py:242 routing_params = {"self_id": …}，在 :276-282、:313、:355-361、:365-370 用；
    aiocqhttp_message_event.py:129-143、:288-320 同样带）；只有 context.send_message 走的 send_by_session（:109-126，event=None）不带。
    aiocqhttp 库按 self_id 选连接的细节本机没核对（没装 aiocqhttp）—— 多号部署要在 NapCat 上实测"""
    sid = norm_id(self_id)
    if sid and len(connected_self_ids(bot)) > 1:
        params["self_id"] = sid
    return await asyncio.wait_for(bot.call_action(action, **params), timeout)


def platform_inst(context, pid_or_umo):
    """平台实例：给平台 id 或 umo。get_platform_inst：4.29.4 core/star/context.py:830 | 4.30 :866"""
    s = str(pid_or_umo or "")
    pid = parse_umo(s)["platform_id"] or s
    try:
        return context.get_platform_inst(pid)
    except Exception:  # noqa: BLE001
        return None


def bot_of(context, umo=None, event=None):
    """拿 aiocqhttp 的 CQHttp：事件上的 bot（AiocqhttpMessageEvent.bot：两版 aiocqhttp_message_event.py:35）→ 平台实例的 get_client()
    （两版 aiocqhttp_platform_adapter.py:512）"""
    b = _g(event, "bot", None) if event is not None else None
    if b is not None:
        return b
    p = platform_inst(context, umo or (umo_of(event) if event is not None else ""))
    fn = _g(p, "get_client", None)
    try:
        return fn() if callable(fn) else _g(p, "bot", None)
    except Exception:  # noqa: BLE001
        return None


# ════════════════════════════ 12 会话级插件开关 ════════════════════════════
def _get_sp(sp=None):
    """AstrBot 的 SharedPreferences（两版 api/__init__.py:4 导出 sp）；测试里传 sp=False 表示不读"""
    if sp is not None:
        return sp
    return _astr("astrbot.api", "sp")


async def _sp_plugin_off(sp, umo, plugin_name) -> bool:
    """4.29.4 sp 里的 session_plugin_config（{umo: {"disabled_plugins": […]}}：core/star/session_plugin_manager.py:26-46）关了本插件没有"""
    pc = await sp.get_async("umo", umo, "session_plugin_config", {}) or {}
    if not isinstance(pc, dict):
        return False
    inner = pc.get(umo) if isinstance(pc.get(umo), dict) else pc
    return str(plugin_name) in [str(x) for x in (inner.get("disabled_plugins") or [])]


_HOOK_CACHE: OrderedDict = OrderedDict()


async def hook_allows(context, event, plugin_name, *, ttl=10.0, sp=None, now=None) -> bool:
    """钩子（on_llm_request / on_decorating_result / after_message_sent / on_using_llm_tool / on_llm_response…）开头问：
    这个会话里本插件开着没有 → True = 开着（读不到也当开着）。会改请求、拦工具、改回复的钩子都要问：
        if not await fk.hook_allows(self.context, event, NAME): return
    4.30：AstrBot 已经按会话过滤了钩子（会话里关掉的插件从 event.plugins_name 拿掉：waking_check/stage.py:189-213），
          关了的根本收不到 → 直接 True，不查。
    4.29.4：event.plugins_name 只取配置档案的 plugin_set（waking_check/stage.py:171-178）；WebUI「会话管理」里按会话关插件
          写的是 sp 的 session_plugin_config（dashboard/services/session_management_service.py:321-324），它只过滤唤醒阶段的
          消息 handler（:258-262），钩子照样派发（pipeline/context_utils.py:78-94 只按 plugins_name 取）。这里只查这一件事，
          按 (插件, umo) 缓存 ttl 秒（sp 自己也有缓存，查一次很便宜）。event 也可以直接给 umo 字符串"""
    if _g(context, "agent", None) is not None:
        return True
    umo = event if isinstance(event, str) else umo_of(event)
    if not umo:
        return True
    t = time.time() if now is None else float(now)
    key = (str(plugin_name), umo)
    hit = _HOOK_CACHE.get(key)
    if hit is not None and t - hit[0] < float(ttl):
        return hit[1]
    sp = _get_sp(sp)
    ok = True
    if sp is not None and sp is not False and hasattr(sp, "get_async"):
        try:
            ok = not await _sp_plugin_off(sp, umo, plugin_name)
        except Exception:  # noqa: BLE001  读不到当开着（只有明确关了才不跑）
            ok = True
    _HOOK_CACHE[key] = (t, ok)
    _HOOK_CACHE.move_to_end(key)
    while len(_HOOK_CACHE) > 2000:
        _HOOK_CACHE.popitem(last=False)
    return ok


async def session_allows(context, umo, plugin_name, *, group_id=None, need_llm=False, sp=None) -> tuple:
    """主动发消息 / 后台补发之前问：这个会话里本插件还能不能说话 → (能不能, 原因, 依据)。
    后台主动发送两版 AstrBot 都不会替插件按会话过滤 —— catchup / promise / alive 的主动说话要自己问（catchup-11 promise-22）。
    钩子：4.30 AstrBot 自己按会话过滤（关掉的插件从 event.plugins_name 拿掉，钩子按它派发：两版 pipeline/context_utils.py
    call_event_hook）；4.29.4 不会 —— WebUI「会话管理」按会话关插件只挡消息 handler，on_llm_request / on_decorating_result /
    after_message_sent / on_using_llm_tool 照样跑，所以 4.29.4 上这些钩子开头要问 hook_allows（只查这一件事，便宜）。
    4.30：读这个会话生效的配置（含会话映射里的覆盖：core/astrbot_config_mgr.py:167-197；可覆盖的键 core/session_overrides.py:17-31）
          platform_settings.id_blacklist（4.30 才有，pipeline/session_status_check/stage.py:23-48）、disabled_plugins、plugin_set
          （pipeline/waking_check/stage.py:188-213）、provider_settings.enable
    4.29.4：没有 id_blacklist / disabled_plugins 配置；SessionServiceManager 在 sp 里存 session_service_config（session_enabled /
          llm_enabled：core/star/session_llm_manager.py:14-39、:161-186），SessionPluginManager 存 session_plugin_config
          （core/star/session_plugin_manager.py:10-46）；4.30 删了这两个类，旧值迁进会话覆盖（db/migration/migra_session_overrides.py:44-75）
    两版都看白名单（platform_settings.enable_id_white_list + id_whitelist：两版 pipeline/whitelist_check/stage.py:14-80，webchat 豁免）。
    读不到的一律当允许（只有明确关了才不发）"""
    umo = str(umo or "")
    gid = norm_id(group_id) or parse_umo(umo)["group_id"]
    how = []
    try:
        cfg = context.get_config(umo=umo) if umo else context.get_config()
        cfg = cfg if _is_map(cfg) else {}
    except Exception:  # noqa: BLE001
        cfg = {}
        how.append("config?")
    ps = cfg.get("platform_settings") or {}
    if _is_map(ps):
        wl = [str(i).strip() for i in (ps.get("id_whitelist") or []) if str(i).strip()]
        if _truthy(ps.get("enable_id_white_list"), False) and wl and not umo.startswith("webchat") \
                and umo not in wl and (not gid or gid not in wl):
            return False, "这个会话不在 AstrBot 的白名单里", "whitelist"
        bl = {str(i).strip() for i in (ps.get("id_blacklist") or [])} - {""}
        if umo in bl or (gid and gid in bl):
            return False, "这个会话被 AstrBot 拉黑了（id_blacklist）", "blacklist"
    disabled = [str(x) for x in (cfg.get("disabled_plugins") or [])]
    if plugin_name in disabled:
        return False, "这个会话里关了本插件", "disabled_plugins"
    pset = cfg.get("plugin_set", ["*"])
    if isinstance(pset, list) and "*" not in pset and plugin_name not in [str(x) for x in pset]:
        return False, "这个会话的配置没启用本插件", "plugin_set"
    if need_llm and _is_map(cfg.get("provider_settings")) and cfg["provider_settings"].get("enable", True) is False:
        return False, "这个会话关了 AI", "provider_settings.enable"
    sp = _get_sp(sp)
    if sp is not None and sp is not False and umo and hasattr(sp, "get_async"):
        try:
            svc = await sp.get_async("umo", umo, "session_service_config", {}) or {}
            if isinstance(svc, dict):
                if svc.get("session_enabled") is False:
                    return False, "这个会话被停用了", "session_service_config"
                if need_llm and svc.get("llm_enabled") is False:
                    return False, "这个会话关了 AI", "session_service_config"
            if await _sp_plugin_off(sp, umo, plugin_name):
                return False, "这个会话里关了本插件", "session_plugin_config"
            how.append("sp")
        except Exception:  # noqa: BLE001
            how.append("sp?")
    return True, "", ",".join(how) or "config"


# ════════════════════════════ 9 当前会话用的人格 ════════════════════════════
NO_PERSONA = "[%None]"


async def _conv_persona_id(context, umo):
    cm = _g(context, "conversation_manager", None) or _g(context, "conversations", None)
    if cm is None:
        return None
    try:
        cid = await cm.get_curr_conversation_id(umo)
        if not cid:
            return None
        conv = await cm.get_conversation(umo, cid)
        return _g(conv, "persona_id", None)
    except Exception:  # noqa: BLE001
        return None


async def session_persona(context, umo, *, platform=None, conversation_persona_id=_UNSET) -> dict:
    """这个会话现在实际用的人格（差距 9：promise-03）→ {"id", "prompt", "begin_dialogs", "custom_error", "how"}；
    id 为 None / "[%None]" 时 prompt 为空（不要人格）。
    4.30：persona_manager.resolve_selected_persona(*, umo, platform_name) → 3 元组，人格只看会话生效配置
          （core/persona_mgr.py:124-196；会话覆盖键 agent.config.persona.persona_id）
    4.29.4：resolve_selected_persona(*, umo, conversation_persona_id, platform_name, provider_settings=None) → 4 元组，
          顺序：session_service_config.persona_id > 对话的 persona_id（[%None] = 不要）> 配置档案默认（core/persona_mgr.py:123-205）；
          对话的 persona_id 用 conversation_manager.get_curr_conversation_id + get_conversation 取（两版 core/conversation_mgr.py:174/352、:190/368）
    用 inspect.signature 看参数表区分两版；都失败 → get_default_persona_v3(umo)（两版 persona_mgr.py:106|107）"""
    pm = _g(context, "persona_manager", None)
    pname = platform
    if pname is None:
        pname = ""
        p = platform_inst(context, umo)
        try:
            pname = str(p.meta().name) if p is not None else ""
        except Exception:  # noqa: BLE001
            pname = ""
    pid, persona, how = None, None, ""
    fn = _g(pm, "resolve_selected_persona", None)
    if callable(fn):
        try:
            params = inspect.signature(fn).parameters
            kw = {"umo": umo, "platform_name": pname}
            if "conversation_persona_id" in params:
                cp = conversation_persona_id if conversation_persona_id is not _UNSET else await _conv_persona_id(context, umo)
                kw["conversation_persona_id"] = cp
                if "provider_settings" in params:
                    try:
                        kw["provider_settings"] = (context.get_config(umo=umo) or {}).get("provider_settings")
                    except Exception:  # noqa: BLE001
                        pass
            res = await fn(**kw)
            pid, persona = res[0], res[1]
            how = "resolve_selected_persona(4.29)" if len(res) >= 4 else "resolve_selected_persona(4.30)"
        except Exception as e:  # noqa: BLE001
            how = f"resolve_failed:{type(e).__name__}"
    resolved = how.startswith("resolve_selected")
    if resolved and pid == NO_PERSONA:
        return {"id": NO_PERSONA, "prompt": "", "begin_dialogs": [], "custom_error": None, "how": how}
    if not resolved:  # 没有 resolve_selected_persona 或者调用失败：退回「这个配置档案的默认人格」（promise 现在的做法）
        fn2 = _g(pm, "get_default_persona_v3", None)
        if callable(fn2):
            try:
                persona = await fn2(umo)
                pid = persona.get("name") if isinstance(persona, dict) else None
                how = (how + ";" if how else "") + "default_persona"
            except Exception:  # noqa: BLE001
                persona = None
    # resolved 但 persona 是 None（人格 id 找不到 / webchat 专用默认）：跟 AstrBot 一样不给人格提示
    p = persona if isinstance(persona, dict) else {}
    return {
        "id": pid,
        "prompt": str(p.get("prompt") or ""),
        "begin_dialogs": list(p.get("_begin_dialogs_processed") or []),
        "custom_error": p.get("custom_error_message"),
        "how": how or "none",
    }


def persona_contexts(info, limit=4) -> list:
    """人格自带的开场对话（用户自己配的，不算插件写死的示范句）最多取 limit 条，当 contexts 给到点那句的模型"""
    return list((info or {}).get("begin_dialogs") or [])[: max(0, int(limit))]


# ════════════════════════════ 10 网页搜索（两版都能调） ════════════════════════════
WEB_SEARCH = {
    # websearch_provider: (工具名, 类名, key 配置项)；key 名 两版 core/config/default.py:144-153|150-159
    "tavily": ("web_search_tavily", "TavilyWebSearchTool", "websearch_tavily_key"),
    "bocha": ("web_search_bocha", "BochaWebSearchTool", "websearch_bocha_key"),
    "brave": ("web_search_brave", "BraveWebSearchTool", "websearch_brave_key"),
    "firecrawl": ("web_search_firecrawl", "FirecrawlWebSearchTool", "websearch_firecrawl_key"),
    "baidu_ai_search": ("web_search_baidu", "BaiduWebSearchTool", "websearch_baidu_app_builder_key"),
    "exa": ("web_search_exa", "ExaWebSearchTool", "websearch_exa_key"),
    "anysearch": ("web_search_anysearch", "AnySearchWebSearchTool", "websearch_anysearch_key"),
    "deepseek": ("web_search_deepseek", "DeepSeekWebSearchTool", "websearch_deepseek_key"),
    "serpapi": ("web_search_serpapi", "SerpApiWebSearchTool", "websearch_serpapi_key"),
}
WEB_SEARCH_MODULES = (
    "astrbot.core.astr_agent_runtime.tools.web_search_tools",  # 4.30（Tavily 类在 :1150）
    "astrbot.core.tools.web_search_tools",                    # 4.29.4（Tavily 类在 :1163）
)


def web_search_ready(provider_settings, provider, *, selected=False) -> bool:
    """这家搜索能不能用：配了 key 就行（工具不看全局 web_search 开关：Tavily 的 call 4.29.4 core/tools/web_search_tools.py:1207-1210 |
    4.30 core/astr_agent_runtime/tools/web_search_tools.py:1194-1197）。
    AnySearch 例外：key 留空走匿名模式（每日有免费额度；4.29.4 web_search_tools.py:1823-1839，工具 call :1974-2010 不查 key |
    4.30 :1854-1870；配置说明 4.29.4 core/config/default.py:3856 | 4.30 :3945）。没 key 时只有它是被选中的那家
    （selected：AstrBot 的 websearch_provider 或插件 prefer 指定了它）才算能用 —— 没选它的用户，查询不该被匿名发给第三方"""
    p = str(provider or "")
    spec = WEB_SEARCH.get(p)
    if not spec or not _is_map(provider_settings):
        return False
    v = provider_settings.get(spec[2])
    has_key = bool([x for x in v if str(x).strip()]) if isinstance(v, list) else bool(str(v or "").strip())
    return has_key or (p == "anysearch" and bool(selected))


def web_search_candidates(provider_settings, prefer=None) -> list:
    """按顺序试哪几家：prefer（插件配置）→ AstrBot 选的 websearch_provider → 其余配了 key 的（没 key 的 AnySearch 只在被选中时算）"""
    ps = provider_settings if _is_map(provider_settings) else {}
    chosen = [str(prefer or ""), str(ps.get("websearch_provider") or "")]
    out = []
    for p in chosen + list(WEB_SEARCH):
        if p and p not in out and web_search_ready(ps, p, selected=p in chosen):
            out.append(p)
    return out


def get_web_search_tool(context, provider, *, importer=None) -> tuple:
    """拿到某家的内置搜索工具 → (工具, 怎么拿的) / (None, 原因)。
    1) 4.29.4：context.get_llm_tool_manager().get_builtin_tool(工具名)（core/provider/func_tool_manager.py:419-441；context.py:397）
    2) 4.30：FunctionToolManager 没有 get_builtin_tool 了，工具按类实例化（astr_agent_runtime/main_agent/web_search.py:68-98）
       → import 新路径的类、直接实例化
    3) 再试 4.29.4 的旧模块路径（core/tools/web_search_tools.py）"""
    spec = WEB_SEARCH.get(str(provider or ""))
    if not spec:
        return None, f"不认识的搜索服务「{provider}」"
    name, cls_name, _ = spec
    try:
        mgr = context.get_llm_tool_manager()
        fn = _g(mgr, "get_builtin_tool", None)
        if callable(fn):
            tool = fn(name)
            if tool is not None:
                return tool, "get_builtin_tool"
    except Exception:  # noqa: BLE001
        pass
    imp = importer or importlib.import_module
    for mod, label in zip(WEB_SEARCH_MODULES, ("class:4.30", "class:4.29")):
        try:
            cls = getattr(imp(mod), cls_name, None)
            if cls is not None:
                return cls(), label
        except Exception:  # noqa: BLE001
            continue
    return None, "这个版本的 AstrBot 找不到内置搜索工具"


def _tool_ctx(context, event=None, umo=""):
    """搜索工具只用到 context.context.event.unified_msg_origin 和 context.context.context.get_config：
    两版 web_search_tools.py _get_runtime（4.29.4 :174-179 | 4.30 :150-155）。用鸭子类型拼一个，不 import AstrAgentContext（4.30 挪了位置）"""
    ev = event if event is not None else SimpleNamespace(unified_msg_origin=str(umo or ""), get_extra=lambda *a, **k: None)
    return SimpleNamespace(context=SimpleNamespace(event=ev, context=context), messages=[], tool_call_timeout=60)


def _tool_text(ret) -> str:
    if ret is None:
        return ""
    if isinstance(ret, str):
        return ret
    content = _g(ret, "content", None)
    if isinstance(content, list):
        return "\n".join(str(_g(c, "text", "") or "") for c in content if _g(c, "text", None))
    return str(ret)


_NO_RESULTS = re.compile(r"does not return any results|no (?:search )?results|没有(?:搜索)?结果|未找到(?:相关)?结果", re.I)
_NO_TOKENS = {"prompt_tokens": 0, "completion_tokens": 0}  # 网页搜索不算 token，只记次数


async def web_search(context, query, *, ledger, daily_max, feature="web_search", hourly_max=None, scope="", unlimited=False,
                     event=None, umo="", prefer=None, fallback=False, max_providers=2, timeout=15.0,
                     importer=None, **kwargs) -> dict:
    """用 AstrBot 自带的网页搜索查一次（差距 10：seememe-08 court-15）→ {"ok", "text", "provider", "why", "tried"}。
    花钱的地方要心里有数：
    - 不看全局「网页搜索」开关（开了对话模型自己也会搜、多花钱），配了 key 就能用 —— 所以插件要有自己的开关（新功能默认关）。
    - 每试一家都在 ledger 里 reserve 一次（每家按次收费）；拿不到工具、没真发出去的不记。ledger 和 daily_max 必填，
      daily_max<=0 只有 unlimited=True 时才算不限（_spend_gate）；hourly_max 不给 = 每日上限的四分之一（至少 5）。
    - fallback=False（默认）只试一家；fallback=True 时最多试 max_providers 家（默认 2），而且只在出错 / 超时 / 拿不到工具时换：
      没有结果（空、「does not return any results」这种）不换 —— 冷门词每家都空，连搜一圈只是多花钱。
    工具 call(context, query=…) 的调法两版一样；返回「Error: …」当失败"""
    gate = _spend_gate(ledger, daily_max, unlimited)
    if gate:
        return {"ok": False, "text": "", "provider": "", "why": gate, "tried": []}
    try:
        cfg = context.get_config(umo=umo or (umo_of(event) if event is not None else None)) if (umo or event) else context.get_config()
        ps = (cfg or {}).get("provider_settings") or {}
    except Exception:  # noqa: BLE001
        ps = {}
    cands = web_search_candidates(ps, prefer)
    if not cands:
        return {"ok": False, "text": "", "provider": "", "why": "没有配任何网页搜索的 key", "tried": []}
    hm = _default_hourly(daily_max, hourly_max)
    tried, why = [], ""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + float(timeout)
    for prov in cands[: max(1, int(max_providers)) if fallback else 1]:
        left = deadline - loop.time()
        if left <= 0.5:
            why = why or "超时"
            break
        tool, how = get_web_search_tool(context, prov, importer=importer)
        tried.append(prov)
        if tool is None:
            why = how
            continue
        ok, w = ledger.reserve(feature, daily_max=_uint(daily_max), hourly_max=hm, scope=scope)
        if not ok:
            why = w
            break
        try:
            ret = await asyncio.wait_for(tool.call(_tool_ctx(context, event, umo), query=str(query), **kwargs), left)
            text = _tool_text(ret).strip()
        except asyncio.TimeoutError:
            ledger.record(feature, model=prov, usage=_NO_TOKENS, ok=False, scope=scope)
            why = f"{prov} 超时"
            continue
        except Exception as e:  # noqa: BLE001
            ledger.record(feature, model=prov, usage=_NO_TOKENS, ok=False, scope=scope)
            why = f"{prov} 出错：{type(e).__name__}"
            continue
        if not text or (text.lower().startswith("error") and _NO_RESULTS.search(text)):
            ledger.record(feature, model=prov, usage=_NO_TOKENS, scope=scope)
            why = f"{prov}：没有结果"
            break
        if text.lower().startswith("error"):
            ledger.record(feature, model=prov, usage=_NO_TOKENS, ok=False, scope=scope)
            why = f"{prov}：{clip(text, 60)}"
            continue
        ledger.record(feature, model=prov, usage=_NO_TOKENS, scope=scope)
        return {"ok": True, "text": text, "provider": prov, "why": "", "tried": tried}
    return {"ok": False, "text": "", "provider": "", "why": why or "没查到", "tried": tried}


# ════════════════════════════ 18 兄弟插件 ════════════════════════════
FAMILY = {
    "alive": "astrbot_plugin_fatfish_alive",
    "seememe": "astrbot_plugin_fatfish_seememe",
    "aiguard": "astrbot_plugin_fatfish_aiguard",
    "sticker": "astrbot_plugin_fatfish_sticker",
    "memhyg": "astrbot_plugin_fatfish_memhyg",
    "promise": "astrbot_plugin_fatfish_promise",
    "court": "astrbot_plugin_fatfish_court",
    "groupadmin": "astrbot_plugin_fatfish_groupadmin",
    "catchup": "astrbot_plugin_fatfish_catchup",
}


def _star(context, name):
    """装了、开着的插件元数据；没装 / 没开 → None。get_registered_star：4.29.4 core/star/context.py:387-391 | 4.30 :405-409；
    StarMetadata.activated / star_cls：4.29.4 core/star/star.py:42、:51 | 4.30 :44、:53"""
    try:
        md = context.get_registered_star(FAMILY.get(name, name))
    except Exception:  # noqa: BLE001
        return None
    if md is None or _g(md, "activated", True) is False:
        return None
    return md


def peer(context, name):
    """兄弟插件的实例（用它的公开方法，duck typing）；没装 / 没开 → None。name 可以写简称（alive）或全名"""
    return _g(_star(context, name), "star_cls", None)


def _close_awaitable(r) -> None:
    close = _g(r, "close", None)
    if callable(close):
        try:
            close()  # 协程对象：关掉，免得「never awaited」警告
        except Exception:  # noqa: BLE001
            pass


def peer_call(context, name, method, *args, default=None, on_error=_UNSET, **kwargs):
    """调兄弟插件的公开方法（同步调用）：没装、没开、没有这个方法 → default；出错 → on_error（不给就是 default），只记 debug 日志。
    方法写成了 async（返回协程）也算出错：同步这里拿不到结果，协程会被关掉（不报「never awaited」），也不会被当成正常返回值。
    async 的方法用 peer_acall"""
    fn = _g(peer(context, name), method, None)
    if not callable(fn):
        return default
    err = default if on_error is _UNSET else on_error
    try:
        r = fn(*args, **kwargs)
    except Exception as e:  # noqa: BLE001
        _log("debug", f"[fishkit] 调 {name}.{method} 出错：{e!r}")
        return err
    if inspect.isawaitable(r):
        _close_awaitable(r)
        _log("debug", f"[fishkit] {name}.{method} 是 async 的，同步调用拿不到结果（改用 peer_acall）")
        return err
    return r


async def peer_acall(context, name, method, *args, default=None, on_error=_UNSET, timeout=5.0, **kwargs):
    """同上，方法可以是 async 的（超时也算出错）"""
    fn = _g(peer(context, name), method, None)
    if not callable(fn):
        return default
    err = default if on_error is _UNSET else on_error
    try:
        r = fn(*args, **kwargs)
        if inspect.isawaitable(r):
            r = await asyncio.wait_for(r, timeout)
        return r
    except Exception as e:  # noqa: BLE001
        _log("debug", f"[fishkit] 调 {name}.{method} 出错：{e!r}")
        return err


_PEER_ERR = object()  # family_may_speak 里区分「没装 / 没这个方法」（当它同意）和「调了出错」（先不说）


def _family_steps(umo, user_id, addressed, kind, exclude, admin):
    """family_may_speak 的问法，同步 / 异步两个版本共用：yield (插件, 方法, args, kwargs) 换回结果；最后 return (能不能, 原因, 谁)。
    出错怎么算（11-27 定）：人定的「别说话」——群管说了算的 may_speak、活人感的免打扰时段——出错时从轻，先不主动说；
    其余兄弟插件的 fishkit_status、说到做到的 away 出错时当它同意（只记 debug 日志）：一个插件有毛病，
    不该让全家连用户自己要的到点提醒都发不出去。原因一律 clip（不原样外传兄弟给的文字）"""
    p = parse_umo(umo)
    for name in FAMILY:
        if name in exclude:
            continue
        st = yield name, "fishkit_status", (umo,), {}
        if st is _PEER_ERR:
            continue
        if isinstance(st, dict) and st.get("may_speak") is False:
            return False, clip(st.get("why") or "它说现在不行", 40), name
    if "groupadmin" not in exclude and p["group_id"]:
        r = yield "groupadmin", "may_speak", (p["group_id"],), {
            "user_id": user_id, "addressed": addressed, "platform_id": p["platform_id"], "admin": admin}
        if r is _PEER_ERR:
            return False, "groupadmin 出错，先不主动说", "groupadmin"
        if isinstance(r, (tuple, list)) and r and r[0] is False:
            return False, clip(r[1] if len(r) > 1 and r[1] else "群管说现在不行", 40), "groupadmin"
    if "promise" not in exclude:
        a = yield "promise", "away", (umo,), {}
        if isinstance(a, dict) and a:
            return False, "它说过暂时不在（" + clip(a.get("kind") or a.get("text") or "离开", 12) + "）", "promise"
    if "alive" not in exclude and p["type"] == "group" and not addressed and kind not in ("private", "direct"):
        q = yield "alive", "quiet_now", (), {}
        if q is _PEER_ERR:
            return False, "alive 出错，先不主动说", "alive"
        if isinstance(q, dict) and q.get("on"):
            return False, f"活人感免打扰时段（{clip(q.get('span', ''), 20)}）", "alive"
    return True, "", ""


def family_may_speak(context, *, umo, user_id="", addressed=False, kind="extra", exclude=(), admin=False) -> tuple:
    """主动开口（冷场试探、收尾、到点提醒、补回）之前问一圈兄弟插件 → (能不能, 原因, 谁说不行)。
    没装 / 没这个方法的当它同意；群管说了算的 may_speak、活人感的 quiet_now 调了出错 → 从轻：先不主动说（原因写「xx 出错，先不主动说」）；
    别的兄弟插件的 fishkit_status、说到做到的 away 出错 → 当它同意。原因一律过 clip（最多 40 字、号码打掉）。
    依次问（这些方法必须是同步的；兄弟插件写成 async 的话用 family_may_speak_async）：
      各插件的标准接口 fishkit_status(umo) → {"may_speak": bool, "why": str} / None（新约定，见 docs）
      群管说了算 may_speak(group_id, user_id, addressed, platform_id) → (bool, why)（groupadmin main.py:961，已有）
      说到做到 away(umo) → dict / None（promise-C3 提的接口；dict 表示它说过「我去睡了」这类话、还没到点）
      活人感 quiet_now() → {"on", "span"}：群里、没人找它时，免打扰时段不主动说（alive main.py:284，已有）
    exclude：自己的简称（别问自己）"""
    gen = _family_steps(umo, user_id, addressed, kind, exclude, admin)
    try:
        req = next(gen)
        while True:
            name, method, args, kw = req
            req = gen.send(peer_call(context, name, method, *args, default=None, on_error=_PEER_ERR, **kw))
    except StopIteration as stop:
        return stop.value


async def family_may_speak_async(context, *, umo, user_id="", addressed=False, kind="extra", exclude=(), admin=False,
                                 timeout=3.0) -> tuple:
    """同 family_may_speak，兄弟插件的这几个方法可以是 async 的（每个最多等 timeout 秒，超时算出错 → 先不说）"""
    gen = _family_steps(umo, user_id, addressed, kind, exclude, admin)
    try:
        req = next(gen)
        while True:
            name, method, args, kw = req
            req = gen.send(await peer_acall(context, name, method, *args, default=None, on_error=_PEER_ERR, timeout=timeout, **kw))
    except StopIteration as stop:
        return stop.value


def family_heard(context, umo, text, *, by="", kind="proactive", exclude=()) -> int:
    """兄弟插件绕开发送流程发出去的一句（context.send_message 直发：冷场试探、收尾、补回）报给大家：
    调每个插件的 fishkit_heard(umo, text, by, kind)（新约定）；说到做到另外认 heard(umo, text)（promise-C3）→ 通知了几个"""
    n = 0
    for name in FAMILY:
        if name in exclude:
            continue
        fn = _g(peer(context, name), "fishkit_heard", None)
        if callable(fn):
            try:
                r = fn(umo, text, by=by, kind=kind)
                if inspect.isawaitable(r):
                    _close_awaitable(r)
                    raise TypeError("fishkit_heard 要是同步方法")
                n += 1
            except Exception as e:  # noqa: BLE001
                _log("debug", f"[fishkit] {name}.fishkit_heard 出错：{e!r}")
        elif name == "promise":
            if peer_call(context, "promise", "heard", umo, text, default=_UNSET) is not _UNSET:
                n += 1
    return n


def share_usage_with_alive(context, resp, *, self_name="") -> float:
    """把自己额外调模型的用量交给活人感的省 token（家族统一记账，alive main.py:619-620 record_usage）。自己就是活人感时不调"""
    if self_name in ("alive", FAMILY["alive"]):
        return 0.0
    r = peer_call(context, "alive", "record_usage", resp, default=0.0)
    try:
        return float(r or 0.0)
    except (TypeError, ValueError):
        return 0.0


def find_installed(context, needles) -> list:
    """装了并启用的插件里，名字 / 目录名 / 显示名含这些关键字的（忽略大小写、下划线、横线）→ [名字]。鱼力max 自家的不算。
    get_all_stars：4.29.4 core/star/context.py:393-395 | 4.30 :411-413"""
    def norm(s):
        return re.sub("[^a-z0-9" + _HAN + "]", "", str(s or "").lower())

    keys = [norm(n) for n in (needles or []) if len(norm(n)) >= 3]
    out = []
    try:
        stars = context.get_all_stars() or []
    except Exception:  # noqa: BLE001
        return []
    for st in stars:
        if _g(st, "activated", True) is False:
            continue
        names = [str(x) for x in (_g(st, "name"), _g(st, "root_dir_name"), _g(st, "display_name")) if x]
        if not names or any(n.startswith("astrbot_plugin_fatfish_") for n in names):
            continue
        blob = " ".join(norm(n) for n in names)
        if any(k in blob for k in keys) and names[0] not in out:
            out.append(names[0])
    return out


# ════════════════════════════ 19 便宜模型 / 决策模型 ════════════════════════════
_DECISION_OFF: dict = {}  # provider_id（"" = 默认决策模型）→ {"until", "why"}：没配 / 不存在的，10 分钟内不再试


def has_decision(context) -> bool:
    """AstrBot ≥ 4.29.4 才有 context.decision（4.29.4 core/star/context.py:181 | 4.30 :186；core/provider/decision.py 两版一样）。
    有接口不等于配了决策模型：没配时调用抛 DecisionError（decision.py:52-62）"""
    return callable(_g(_g(context, "decision", None), "yes_no", None))


def _decision_off(provider_id=None, now=None) -> str:
    """这个决策模型（provider_id；空 = 默认的那个）还在熔断里 → 原因；没有 → ''"""
    e = _DECISION_OFF.get(str(provider_id or ""))
    t = time.time() if now is None else float(now)
    if isinstance(e, dict) and t < float(e.get("until") or 0):
        return str(e.get("why") or "没配决策模型")
    return ""


def _decision_failed(e, provider_id=None) -> tuple:
    """→ (原因, 是不是「没配」)。AstrBot 在「默认决策模型没配」和「显式给的 provider_id 不存在 / 不是决策模型」时抛的是同一句
    DecisionError（…is not configured：两版 core/provider/decision.py:53-62）。熔断按 provider_id 分开记：
    插件某一处传错 provider_id，不连累走默认决策模型（或别的 provider_id）的那些调用"""
    name = type(e).__name__
    if name == "DecisionError" and "not configured" in str(e):
        pid = str(provider_id or "")
        why = f"决策模型「{clip(pid, 24)}」没配" if pid else "没配决策模型"
        _DECISION_OFF[pid] = {"until": time.time() + 600, "why": why}
        return why, True
    return f"决策模型出错：{name}", False


async def _ask_decision(context, call, question, *, provider_id, timeout, ledger, feature, daily_max, hourly_max, scope,
                        unlimited) -> tuple:
    """ask_yes_no / ask_choice 共用：账本关 → 接口 / 熔断 → reserve → 调 → 记账 → (答案, '') / (None, 原因)"""
    gate = _spend_gate(ledger, daily_max, unlimited)
    if gate:
        return None, gate
    if not has_decision(context):
        return None, "这个 AstrBot 没有决策模型接口（4.29.4 起才有）"
    off = _decision_off(provider_id)
    if off:
        return None, off
    ok, why = ledger.reserve(feature, daily_max=_uint(daily_max), hourly_max=_default_hourly(daily_max, hourly_max), scope=scope)
    if not ok:
        return None, why
    try:
        ans = await asyncio.wait_for(call(), timeout)
    except asyncio.TimeoutError:
        ledger.record(feature, model="decision", prompt_text=question, ok=False, scope=scope)
        return None, "决策模型超时"
    except Exception as e:  # noqa: BLE001
        why, not_configured = _decision_failed(e, provider_id)
        if not_configured:
            ledger.refund(feature, scope=scope)  # 没真调到模型：不占次数
        else:
            ledger.record(feature, model="decision", prompt_text=question, ok=False, scope=scope)
        return None, why
    ledger.record(feature, model="decision", prompt_text=question, scope=scope)
    return ans, ""


async def ask_yes_no(context, question, *, ledger, daily_max, state=None, threshold=0.5, provider_id=None, timeout=8.0,
                     feature="decision", hourly_max=None, scope="", unlimited=False) -> tuple:
    """是非判断优先交给决策模型（比让聊天模型吐 JSON 省、稳）→ (True/False, "decision") 或 (None, 原因)（调用方退回旧做法）。
    decision.yes_no(question, *, state, threshold, provider_id, default)：两版 core/provider/decision.py:132-180。
    ledger、daily_max 必填（决策模型也按 token 收钱）：daily_max<=0 只有 unlimited=True 才算不限；hourly_max 不给 = 每日上限的
    四分之一（至少 5）。没配决策模型 / provider_id 不存在 → 这个 provider_id 10 分钟内不再试、不占次数"""
    ans, why = await _ask_decision(
        context,
        lambda: context.decision.yes_no(str(question), state=state, threshold=float(threshold), provider_id=provider_id),
        question, provider_id=provider_id, timeout=timeout, ledger=ledger, feature=feature, daily_max=daily_max,
        hourly_max=hourly_max, scope=scope, unlimited=unlimited,
    )
    return (None, why) if why else (bool(ans), "decision")


async def ask_choice(context, question, criteria, *, ledger, daily_max, state=None, provider_id=None, timeout=8.0,
                     feature="decision", hourly_max=None, scope="", unlimited=False) -> tuple:
    """多选一 → (选中的值, {"probability", "probabilities", "confidence"}, "decision") 或 (None, {}, 原因)。
    decision.choose(question, criteria, *, state, provider_id)：两版 decision.py:65-130（criteria 可以是 {值: 说明}）。
    ledger、daily_max 的规矩同 ask_yes_no"""
    ans, why = await _ask_decision(
        context,
        lambda: context.decision.choose(str(question), criteria, state=state, provider_id=provider_id),
        question, provider_id=provider_id, timeout=timeout, ledger=ledger, feature=feature, daily_max=daily_max,
        hourly_max=hourly_max, scope=scope, unlimited=unlimited,
    )
    if why:
        return None, {}, why
    info = {
        "probability": _g(ans, "probability", None),
        "probabilities": dict(_g(ans, "probabilities", None) or {}),
        "confidence": _g(ans, "confidence", None),
    }
    return _g(ans, "choice", None), info, "decision"


def supports_modality(provider, modality="image") -> bool:
    """模型声明支不支持这种输入（空列表 = 老配置，当支持）：4.29.4 core/astr_main_agent.py:1410-1414 | 4.30 core/provider/capabilities.py:11-24"""
    cfg = _g(provider, "provider_config", None)
    mods = cfg.get("modalities", None) if _is_map(cfg) else None
    if mods == []:
        return True
    return isinstance(mods, list) and modality in mods


def provider_exists(context, provider_id) -> bool:
    """get_provider_by_id 是同步的（查 inst_map）：4.29.4 core/star/context.py:456-485 | 4.30 :474-503"""
    if not str(provider_id or "").strip():
        return False
    try:
        p = context.get_provider_by_id(str(provider_id))
    except Exception:  # noqa: BLE001
        return False
    return p is not None and callable(_g(p, "text_chat", None))


async def pick_provider(context, umo=None, *, configured="", purpose="text", allow_chat_model=False) -> dict:
    """额外调用用哪个模型（默认用便宜的）→ {"id", "how", "chat_model"(用的是对话模型 → 面板标黄), "ok"}
    顺序：插件自己配的 → （看图时）AstrBot 的「图片转述模型」provider_settings.default_image_caption_provider_id
    （两版 core/config/default.py:139|145）→ 都没有时：
      allow_chat_model=False（默认）→ ok=False、how="没配便宜模型"：调用方别调（家规：默认用便宜的，不额外花钱的方案优先）；
      allow_chat_model=True（面板上「用对话模型代替」的开关，默认关）→ 这个会话的对话模型（get_current_chat_provider_id：
      4.29.4 context.py:370-385 | 4.30 :388-403），chat_model=True（面板标黄；对话模型常常还开着思考，按它的价格走）。
    决策类的是非判断别用这个，先用 ask_yes_no / ask_choice"""
    if provider_exists(context, configured):
        return {"id": str(configured), "how": "插件配置", "chat_model": False, "ok": True}
    if purpose == "image":
        try:
            cap = str(((context.get_config(umo=umo) if umo else context.get_config()) or {}).get("provider_settings", {})
                      .get("default_image_caption_provider_id") or "")
        except Exception:  # noqa: BLE001
            cap = ""
        if provider_exists(context, cap):
            return {"id": cap, "how": "AstrBot 图片转述模型", "chat_model": False, "ok": True}
    if not allow_chat_model:
        return {"id": "", "how": "没配便宜模型", "chat_model": False, "ok": False}
    try:
        pid = await context.get_current_chat_provider_id(umo)
    except Exception:  # noqa: BLE001
        pid = ""
    if pid and purpose == "image":
        try:
            if not supports_modality(context.get_provider_by_id(pid), "image"):
                return {"id": "", "how": "对话模型不能看图，也没配看图模型", "chat_model": True, "ok": False}
        except Exception:  # noqa: BLE001
            pass
    return {"id": str(pid or ""), "how": "对话模型（建议另选便宜、不开思考的）", "chat_model": True, "ok": bool(pid)}


def use_provider_for_turn(event, context, provider_id) -> bool:
    """这一轮主对话换个模型（比如某人 / 某群超额后换便宜的：alive-C4）：设 event extra selected_provider。
    两版都认这个键：4.29.4 core/astr_main_agent.py:285-306 | 4.30 core/astr_agent_runtime/main_agent/providers.py:36-57。
    模型不存在时 AstrBot 会直接报错不回，所以先确认存在；别的插件已经设过就不抢"""
    if not provider_exists(context, provider_id):
        return False
    if get_extra(event, "selected_provider", None):
        return False
    return set_extra(event, "selected_provider", str(provider_id))


async def guarded_llm(context, *, provider_id, prompt, ledger, daily_max, system_prompt=None, image_urls=None, contexts=None,
                      feature="extra", hourly_max=None, daily_tokens=0, scope="", unlimited=False,
                      timeout=30.0, share_alive=False, self_name="") -> tuple:
    """带上限、带记账的一次额外调用 → (resp / None, 原因)。
    ledger、daily_max 必填（家规：任何额外的模型调用都要有每日上限和开关）：ledger=None 或 daily_max<=0 → 不调
    （真要不限得显式传 unlimited=True）；hourly_max 不给 = 每日上限的四分之一（至少 5）。每个调用点都要挂插件自己的开关（新功能默认关）。
    daily_tokens：按输入估的 token 先占上（reserve 的 est_tokens），输出要调完才知道 —— 并发时最多超出几次调用的输出量。
    llm_generate(chat_provider_id=…, prompt, image_urls, system_prompt, contexts)：4.29.4 core/star/context.py:184-226 | 4.30 :193-235。
    share_alive=True：用量也交给活人感的省 token（非活人感插件用）"""
    gate = _spend_gate(ledger, daily_max, unlimited)
    if gate:
        return None, gate
    if not str(provider_id or "").strip():
        return None, "没有可用的模型"
    sent = (system_prompt or "") + str(prompt or "")
    est = 0
    if daily_tokens:
        est = estimate_tokens(sent) + (estimate_tokens(json.dumps(contexts, ensure_ascii=False, default=str)) if contexts else 0)
    ok, why = ledger.reserve(feature, daily_max=_uint(daily_max), hourly_max=_default_hourly(daily_max, hourly_max),
                             daily_tokens=daily_tokens, est_tokens=est, scope=scope)
    if not ok:
        return None, why
    kw = {"chat_provider_id": str(provider_id), "prompt": prompt}
    if system_prompt:
        kw["system_prompt"] = system_prompt
    if image_urls:
        kw["image_urls"] = list(image_urls)
    if contexts:
        kw["contexts"] = contexts
    try:
        resp = await asyncio.wait_for(context.llm_generate(**kw), timeout)
    except asyncio.TimeoutError:
        ledger.record(feature, model=str(provider_id), prompt_text=sent, ok=False, scope=scope)
        return None, "超时"
    except Exception as e:  # noqa: BLE001
        ledger.record(feature, model=str(provider_id), prompt_text=sent, ok=False, scope=scope)
        return None, f"出错：{type(e).__name__}"
    ledger.record(feature, model=str(provider_id), resp=resp, prompt_text=sent,
                  ok=str(_g(resp, "role", "") or "") != "err", scope=scope)
    if share_alive:
        share_usage_with_alive(context, resp, self_name=self_name)
    return resp, ""


# ════════════════════════════ 能力探测 / 系统语言 ════════════════════════════
def astrbot_version() -> str:
    """astrbot/__init__.py:3（两版：「4.29.4」/「4.30.0-beta.2」）；没装 → ''"""
    return str(_g(_astr("astrbot"), "__version__", "") or "")


def _has_run_end_reason() -> bool:
    """4.30 才有 ContextWrapper.run_end_reason（agent/run_context.py:19-24）"""
    cw = _astr("astrbot.core.agent.run_context", "ContextWrapper")
    return "run_end_reason" in (_g(cw, "__dataclass_fields__", {}) or {})


def host_caps(context=None) -> dict:
    """开机探一遍 AstrBot 有哪些能力（写进自检 / 面板总览「AstrBot 能力」那一行：alive-01）"""
    caps = {
        "astrbot": astrbot_version(),
        "fishkit": FISHKIT_VERSION,
        "steering": steering_mode(context),
        "agent_service": context is not None and _g(context, "agent", None) is not None,
        "decision": context is not None and has_decision(context),
        "get_locale": context is not None and callable(_g(context, "get_locale", None)),
        "run_end_reason": _has_run_end_reason(),
        "temp_part": temp_part("x") is not None,
        "web_search": "",
    }
    if context is not None:
        tool, how = get_web_search_tool(context, "tavily")
        caps["web_search"] = how if tool is not None else ""
    caps["contexts_persist"] = caps["agent_service"]  # 4.30 on_llm_request 改 contexts 会进历史
    return caps


def caps_text(caps) -> str:
    c = caps or {}
    bits = [f"AstrBot {c.get('astrbot') or '?'}"]
    bits.append({"any_sender": "运行中追加：谁的话都可能并进", "same_sender": "运行中追加：只并同一个人"}.get(c.get("steering"), "运行中追加：未知"))
    bits.append("决策模型接口：有" if c.get("decision") else "决策模型接口：无")
    bits.append("网页搜索：" + (c.get("web_search") or "拿不到"))
    return " · ".join(bits)


async def reply_locale(context, umo=None) -> str:
    """固定回复跟 AstrBot 的「系统语言」走：4.30 才有 await context.get_locale(umo)（core/star/context.py:683-699；
    读 platform_settings.locale：core/i18n.py:44-54）；4.29.4 没有 → "zh-CN" """
    fn = _g(context, "get_locale", None)
    if not callable(fn):
        return "zh-CN"
    try:
        loc = await fn(umo)
        return loc if loc in ("zh-CN", "en-US") else "zh-CN"
    except Exception:  # noqa: BLE001
        return "zh-CN"


# ════════════════════════════ 体检分级（1.2.0，统一做法十.1、十.6）════════════════════════════
# 9 个插件的体检都用这几个函数出「一句话状态」和聊天里的那段字，不各写一份。一项体检（dict）至少有 status、title，
# 常有 now（现在）、why（影响）、fix（怎么改）、where（去哪改）、short（可选：一句话状态里「→」后面那截）、
# faq（可选：{"q": README「常见问题」里那一条的标题，一字不差, "a": 一两句怎么办}，只给 error / warn 配）。
#   error 要处理（红，亮状态条）：功能不工作、会出错、会把不该发的发出去
#   warn  建议（黄，亮）：能用，但会多花钱、会重复、会被别的盖住，而且是用户自己改出来的
#   info  提示（灰，不亮）：AstrBot 的出厂设置引起的；没另选便宜模型（退到对话模型）；已经自动让给 AstrBot / 别的插件了；
#         单独装时看不出效果；回退模型没配 —— 知道一下就行
#   ok    正常
#   skip  查不了（灰，不亮）：这个版本拿不到、没装那个插件
# 目标：全新安装（AstrBot 出厂设置 + 插件默认配置 + 一个能看图、能用工具的对话模型）时没有 error / warn。
CHECK_LEVELS = ("error", "warn", "info", "ok", "skip")
CHECK_NAMES = {"error": "要处理", "warn": "建议", "info": "提示", "ok": "正常", "skip": "查不了"}
CHECK_CHAT_MAX = 6  # 群里最多列几条（要处理在前）
CHECK_PANEL = "面板「体检明细」"
USD_CNY = 7.2  # 价格配置一律是美元 / 百万 token；面板写「约 ¥x」时按这个折（跟活人感的汇率默认值一样）


def check_level(item) -> str:
    """一项的级别（CHECK_LEVELS 之一）。1.1.x 时有的插件把「提示」写成 status=ok + tip=True：照样当 info；认不出 → skip"""
    if not isinstance(item, dict):
        return "skip"
    s = str(item.get("status") or "")
    if s == "ok" and item.get("tip"):
        return "info"
    return s if s in CHECK_LEVELS else "skip"


def check_sort(items) -> list:
    """按 要处理 → 建议 → 提示 → 正常 → 查不了 排（同一级里保持原来的顺序）；不是 dict 的丢掉"""
    order = {k: i for i, k in enumerate(CHECK_LEVELS)}
    return sorted([x for x in (items or []) if isinstance(x, dict)], key=lambda x: order[check_level(x)])


def check_counts(items) -> dict:
    """{"error", "warn", "info", "ok", "skip"} 各几项（体检结构里的 summary 就用它）"""
    c = {k: 0 for k in CHECK_LEVELS}
    for x in items or []:
        if isinstance(x, dict):
            c[check_level(x)] += 1
    return c


def check_fix_text(item) -> str:
    """「改：」那一句：去哪改 → 怎么改（「AstrBot 配置 → AI →「流式输出」→ 关掉」）；只有一样就只写那一样"""
    x = item if isinstance(item, dict) else {}
    where, fix = str(x.get("where") or "").strip(), str(x.get("fix") or "").strip()
    if where and fix:
        return where + ("→ " if where.endswith(("」", "）")) else " → ") + fix
    return where or fix


def _check_short(item, n=30) -> str:
    """一句话状态里「→」后面那截：有 short 用 short；没有就取 fix 的第一句（到「。；」为止），截到 n 个字"""
    s = str(item.get("short") or "").strip()
    if not s:
        s = re.split(r"[。；;！!？?\n]", str(item.get("fix") or "").strip(), maxsplit=1)[0].strip()
    return clip(s, n) if s else ""


def _check_n(c, k) -> int:
    try:
        return max(0, int((c or {}).get(k) or 0))
    except (TypeError, ValueError, AttributeError):
        return 0


def _check_sum(c) -> str:
    """「有 1 件事要处理、2 条建议」/「有 2 条建议」/「正常」"""
    e, w = _check_n(c, "error"), _check_n(c, "warn")
    if e:
        return f"有 {e} 件事要处理" + (f"、{w} 条建议" if w else "")
    return f"有 {w} 条建议" if w else "正常"


def _check_rest(c) -> str:
    """「3 条提示、9 项正常、1 项查不了」（没有的不写；都没有 → ''）"""
    return "、".join(x for x in (f"{c['info']} 条提示" if c.get("info") else "", f"{c['ok']} 项正常" if c.get("ok") else "",
                                 f"{c['skip']} 项查不了" if c.get("skip") else "") if x)


def check_headline(counts, items) -> str:
    """一句话状态（面板最上面、/短名 第一行、体检指令第一行都用这一句）：
    没有 error / warn →「正常」；有 error →「有 N 件事要处理：<第一件的标题> → <怎么改，短>」；
    只有 warn →「有 N 条建议：<第一条的标题> → <怎么改，短>」。counts 给 None 就按 items 现数"""
    items = [x for x in (items or []) if isinstance(x, dict)]
    c = counts if isinstance(counts, dict) else check_counts(items)
    e, w = _check_n(c, "error"), _check_n(c, "warn")
    if not e and not w:
        return "正常"
    lv = "error" if e else "warn"
    head = f"有 {e} 件事要处理" if e else f"有 {w} 条建议"
    first = next((x for x in items if check_level(x) == lv), None)
    if first is None:
        return head
    short = _check_short(first)
    return f"{head}：{clip(first.get('title'), 40)}" + (f" → {short}" if short else "")


def check_status_line(counts, cmd) -> str:
    """/短名（看状态）的第一行：「体检：正常」或「体检：有 1 件事要处理、2 条建议（发 /短名 体检 看）」。
    cmd 写「/说了算 体检」或「/说了算」都行（没写「体检」就补上）"""
    s = _check_sum(counts if isinstance(counts, dict) else {})
    if s == "正常":
        return "体检：正常"
    cmd = str(cmd or "").strip()
    if cmd and not cmd.endswith("体检"):
        cmd += " 体检"
    return f"体检：{s}" + (f"（发 {cmd} 看）" if cmd else "")


def check_chat(report, *, limit=CHECK_CHAT_MAX, name=None, version=None, astrbot=None, panel=True, tips=0, panel_at="") -> str:
    """聊天里的体检（/短名 体检）：
        鱼力max · 掉线补回 v0.3.0 体检（AstrBot 4.29.4）：有 1 件事要处理、2 条建议
        【要处理】1.「流式输出」开着
          影响：……
          改：……
        【建议】2. ……
        另有 3 条提示、9 项正常（面板「体检明细」里看）
        只读，没改任何设置。
    只列 error / warn（要处理在前），最多 limit 条，多的写「还有 N 条，去面板「体检明细」看」；提示、正常只数个数。
    name / version / astrbot 不给就用 report 里的；panel=False（这个 AstrBot 没有面板）时不叫人去面板看。
    不用 emoji；5 位以上的数字一律打掉。
    1.3.0 加的两个参数（不给就跟 1.2.0 一字不差）：
      tips=N：要处理 / 建议后面再列最要紧的 N 条提示（标了 first=True 的「新手先做」排前面，标题后面带「（新手先做）」），
              「另有 N 条提示」不再数它们；
      panel_at="WebUI 左侧「扩展功能」→「X面板」"（panel_where(name)["text"]）：末行改成
              「只读，没改任何设置；要改的请 AstrBot 管理员在 WebUI 里改。」，再加一行「面板：…（最上面点开「体检明细」）」"""
    r = report if isinstance(report, dict) else {}
    items = check_sort(r.get("items"))
    c = check_counts(items)
    name = str(r.get("name") or "") if name is None else str(name)
    version = str(r.get("version") or "") if version is None else str(version)
    astrbot = str(r.get("astrbot") or "") if astrbot is None else str(astrbot)
    head = " ".join(x for x in (name, version) if x)
    lines = [f"{head} 体检（AstrBot {astrbot or '?'}）：{_check_sum(c)}".strip()]
    probs = [x for x in items if check_level(x) in ("error", "warn")]
    try:
        limit = max(1, int(limit))
    except (TypeError, ValueError):
        limit = CHECK_CHAT_MAX
    try:
        tips = max(0, int(tips or 0))
    except (TypeError, ValueError):
        tips = 0
    infos = [x for x in items if check_level(x) == "info"]
    shown = ([x for x in infos if x.get("first")] + [x for x in infos if not x.get("first")])[:tips]
    rows = [(x, "") for x in probs[:limit]] + [(x, "（新手先做）" if x.get("first") else "") for x in shown]
    for i, (x, tag) in enumerate(rows, 1):
        title = _WS.sub(" ", str(x.get("title") or "")).strip()
        lines.append(f"【{CHECK_NAMES[check_level(x)]}】{i}." + ("" if title.startswith("「") else " ") + title + tag)
        if x.get("why"):
            lines.append(f"  影响：{x['why']}")
        fx = check_fix_text(x)
        if fx:
            lines.append(f"  改：{fx}")
    if len(probs) > limit:
        lines.append(f"还有 {len(probs) - limit} 条，" + (f"去{CHECK_PANEL}看" if panel else "没列出来"))
    rest = _check_rest(dict(c, info=max(0, c["info"] - len(shown))))
    if rest:
        lines.append(f"另有 {rest}" + (f"（{CHECK_PANEL}里看）" if panel else ""))
    if panel_at:
        lines.append("只读，没改任何设置；要改的请 AstrBot 管理员在 WebUI 里改。")
        if panel:
            lines.append(f"面板：{panel_at}（最上面点开「体检明细」）")
    else:
        lines.append("只读，没改任何设置。")
    return scrub_digits("\n".join(lines))


def check_log(report, *, cmd="", why="") -> list:
    """开机日志（只写 error / warn，info 不写成警告）→ [行]：每个问题一行「体检【要处理】标题（现在：…）：影响 改：…」，
    最后一行汇总「体检（开机）：正常；另有 3 条提示、9 项正常；发 /短名 体检 看明细（只读，没改任何设置）」。
    插件把前面的行按 warning 记、最后一行按 info 记"""
    r = report if isinstance(report, dict) else {}
    items = check_sort(r.get("items"))
    out = []
    for x in items:
        lv = check_level(x)
        if lv not in ("error", "warn"):
            continue
        s = f"体检【{CHECK_NAMES[lv]}】{x.get('title') or ''}"
        if x.get("now"):
            s += f"（现在：{x['now']}）"
        if x.get("why"):
            s += f"：{x['why']}"
        fx = check_fix_text(x)
        if fx:
            s += f" 改：{fx}"
        out.append(scrub_digits(_WS.sub(" ", s).strip()))
    c = check_counts(items)
    rest = _check_rest(c)
    cmd = str(cmd or "").strip()
    tail = f"体检{f'（{why}）' if why else ''}：{_check_sum(c)}" + (f"；另有 {rest}" if rest else "")
    tail += (f"；发 {cmd} 看明细" if cmd else "") + "（只读，没改任何设置）"
    out.append(scrub_digits(tail))
    return out


def money_cny(usd, rate=USD_CNY) -> str:
    """美元 →「¥0.0012」「¥0.02」「¥1.20」「¥1.2万」（面板「约 ¥x」用；不出现 5 位以上的连续数字）；0 / 写坏 →「¥0」"""
    try:
        v = float(usd or 0) * float(rate if rate else USD_CNY)
    except (TypeError, ValueError):
        return "¥0"
    if v != v or v <= 0:
        return "¥0"
    if v < 0.0001:
        return "<¥0.0001"
    if v < 0.01:
        return f"¥{v:.4f}"
    if v < 1e4:
        return f"¥{v:.2f}"
    return f"¥{v / 1e4:.1f}万"


# ════════════════════════════ 面板操控、去改、去哪改（1.3.0，统一做法十一）════════════════════════════
# Mario 12-01 定的：面板能就地改本插件白名单里的配置（选模型、体检指着的单个开关、每日上限），走 AstrBot 官方的
# save_config()（两版都不重载插件）；别的给「复制直达地址」+ 一两步点法；群里的 /x 体检多列 1～2 条要紧的提示、最后一行写面板在哪；
# 面板总览第一屏有「这一阵」（到点自己恢复的临时设置，带撤销）。下面这些给 9 个插件共用：
#   astr_where / ASTR_WHERE  AstrBot 自己的设置在 WebUI 哪里（两版的点法、直达地址、页内搜什么；照两版 zh-CN 语言文件一字不差）
#   plugin_where / panel_where / where_of / where_text   本插件配置、插件卡片、面板在哪（统一一种写法）
#   check_go / check_attach  体检项的「去改」：白名单里的项面板画控件，别的给直达地址 + 点法（插件只给 ref，go 从 ref 推）
#   ConfEdit                 面板改本插件配置：白名单 + 按 schema 校验 + save_config + 记「面板改过的」（被配置弹窗盖回去时提示）
#   model_choices            选模型的下拉：现有模型 + 能看图 / 能用工具 / 是不是对话模型
#   Holds                    「这一阵」：到点自己恢复的临时设置（建在 Expiring 上，存进插件自己的 JsonStore 一节）
#   SeenGroups               见过的群（选群下拉用；原号只在插件自己的数据目录，面板只拿 ref + 打码名）
#   check_chat 加了 tips / panel_where 两个参数（不给就跟 1.2.0 一模一样）
# 核对：AstrBot 4.29.4 = tag v4.29.4；4.30 = 4.30.0-beta.2 时的主分支（dashboard/src/i18n/locales/zh-CN、router/MainRoutes.ts、
# components/config/AiConfigPanel.vue、core/config/default.py 的 CONFIG_METADATA_3）。直达地址都是 hash 路由（两版 createWebHashHistory）。
# 面板（沙箱 iframe，没有 allow-top-navigation / allow-popups）跳不出去：只能复制地址、粘到地址栏。

ASTR_SAVE = "改完点右下角的软盘图标（保存配置）"
PLUGIN_SAVE = "改完点「保存并关闭」（会重载插件）"
CONF_SEARCH = "右上搜「{}」"
_CFG = "配置文件"
_AI = (_CFG, "AI")
_BI = _AI + ("AstrBot 内置 AI",)
_GEN = _AI + ("通用设置",)
_MSG = _GEN + ("消息处理",)
_MEDIA = _GEN + ("图像与语音",)
_BASIC = (_CFG, "平台与消息", "基本")
_PLAT_OTHER = (_CFG, "平台与消息", "其他配置")
_EXT = (_CFG, "扩展功能")
_GCTX = _EXT + ("群聊上下文感知",)
_ACL = (_CFG, "访问控制")
_RULES29 = ("自定义规则", "编辑规则")
_ROW29 = "还没有这个会话的规则（全新安装一条都没有）：先点「添加规则」选它、点「确认」，会直接打开这条规则；已经有了就点它那一行的「编辑规则」"
_MAP30 = (_CFG, "管理会话配置映射", "添加覆盖")
_LOW = "在 AI 页下半块「通用设置」里，往下滚"
_MORE30 = "4.30 收在这张卡片最后的「更多配置」里，先点开"
_ROW30 = "列表里没有这个会话：先点「添加映射」→「添加会话或分组」选它，再切到「覆盖项」；改完点「保存修改」"


def _tab(name):
    return f"AI 页默认停在「模型」小页签：先点「{name}」（搜索只搜当前这个小页签）"


# 一条：path = 从左侧菜单开始的点法（最后一个是项名，跟 zh-CN 语言文件一字不差）；hash = 直达地址（#/ 后面那截）；
# land = 直达地址落到 path 的第几层（默认 1：只到那一页）；search = 页内右上搜什么（"" = 搜不到 / 那页没有搜索）；
# pre = 显示前提 / 要先点的；text = 特殊的写法（不给就按 path 拼）；key = 两版真正的配置键（不给 = 跟 id 一样）；
# v430 = 4.30 跟 4.29.4 不一样的那几样（None = 4.30 没有这一项）。4.29.4 没有的写 path=None
ASTR_WHERE = {
    # ── 配置文件 → AI ──
    "provider_settings.enable": dict(what="AI 总开关", path=_AI + ("启用 AI",), search="",
                                     pre="就是「AI」标题右边那个开关（悬停显示「启用 AI」），搜不到"),
    "agent_runner.config.model.provider_id": dict(what="对话模型", path=_BI + ("模型", "对话模型"), search="对话模型",
                                                  v430=dict(key="agent.config.model.provider_id")),
    "agent_runner.config.model.fallback_provider_ids": dict(
        what="回退对话模型", path=_BI + ("模型", "回退对话模型"), search="回退对话模型",
        pre="下拉里要先有第二个模型（没有就先去左侧「模型提供商」加）", v430=dict(key="agent.config.model.fallback_provider_ids")),
    "agent_runner.config.persona.persona_id": dict(what="默认人格", path=_BI + ("人格", "默认采用的人格"), search="默认采用的人格",
                                                   pre=_tab("人格"), v430=dict(key="agent.config.persona.persona_id")),
    "provider_settings.web_search": dict(what="网页搜索总开关", path=_BI + ("能力", "网页搜索", "启用网页搜索"), search="启用网页搜索",
                                         pre=_tab("能力")),
    "provider_settings.websearch_provider": dict(what="网页搜索提供商", path=_BI + ("能力", "网页搜索", "网页搜索提供商"), search="网页搜索",
                                                 pre=_tab("能力") + "；要先打开「启用网页搜索」才出现"),
    "provider_settings.proactive_capability.add_cron_tools": dict(what="主动型能力", path=_BI + ("能力", "主动型能力", "启用"),
                                                                  search="主动型", pre=_tab("能力")),
    "agent_runner.config.compression.overflow_strategy": dict(
        what="上下文压缩策略", path=_BI + ("高级", "上下文管理策略", "压缩策略"), search="压缩策略", pre=_tab("高级"),
        v430=dict(key="agent.config.compression.overflow_strategy")),
    "agent_runner.config.compression.provider_id": dict(
        what="压缩模型", path=_BI + ("高级", "上下文管理策略", "压缩模型"), search="压缩模型",
        pre=_tab("高级") + "；「压缩策略」选「由 LLM 压缩上下文」才出现", v430=dict(key="agent.config.compression.provider_id")),
    "agent_runner.config.compression.max_turns": dict(
        what="压缩前最多保留几轮", path=_BI + ("高级", "上下文管理策略", "更多配置", "压缩前最多保留对话轮数"),
        search="压缩前最多保留对话轮数", pre=_tab("高级") + "；在这张卡片最后的「更多配置」里",
        v430=dict(key="agent.config.compression.max_turns")),
    "provider_settings.default_image_caption_provider_id": dict(what="图片转述模型", path=_MEDIA + ("图片转述模型",),
                                                                search="图片转述模型", pre=_LOW),
    "provider_tts_settings.enable": dict(what="语音回复", path=_MEDIA + ("语音回复",), search="语音回复", pre=_LOW),
    "provider_tts_settings.trigger_probability": dict(what="TTS 触发概率", path=_MEDIA + ("TTS 触发概率",), search="TTS 触发概率",
                                                      pre=_LOW + "；要先打开「语音回复」"),
    "provider_settings.display_reasoning_text": dict(what="显示思考内容", path=_MSG + ("显示思考内容",), search="显示思考内容", pre=_LOW),
    "provider_settings.streaming_response": dict(what="流式输出", path=_MSG + ("流式输出",), search="流式输出", pre=_LOW),
    "provider_settings.unsupported_streaming_strategy": dict(what="不支持流式回复的平台", path=_MSG + ("不支持流式回复的平台",),
                                                             search="不支持流式回复", pre=_LOW + "；「流式输出」开着才出现"),
    "provider_settings.identifier": dict(what="用户识别", path=_MSG + ("用户识别",), search="用户识别", pre=_LOW),
    "provider_settings.show_tool_use_status": dict(what="输出工具调用信息", path=_MSG + ("输出工具调用信息",), search="输出工具调用信息",
                                                   pre=_LOW),
    "provider_settings.buffer_intermediate_messages": dict(what="合并 Agent 中间消息", path=_MSG + ("合并 Agent 中间消息",),
                                                           search="合并 Agent 中间消息", pre=_LOW + "；「流式输出」关着才出现"),
    "provider_settings.wake_prefix": dict(what="额外唤醒前缀", path=_MSG + ("额外唤醒前缀",), search="额外唤醒前缀",
                                          pre=_LOW + "；跟「平台与消息」里的「唤醒词」不是一回事"),
    "runner": dict(what="执行方式", path=_AI + ("更多操作", "更换执行方式", "内置 AI"), search="", key="agent_runner.runner_type",
                   steps=["左侧「配置文件」→「AI」", "点「AI」标题右边的「⋯」（更多操作）→「更换执行方式」", "选「内置 AI」，勾上确认，点「使用此方式」",
                          ASTR_SAVE],
                   v430=dict(path=_AI + ("更多操作", "切换 Agent Runtime", "内置 AI"), key="agent.runtime",
                             steps=["左侧「配置文件」→「AI」", "点「AI」标题右边的「⋯」（更多操作）→「切换 Agent Runtime」",
                                    "选「内置 AI」，勾上确认，点「使用此方式」", ASTR_SAVE])),
    # ── 配置文件 → 平台与消息 ──
    "platform_settings.locale": dict(what="系统语言", path=None, v430=dict(path=_BASIC + ("系统语言",), search="系统语言")),
    "platform_settings.unique_session": dict(what="隔离对话", path=_BASIC + ("隔离对话",), search="隔离对话"),
    "wake_prefix": dict(what="唤醒词", path=_BASIC + ("唤醒词",), search="唤醒词"),
    "platform_settings.reply_prefix": dict(what="回复前缀", path=_BASIC + ("回复时的文本前缀",), search="回复时的文本前缀",
                                           v430=dict(path=_BASIC + ("更多配置", "回复时的文本前缀"), pre=_MORE30)),
    "platform_settings.reply_with_mention": dict(what="回复时 @", path=_BASIC + ("回复时 @ 发送人",), search="回复时 @ 发送人"),
    "platform_settings.reply_with_quote": dict(what="回复时引用", path=_BASIC + ("回复时引用发送人消息",), search="引用发送人消息"),
    "platform_settings.forward_threshold": dict(what="转发消息的字数阈值", path=_BASIC + ("转发消息的字数阈值",), search="转发消息的字数阈值",
                                                v430=dict(path=_BASIC + ("更多配置", "转发消息的字数阈值"), pre=_MORE30)),
    "platform_settings.empty_mention_waiting": dict(what="只 @ 机器人时等下一句", path=_BASIC + ("只 @ 机器人是否触发等待",),
                                                    search="只 @ 机器人",
                                                    v430=dict(path=_BASIC + ("更多配置", "只 @ 机器人是否触发等待"), pre=_MORE30)),
    "platform_settings.ignore_at_all": dict(what="忽略 @ 全体成员", path=_PLAT_OTHER + ("是否忽略 @ 全体成员事件",), search="全体成员"),
    "platform_settings.no_permission_reply": dict(what="权限不足时回复", path=_PLAT_OTHER + ("用户权限不足时是否回复",), search="用户权限不足"),
    "content_safety": dict(what="内容安全", path=(_CFG, "平台与消息", "内容安全"), search="", pre="「平台与消息」第三张卡片，直接点过去"),
    # ── 配置文件 → 访问控制 ──
    "admins_id": dict(what="管理员 ID", path=_ACL + ("管理员", "管理员 ID"), search="管理员 ID",
                      post="点「选择用户」，搜不到的号点「添加 ID」手加（给机器人私聊发 /sid 能看到自己的 ID）"),
    "platform_settings.enable_id_white_list": dict(what="启用白名单", path=_ACL + ("白名单", "启用白名单"), search="启用白名单"),
    "platform_settings.id_whitelist": dict(what="白名单", path=_ACL + ("白名单", "白名单 ID 列表"), search="白名单 ID 列表"),
    "platform_settings.id_blacklist": dict(
        what="黑名单", path=_RULES29 + ("服务配置", "启用该消息会话来源的消息处理"), hash="/session-management", search="",
        pre="4.29.4 没有黑名单：给那个会话加一条规则，在「服务配置」里取消勾选，再点这一块的「保存」",
        v430=dict(path=_ACL + ("黑名单", "黑名单 ID 列表"), hash="/config", search="黑名单", pre="在「管理员」下面、「白名单」上面")),
    # ── 配置文件 → 插件 ──
    "plugin_set": dict(what="这份配置能用哪些插件", path=(_CFG, "插件"), search="",
                       post="这一节的标题就叫「插件」，列表里每个插件一行，打勾 = 能用"),
    "disabled_plugins": dict(what="禁用的插件", path=_RULES29 + ("插件配置", "禁用的插件"), hash="/session-management", search="",
                             pre="4.29.4 按会话禁用：" + _ROW29 + "；在那条规则的「插件配置」里，改完点这一块的「保存」",
                             v430=dict(path=(_CFG, "插件", "禁用的插件"), hash="/config", pre="禁用过插件才显示这一块")),
    # ── 配置文件 → 扩展功能 ──
    "platform_settings.segmented_reply.enable": dict(what="分段回复", path=_EXT + ("分段回复", "启用分段回复"), search="启用分段回复"),
    "platform_settings.segmented_reply.interval": dict(what="分段间隔", path=_EXT + ("分段回复", "随机间隔时间"), search="随机间隔时间",
                                                       pre="要先打开「启用分段回复」"),
    "provider_ltm_settings.group_icl_enable": dict(what="群聊消息记录注入上下文", path=_GCTX + ("群聊消息记录注入上下文",), search="注入上下文"),
    "provider_ltm_settings.group_message_max_cnt": dict(what="注入几条群聊记录", path=_GCTX + ("注入上下文最大消息数量",),
                                                        search="注入上下文最大消息数量", pre="要先打开「群聊消息记录注入上下文」"),
    "provider_ltm_settings.image_caption": dict(what="自动理解图片", path=_GCTX + ("自动理解图片",), search="自动理解图片",
                                                pre="要先打开「群聊消息记录注入上下文」"),
    "provider_ltm_settings.image_caption_provider_id": dict(what="群聊图片转述模型", path=_GCTX + ("群聊图片转述模型",),
                                                            search="群聊图片转述模型", pre="要先打开「群聊消息记录注入上下文」和「自动理解图片」"),
    "provider_ltm_settings.group_message_history_enable": dict(what="持久化群聊消息记录", path=_GCTX + ("持久化群聊消息记录",),
                                                               search="持久化群聊消息记录"),
    "provider_ltm_settings.active_reply.enable": dict(what="主动回复", path=_GCTX + ("主动回复",), search="主动回复"),
    "provider_ltm_settings.active_reply.possibility_reply": dict(what="主动回复的概率", path=_GCTX + ("回复概率",), search="回复概率",
                                                                 pre="要先打开「主动回复」"),
    "provider_ltm_settings.active_reply.whitelist": dict(what="主动回复白名单", path=_GCTX + ("主动回复白名单",), search="主动回复白名单",
                                                         pre="要先打开「主动回复」"),
    "t2i": dict(what="文本转图像", path=_EXT + ("文本转图像", "文本转图像输出"), search="文本转图像输出"),
    "t2i_word_threshold": dict(what="文本转图像字数阈值", path=_EXT + ("文本转图像", "文本转图像字数阈值"), search="文本转图像字数阈值",
                               pre="要先打开「文本转图像输出」"),
    # ── 系统设置（左侧栏最底下；不在「配置文件」里，那边搜不到）──
    "timezone": dict(what="时区", path=("系统设置", "常规", "基础运行", "时区"), hash="/settings", search="",
                     text="系统设置（左侧栏最底下）→ 常规 → 基础运行 →「时区」",
                     steps=["左侧栏最底下「系统设置」（默认就在「常规」）", "「基础运行」里找到「时区」，填 IANA 时区名（比如 Asia/Shanghai）",
                            "离开输入框就自动保存（这一页没有保存按钮）"]),
    "http_proxy": dict(what="HTTP 代理", path=("系统设置", "网络", "代理与依赖源", "HTTP 代理"), hash="/settings#settings-network",
                       land=2, search="", text="系统设置（左侧栏最底下）→ 网络 → 代理与依赖源 →「HTTP 代理」",
                       steps=["左侧栏最底下「系统设置」→「网络」", "「代理与依赖源」里找到「HTTP 代理」",
                              "离开输入框就自动保存，多半要重启 AstrBot 才生效"]),
    # ── 别的页（不是配置项）──
    "platforms": dict(what="机器人（消息平台）", path=("机器人",), hash="/platforms", search="", pre="新建点「创建机器人」"),
    "providers": dict(what="模型提供商", path=("模型提供商",), hash="/providers", search=""),
    "providers.decision": dict(what="判断模型（决策模型）", path=("模型提供商", "判断"), hash="/providers", search="",
                               post="在「判断」页签左边点「新增」，加一个便宜的模型"),
    "provider.key": dict(what="模型的 API Key", path=("模型提供商", "对话", "那家提供商", "设置", "API Key"), hash="/providers", search="",
                         text="模型提供商 → 那一家 → 设置 →「API Key」",
                         steps=["左侧「模型提供商」（默认在「对话」页签）", "左边点那一家，右边「设置」里改「API Key」", "改完点右上「保存配置」"]),
    "provider.modalities": dict(what="模型能力（能不能看图、用工具）", path=("模型提供商", "对话", "那家提供商", "那个模型", "模型能力"),
                                hash="/providers", search="", text="模型提供商 → 那一家 → 那个模型 →「模型能力」",
                                steps=["左侧「模型提供商」（默认在「对话」页签）", "左边点那一家，再点「已配置的模型」里那个模型那一行（或行末的齿轮）",
                                       "「模型能力」里勾上「图像」「工具使用」，点「保存」"]),
    "provider.custom_body": dict(what="自定义请求体参数（关思考等）", path=("模型提供商", "对话", "那家提供商", "那个模型", "自定义请求体参数"),
                                 hash="/providers", search="", text="模型提供商 → 那一家 → 那个模型 →「自定义请求体参数」",
                                 steps=["左侧「模型提供商」（默认在「对话」页签）", "左边点那一家，再点「已配置的模型」里那个模型那一行（或行末的齿轮）",
                                        "在「自定义请求体参数」里改，点「保存」"]),
    "session": dict(what="按会话的设置", path=("自定义规则",), hash="/session-management", search="",
                    post="新会话点「添加规则」；已有的点行末的铅笔（编辑规则）",
                    v430=dict(path=(_CFG, "管理会话配置映射"), hash="/config?scope=sessions", land=2,
                              pre="直达地址会直接弹出这个弹窗；" + _ROW30)),
    "session.llm": dict(what="这个会话的 AI", path=_RULES29 + ("服务配置", "启用 LLM"), hash="/session-management", search="",
                        pre=_ROW29 + "；改完点这一块的「保存」",
                        v430=dict(path=_MAP30 + ("AI 与对话", "AI 回复"), hash="/config?scope=sessions", land=2, pre=_ROW30)),
    "session.enable": dict(what="这个会话的消息处理", path=_RULES29 + ("服务配置", "启用该消息会话来源的消息处理"), hash="/session-management",
                           search="", pre=_ROW29 + "；取消勾选后点这一块的「保存」",
                           v430=dict(path=_MAP30 + ("会话", "会话启停"), hash="/config?scope=sessions", land=2, pre=_ROW30)),
    "session.plugins": dict(what="这个会话禁用的插件", path=_RULES29 + ("插件配置", "禁用的插件"), hash="/session-management", search="",
                            pre=_ROW29 + "；改完点「插件配置」这一块的「保存」",
                            v430=dict(path=_MAP30 + ("插件", "禁用的插件"), hash="/config?scope=sessions", land=2, pre=_ROW30)),
    "logs": dict(what="日志", path=("数据与日志", "日志"), hash="/data/logs", land=2, search=""),
    "pip": dict(what="装 pip 包（tzdata、pypinyin）", path=("数据与日志", "日志", "安装 Pip 库"), hash="/data/logs", land=2, search="",
                post="弹窗里填包名，点「安装」；装完重载插件（卡片上的刷新图标），不行再重启 AstrBot"),
    "diagnostics": dict(what="导出诊断包", path=("数据与日志", "日志", "导出诊断包"), hash="/data/logs", land=2, search=""),
    "stats": dict(what="统计", path=("数据与日志", "统计"), hash="/data/statistics", land=2, search=""),
    "update": dict(what="升级 AstrBot", path=("选项", "更新 AstrBot"), hash="", search="", text="右上角「⋮ 选项」→「更新 AstrBot」",
                   steps=["点右上角顶栏最右边的「⋮」（选项）", "菜单里点「更新 AstrBot」，再点「更新到最新版本」"]),
    "plugins": dict(what="插件页", path=("插件",), hash="/extension", search=""),
    "market": dict(what="插件市场", path=("插件", "插件市场"), hash="/extension/plugins/market", land=2, search=""),
    "tools": dict(what="函数工具", path=("插件", "管理行为", "函数工具"), hash="/extension/components", land=2, search="",
                  pre="先点「函数工具」切过去，再在「搜索函数工具」框里搜工具名"),
    "persona": dict(what="人格设定", path=("人格设定",), hash="/persona", search=""),
    "cron": dict(what="未来任务", path=("未来任务",), hash="/cron", search=""),
}
ASTR_ALIAS = {
    "agent.config.model.provider_id": "agent_runner.config.model.provider_id",
    "agent.config.model.fallback_provider_ids": "agent_runner.config.model.fallback_provider_ids",
    "agent.config.persona.persona_id": "agent_runner.config.persona.persona_id",
    "agent.config.compression.overflow_strategy": "agent_runner.config.compression.overflow_strategy",
    "agent.config.compression.provider_id": "agent_runner.config.compression.provider_id",
    "agent.config.compression.max_turns": "agent_runner.config.compression.max_turns",
    "agent_runner.runner_type": "runner", "agent.runtime": "runner", "blacklist": "platform_settings.id_blacklist",
}


def astr_ver(ver) -> str:
    """AstrBot 版本 → 位置表用哪一套："4.30"（4.30 及以后）/ "4.29"（4.29.x 及以前）/ ""（读不到：两版都写）"""
    m = re.match(r"\D*(\d+)\.(\d+)", str(ver or ""))
    if not m:
        return ""
    return "4.30" if (int(m.group(1)), int(m.group(2))) >= (4, 30) else "4.29"


def _astr_one(e, which) -> dict:
    """表里一条 → 这一版的 {path, hash, search, pre, text, land, key}；这一版没有 → None"""
    d = {"path": e.get("path"), "hash": e.get("hash", "/config"), "search": e.get("search", ""), "pre": e.get("pre", ""),
         "text": e.get("text", ""), "land": e.get("land", 1), "key": e.get("key", ""), "steps": e.get("steps"),
         "post": e.get("post", "")}
    if which == "4.30" and "v430" in e:
        if e["v430"] is None:
            return None
        if "path" in e["v430"] and "text" not in e["v430"]:
            d["text"] = ""
        if "path" in e["v430"] and "steps" not in e["v430"]:
            d["steps"] = None
        if "path" in e["v430"] and "post" not in e["v430"]:
            d["post"] = ""
        d.update(e["v430"])
    return d if d.get("path") else None


def _arrow(parts) -> str:
    """几段用「→」连起来：「配置文件 → AI → 消息处理 →「流式输出」」（「」开头的不空格，」结尾的后面不空格）"""
    parts = [str(x) for x in parts if str(x or "")]
    if not parts:
        return ""
    out = parts[0]
    for x in parts[1:]:
        out += ("→" if out.endswith("」") else " →") + ("" if x.startswith("「") else " ") + x
    return out


def _path_text(path, text="") -> str:
    """点法 →「配置文件 → AI → 通用设置 → 消息处理 →「流式输出」」（最后一个是项名，加「」）"""
    if text:
        return text
    p = [str(x) for x in path or ()]
    if not p:
        return ""
    if len(p) == 1:
        return f"左侧「{p[0]}」"
    return _arrow(p[:-1] + [f"「{p[-1]}」"])


def _steps(one) -> tuple:
    """这一版的点法 → (nav, steps)：nav = 自己点到直达地址落地的那一处（复制地址就省了这一步）；
    steps = 落地以后还要点的（一层一层点 → 显示前提 →「找到」→ 补充 → 怎么保存）。表里给了 steps 的：第一条当 nav"""
    if one.get("steps"):
        st = list(one["steps"])
        return st[0], st[1:]
    p = list(one.get("path") or ())
    land = max(1, int(one.get("land") or 1))
    out = []
    nav = ""
    if p:
        head = "左侧栏最底下「系统设置」" if p[0] == "系统设置" else f"左侧「{p[0]}」"
        nav = head + "".join(f"→「{x}」" for x in p[1:land])
    mid = p[land:-1] if len(p) > land else []
    if mid:
        out.append("点" + "→".join(f"「{x}」" for x in mid))
    if one.get("pre"):
        out.append(str(one["pre"]))
    if len(p) > land:
        s = f"找到「{p[-1]}」"
        if one.get("search"):
            s += "（也可以" + CONF_SEARCH.format(one["search"]) + "）"
        out.append(s)
    if one.get("post"):
        out.append(str(one["post"]))
    if one.get("hash") == "/config" and len(p) > 2:
        out.append(ASTR_SAVE)
    return nav, out


def astr_where(key, astrbot="") -> dict:
    """AstrBot 自己的设置 / 页面在 WebUI 哪里（体检、README、日志、指令回复、面板都从这里出）→
    {"id", "ver", "key", "what", "text", "hash", "search", "pre", "nav", "steps", "path", "missing"}：
      ver：用的是哪一版的点法（"4.29" / "4.30"；astrbot 读不到 → ""，text 里两版都写，hash / steps 按 4.29.4）；
      text：「配置文件 → AI → 通用设置 → 消息处理 →「流式输出」」（两版不一样又不知道是哪版 →「4.29：…；4.30：…」）；
      hash：直达地址（#/ 后面那截，前面拼 WebUI 地址）；nav：不复制地址、自己点过去的那一步；steps：落地以后还要点的；
      missing：这一版没有这一项。
    key 可以写两版的键名（4.30 的 agent.config.… 认得出）、也可以写表里的地方（platforms / providers.decision / session / logs / pip …）；
    表里没有的 → 退回「配置文件 → 右上搜键名」"""
    k = ASTR_ALIAS.get(str(key or ""), str(key or ""))
    e = ASTR_WHERE.get(k)
    ver = astr_ver(astrbot)
    if e is None:
        return {"id": k, "ver": ver, "key": k, "what": k, "text": f"{_CFG}（{CONF_SEARCH.format(k)}）", "hash": "/config", "search": k,
                "pre": "", "nav": f"左侧「{_CFG}」", "steps": [CONF_SEARCH.format(k), ASTR_SAVE], "path": [_CFG], "missing": False}
    one29, one30 = _astr_one(e, "4.29"), _astr_one(e, "4.30")
    use = (one30 if ver == "4.30" else one29) if ver else (one29 or one30)
    t29 = _path_text(one29["path"], one29["text"]) if one29 else "没有这一项"
    t30 = _path_text(one30["path"], one30["text"]) if one30 else "没有这一项"
    if ver:
        text = (t30 if ver == "4.30" else t29) if use else (f"AstrBot {ver} 没有这一项")
    else:
        text = t29 if t29 == t30 else f"4.29：{t29}；4.30：{t30}"
    if use is None:
        return {"id": k, "ver": ver, "key": "", "what": e.get("what", k), "text": text, "hash": "", "search": "", "pre": "",
                "nav": "", "steps": [], "path": [], "missing": True}
    nav, steps = _steps(use)
    return {"id": k, "ver": ver, "key": use.get("key") or (k if "." in k or k in ("admins_id", "wake_prefix", "timezone", "t2i") else ""),
            "what": e.get("what", k), "text": text, "hash": use.get("hash") or "", "search": use.get("search") or "",
            "pre": use.get("pre") or "", "nav": nav, "steps": steps, "path": list(use.get("path") or ()), "missing": False}


# ── 本插件的配置、插件卡片、面板在哪（统一一种写法；C2：卡片上没有「配置」两个字，齿轮在卡片底部那排图标里）──
GEAR = "插件卡片上的齿轮"
CARD_WHERE = {  # 本插件卡片上的几个按钮（两版 ExtensionCard.vue、zh-CN extension.json 一样）
    "config": ("卡片底部的齿轮（插件配置）", "/extension?open_config={plugin}"),
    "toggle": ("卡片右上的开关（关闭插件 / 打开插件）", "/extension"),
    "reload": ("卡片底部的刷新图标（重载插件）", "/extension"),
    "reinstall": ("卡片底部最右的「⋯」→「重新安装」", "/extension"),
    "view": ("卡片底部的「打开视图」", "/extension"),
    "detail": ("点卡片空白处进详情页（README、更新日志）", "/extension/plugins/{plugin}"),
}


def _short_name(name) -> str:
    """「鱼力max · 群管说了算」→「群管说了算」"""
    s = str(name or "").strip()
    return s.split("·", 1)[1].strip() if "·" in s else s


def card_where(what="config", *, plugin="", name="") -> dict:
    """本插件卡片上的某个按钮 → {"text", "hash", "nav", "steps"}：「左侧「插件」→「鱼力max · X」卡片底部的齿轮（插件配置）」"""
    label, hash_ = CARD_WHERE.get(what) or CARD_WHERE["config"]
    disp = str(name or "").strip() or "本插件"
    text = f"左侧「插件」→「{disp}」{label}" if disp != "本插件" else f"左侧「插件」→ 本插件{label}"
    h = hash_.format(plugin=plugin) if plugin or "{plugin}" not in hash_ else "/extension"
    nav = f"左侧「插件」，找到「{disp}」的卡片（多了就在「搜索插件...」里打字）"
    if what == "config" and plugin:
        return {"text": text, "hash": h, "nav": nav + f"，点{label}", "steps": []}
    return {"text": text, "hash": h, "nav": nav, "steps": [f"点{label}"]}


def panel_where(name, *, plugin="") -> dict:
    """本插件的面板在哪 → {"text": "WebUI 左侧「扩展功能」→「X面板」", "hash": "/plugin-view/<目录名>/panel"}（给 QQ 里的回复、README 用）"""
    short = _short_name(name)
    title = short if short.endswith("面板") else short + "面板"
    text = f"WebUI 左侧「扩展功能」→「{title}」"
    return {"text": text, "hash": f"/plugin-view/{plugin}/panel" if plugin else "", "title": title, "nav": text, "steps": []}


def _schema_node(schema, key):
    """「组.键」/「键」→ (这一项, 它所在的那一层 items, 组节点 / None)；没有 → (None, None, None)"""
    parts = str(key or "").split(".")
    cur, group = schema if isinstance(schema, dict) else {}, None
    for i, p in enumerate(parts):
        node = cur.get(p) if isinstance(cur, dict) else None
        if not isinstance(node, dict):
            return None, None, None
        if i == len(parts) - 1:
            return node, cur, group
        if node.get("type") != "object":
            return None, None, None
        group, cur = node, node.get("items") or {}
    return None, None, None


def _opt_label(node, value) -> str:
    opts, labels = list(node.get("options") or []), list(node.get("labels") or [])
    if value in opts and opts.index(value) < len(labels):
        return str(labels[opts.index(value)])
    return str(value)


def _unlock(cond, items, *, in_group) -> list:
    """condition → 要先做的（「打开「显示高级项」」「打开这一组的「显示高级项」」「打开「X」」「把「X」选成「Y」」）；
    只看同一层（AstrBot 也只在同一层比）"""
    out = []
    for ck, cv in (cond or {}).items():
        if ck == "show_section":
            continue
        if ck == "show_advanced":
            out.append("打开这一组的「显示高级项」" if in_group else "打开「显示高级项」")
            continue
        n = (items or {}).get(ck) if isinstance(items, dict) else None
        label = str((n or {}).get("description") or ck)
        if cv is True:
            out.append(f"打开「{label}」")
        elif cv is False:
            out.append(f"关掉「{label}」")
        else:
            out.append(f"把「{label}」选成「{_opt_label(n or {}, cv)}」")
    return out


def plugin_where(schema, key, *, plugin="", name="") -> dict:
    """本插件的一项配置在哪（9 个插件统一一种写法；分组插件的「还要调别的」、平铺插件的「显示高级项」都写清先点哪个）→
    {"key", "label", "text", "hash", "nav", "steps", "type", "hidden", "missing"}：
      text：「插件卡片上的齿轮 →「规则拿不准时问一次模型（默认关）」（先打开「显示高级项」）」
            分组：「插件卡片上的齿轮 →「还要调别的」选「拉黑庭」→「开启拉黑庭」（先打开这一组的「显示高级项」）」
      hash：/extension?open_config=<插件目录名>（两版都会直接弹出本插件的配置弹窗）
      hidden：invisible 的项（配置页上没有：只能手改 data/config/<插件名>_config.json —— 体检别叫人改这种）"""
    node, items, group = _schema_node(schema, key)
    hash_ = f"/extension?open_config={plugin}" if plugin else "/extension"
    nav = card_where("config", plugin=plugin, name=name)["text"]
    if node is None:
        return {"key": str(key), "label": str(key), "text": f"{GEAR} →「{key}」", "hash": hash_, "nav": nav, "steps": [],
                "type": "", "hidden": False, "missing": True}
    label = str(node.get("description") or str(key).split(".")[-1])
    bits, pre = [GEAR], []
    if group is not None:
        gcond = group.get("condition") or {}
        glabel = str(group.get("description") or "")
        if "show_section" in gcond:
            ss = (schema or {}).get("show_section") or {}
            bits.append(f"「还要调别的」选「{_opt_label(ss, gcond['show_section']) if ss else glabel}」")
        elif glabel:
            bits.append(f"「{glabel}」")
        pre += _unlock({k: v for k, v in gcond.items() if k != "show_section"}, schema, in_group=False)
    pre += _unlock(node.get("condition"), items, in_group=group is not None)
    hidden = bool(node.get("invisible")) or bool(group is not None and group.get("invisible"))
    text = _arrow(bits + [f"「{label}」"])
    if pre:
        merged = [pre[0]] + [b[2:] if b.startswith("打开") and a.startswith("打开") else b for a, b in zip(pre, pre[1:])]
        text += "（先" + "、".join(merged) + "）"
    if hidden:
        text = f"「{label}」不在配置页显示（改过的照样生效；要改只能手改 data/config/{plugin or '<插件名>'}_config.json）"
    steps = [f"先{p}" for p in pre[:3]]
    steps.append(f"找到「{label}」，" + PLUGIN_SAVE)
    if group is not None and "show_section" in (group.get("condition") or {}):
        steps.insert(0, bits[1].replace("」选「", "」下拉里选「"))
    return {"key": str(key), "label": label, "text": text, "hash": "" if hidden else hash_, "nav": "" if hidden else nav,
            "steps": [] if hidden else steps, "type": str(node.get("type") or ""), "hidden": hidden, "missing": False}


def where_of(ref, *, schema=None, plugin="", name="", astrbot="") -> dict:
    """体检项的 ref → 去哪改（dict，至少有 text / hash / steps）：
      plugin:键 / plugin:组.键 → plugin_where；astrbot:键或地方 → astr_where；card:config|toggle|reload|reinstall|view|detail → card_where；
      panel: → 本插件面板；peer:<插件目录名>[/项名] → 别的插件的配置弹窗（open_config）；outside:<一句话> → WebUI 外面（NapCat、数据目录…），
      没有地址。认不出 → {"text": "", "hash": "", "steps": []}"""
    kind, _, rest = str(ref or "").partition(":")
    if kind == "plugin":
        return plugin_where(schema, rest, plugin=plugin, name=name)
    if kind == "astrbot":
        return astr_where(rest, astrbot)
    if kind == "card":
        return card_where(rest or "config", plugin=plugin, name=name)
    if kind == "panel":
        return panel_where(name, plugin=plugin)
    if kind == "peer":
        pdir, _, item_ = rest.partition("/")
        return {"text": "那个插件的配置（它卡片底部的齿轮）" + (f" →「{item_}」" if item_ else ""),
                "hash": f"/extension?open_config={pdir}" if pdir else "/extension",
                "nav": "左侧「插件」→ 那个插件卡片底部的齿轮（插件配置）", "steps": [f"找到「{item_}」，" + PLUGIN_SAVE] if item_ else []}
    if kind == "outside":
        return {"text": f"在 WebUI 外面：{rest}" if rest else "在 WebUI 外面", "hash": "", "nav": rest, "steps": []}
    return {"text": "", "hash": "", "nav": "", "steps": []}


def where_text(ref, *, schema=None, plugin="", name="", astrbot="") -> str:
    """where_of 的那一句话（体检的 where、README、日志、指令回复用）"""
    return str(where_of(ref, schema=schema, plugin=plugin, name=name, astrbot=astrbot).get("text") or "")


def _conf_get(config, key, default=None):
    cur = config
    for p in str(key).split("."):
        try:
            cur = cur.get(p) if callable(getattr(cur, "get", None)) else None
        except Exception:  # noqa: BLE001
            cur = None
        if cur is None:
            return default
    return cur


def _num_text(v) -> str:
    """数字写给人看：1 万以下照写（9999、0.5），再大用 fmt_count（不出现 5 位以上的连续数字）"""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    if abs(x) >= 1e4:
        return fmt_count(x)
    return str(int(x)) if x == int(x) else f"{x:g}"


def _to(t) -> str:
    """「到 21:00」/「到明天 08:00」"""
    t = str(t or "")
    return "到" + (" " if t[:1].isascii() else "") + t


def check_go(item, *, schema=None, plugin="", name="", astrbot="", conf=None, config=None):
    """体检项（check_* 那一套的结构）的「去改」：插件只给 ref（plugin:组.键 / astrbot:键 …），go 从 ref 推 →
      本插件白名单里的项（conf 是 ConfEdit，或者能用 in 判断的键的集合）→ {"kind": "conf", "key", "type", "special", "label",
        "value"（现在的值）, "options", "labels", "min", "max", "step", "where", "hash", "nav", "steps"}：面板就地画控件、调 set_conf；
      别的 → {"kind": "link", "hash", "nav", "steps", "search", "where"}：复制直达地址（hash）+ 落地以后的点法（steps），
        不复制、自己点过去写在 nav（hash 空 = WebUI 外面 / 没有直达地址，只有 nav 和点法）。
    item 带 go_ref 时用它（ref 指着的项不在白名单、又想让面板改另一项时），没有 ref → None"""
    x = item if isinstance(item, dict) else {}
    ref = str(x.get("go_ref") or x.get("ref") or "")
    if not ref:
        return None
    w = where_of(ref, schema=schema, plugin=plugin, name=name, astrbot=astrbot)
    kind, _, key = ref.partition(":")
    allow = conf.allowed(key) if isinstance(conf, ConfEdit) else (key in conf if conf is not None else False)
    if kind == "plugin" and allow and not w.get("hidden") and not w.get("missing"):
        node = _schema_node(schema, key)[0] or {}
        lim = conf.limits(key) if isinstance(conf, ConfEdit) else {}
        cfg = conf.config if isinstance(conf, ConfEdit) and config is None else config
        sl = node.get("slider") if isinstance(node.get("slider"), dict) else {}
        go = {"kind": "conf", "key": key, "type": str(node.get("type") or ""), "special": str(node.get("_special") or ""),
              "label": w.get("label") or key, "value": _conf_get(cfg, key, node.get("default")),
              "where": w.get("text", ""), "hash": w.get("hash", ""), "nav": w.get("nav", ""), "steps": w.get("steps", [])}
        if node.get("options"):
            go["options"], go["labels"] = list(node["options"]), list(node.get("labels") or node["options"])
        for k_ in ("min", "max", "step"):
            v = lim.get(k_, sl.get(k_))
            if v is not None:
                go[k_] = v
        return go
    return {"kind": "link", "hash": w.get("hash", ""), "nav": w.get("nav", ""), "steps": list(w.get("steps") or []),
            "search": w.get("search", ""), "where": w.get("text", "")}


def check_attach(report, *, schema=None, plugin="", name="", astrbot=None, conf=None, config=None, models=None) -> dict:
    """给体检结果的每一项补上 go（已经有 go 的不动）→ 新的 dict（不改原来那份：缓存着的体检结果里没有 go，现在的值每次现读）。
    有「选模型」的控件时带上 models（model_choices 的结果；不给就不带，面板退回只给复制地址）。astrbot 不给就用 report["astrbot"]"""
    r = dict(report if isinstance(report, dict) else {})
    ver = r.get("astrbot", "") if astrbot is None else astrbot
    out, need_models = [], False
    for x in r.get("items") or []:
        if not isinstance(x, dict):
            continue
        y = dict(x)
        if "go" not in y:
            g = check_go(y, schema=schema, plugin=plugin, name=name or r.get("name", ""), astrbot=ver, conf=conf, config=config)
            if g:
                y["go"] = g
        if (y.get("go") or {}).get("special", "").startswith("select_provider"):
            need_models = True
        out.append(y)
    r["items"] = out
    if need_models and models is not None:
        r["models"] = list(models)
    return r


# ── 面板改本插件的配置（Mario 12-01：白名单里的选模型、体检指着的单个开关、每日上限）──
# 两版 self.config.save_config() 都不重载插件（4.29.4 / 4.30 core/config/astrbot_config.py 同一份代码；只有配置弹窗「保存并关闭」
# → config_service.save_plugin_configs → plugin_manager.reload 才重载）。弹窗读的是插件内存里那同一个对象：面板改完以后再打开弹窗，
# 看到的是新值。唯一的坑：弹窗先开着、面板里改、再回弹窗点保存 → 整份旧值盖回去（没有版本比对）—— 所以记下面板改过什么，被盖回去时提示。
CONF_EDIT_DAYS = 7  # 「面板改过的」记多久（过了就不再比）


class ConfEdit:
    """面板就地改本插件配置（只认白名单里的键）：
        ce = fk.ConfEdit(self.config, schema, {"judge_provider_id": {}, "enabled": {}, "judge_daily_max": {"min": 0, "max": 9999}},
                         store=self.store, context=self.context, on_change=lambda r: self._log(...))
        r = ce.set("judge_daily_max", 50)   # → {"ok", "key", "label", "old", "new", "old_text", "new_text", "msg", "undo", "why"}
        ce.overridden()                     # → 面板改过、现在配置里又不是那个值了（多半被开着的配置弹窗盖回去）的那几项
    allow：键（平铺「键」/ 分组「组.键」）的列表，或者 {键: {"min", "max"}}（数字的范围；不给就用 schema 的 slider）。
    只改 bool / int / float / string（带 options 的要在 options 里；select_provider 要是现有的模型 id 或者空）；list、号码名单、
    AstrBot 自己的设置一律不在这改。改完 save_config()，写不成就把内存里的值改回去、回一句人话。"""

    def __init__(self, config, schema, allow, *, store=None, section="panel_conf", context=None, on_change=None, clock=None):
        self.config = config
        self.schema = schema if isinstance(schema, dict) else {}
        self.allow = {str(k): dict(v or {}) for k, v in allow.items()} if isinstance(allow, dict) else {str(k): {} for k in (allow or ())}
        self.store = store
        self.section = section
        self.context = context
        self.on_change = on_change
        self.clock = clock or time.time

    def allowed(self, key) -> bool:
        k = str(key or "")
        node = _schema_node(self.schema, k)[0]
        return k in self.allow and isinstance(node, dict) and node.get("type") in ("bool", "int", "float", "string")

    def limits(self, key) -> dict:
        node = _schema_node(self.schema, key)[0] or {}
        sl = node.get("slider") if isinstance(node.get("slider"), dict) else {}
        out = {k: sl[k] for k in ("min", "max", "step") if isinstance(sl.get(k), (int, float))}
        out.update({k: v for k, v in self.allow.get(str(key), {}).items() if k in ("min", "max", "step")})
        return out

    def label(self, key) -> str:
        node = _schema_node(self.schema, key)[0] or {}
        return str(node.get("description") or str(key).split(".")[-1])

    def get(self, key):
        node = _schema_node(self.schema, key)[0] or {}
        return _conf_get(self.config, key, node.get("default"))

    def text(self, key, value) -> str:
        """值写给人看：开 / 关、下拉的中文、模型 id（空 →「不选（用默认）」）、数字"""
        node = _schema_node(self.schema, key)[0] or {}
        t = node.get("type")
        if t == "bool":
            return "开" if value is True else "关" if value is False else str(value)
        if node.get("options"):
            return _opt_label(node, value)
        if str(node.get("_special") or "").startswith("select_provider"):
            return clip(value, 40) if str(value or "").strip() else "不选（用默认）"
        if t in ("int", "float") and isinstance(value, (int, float)) and not isinstance(value, bool):
            return _num_text(value)
        return clip(value, 40)

    def check(self, key, value) -> tuple:
        """→ (True, 规整好的值) / (False, 一句人话)"""
        k = str(key or "")
        if not self.allowed(k):
            return False, "这一项不能在面板里改：去插件配置里改（插件卡片上的齿轮）"
        node = _schema_node(self.schema, k)[0]
        t, lim = node.get("type"), self.limits(k)
        if t == "bool":
            if not isinstance(value, bool):
                return False, "要选开或关"
            return True, value
        if t in ("int", "float"):
            if isinstance(value, bool) or value is None or (isinstance(value, str) and not value.strip()):
                return False, "要填一个数"
            try:
                v = float(value)
            except (TypeError, ValueError):
                return False, "要填一个数"
            if v != v or v in (float("inf"), float("-inf")):
                return False, "要填一个数"
            if t == "int":
                if v != int(v):
                    return False, "要填整数"
                v = int(v)
            lo, hi = lim.get("min"), lim.get("max")
            if (lo is not None and v < lo) or (hi is not None and v > hi):
                rng = f"{_num_text(lo) if lo is not None else '…'}～{_num_text(hi) if hi is not None else '…'}"
                return False, f"要在 {rng} 之间"
            return True, v
        if not isinstance(value, str):
            return False, "要选一项"
        v = value.strip()
        if node.get("options") and v not in node["options"]:
            return False, "不是能选的那几样"
        if str(node.get("_special") or "").startswith("select_provider") and v:
            if self.context is not None and not provider_exists(self.context, v):
                return False, f"找不到模型「{clip(v, 24)}」：刷新一下页面再选"
        if len(v) > 200:
            return False, "太长了"
        return True, v

    def _records(self) -> dict:
        if self.store is None:
            self._mem = getattr(self, "_mem", {})
            return self._mem
        d = self.store.data.get(self.section)
        if not isinstance(d, dict):
            d = self.store.data[self.section] = {}
        return d

    def set(self, key, value, *, now=None) -> dict:
        """改一项 → {"ok", "key", "label", "old", "new", "old_text", "new_text", "msg", "undo", "why"}。
        改成跟现在一样的 → ok，msg「本来就是…」，不写盘。写盘失败（save_config 抛错）→ 内存里改回去，ok=False"""
        k = str(key or "")
        ok, v = self.check(k, value)
        if not ok:
            return {"ok": False, "key": k, "why": v, "msg": v}
        old, lab = self.get(k), self.label(k)
        base = {"key": k, "label": lab, "old": old, "new": v, "old_text": self.text(k, old), "new_text": self.text(k, v)}
        if old == v and type(old) is type(v):
            nt = base["new_text"]
            sp = " " if nt[:1].isascii() else ""
            return dict(base, ok=True, msg=f"「{lab}」本来就是{sp}{nt}，没改。", undo=None, why="")
        parts = k.split(".")
        holder, had = self.config, False
        try:
            for p in parts[:-1]:
                nxt = holder.get(p)
                if not isinstance(nxt, dict):
                    nxt = {}
                    holder[p] = nxt
                holder = nxt
            had = parts[-1] in holder
            holder[parts[-1]] = v
            save = getattr(self.config, "save_config", None)
            if callable(save):
                save()
        except Exception as e:  # noqa: BLE001  写不成：内存里改回去
            try:
                if had:
                    holder[parts[-1]] = old
                else:
                    holder.pop(parts[-1], None)
            except Exception:  # noqa: BLE001
                pass
            why = f"没存上（{type(e).__name__}）：去插件配置里改"
            return dict(base, ok=False, msg=why, undo=None, why=why)
        t = float(self.clock() if now is None else now)
        self._records()[k] = {"v": v, "old": old, "at": t}
        if self.store is not None:
            self.store.mark()
        msg = (f"改好了：「{lab}」{base['old_text']} → {base['new_text']}，马上生效（不用重载插件）。"
               "另一个标签页里还开着本插件的配置弹窗的话，先关掉、别点保存（会把这里改的盖回去）。")
        r = dict(base, ok=True, msg=msg, undo={"op": "set_conf", "key": k, "value": old}, why="")
        if callable(self.on_change):
            try:
                self.on_change(r)
            except Exception:  # noqa: BLE001
                pass
        return r

    def overridden(self, now=None) -> list:
        """面板改过、现在配置里又不是那个值了（多半是配置弹窗先开着、后来点了保存，把面板改的盖回去）→
        [{"key", "label", "want", "want_text", "now", "now_text", "at"}]；超过 CONF_EDIT_DAYS 天的不再比（顺手清掉）"""
        t = float(self.clock() if now is None else now)
        rec, out = self._records(), []
        for k in list(rec):
            r = rec.get(k)
            if not isinstance(r, dict) or t - float(r.get("at") or 0) > CONF_EDIT_DAYS * 24 * 3600 or k not in self.allow:
                rec.pop(k, None)
                if self.store is not None:
                    self.store.mark()
                continue
            cur = self.get(k)
            if cur != r.get("v"):
                out.append({"key": k, "label": self.label(k), "want": r.get("v"), "want_text": self.text(k, r.get("v")),
                            "now": cur, "now_text": self.text(k, cur), "at": int(float(r.get("at") or 0))})
        return out

    def ack(self, key) -> bool:
        """「知道了」：不再提示这一项被盖回去 → 有没有这条记录"""
        hit = self._records().pop(str(key or ""), None) is not None
        if hit and self.store is not None:
            self.store.mark()
        return hit


def model_choices(context, *, value="") -> list:
    """选模型下拉的数据：AstrBot 现有的对话类模型 → [{"id", "model", "image", "tools", "chat", "missing"}]：
      image / tools：模型能力里勾了「图像」/「工具使用」（True / False；模型能力是空的老配置 → None =「没标」，AstrBot 当它都能）；
      chat：这是 AstrBot 默认的对话模型（往往最贵）；missing：value 给的那个 id 现在找不到（列在最后，让人看得出要重选）。
    get_all_providers：4.29.4 core/star/context.py:487 | 4.30 :505；modalities：provider_config["modalities"]（两版
    core/provider/modalities.py 认 "image" / "tool_use"）"""
    try:
        provs = list(context.get_all_providers() or [])
    except Exception:  # noqa: BLE001
        provs = []
    chat = ""
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            cur = context.get_using_provider()
        chat = str(_g(_g(cur, "meta", lambda: None)(), "id", "") or "") if cur is not None else ""
    except Exception:  # noqa: BLE001
        chat = ""
    out, seen = [], set()
    for p in provs:
        cfg = _g(p, "provider_config", None)
        cfg = cfg if _is_map(cfg) else {}
        pid = str(cfg.get("id") or "")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        mods = cfg.get("modalities", None)
        known = isinstance(mods, list) and bool(mods)
        try:
            model = str(p.get_model() or "")
        except Exception:  # noqa: BLE001
            model = str(cfg.get("model") or "")
        out.append({"id": pid, "model": clip(model, 40), "image": ("image" in mods) if known else None,
                    "tools": ("tool_use" in mods) if known else None, "chat": bool(chat) and pid == chat, "missing": False})
    v = str(value or "").strip()
    if v and v not in seen:
        out.append({"id": v, "model": "", "image": None, "tools": None, "chat": False, "missing": True})
    return out


# ── 「这一阵」：面板设的临时设置，到点自己恢复（统一做法十一.3）──
HOLD_MIN_H, HOLD_MAX_H = 0.5, 72.0
HOLD_SCOPE = {"*": "所有群", "p": "私聊"}


def next_morning(clock=None, hour=8, now=None) -> float:
    """「到明早 8 点」：按 AstrBot 的时区（clock 不给 = 北京时间），现在还没到 hour 点 → 今天的 hour 点，过了 → 明天的"""
    ck = clock if clock is not None else Clock()
    t = time.time() if now is None else float(now)
    d = ck.now(t)
    m = d.replace(hour=int(hour), minute=0, second=0, microsecond=0)
    if m <= d:
        m += timedelta(days=1)
    return m.timestamp()


def until_text(ts, now=None, clock=None) -> str:
    """到点时间写给人看（按 AstrBot 的时区）：今天 →「21:00」；明天 →「明天 08:00」；再往后 →「12-03 08:00」"""
    ck = clock if clock is not None else Clock()
    t = time.time() if now is None else float(now)
    a, b = ck.now(float(ts)), ck.now(t)
    days = (a.date() - b.date()).days
    if days <= 0:
        return a.strftime("%H:%M")
    if days == 1:
        return "明天 " + a.strftime("%H:%M")
    return a.strftime("%m-%d %H:%M")


def left_text(sec) -> str:
    """还剩多久：「1 小时 5 分」「40 分」「不到 1 分」（跟面板 P.until 同一个写法）"""
    s = max(0, int(sec or 0))
    if s < 60:
        return "不到 1 分"
    h, m = divmod(s // 60, 60)
    if h and m:
        return f"{h} 小时 {m} 分"
    return f"{h} 小时" if h else f"{m} 分"


def _ww(where, what) -> str:
    """「所有群安静」「私聊先别记」「群#k3fa 先不看图」：编号后面空一格"""
    w, t = str(where or ""), str(what or "")
    return (w + " " + t) if w and w[-1:].isascii() else (w + t)


class Holds:
    """「这一阵」：面板设的临时设置（先不看图 N 小时、所有群安静到明早 8 点……），到点自己恢复。建在 Expiring 上，存进插件自己的 JsonStore 一节：
        self.holds = fk.Holds(self.store, kinds={"no_look": "先不看图"}, clock=self._clock, on_change=self._hold_log)
        h = self.holds.add("no_look", "*", hours=2, show="所有群")   # 设：{"ok", "id", "msg", "hold", "undo"}
        self.holds.active("no_look", gkey)                          # 拦截处问：这个群（或者「所有群」*）有没有 → 那一条 / None
        self.holds.why("no_look", gkey)                             # 拦截原因：「面板设了所有群先不看图（到 16:00）」
        self.holds.undo(hid)                                        # 撤销
        self.holds.view()                                           # 面板：{"rows": [...], "n"}（每行带 undo: {op: "unhold", id}）
        self.holds.text()                                           # /x 状态 第一行：「临时 1 条：所有群先不看图（到 16:00）」
    群键（gk）由插件定：「*」= 所有群，「p」= 私聊，单个群用插件自己的存档键（masker.key，存档里不放原号）；aiguard 那种「人 + 群」
    写成「u:…@g:…」。active / why 默认顺带认「*」（star=False 不认）。同一种、同一个群键只有一条，再设 = 换掉（到点时间按新的）。
    时长夹到 min_h～max_h 小时（默认 0.5～72）；until="morning" = 到明早 8 点（按 AstrBot 时区，也夹在范围里）。
    到点懒失效：读的时候（active / view / text / why / sweep）顺手清掉，重启照算（存的是绝对时间）。
    on_change(event, hold)：event = "add" / "undo" / "expire"，插件拿去记一行打码的日志（hold 里只有 ref / 显示用的编号，没有原号）"""

    def __init__(self, store=None, *, section="holds", kinds=None, clock=None, on_change=None, min_h=HOLD_MIN_H, max_h=HOLD_MAX_H):
        self.store = store
        self.section = section
        self.kinds = dict(kinds or {})
        self.clock = clock
        self.on_change = on_change
        self.min_h, self.max_h = float(min_h), float(max_h)
        data = store.data.get(section) if store is not None and isinstance(getattr(store, "data", None), dict) else None
        self.exp = Expiring(data if isinstance(data, dict) else {}, now=0)

    @staticmethod
    def hid(kind, gk="*") -> str:
        return f"{kind}|{gk or '*'}"

    def _save(self) -> None:
        if self.store is not None:
            self.store.data[self.section] = self.exp.dump()
            self.store.mark()

    def _emit(self, event, h) -> None:
        if callable(self.on_change):
            try:
                self.on_change(event, dict(h))
            except Exception:  # noqa: BLE001  记日志出错不能影响设 / 撤
                pass

    def span(self, hours=None, until=None, now=None, *, min_h=None, max_h=None) -> tuple:
        """要设多久 → (秒, '' / 「按最长 72 小时截了」这种说明, 看不懂时的那句话 / '')"""
        t = time.time() if now is None else float(now)
        lo = float(self.min_h if min_h is None else min_h) * 3600
        hi = float(self.max_h if max_h is None else max_h) * 3600
        if until == "morning":
            sec = next_morning(self.clock, 8, t) - t
        elif until is not None and str(until).strip():
            try:
                sec = float(until) - t
            except (TypeError, ValueError):
                return 0, "", "到几点看不懂"
        else:
            if isinstance(hours, bool) or hours is None or (isinstance(hours, str) and not hours.strip()):
                return 0, "", "要选多久"
            try:
                sec = float(hours) * 3600
            except (TypeError, ValueError):
                return 0, "", "时长看不懂：写小时数（比如 2）"
            if sec != sec:
                return 0, "", "时长看不懂：写小时数（比如 2）"
        if sec <= 0:
            return 0, "", "时长要大于 0"
        if sec < lo:
            return lo, f"最短 {left_text(lo)}", ""
        if sec > hi:
            return hi, f"按最长 {left_text(hi)}截了", ""
        return sec, "", ""

    def add(self, kind, gk="*", *, hours=None, until=None, show="", by="面板", what=None, now=None, min_h=None, max_h=None) -> dict:
        """设一条 → {"ok", "id", "hold", "msg", "undo", "why"}；kind 不在 kinds 里 / 时长看不懂 → ok=False"""
        t = time.time() if now is None else float(now)
        kind, gk = str(kind or ""), str(gk or "*")
        if self.kinds and kind not in self.kinds:
            return {"ok": False, "why": "不认识的操作", "msg": "不认识的操作"}
        sec, note, bad = self.span(hours, until, t, min_h=min_h, max_h=max_h)
        if bad:
            return {"ok": False, "why": bad, "msg": bad}
        hid = self.hid(kind, gk)
        old = self._get(hid, t)
        h = {"kind": kind, "gk": gk, "show": str(show or HOLD_SCOPE.get(gk) or gk)[:40], "what": str(what or self.kinds.get(kind) or kind)[:40],
             "at": t, "by": str(by or "面板")[:24]}
        self.exp.put(hid, h, until=t + sec)
        self._save()
        row = self._row(hid, t)
        self._emit("add", row)
        msg = (f"好了：{_ww(row['where'], row['what'])}，{_to(row['until_text'])}（{left_text(sec)}）自己恢复" + (f"，{note}" if note else "")
               + ("（换掉了原来那条）" if old else "") + "。")
        return {"ok": True, "id": hid, "hold": row, "msg": msg, "undo": {"op": "unhold", "id": hid}, "why": ""}

    def _get(self, hid, now):
        e = self.exp.d.get(str(hid))
        if not e or "v" not in e or not isinstance(e.get("v"), dict):
            return None
        return e if float(e.get("until") or 0) > now else None

    def undo(self, hid, *, now=None, by="面板") -> dict:
        """撤销一条 → {"ok", "msg", "hold"}；已经没了（到点了 / 撤过了）→ ok=True、msg 照实说"""
        t = time.time() if now is None else float(now)
        self.sweep(t)
        e = self._get(str(hid or ""), t)
        if e is None:
            return {"ok": True, "msg": "那一条已经没了（到点了，或者撤过了）。", "hold": None}
        row = self._row(str(hid), t)
        self.exp.drop(str(hid))
        self._save()
        row["undone_by"] = str(by or "面板")
        self._emit("undo", row)
        return {"ok": True, "msg": f"撤销了：{_ww(row['where'], row['what'])}（原来{_to(row['until_text'])}）。", "hold": row}

    def sweep(self, now=None) -> list:
        """到点的清掉（每条记一次 expire）→ 清掉的那几条"""
        t = time.time() if now is None else float(now)
        gone = []
        for hid in list(self.exp.d):
            e = self.exp.d.get(hid) or {}
            if "v" in e and isinstance(e.get("v"), dict) and float(e.get("until") or 0) <= t:
                gone.append(self._row(hid, t, expired=True))
                self.exp.drop(hid)
            elif "v" in e and not isinstance(e.get("v"), dict):
                self.exp.drop(hid)
        if gone:
            self._save()
            for g in gone:
                self._emit("expire", g)
        return gone

    def _row(self, hid, now, expired=False) -> dict:
        e = self.exp.d.get(hid) or {}
        v = dict(e.get("v") or {})
        u = float(e.get("until") or 0)
        gk = str(v.get("gk") or "*")
        show = str(v.get("show") or HOLD_SCOPE.get(gk) or gk)
        return {"id": hid, "kind": v.get("kind", ""), "what": v.get("what", ""), "gk": gk, "show": show,
                "where": "所有群" if gk == "*" else show, "until": int(u), "until_text": until_text(u, now, self.clock),
                "left": 0 if expired else max(0, int(u - now)), "by": v.get("by", ""), "at": int(float(v.get("at") or 0)),
                "undo": {"op": "unhold", "id": hid}}

    def active(self, kind, *gks, star=True, now=None):
        """这几个群键（再加「*」，star=False 不加）里有没有这一种临时设置 → 最晚到点的那一条（view 里那一行的写法）/ None"""
        t = time.time() if now is None else float(now)
        self.sweep(t)
        keys = [str(g) for g in gks if str(g or "")] + (["*"] if star else [])
        hits = [self._row(self.hid(kind, g), t) for g in dict.fromkeys(keys) if self._get(self.hid(kind, g), t)]
        return max(hits, key=lambda r: r["until"]) if hits else None

    def rows(self, now=None) -> list:
        t = time.time() if now is None else float(now)
        self.sweep(t)
        rows = [self._row(h, t) for h in list(self.exp.d) if self._get(h, t)]
        return sorted(rows, key=lambda r: (r["until"], r["id"]))

    def view(self, now=None) -> dict:
        """面板「这一阵」块要的：{"rows": [{"id", "kind", "what", "where", "show", "gk", "until", "until_text", "left", "by", "at",
        "undo": {"op": "unhold", "id"}}], "n"}（gk 是插件自己的存档键 / * / p，不是原号）"""
        rows = self.rows(now)
        return {"rows": rows, "n": len(rows)}

    def text(self, now=None, limit=3) -> str:
        """/x 状态 第一行用：「临时 2 条：所有群安静（到 21:00）；群#k3fa 先不看图（到明天 08:00）」；没有 → ''"""
        rows = self.rows(now)
        if not rows:
            return ""
        bits = [f"{_ww(r['where'], r['what'])}（{_to(r['until_text'])}）" for r in rows[: max(1, int(limit))]]
        return f"临时 {len(rows)} 条：" + "；".join(bits) + ("……" if len(rows) > limit else "")

    def why(self, kind, *gks, star=True, now=None) -> str:
        """拦截处的原因句：「面板设了先不看图（到 16:00）」/「面板设了所有群先不看图（到 16:00）」；没有 → ''"""
        h = self.active(kind, *gks, star=star, now=now)
        if not h:
            return ""
        where = "所有群" if h["gk"] == "*" else ("私聊" if h["gk"] == "p" else "")
        return f"{h['by'] or '面板'}设了{where}{h['what']}（{_to(h['until_text'])}）"


def mask_group(name) -> str:
    """群名打码（面板默认）：前 2 个字 + …（不超过 2 个字的留 1 个字）；没有 → ''"""
    s = _WS.sub("", str(name or ""))
    s = "".join(ch for ch in s if ch.isprintable())
    if not s:
        return ""
    return scrub_digits(s[: 2 if len(s) > 2 else 1]) + "…"


class SeenGroups:
    """见过的群（「这一阵」选群下拉用，重启以后不再是空的）：最多 cap 个，新见的 / 最近说过话的在前。
    原号和群名只存在插件自己的数据目录（JsonStore 的一节）；给面板的 view() 只有 ref（masker.ref，按钮带回来用 from_ref 认）、
    打码的编号和打码的群名。gap 秒内同一个群再见到不写盘（不是每条消息都标脏）。
        self.seen = fk.SeenGroups(self.store, self.masker)
        self.seen.saw(group_id, group_name)       # 群里来消息时
        self.seen.view()                          # → [{"ref", "show", "name"}]（full=True 时另加 raw_id / raw_name）
        self.seen.from_ref(ref)                   # 面板带回来的 ref → 原来的群键（认不出 → None）
    群键不是裸群号的（群管说了算存的是「平台:群号」）：kind 给自己面板用的 ref 前缀，show 给一个 群键 →「群#xxxx」的函数，
    跟面板别处的编号对得上（默认 masker.gid(群键)）。view() 给的 ref 是 masker.key 的写法（不登记进 Masker 的 ref 表，
    不挤掉别的；按钮带回来用 from_ref 认）。lazy=True：只改存档里那一份、不标脏（插件自己有常写的东西时用：新群一来不整份重写，
    跟着下一次写盘一起写）"""

    def __init__(self, store=None, masker=None, *, section="seen_groups", cap=50, kind="g", gap=3600.0, show=None, lazy=False):
        self.store = store
        self.masker = masker
        self.show = show
        self.lazy = bool(lazy)
        self.section = section
        self.cap = int(cap)
        self.kind = str(kind)
        self.gap = float(gap)
        data = store.data.get(section) if store is not None and isinstance(getattr(store, "data", None), dict) else None
        self._list = [x for x in (data or []) if isinstance(x, dict) and norm_id(x.get("id"))][: self.cap] if isinstance(data, list) else []

    def _save(self) -> None:
        if self.store is not None:
            self.store.data[self.section] = self._list
            if not self.lazy:
                self.store.mark()

    def saw(self, gid, name="", now=None) -> bool:
        """见到一个群（gid：插件自己的群键，原号也行）→ 这次写没写（新群、改了名、上次见是 gap 秒以前）"""
        g = norm_id(gid)
        if not g:
            return False
        t = time.time() if now is None else float(now)
        nm = _WS.sub(" ", str(name or "")).strip()[:60]
        for i, x in enumerate(self._list):
            if norm_id(x.get("id")) == g:
                if (nm and nm != x.get("name")) or t - float(x.get("t") or 0) >= self.gap:
                    x.update(t=t, **({"name": nm} if nm else {}))
                    self._list.insert(0, self._list.pop(i))
                    self._save()
                    return True
                return False
        self._list.insert(0, {"id": g, "name": nm, "t": t})
        del self._list[self.cap:]
        self._save()
        return True

    def keys(self) -> list:
        return [norm_id(x.get("id")) for x in self._list]

    def view(self, *, full=False) -> list:
        out = []
        for x in self._list:
            g = norm_id(x.get("id"))
            ref = self.masker.key(self.kind, g) if self.masker is not None else ""
            try:
                show = self.show(g) if callable(self.show) else (self.masker.gid(g) if self.masker is not None else "群#?")
            except Exception:  # noqa: BLE001
                show = "群#?"
            row = {"ref": ref, "show": show, "name": mask_group(x.get("name"))}
            if full:
                row.update(raw_id=g, raw_name=str(x.get("name") or ""))
            out.append(row)
        return out

    def from_ref(self, ref):
        r = str(ref or "")
        if not r or self.masker is None:
            return None
        v = self.masker.reveal(r)
        if v is not None and v in self.keys():
            return v
        return next((g for g in self.keys() if self.masker.key(self.kind, g) == r), None)

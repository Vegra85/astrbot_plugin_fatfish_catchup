# -*- coding: utf-8 -*-
"""单独装时的补位 + 两个可选的小功能（B7：catchup-C5 / C6 / 21）。纯逻辑，不依赖 AstrBot；调接口、发消息由 main.py 做。

一 自己查禁言（没装群管说了算时；装了它以它为准）：群里补之前问一次 NapCat ——
   get_group_member_info（查它自己）的禁言到期时间、get_group_info 的全员禁言；几种字段名都认，查不到 / 出错当没禁言；结果缓存 5 分钟。
   禁言中 → 这几条先放进延后队列（原因「被禁言（到 14:30）」/「被禁言（全员禁言）」），解了再补（仍按原消息的时间算过期）
二 没补的贴个表情（react_skipped，默认关）：只对「太久以前」「一次最多补几个对话（多的没补）」这两类，每个对话在他最后一条找它的消息上
   贴一个表情（NapCat 的 set_msg_emoji_like）；不 @、不发消息、不调模型。别家 AI、指令、不补的号、被静音 / 被禁言的群不贴；
   接口报错这次就不贴了、这次运行里也不再试；每天最多 REACT_DAILY 个（落盘）
三 掉线后私聊告诉管理员（notify_admin，默认关）：重启 / 断线那次掉线满 NOTIFY_GAP 秒、或者有没补的 → 私聊 admins_id 里每个数字 QQ 一条
   固定格式的摘要（掉线多久、补了几个对话、各类没补的条数；打码、不带原话）；NOTIFY_EVERY 秒最多 1 条、每天最多 NOTIFY_DAILY 条（落盘）
每天的次数（DailyQuota）存在 state.json 的 quota 那一节（一直没用过的存档不多出这个键）；先占名额再做，做不成退回（不扣）。
"""

import time

from .caps import GATE_AI, GATE_BLACK, GATE_OFF, GATE_STOP, GATE_WHITE
from .pick import OLD_WHY, RECALL_WHY, RESET_WHY, SKIP_WHY

BAN_TTL = 300  # 查过的禁言状态缓存这么久
BAN_CACHE_MAX = 500
REACT_EMOJI = "289"  # 贴哪个表情：QQ 系统表情 id 289（同类插件拿它表示「看到了 / 收到了」）；不是 NapCat 的话接口会报错 → 这次运行不再试
REACT_DAILY = 30
MAXCONV_WHY = "一次最多补几个对话（多的没补）"  # 跟 main.py _queue 记的一样
REACT_WHYS = (OLD_WHY, MAXCONV_WHY)  # 只对这两类没补的贴
NOTIFY_GAP = 600  # 掉线满这么久才说（有没补的另算）
NOTIFY_EVERY = 1800  # 最多隔这么久说一次
NOTIFY_DAILY = 10
NOTIFY_KINDS = ("restart", "napcat")
NOTIFY_WAIT = 10.0  # 发一条最多等这么久
# 这几种「没补」不用告诉管理员：本来就该这样（已经回过了、补过了、指令、撤回、别家 AI、配置里不补的、会话开关关着的）
BENIGN = ("补过了", "它后来回过了", "两条路都捡到了（只补一次）", "指令（不补）", RECALL_WHY, RESET_WHY, "别人家的 AI", SKIP_WHY,
          GATE_OFF, GATE_AI, GATE_BLACK, GATE_WHITE, GATE_STOP)

# 禁言到期时间：OneBot 标准 shut_up_timestamp；别的协议端 shut_up_time / shutUpTime…（大数 = 到期的时间戳，小的正数 = 还剩几秒）
MEMBER_KEYS = ("shut_up_timestamp", "shut_up_time", "shutUpTimestamp", "shutUpTime", "shut_up_until", "mute_until", "ban_until",
               "mute_time")
# 全员禁言：NapCat group_all_shut（0 = 没有）；别的写法
GROUP_KEYS = ("group_all_shut", "shutup_all", "shut_up_all", "is_whole_ban", "whole_ban", "all_shut", "mute_all", "is_mute_all")


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _data(x):
    """接口回的东西：有的协议端整个包在 data 里"""
    if isinstance(x, dict) and isinstance(x.get("data"), dict) and not any(k in x for k in MEMBER_KEYS + GROUP_KEYS + ("role",)):
        return x["data"]
    return x if isinstance(x, dict) else {}


def _truthy(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    s = str(v or "").strip().lower()
    if s in ("true", "yes", "on"):
        return True
    try:
        return float(s) != 0
    except ValueError:
        return False


def member_mute_until(info, now=None):
    """get_group_member_info（查它自己）→ 禁言到几点（时间戳）/ 0.0（没禁言、认不出）。
    值大于 1e9 当到期时间戳（大于 1e12 的当毫秒）；小的正数当还剩几秒"""
    now = time.time() if now is None else float(now)
    d = _data(info)
    for k in MEMBER_KEYS:
        if k not in d:
            continue
        v = _f(d.get(k))
        if v <= 0:
            continue
        if v > 1e12:
            v = v / 1000.0
        until = v if v > 1e9 else now + v
        if until > now:
            return until
    return 0.0


def member_role(info):
    return str(_data(info).get("role") or "")


def group_all_muted(info):
    """get_group_info → 开着全员禁言没有（认不出 = 没有）"""
    d = _data(info)
    return any(_truthy(d.get(k)) for k in GROUP_KEYS if k in d)


def mute_state(member=None, group=None, now=None):
    """两样接口的结果 → {"until": 到几点 / 0, "all": 全员禁言（它是群主 / 管理员时不算）}；拿不到的给 None"""
    until = member_mute_until(member, now) if member is not None else 0.0
    role = member_role(member) if member is not None else ""
    whole = bool(group is not None and group_all_muted(group) and role not in ("owner", "admin"))
    return {"until": until, "all": whole}


def mute_why(st, hhmm=None, now=None):
    """禁言状态 → 延后的原因 / ''（没禁言；到期时间已经过了的也算没有：状态是缓存的）。
    hhmm(时间戳) → 「14:30」（main.py 按 AstrBot 的时区给）"""
    st = st if isinstance(st, dict) else {}
    now = time.time() if now is None else float(now)
    until = _f(st.get("until"))
    if until > now:
        try:
            when = hhmm(until) if hhmm is not None else time.strftime("%H:%M", time.localtime(until))
        except Exception:  # noqa: BLE001
            when = "?"
        return f"被禁言（到 {when}）"
    if st.get("all"):
        return "被禁言（全员禁言）"
    return ""


def admin_ids(v):
    """AstrBot 的 admins_id → 里面的数字 QQ（默认的「astrbot」、写错的不要；去重、保持顺序）"""
    out = []
    for x in (v if isinstance(v, (list, tuple)) else [v] if v else []):
        s = str(x if x is not None else "").strip()
        if s.isdigit() and s not in out:
            out.append(s)
    return out


def missed(skipped):
    """一次补回的「没补」→ 要告诉管理员的那几类 {原因: 条数}（BENIGN 那几种不算；群管说了算这类兄弟插件给的原因算）"""
    out = {}
    for k, v in (skipped or {}).items() if isinstance(skipped, dict) else ():
        if str(k) in BENIGN:
            continue
        try:
            n = int(v)
        except (TypeError, ValueError):
            continue
        if n > 0:
            out[str(k)] = n
    return out


def _notes_left(notes):
    """掉线记录里的备注（{"scene", "peer", "what"}）→ 要告诉管理员的（「拿不到聊天记录」「QQ 没连上」这类；会话开关那几种不算）"""
    out = []
    for x in notes or ():
        what = str((x.get("what") if isinstance(x, dict) else x) or "").strip()
        if what and what not in BENIGN:
            out.append(what)
    return out


def notify_due(kind, span, skipped=None, deferred=None, notes=None, gap=NOTIFY_GAP):
    """要不要私聊告诉管理员：重启 / 断线那次 → 掉线满 gap 秒，或者有没补的（不算 BENIGN 那几种）、有延后的、
    有「拿不到聊天记录」这类备注（会话开关关着那几种不算）"""
    if kind not in NOTIFY_KINDS:
        return False
    return _f(span) >= gap or bool(missed(skipped)) or bool(deferred) or bool(_notes_left(notes))


class DailyQuota:
    """不调模型的几样动作（贴表情、私聊通知管理员）每天的次数 + 上次做的时间（存进 state.json 的 quota 那一节）。
    先占名额再做（reserve），做不成退回（refund：不扣、上次的时间也退回去）。天按 main.py 给的 day（AstrBot 的时区）分"""

    def __init__(self, data=None):
        d = data if isinstance(data, dict) else {}
        self.day = str(d.get("day") or "")
        self.n = {str(k): int(_f(v)) for k, v in (d.get("n") or {}).items()} if isinstance(d.get("n"), dict) else {}
        self.at = {str(k): _f(v) for k, v in (d.get("at") or {}).items()} if isinstance(d.get("at"), dict) else {}
        self.dirty = False

    def _roll(self, day):
        day = str(day or "")
        if day and day != self.day:
            self.day, self.n = day, {}
            self.dirty = True

    def used(self, name, day):
        self._roll(day)
        return int(self.n.get(name) or 0)

    def can(self, name, day, cap, now=None, every=0.0):
        """→ (能不能, 不能的原因)"""
        now = time.time() if now is None else float(now)
        if self.used(name, day) >= int(cap):
            return False, f"今天已经 {int(cap)} 次了"
        last = _f(self.at.get(name))
        if every and last and now - last < float(every):
            return False, f"离上一次不到 {int(float(every) // 60)} 分钟"
        return True, ""

    def reserve(self, name, day, cap, now=None, every=0.0):
        """占一个名额 → 退回用的凭据（None = 占不上：到上限了 / 离上一次太近）"""
        ok, _ = self.can(name, day, cap, now, every)
        if not ok:
            return None
        now = time.time() if now is None else float(now)
        tok = (name, self.day, self.at.get(name))
        self.n[name] = int(self.n.get(name) or 0) + 1
        self.at[name] = now
        self.dirty = True
        return tok

    def refund(self, tok):
        """做不成：退回占的名额（还是同一天才退次数），上次的时间也恢复成占之前的"""
        if not tok:
            return
        name, day, prev = tok
        if day == self.day and int(self.n.get(name) or 0) > 0:
            self.n[name] = int(self.n[name]) - 1
        if prev is None:
            self.at.pop(name, None)
        else:
            self.at[name] = prev
        self.dirty = True

    def dump(self):
        """→ 存档的那一节；一次都没用过 → {}（存档里不多出这个键）"""
        if not self.n and not self.at:
            return {}
        return {"day": self.day, "n": dict(self.n), "at": dict(self.at)}

# -*- coding: utf-8 -*-
"""派发补回（B4：catchup-01 / 03 / C1 / 15⑤）：同一个会话一轮一轮来、一批先补一个探路、每条在途补回的结局。
纯逻辑，不依赖 AstrBot；时钟和 sleep 由调用方给（main.py 给 time.time / asyncio.sleep，单测给假时钟，不真等）。

一条补回（Flight）从交出去到有结局：
  LAUNCHED  交出去了（commit_event）：只占着（core/track.py hold），不算补过
  IN_MODEL  进了模型（on_llm_request 看到补回标记）：这时才算补了一次（entered() 只在第一次进来、还没算过时说「算」）
  结局（第一个说了算，后来的不改；结局一定，main.py 的回调撤掉占位、补上该记的账）：
    SENT      发出去了（after_message_sent；或者最后那个发送前钩子里链里有真内容）
    CLEARED   被别的插件清空了（链里只剩空白字 / 只剩 @、引用）：不加 @，仍算处理过
    ERROR     出错：B3 认出来的（模型报错 / 框架报错），或者请求还没发出去就失败了（事件上的 _llm_error_message）→ 回 failed
    EMPTY     模型什么都没说（有意不回）
    REPLIED   这期间已经回过他了，补的这句不发
    STEERED   被 AstrBot 并进了别的回合（事件上的 _follow_up_captured）：撤掉占位、回延后，最多 STEER_MAX 次
    NO_MODEL  交出去 NO_MODEL_SEC 秒还没进模型：当成被别的插件拦在了模型之前，记成处理过（宁少勿重）
    LOST      交出去 END_WAIT 秒还没结局（进了模型、发没发出去不知道）：不再等（进模型那一刻已经算过补过了）
  所有等待都有上限：没进模型最多 NO_MODEL_SEC 秒、整条最多 END_WAIT 秒、等「这个会话正在回」最多 BUSY_WAIT 秒 ——
  钩子信号丢了（别的插件 stop_event 吞掉、AstrBot 改了内部键）也只会按超时处理，不会卡住、不会补两遍。

一批（run_batch）：见那个函数的说明。延后队列（core/track.py deferred）里的一条跟对话之间的转换：defer_rec / unit_from_rec；
没交出去就先停下的那几条（探路失败）转成「没回上」的记录：failed_rec。
"""

import asyncio
import time

from .notes import PAUSE_WHY
from .pick import rec_lines, unit_key

LAUNCHED, IN_MODEL = "launched", "in_model"
SENT, CLEARED, ERROR, EMPTY, REPLIED = "sent", "cleared", "error", "empty", "replied"
STEERED, NO_MODEL, LOST = "steered", "no_model", "lost"
RECALLED = "recalled"  # B6：在途的这一条补回带的几条他全撤回了 → 补的这句不发
DEFERRED, PAUSED, SKIPPED = "deferred", "paused", "skipped"  # 没交出去的那几种（run_batch 的结果里用）
END_TEXT = {
    SENT: "发出", CLEARED: "被清空", ERROR: "出错", EMPTY: "有意不回", REPLIED: "已经回过", STEERED: "被并走",
    NO_MODEL: "没进模型", LOST: "没结果", DEFERRED: "延后", PAUSED: "先停了", SKIPPED: "没补", RECALLED: "他撤回了",
}
MODEL_OK = frozenset({SENT, CLEARED, EMPTY, REPLIED, RECALLED})  # 探路：模型回了（话发没发出去是别的事）
MODEL_BAD = frozenset({ERROR, LOST})  # 探路：没回上 → 先停
GO, SKIP, DEFER, DEFER_ALL = "go", "skip", "defer", "defer_all"
BUSY, IDLE, UNKNOWN = "busy", "idle", "unknown"  # 跟 core/caps.py 一样

NO_MODEL_SEC = 45.0  # 交出去这么久还没进模型：当成被别的插件拦在模型之前（30～45 秒，取上限：机器忙时进模型也要一会儿）
END_WAIT = 120.0  # 一条从交出去起最多等这么久的结局（同一会话的下一条也就最多等这么久）
BUSY_POLL = 2.0  # 这个会话正在回：每隔这么久再看一次
BUSY_WAIT = 120.0  # 最多等这么久，还在回 → 延后
POLL = 0.5  # 等结局时多久看一次（被并走 / 请求前就失败了只能从事件上读）
STEER_MAX = 3  # 被并进别的回合最多放回延后几次（再被并走：算处理过，不再补）
CONN_FLOOR = 90.0  # NapCat 多久没动静算「可能断了」：max(90 秒, 3 × 心跳间隔)
HB_DEFAULT = 30.0  # 没收到过心跳时按 30 秒一次算

STEER_WHY = "被并进别的回合"  # PAUSE_WHY（「补的时候模型又出错，先停了」）在 core/notes.py：/补回 里也要写它
CONN_WHY = "QQ 又断了（连上再补）"
BUSY_WHY = "这个会话一直在回"
UNKNOWN_WHY = "查不到这个会话是不是正在回"
QUIET_WHY = "活人感免打扰（免打扰时被 @ 也不回）"
EXPIRED_WHY = "让路期间过期"
CLOSED_WHY = "关掉了（下次起来接着补）"
NO_MODEL_WHY = "交出去 45 秒还没进模型（多半被别的插件拦在了模型之前）"
LOST_WHY = "交出去 2 分钟还没结局"
FOLD_WHY = "他先开口了（并进他那一轮）"  # B6（catchup-05）：排着队 / 延后着的他的那几条并进了他刚发来的那一轮：先放在延后里，回上了就划掉
RECHECK_WHY = "派之前又查了一遍（有几行被别的路补了 / 撤回了）"  # B6：等「正在回」的时候有几行没了：剩下的放回延后（合成的那条要重拼）
# 复查（11-27）：派之前「这次没建成」跟「不该补」分开 —— 平台正在重载、合成的那条建不出来 / 出异常：放回延后，最多 BUILD_MAX 次
BUILD_WHY = "这次没建成要补的那条（下次再试）"
AT_WHY = "群里的 @ 没建上（查不到群成员信息，下次再试）"  # convert_message 查 get_group_member_info 失败时 AstrBot 把 @ 段丢掉：交出去也唤不醒它
BUILD_MAX = 3  # 同一个对话最多这么多次没建成；再不成就不补了（BUILD_GIVEUP）
BUILD_GIVEUP = "建了几次都没建成（不补了）"
NOPROV_WHY = "这个会话没有可用的对话模型（配好了再补）"  # 4.29.4：请求还没发出去就失败时 AstrBot 直接 event.send 报错，发送前钩子拦不住
PAUSE_RETRY_WHY = "补的时候模型又出错（过 5 分钟再试）"  # 「模型出错没回上的也补」关着时探路失败、先停下的：放进延后，隔 PAUSE_HOLD 秒再试
PAUSE_HOLD = 300.0

UNIT_FIELDS = ("pid", "scene", "peer", "uid", "name", "role", "how", "self_id")


def _now(now=None) -> float:
    try:
        return float(time.time() if now is None else now)
    except (TypeError, ValueError):
        return time.time()


class Flight:
    """在途的一条补回（只在内存里）。event：main.py 放的那个事件（等结局的循环从它上面读「被并走了没有」「请求前就失败了没有」）；
    on_end(flight)：有结局的那一下调一次（撤掉占位、补账），出错不往外抛；meta：main.py 自己记的（没隔离的会话等）"""

    def __init__(self, eid, umo="", unit=None, now=None, *, token="", event=None, on_end=None, **meta):
        self.eid = str(eid)
        self.umo = str(umo or "")
        self.unit = unit if isinstance(unit, dict) else {}
        self.token = str(token or "")
        self.event = event
        self.on_end = on_end
        self.meta = dict(meta)
        self.t0 = _now(now)
        self.t_in = 0.0
        self.t_end = 0.0
        self.state = LAUNCHED
        self.end = ""
        self.why = ""
        self.counted = False  # 记过「补过」没有（进模型那一刻；没进模型就超时的由回调补记）
        self.model_ok = False  # 模型回了一条有内容的（on_llm_response / on_agent_done 说回上了）：探路时算模型通
        self._waiters = []  # 正在等它结局的（nap_until_end 放进来的 future）：一有结局马上叫醒，不用干等到下一次轮询

    def entered(self, now=None) -> bool:
        """进了模型（on_llm_request 看到补回标记）→ 这一次要不要记「补过」：第一次进来、还没算过才算（同一轮再来一次、
        超时算过处理过以后才进来的，都不再算 —— 不然一条补一次就记成两次，下次没回上也不能再补）"""
        if not self.end and self.state == LAUNCHED:
            self.state = IN_MODEL
            self.t_in = _now(now)
        if self.counted:
            return False
        self.counted = True
        return True

    def finish(self, end, now=None, why="") -> bool:
        """定结局（只定一次）→ True = 这一下定的"""
        if self.end or not end:
            return False
        self.end, self.why, self.t_end = str(end), str(why or ""), _now(now)
        cb = self.on_end
        if callable(cb):
            try:
                cb(self)
            except Exception:  # noqa: BLE001  收尾出错不连累等结局的那一路
                pass
        for f in list(self._waiters):
            try:
                if not f.done():
                    f.set_result(True)
            except Exception:  # noqa: BLE001  事件循环已经关了
                pass
        self._waiters.clear()
        return True

    def tick(self, now=None, *, steered=False, pre_error="", no_model=NO_MODEL_SEC, limit=END_WAIT) -> str:
        """等结局的循环里每隔一会儿调：被并走了 / 请求前就失败了 / 超时 → 定结局。→ 结局（'' = 还没有）"""
        if self.end:
            return self.end
        now = _now(now)
        if self.state == LAUNCHED and steered:
            self.finish(STEERED, now, STEER_WHY)
        elif pre_error:
            self.finish(ERROR, now, str(pre_error))
        elif self.state == LAUNCHED and now - self.t0 >= no_model:
            self.finish(NO_MODEL, now, NO_MODEL_WHY)
        elif now - self.t0 >= limit:
            self.finish(LOST, now, LOST_WHY)
        return self.end

    def probe_ok(self) -> bool:
        """探路：模型是通的（回了有内容的一条，或者结局是模型回过的那几种）"""
        return self.model_ok or self.end in MODEL_OK

    def probe_bad(self) -> bool:
        """探路：没回上（出错、等到头也没回出来）→ 这一批先停"""
        return self.end in MODEL_BAD and not self.model_ok


class Flights:
    """在途的补回们：事件 id → Flight。有结局的留 keep 秒（晚到的钩子还找得到它）；最多 cap 条（在途的不丢：各自有超时）"""

    def __init__(self, cap=300):
        self.cap = max(10, int(cap))
        self.d = {}

    def add(self, fl) -> "Flight":
        self.d.pop(fl.eid, None)
        self.d[fl.eid] = fl
        if len(self.d) > self.cap:
            for k in [k for k, f in sorted(self.d.items(), key=lambda kv: kv[1].t0) if f.end][: len(self.d) - self.cap]:
                self.d.pop(k, None)
        return fl

    def get(self, eid):
        return self.d.get(str(eid)) if eid is not None else None

    def live(self, umo=None) -> list:
        """还没结局的（umo 给了就只要这个会话的），先交出去的在前"""
        out = [f for f in self.d.values() if not f.end and (umo is None or f.umo == str(umo or ""))]
        return sorted(out, key=lambda f: f.t0)

    def tick_all(self, now=None, look=None) -> int:
        """心跳里调：没人在等的在途补回也按超时 / 被并走定结局 → 这一下定了几条"""
        n = 0
        for f in self.live():
            st, pre = _look(look, f)
            before = f.end
            if f.tick(now, steered=st, pre_error=pre) and not before:
                n += 1
        return n

    def prune(self, now=None, keep=600.0) -> int:
        now = _now(now)
        old = [k for k, f in self.d.items() if f.end and now - (f.t_end or f.t0) >= keep]
        for k in old:
            self.d.pop(k, None)
        return len(old)

    def __len__(self):
        return len(self.d)


def _look(look, fl) -> tuple:
    if look is None:
        return False, ""
    try:
        st, pre = look(fl)
    except Exception:  # noqa: BLE001  读事件出错 = 什么都没看到（照样按超时走）
        return False, ""
    return bool(st), str(pre or "")


async def nap_until_end(fl, poll):
    """真时钟用（main.py 给 wait_end / run_batch 的 wake）：睡到这一条有结局、或者 poll 秒到了 —— 结局一来马上醒（发出去以后不用干等
    下一次轮询，同一会话的下一条、汇总那一行都能早一点）。单测不给 wake：走 sleep(poll)，假时钟照样能拨"""
    fut = asyncio.get_running_loop().create_future()
    fl._waiters.append(fut)
    try:
        await asyncio.wait({fut}, timeout=max(0.0, float(poll)))
    finally:
        if fut in fl._waiters:
            fl._waiters.remove(fut)
        if not fut.done():
            fut.cancel()


async def wait_end(fl, *, sleep, clock=time.time, look=None, poll=POLL, wake=None) -> str:
    """等这一条有结局：每 poll 秒看一次（look(fl) → (被并走了没有, 请求前就失败的原因 / '')，从持有的事件上读）。
    wake(fl, poll)：给了就用它睡（有结局马上醒：nap_until_end），不给用 sleep(poll)。超时由 Flight.tick 判，所以一定等得到头 → 结局"""
    while not fl.end:
        st, pre = _look(look, fl)
        if fl.tick(clock(), steered=st, pre_error=pre):
            break
        if wake is not None:
            await wake(fl, poll)
        else:
            await sleep(poll)
    return fl.end


async def wait_idle(look, *, sleep, clock=time.time, poll=BUSY_POLL, limit=BUSY_WAIT) -> str:
    """派发之前：这个会话正在回就每 poll 秒再看一次，最多等 limit 秒 → idle / busy（等到头还在回）/ unknown（不知道：不等，直接说）"""
    t0 = clock()
    while True:
        try:
            st = look()
        except Exception:  # noqa: BLE001
            st = UNKNOWN
        if st != BUSY:
            return st if st in (IDLE, UNKNOWN) else UNKNOWN
        if clock() - t0 >= limit:
            return BUSY
        await sleep(poll)


def conn_window(hb_iv=None) -> float:
    """NapCat 多久没动静算「可能断了」：max(90 秒, 3 × 心跳间隔)；没收到过心跳按 30 秒一次算"""
    try:
        iv = float(hb_iv or 0)
    except (TypeError, ValueError):
        iv = 0.0
    return max(CONN_FLOOR, 3 * (iv if iv > 0 else HB_DEFAULT))


def conn_quiet(last, hb_iv=None, now=None) -> bool:
    """从没收到过 NapCat 的东西、或者超过 conn_window 没动静 → True（这时现问一次 get_login_info，问不通才算断了）"""
    try:
        last = float(last or 0)
    except (TypeError, ValueError):
        last = 0.0
    if last <= 0:
        return True
    return _now(now) - last > conn_window(hb_iv)


def chain_has_content(chain) -> bool:
    """要发的链里有没有真内容：不是空白的字、图、语音、表情、转发……都算；只剩空白字、只剩 @ / 引用 → 没有
    （输出增强的拦截词命中时把结果换成一个空字符串：再给它加 @ 就成了一条光秃秃的「@某人」）。只按类名认，不 import AstrBot"""
    for c in chain or ():
        n = type(c).__name__
        if n == "Plain":
            if str(getattr(c, "text", "") or "").strip():
                return True
        elif n not in ("At", "AtAll", "Reply"):
            return True
    return False


def unit_keys(u) -> list:
    """一个对话带的消息 id（按行的顺序，不重复）"""
    out = []
    for ln in (u.get("lines") or []) if isinstance(u, dict) else ():
        for k in (ln.get("keys") or []) if isinstance(ln, dict) else ():
            if k and k not in out:
                out.append(k)
    return out


def drop_lines(u, bad):
    """一个对话 → 去掉 bad(行) 为真的那几行 →（剩下的对话 / None（一行不剩）, 去掉了几行）；一行没去掉时原样返回同一个对话"""
    lines = list(u.get("lines") or []) if isinstance(u, dict) else []
    keep = [ln for ln in lines if not bad(ln)]
    n = len(lines) - len(keep)
    if not keep:
        return None, n
    if not n:
        return u, 0
    return dict(u, lines=keep, first=keep[0]["t"], last=keep[-1]["t"]), n


def _ident(x, rec=False) -> dict:
    """身份字段 + 对话的名字（unit）。对话（pick / merge_failed 给的）里对话的名字在 key；记录（延后的 / 没回上的）里在 unit，
    记录的 key 是最后那条的消息 id —— rec=True 时只认 unit"""
    x = x or {}
    d = {k: str(x.get(k) or "") for k in UNIT_FIELDS}
    name = x.get("unit") if rec else (x.get("key") or x.get("unit"))
    d["unit"] = str(name or unit_key(d["pid"], d["scene"], d["peer"], d["uid"]))
    return d


def _lines_of(u) -> list:
    return [ln for ln in ((u or {}).get("lines") or []) if isinstance(ln, dict)]


def defer_rec(u, why, now=None, *, umo="", run_umo="", kind="", t_from=0.0, t_to=0.0, tries=0, at=None, builds=0, hold=0.0) -> dict:
    """一个对话 → 延后队列里的一条（存进 state.json）：对话（身份字段、unit）、keys、lines / line_keys、umo、原因、时间、试了几次，
    外加原来那一次补回的种类和时间窗（放行了照原样补：给模型的事实段还写「那时候掉线了（重启）」）。格式跟「没回上」的记录一样
    （key = 最后那条的消息 id，unit = 对话的名字），core/pick.py rec_lines、core/view.py 都认。
    builds（复查 11-27）：这个对话已经几次没建成（BUILD_MAX 次就不补了）；hold：这么多秒以内先不放行（探路失败、
    「模型出错没回上的也补」关着：隔 PAUSE_HOLD 秒再试）。都是 0 时不写这两个键（跟以前一样）"""
    now = _now(now)
    lines = _lines_of(u)
    rec = _ident(u)
    keys = unit_keys(u)
    rec.update(
        key=keys[-1] if keys else "", keys=keys,
        lines=[[float(ln.get("t") or 0), str(ln.get("text") or "")] for ln in lines],
        line_keys=[[k for k in (ln.get("keys") or []) if k] for ln in lines],
        text=str(lines[-1].get("text") or "") if lines else "",
        t=float(lines[0].get("t") or now) if lines else now,
        umo=str(umo or ""), run_umo=str(run_umo or umo or ""), why=str(why or ""),
        at=_now(now if at is None else at), tries=int(tries or 0), kind=str(kind or ""),
    )
    rec["from"], rec["to"] = float(t_from or 0), float(t_to or 0)
    if int(builds or 0) > 0:
        rec["builds"] = int(builds)
    if float(hold or 0) > 0:
        rec["next"] = now + float(hold)
    aft = _after_of(u)
    if aft:
        rec["after"] = aft  # B6：他恢复以后又说的几句（放行了照样写进事实段）
    _extras_to_rec(u, lines, rec)
    return rec


def _after_of(x) -> list:
    """对话 / 记录里的 after（他恢复以后又说的几句，B6）→ [[时间, 原话]]（最多 3 句）；没有 / 写坏了 → []"""
    out = []
    for a in (x or {}).get("after") or []:
        try:
            out.append([float(a[0]), str(a[1])])
        except (TypeError, ValueError, IndexError):
            continue
    return out[-3:]


SEG_KEYS = ("addr", "imgs", "reply", "faces")  # 一行里 B7 多带的几样（延后的记录里按消息 id 存：行被删掉、挪动也对得上）


def _extras_to_rec(u, lines, rec) -> None:
    """B7：对话里多带的几样存进延后的记录（放行了照样带图、带引用、写「之后群里的几句」）：
    每行的 addr / imgs / reply → rec["seg"] = {消息 id: {...}}；对话的 n_after、group_after 照抄"""
    seg = {}
    for ln in lines:
        mid = str(ln.get("mid") or "")
        if not mid:
            ks = [k for k in (ln.get("keys") or []) if k]
            mid = ks[-1].rpartition(":")[2] if ks else ""
        x = {k: ln[k] for k in SEG_KEYS if k in ln and ln[k] not in (None, "", [])}
        if mid and x:
            seg[mid] = x
    if seg:
        rec["seg"] = seg
    if (u or {}).get("n_after") is not None:
        try:
            rec["n_after"] = int(u.get("n_after") or 0)
        except (TypeError, ValueError):
            pass
    ga = [list(r) for r in (u or {}).get("group_after") or [] if isinstance(r, (list, tuple)) and len(r) >= 3]
    if ga:
        rec["group_after"] = ga


def _extras_from_rec(r, u) -> None:
    """延后的记录 → 对话：把 seg / n_after / group_after 放回去（老记录没有：照旧只有文字）"""
    seg = r.get("seg") if isinstance(r.get("seg"), dict) else {}
    for ln in u.get("lines") or []:
        x = seg.get(str(ln.get("mid") or ""))
        if isinstance(x, dict):
            for k in SEG_KEYS:
                if k in x:
                    ln[k] = x[k]
    if r.get("n_after") is not None:
        try:
            u["n_after"] = int(r.get("n_after") or 0)
        except (TypeError, ValueError):
            pass
    ga = [list(x) for x in r.get("group_after") or [] if isinstance(x, (list, tuple)) and len(x) >= 3]
    if ga:
        u["group_after"] = ga


def unit_from_rec(r):
    """一条记录（延后的 / 没回上的）→ 对话（跟 core/pick.py pick / merge_failed 同样的格式）；一行都没有 → None"""
    if not isinstance(r, dict):
        return None
    lines = []
    for t, text, ks in rec_lines(r):
        mid = ks[-1].rpartition(":")[2] if ks else str(r.get("mid") or "")
        lines.append({"mid": mid, "t": t, "text": text, "keys": list(ks)})
    if not lines:
        return None
    lines.sort(key=lambda ln: ln["t"])
    idn = _ident(r, rec=True)
    u = {k: idn[k] for k in UNIT_FIELDS}
    u.update(key=idn["unit"], lines=lines, first=lines[0]["t"], last=lines[-1]["t"])
    u["name"] = u["name"] or u["uid"]
    aft = _after_of(r)
    if aft:
        u["after"] = aft
    _extras_from_rec(r, u)
    return u


def failed_rec(u, why, now=None, *, umo="", kind="", paused=False, t_from=0.0, t_to=0.0) -> dict:
    """没交出去的一个对话 → 一条「没回上」的记录（跟 on_llm_request 记的 asking 那一条同样的格式，带着原来的行和键：
    下次补的还是这几条）。paused：探路失败、先停下的（任何一个会话回上了一句就一起放出来，见 core/track.py take_failed）。
    kind 存进 replay、t_from / t_to 存进 from / to（复查 11-27）：之后放出来补时，事实段照原来的种类写（「掉线了（重启）」+ 掉线那段），
    不一律写成「出了错没回上」（core/pick.py merge_failed 读它们）"""
    now = _now(now)
    lines = _lines_of(u)
    rec = _ident(u)
    keys = unit_keys(u)
    last = lines[-1] if lines else {}
    rec.update(
        key=keys[-1] if keys else "", keys=keys, mid=str(last.get("mid") or ""), text=str(last.get("text") or ""),
        t=float(lines[0].get("t") or now) if lines else now, t_req=now, umo=str(umo or ""),
        lines=[[float(ln.get("t") or 0), str(ln.get("text") or "")] for ln in lines],
        line_keys=[[k for k in (ln.get("keys") or []) if k] for ln in lines],
        replay=str(kind or ""), why=str(why or ""), failed_at=now,
    )
    try:
        f, t = float(t_from or 0), float(t_to or 0)
    except (TypeError, ValueError):
        f = t = 0.0
    if f > 0 and t > 0:
        rec["from"], rec["to"] = f, t
    if paused:
        rec["paused"] = True
    return rec


async def run_batch(units, *, prep, launch, flights, sleep, clock=time.time, gap_sec=0.0, look=None, closed=None, wake=None) -> list:
    """一批对话（锁外、按顺序一个一个来）→ [(对话, 结局, 原因, Flight / None)]，顺序跟 units 一样。
      prep(u)      → (GO, p) / (SKIP, 原因) / (DEFER, 原因) / (DEFER_ALL, 原因)：建好事件、过会话开关；p.u = 再查一遍以后的对话，
                     p.umo = 这一轮在 AstrBot 里真正的会话（开了会话隔离是「发送人_群号」那个）—— 同一会话的串行按它排。
                     DEFER（复查 11-27）：这次没建成（平台正在重载、事件建不出来、群里的 @ 没建上）→ 放回延后，不扔；
                     DEFER_ALL：建的时候看出 QQ 断了 → 这一条和剩下的都延后
      launch(u, p) → (GO, Flight) / (DEFER, 原因) / (DEFER_ALL, 原因) / (SKIP, 原因)：兄弟插件、活人感、连接、正在回这几道闸，
                     都过了才交出去
    规矩：
      - 同一会话：上一条（这一批的、别的补回的都算）还没结局就先等它（最多到它交出去 END_WAIT 秒：Flight.tick 判超时）
      - 交出去过一条以后，每条之前隔 gap_sec 秒（不同会话照旧隔开；同一会话等完上一条再隔）
      - 探路：交出去的第一条单独等结局。模型回了（probe_ok）→ 后面的照常派、不再一条条等；没回上（probe_bad）→ 停：
        剩下的都不派（PAUSED，原因 PAUSE_WHY）；没进模型、被并走 → 下一条接着探路
      - 断线（DEFER_ALL）→ 这一条和剩下的都延后（DEFERRED，原因一样）；closed() 为真 → 剩下的都延后（CLOSED_WHY）
      - 最后等这一批交出去的都有结局（各自最多 END_WAIT 秒）再返回"""
    out, launched = [], []
    probing, stop, stop_why = True, "", ""
    for u in units:
        if not stop and closed is not None and closed():
            stop, stop_why = DEFERRED, CLOSED_WHY
        if stop:
            out.append([u, stop, stop_why, None])
            continue
        kind, p = await prep(u)
        if kind in (DEFER, DEFER_ALL):
            out.append([u, DEFERRED, str(p or ""), None])
            if kind == DEFER_ALL:
                stop, stop_why = DEFERRED, str(p or "")
            continue
        if kind != GO or p is None:
            out.append([u, SKIPPED, str(p or ""), None])
            continue
        cur = getattr(p, "u", None) or u
        for prev in flights.live(getattr(p, "umo", "")):
            await wait_end(prev, sleep=sleep, clock=clock, look=look, wake=wake)
        if launched and gap_sec and float(gap_sec) > 0:
            await sleep(float(gap_sec))
        kind, val = await launch(cur, p)
        if kind == GO and val is not None:
            launched.append(val)
            out.append([cur, "", "", val])
            if probing:
                await wait_end(val, sleep=sleep, clock=clock, look=look, wake=wake)
                if val.probe_ok():
                    probing = False
                elif val.probe_bad():
                    stop, stop_why = PAUSED, PAUSE_WHY
        elif kind in (DEFER, DEFER_ALL):
            out.append([cur, DEFERRED, str(val or ""), None])
            if kind == DEFER_ALL:
                stop, stop_why = DEFERRED, str(val or "")
        else:
            out.append([cur, SKIPPED, str(val or ""), None])
    for fl in launched:
        if not fl.end:
            await wait_end(fl, sleep=sleep, clock=clock, look=look, wake=wake)
    return [(u, (fl.end if fl is not None else end), (fl.why if fl is not None else why), fl) for u, end, why, fl in out]

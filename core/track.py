# -*- coding: utf-8 -*-
"""补回要记的东西：心跳、收到过哪些消息、补过哪些、正在等模型回的、模型出错没回上的、它上次回每个对话的时间、最近几次掉线。
不依赖 AstrBot；整个存成一个 dict，main.py 负责写进 plugin_data（fishkit 的 JsonStore：原子写 + 每日 .bak + 坏档隔离；
AstrBot 被直接关掉不会调 terminate，所以勤存）。存档带 schema 版本号（SCHEMA），读到老格式就迁移（core/fk.py 的 open_state）。

消息 id 一律带上平台：「napcat:1234」（两个 QQ 号的消息 id 会撞）。

「模型好了没有」按会话算（v0.1.0 复查）：某个会话一直出错、别的会话正常 —— 不拿别处的「回上了」去重试它
（不然每条都再试一遍、没装活人感时还会往群里发「LLM 响应错误」）。这个会话自己回上了一句才算它好了：
  - 同一个会话里别人那几条 → 补（群里：别的群友找它没回上的）
  - 他本人又来找它 → 他之前没回上的那几条并进这一轮一起给模型（不用另补一次）
    并进去的那几条先「占着」：这一轮回上了算补过；没回上 / 被拦了放回去等下次。占着的不会被别的路再补一遍

「收到了、还没进模型」（open，catchup-06）：收到一条找它的就记进 open；进了模型（ask）/ 回出去了（ok）/ 被拦下（drop）就 settle。
  心跳把 open 里两分钟（OPEN_SETTLE）还没结果的 settle（多半是被别的插件故意拦了）。
  这期间崩了 / 被直接杀掉：存档里还在 open 的那几条，下次开机补回照 pending 一样当成要重补的（take_open），
  照样受「同一条最多补两次」「它后来回过了」「最长补多久」管着；不跑开机补回（热重载 / 秒重启）就丢掉（宁少勿重）。
  指令、已经被别的插件拦下默认链路的，收到就算有结果了，不进 open。老存档没有 open：全当有结果了。

内存里的表都有上限（条数，按时间丢最老的；另有按时间清的 prune）：收到过、open、正在等模型回的、补过的、回过谁、对话、会话出错。

「补过」分两段（B4：catchup-01 ②）：交出去的时候只「占着」（held：消息 id → 谁占着，只在内存里），进了模型才 mark_done（main.py 的
on_llm_request）。占着的、延后着的，别的路（翻聊天记录、模型出错的那一路、他本人又来找它时并进那一轮）都不再捡（held_keys / _held）。
延后队列（deferred，catchup-03）：该让路的（群管静音、活人感免打扰 + 被 @ 也不回、QQ 又断了、这个会话一直在回、被并进别的回合）
放进来，不算补过；心跳每 30 秒重问一次，放行了照补。存进 state.json 的 deferred（一直没延后过的存档不写这个键：顶层键不多出来）。
探路失败、先停下的那几条（paused）记成「没回上」：任何一个会话回上了一句就一起放出来（take_failed(paused=True)）。

欠账（owed，B5：catchup-C2）：没补完的一段都记下来，补完了才划掉 —— QQ 晚连上 / 一直没连上、补到一半热重载或关机、某个对话拿不到记录，
都不再整段丢。一笔 = {id, pid, kind（restart / napcat / manual…）, from, to（0 = 还没连上，到连上为止）, why, at, n（试过几次没成）,
next（最早什么时候再试）, scene / peer（只欠这一个对话：拿不到记录）}。开补之前写下（owe），补完了划掉（settle_owed），
补的时候被打断 / 没连上就放回去接着欠（release_owed；出错的算试了一次，OWED_TRIES 次不成就不再试）。跟「最长补多久」一起过期（prune_owed），
最多 OWED_MAX 笔。开机那一笔还不知道有哪几个平台（插件比平台先加载）：记成 pid="*"，main.py 看到平台时分给每个平台一份。
存进 state.json 的 owed（一直没欠过的存档不写这个键）；正在补的那几笔只在内存里（owed_busy：重启了就是没补完的，接着补）。
qq_seen：每个平台最后一次收到 NapCat 的任何东西（落盘；NapCat 先断、AstrBot 跟着又重启：开机那段从 min(上次心跳, 它) 开始）。
pending（被打断的）、failed（模型出错没回上的）也改成「派发以后才删」：take_failed(keep=True) 只给出来，main.py 交出去 / 放进延后 /
不补了的时候 forget_failed；开机那次把上次 open 着的并进 pending（open_to_pending），这个对话翻完了才 forget_pending。

B6：
  - 没回上的记下报错分类 cls（core/errs.py classify：global / session / unknown）。global 的：任何一个会话回上了一句，
    出错早于这一句的也拿出来补（take_failed(also=…, before=…)、global_umos）；session / unknown 照旧只等它自己的会话
  - 撤回了的 / 他后来发了 reset 的：forget_lines / forget_unit 从没回上的、延后的、被打断的里按行删掉（还有 open、folding）
  - 他先开口了（catchup-05）：延后里他的那几条也能并进他这一轮（main.py _fold），回上了 fold_done 连延后里的那几行一起划掉
  - 欠账记下「它恢复的那一刻」（back：重启那段 = 这次开机、断线那段 = 连上的时间），翻记录时「它后来回过了」只认这以前它说的话
"""

import time
import uuid

SCHEMA = 2  # state.json 的格式：1 = v0.1.0（没有 schema、没有 open）；2 = v0.2.0（加了 schema、open；账本另放在 ledger 那一节）
SEEN_MAX = 4000
DONE_KEEP = 2 * 86400  # 补过的、它回过谁：至少留 2 天；「最长补多久」设得更长时留到它再加 1 小时（keep_for，catchup-15 ③）
REPLIED_KEEP = 2 * 86400
CONV_KEEP = 7 * 86400
LOG_MAX = 20
MAX_TRIES = 2  # 同一条最多补两次（第一次补的时候模型又出错了，等它好了再补一次；再不行就算了）
BOOT_GAP = 90  # 正常关掉（调了 terminate）又起来、中间不到这么多秒：是热重载 / 秒重启，不跑开机补回
FOLD_HOLD = 600  # 并进正在回的那一轮的几条最多占着这么久（那一轮一直没结果也会放回去）
OPEN_SETTLE = 120  # 收到了、这么久还没进模型也没回出去：多半是被别的插件故意拦了 → 算有结果了（catchup-06）
# 内存里各张表最多几条（超了按时间丢最老的；多给两成余量再清，免得每来一条都排一次序）
OPEN_MAX = 500
ASKING_MAX = 500
FAILED_MAX = 200  # 模型出错没回上、等着补的（存档里本来就只存最近 200 条）
DONE_MAX = 6000
REPLIED_MAX = 3000
CONV_MAX = 3000
SESS_MAX = 500
DEFER_MAX = 200  # 延后队列最多几个对话（存档里也只存这么多，留最近的）
HELD_MAX = 2000  # 占着的消息 id 最多几条
HOLD_TTL = 6 * 3600  # 占着的最多算这么久（正常是这一条补回有了结局就撤掉；万一漏撤，过了这么久自动失效）
# 欠账（B5：catchup-C2）
OWED_MAX = 60  # 最多记几笔（超了丢最老的）
OWED_TRIES = 3  # 一笔最多试几次没成（拿不到记录 / 补的时候出错；QQ 没连上、被关掉打断的不算一次）：够了就不再试
OWED_RETRY = 300  # 试了没成：隔这么久再试
ANY_PID = "*"  # 开机那一笔：那时还不知道有哪几个平台
WAIT_WHY = "等 QQ 连上"
NEVER_WHY = "QQ 一直没连上"
HISTORY_WHY = "拿不到记录"
SEEN_PLATS = 50  # qq_seen 最多记几个平台


def keep_for(max_age, floor=DONE_KEEP):
    """补过的、它回过谁留多久（秒）：至少 floor（2 天），「最长补多久」（max_age 秒）更长时留到 max_age + 1 小时 ——
    不然把「最长补多久」设成 3 天，2 天前补过的那条记录先清掉了，手动补会再补一遍（catchup-15 ③）"""
    try:
        return max(float(floor), float(max_age or 0) + 3600)
    except (TypeError, ValueError):
        return float(floor)


def schema_of(d):
    """存档是哪一版的格式：0 = 空的（新装 / 坏了从空开始）；1 = v0.1.0（没有 schema 键）；其余照写的"""
    if not isinstance(d, dict) or not d:
        return 0
    try:
        return max(1, int(d.get("schema") or 1))
    except (TypeError, ValueError):
        return 1


def _trim(d, n, key=None):
    """dict 超过 n 条（多给两成余量）→ 原地丢掉最老的，只留 n 条（按 key(值) 排，默认值本身就是时间）→ 丢了几条。
    原地删：存档那边拿着的是同一个 dict"""
    n = max(1, int(n))
    if len(d) <= n + max(10, n // 5):
        return 0
    k = key or _f
    drop = sorted(d, key=lambda x: k(d[x]))[: len(d) - n]
    for x in drop:
        d.pop(x, None)
    return len(drop)


def _keys(r):
    """一条记录（找它的那一条 / 补回那一轮）带的消息 id"""
    if not isinstance(r, dict):
        return []
    return [k for k in (r.get("keys") or [r.get("key")]) if k]


def _rows(r):
    """一条记录 → [(时间, 原话, [消息 id])]（跟 core/pick.py rec_lines 一样的读法；按行带着各自的 id 才拆得开）→ (行们, 拆得开没有)。
    拆不开（老记录只有一句、或者每行没带自己的 id）：当成一整行（时间 = t，id = 整条的）"""
    keys = _keys(r)
    ls = r.get("lines") if isinstance(r.get("lines"), list) else None
    lk = r.get("line_keys") if isinstance(r.get("line_keys"), list) else None
    if ls and lk and len(lk) == len(ls):
        rows = []
        for x, ks in zip(ls, lk):
            try:
                rows.append((float(x[0]), str(x[1]), [k for k in (ks or []) if k]))
            except (TypeError, ValueError, IndexError):
                return [(_f(r.get("t")), str(r.get("text") or ""), keys)], False
        if rows and any(ks for _, _, ks in rows):
            return rows, True
    return [(_f(r.get("t")), str(r.get("text") or ""), keys)], False


def strip_rec(r, bad):
    """一条记录去掉 bad(时间, [消息 id]) 为真的那几行 → (剩下的记录 / None（一行不剩）, 去掉了几行)；一行没去掉 → (原样那一条, 0)。
    每行只问一次 bad（main.py 拿它按原因记条数）。拆不开的老记录：有一行是坏的就整条去掉（宁少勿重）"""
    rows, split = _rows(r)
    flags = [bool(bad(t, ks)) for t, _, ks in rows]
    if not any(flags):
        return r, 0
    if not split:
        return None, max(1, len(r.get("lines") or []))
    keep = [row for row, f in zip(rows, flags) if not f]
    n = len(rows) - len(keep)
    if not keep:
        return None, n
    ks = [k for _, _, row_ks in keep for k in row_ks]
    out = dict(r, lines=[[t, x] for t, x, _ in keep], line_keys=[list(row_ks) for _, _, row_ks in keep], keys=ks)
    out["key"] = ks[-1] if ks else ""
    out["t"], out["text"] = keep[0][0], keep[-1][1]
    if "mid" in r:
        out["mid"] = out["key"].rpartition(":")[2] if out["key"] else str(r.get("mid") or "")
    return out, n


def _strip_list(recs, bad, where=None):
    """一串记录（没回上的 / 延后的 / 被打断的）按行去掉 bad 的；where(记录) 给了只动它说是的那几条 → (新的一串, 去掉了几行)"""
    out, n = [], 0
    for r in recs:
        if not isinstance(r, dict) or (where is not None and not where(r)):
            out.append(r)
            continue
        r2, k = strip_rec(r, bad)
        n += k
        if r2 is not None:
            out.append(r2)
    return out, n


class TTLMap:
    """内存里的小表：键 → (放进来的时间, 值)；prune(now, ttl) 清掉 ttl 秒以前放进来的；超过 cap 条先丢最老的。
    给「这一轮记成了没回上」「模型什么都没回的那几轮」用（catchup-15 ②：以前超过 200 条才清，残留的会算到别的事件头上）"""

    def __init__(self, cap=500):
        self.cap = max(1, int(cap))
        self.d = {}

    def put(self, k, v=True, now=None):
        self.d.pop(k, None)
        self.d[k] = (time.time() if now is None else float(now), v)
        while len(self.d) > self.cap:
            self.d.pop(next(iter(self.d)), None)

    def get(self, k, default=None):
        e = self.d.get(k)
        return default if e is None else e[1]

    def pop(self, k, default=None):
        e = self.d.pop(k, None)
        return default if e is None else e[1]

    def prune(self, now=None, ttl=600):
        """清掉 ttl 秒以前放进来的 → 清了几条"""
        now = time.time() if now is None else float(now)
        old = [k for k, (t, _) in self.d.items() if now - t >= ttl]
        for k in old:
            self.d.pop(k, None)
        return len(old)

    def keys(self):
        return list(self.d)

    def __contains__(self, k):
        return k in self.d

    def __len__(self):
        return len(self.d)

    def __iter__(self):
        return iter(list(self.d))


async def drain(take, run, *, closed=None, pause=None, max_rounds=10):
    """把排着的时间窗一轮一轮补完（NapCat 断开又连上，catchup-15 ①）：每轮先 take() 拿走现在攒着的全部 {平台: 从几点}，
    逐个 await run(平台, 从几点)；补的时候 NapCat 又闪断了一次 → 新的时间窗攒着，下一轮拿走接着补
    （以前只补一轮：补的时候来的那段要等下次断线才补）。第二轮起、真有要补的才先 await pause()（给了的话：等 QQ 把离线消息同步下来；
    等的时候又来的留给再下一轮）。最多 max_rounds 轮（NapCat 一直来回闪断也有个头，剩下的留着等下次）；closed() 为真就停 → 跑了几轮"""
    n = 0
    while n < max(1, int(max_rounds)) and not (closed and closed()):
        froms = take()
        if not froms:
            break
        if pause is not None and n:
            await pause()
        n += 1
        for p, f in list(froms.items()):
            if closed and closed():
                break
            await run(p, f)
    return n


def should_boot(prev_hb, prev_clean, now, gap=BOOT_GAP):
    """开机要不要补：上次没正常关（崩了 / 被直接杀掉）或者中间空得够久 → 补；改配置热重载、秒重启 → 不补"""
    if not prev_hb:
        return False  # 第一次装上：那之前没记「收到过」，分不清哪些是故意没回的
    return (not prev_clean) or (now - float(prev_hb) > gap)


ALIVE_FAIL = ("errors", "rescue_failed", "fail_notice")


def alive_says(recent, t0, t1, umo):
    """活人感的兜底记录（它的 snapshot 里最近几条）→ 这个会话在 [t0, t1] 里：「回不上」"fail" / 补救成功 "ok" / 对不上 None。
    只认带着同一个会话的记录：它的记录是全局最近 10 条，只按时间对，会把别的会话的报错算到这一轮
    （活人感 v0.4.3 的记录不带会话 → 一条都对不上，等于不用；靠的是本插件逐条看到的报错 / 空回复）"""
    got = None
    for r in recent or ():
        if not isinstance(r, dict):
            continue
        try:
            t = float(r.get("t") or 0)
        except (TypeError, ValueError):
            continue
        if not (t0 <= t <= t1):
            continue
        if not umo or str(r.get("umo") or r.get("session") or "") != str(umo):
            continue
        k = str(r.get("kind") or "")
        if k in ALIVE_FAIL or (k == "draft" and "不发" in str(r.get("why") or "")):
            return "fail"
        if k == "rescued":
            got = "ok"
    return got


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _map(v):
    """存档里该是 {} 的那一节：不是 dict（手改坏了）→ 当空的（不让整个插件起不来）"""
    return v if isinstance(v, dict) else {}


def _list(v):
    return v if isinstance(v, list) else []


class Tracker:
    def __init__(self, data=None, clock=time.time):
        d = data if isinstance(data, dict) else {}
        self.clock = clock
        now = clock()
        self.prev_hb = _f(d.get("hb"))  # 上次活着的时间（开机时拿它算中间空了多久）
        self.prev_clean = bool(d.get("clean"))
        self.hb = now
        self.installed = _f(d.get("installed")) or now
        self.seen = {k: _f(v) for k, v in _map(d.get("seen")).items()}
        self.done = {k: list(v) for k, v in _map(d.get("done")).items() if isinstance(v, (list, tuple)) and len(v) == 2}
        self.pending = [r for r in _list(d.get("asking")) if isinstance(r, dict)]  # 上次关掉时正在等模型回的
        self.pending += [r for r in _list(d.get("pending")) if isinstance(r, dict)]
        self.failed = [r for r in _list(d.get("failed")) if isinstance(r, dict)]
        self.replied = {k: _f(v) for k, v in _map(d.get("replied")).items()}
        self.convs = {k: _f(v) for k, v in _map(d.get("convs")).items()}
        self.outages = [x for x in _list(d.get("outages")) if isinstance(x, dict)][-LOG_MAX:]
        self.sess_down = {k: v for k, v in _map(d.get("sess_down")).items() if isinstance(v, dict)}
        # 上次运行收到了、还没走到模型那一步的（catchup-06）：开机补回拿走（take_open）当成要重补的；不跑开机补回就丢掉
        # （drop_prev_open）。老存档没有 open → 空的（全当有结果了）
        self.prev_open = {k: _f(v) for k, v in _map(d.get("open")).items() if k}
        _trim(self.prev_open, OPEN_MAX)
        self.open = {}  # 这次运行收到了、还没进模型（也没回出去、没被拦下）的：消息 id -> 收到的时间
        self.asking = {}  # 事件 id -> 记录（只在内存里；存档时并进 asking 一起存，重启了就是「被打断的」）
        self.folding = {}  # 并进了正在回的那一轮的消息 id -> 时间（只在内存里）
        self.held = {}  # 排着队 / 交出去了、还没结局的补回占着的消息 id -> (谁占着, 时间)（只在内存里，B4）
        # 延后的（让路，B4：catchup-03）：存档里有 deferred 这一节才写回去（一直没延后过的存档不多出这个键）
        self._has_deferred = "deferred" in d
        self.deferred = [r for r in _list(d.get("deferred")) if isinstance(r, dict)][-DEFER_MAX:]
        # 欠账（B5）：存档里有 owed 这一节才写回去；正在补的那几笔只在内存里
        self._has_owed = "owed" in d
        self.owed = [dict(x) for x in _list(d.get("owed")) if isinstance(x, dict) and x.get("id") and x.get("kind")][-OWED_MAX:]
        self.owed_busy = set()
        # 每个平台最后一次收到 NapCat 的任何东西（B5）：存档里有 qq_seen 才写回去
        self._has_qq_seen = "qq_seen" in d
        self.qq_seen = {str(k): _f(v) for k, v in _map(d.get("qq_seen")).items() if k and _f(v) > 0}
        # 上次关掉时正在等模型回的那几条（从 asking 读回来的）：热重载起来时它们多半还在 AstrBot 的流水线里（main.py 头几分钟不拿它们当线索）
        self.pending_inflight = {k for r in _list(d.get("asking")) if isinstance(r, dict) for k in _keys(r)}
        self.dirty = False

    def dump(self, clean=False):
        """→ 存档的那几节（顶层键跟 v0.1.0 一样，多了 schema、open；main.py 用 update 并进存档，账本那一节不动）"""
        op = {**self.prev_open, **self.open}
        if len(op) > OPEN_MAX:
            op = dict(sorted(op.items(), key=lambda kv: kv[1])[-OPEN_MAX:])
        out = {
            "schema": SCHEMA,
            "hb": self.hb,
            "clean": bool(clean),
            "installed": self.installed,
            "seen": self.seen,
            "open": op,
            "done": self.done,
            "asking": list(self.asking.values())[-200:],
            "pending": self.pending[-200:],
            "failed": self.failed[-FAILED_MAX:],
            "replied": self.replied,
            "convs": self.convs,
            "outages": self.outages[-LOG_MAX:],
            "sess_down": self.sess_down,
        }
        if self.deferred or self._has_deferred:
            out["deferred"] = self.deferred[-DEFER_MAX:]  # 延后过一次以后一直写（变空了也写：不然存档里留着旧的那份）
        if self.owed or self._has_owed:
            out["owed"] = self.owed[-OWED_MAX:]  # 欠过一次以后一直写（同上）
            self._has_owed = True
        if self.qq_seen or self._has_qq_seen:
            out["qq_seen"] = self.qq_seen
            self._has_qq_seen = True
        return out

    # ───────── 收到的 / 补过的 ─────────
    def heard(self, key, t=None, opened=True):
        """收到了一条找它的：记进「收到过」（在线时收到过的，掉线补回不当成漏掉的）。
        opened（默认）：还要等它走到模型那一步 → 也记进 open（有结果了 settle；这期间崩了，开机照补）；
        指令、已经被别的插件拦下默认链路的 → opened=False（收到就算有结果了）。
        上次运行 open 着的那条又推过来了（NapCat 重连后重发）：这次运行自己接着走，开机补回不再拿它"""
        t = self.clock() if t is None else float(t)
        self.seen[key] = t
        self.prev_open.pop(key, None)
        if opened:
            self.open[key] = t
            _trim(self.open, OPEN_MAX)
        else:
            self.open.pop(key, None)
        self.dirty = True
        _trim(self.seen, SEEN_MAX)

    def settle(self, *keys):
        """这几条有结果了（进了模型 / 回出去了 / 被拦下了）：不再算「收到了、还没进模型」→ 清了几条"""
        n = 0
        for k in keys:
            if not k:
                continue
            a = self.open.pop(k, None) is not None
            b = self.prev_open.pop(k, None) is not None
            n += int(a or b)
        if n:
            self.dirty = True
        return n

    def settle_open(self, now=None, age=OPEN_SETTLE):
        """心跳里调：这次运行收到的、过了 age 秒还没进模型也没回出去的 → 算有结果了（多半是被别的插件故意拦了）→ 清了几条。
        上次运行留下的（prev_open）不在这里清：开机补回拿走（take_open），不跑开机补回就在开机时丢掉（drop_prev_open）"""
        now = self.clock() if now is None else float(now)
        old = [k for k, t in self.open.items() if now - t >= age]
        for k in old:
            self.open.pop(k, None)
        if old:
            self.dirty = True
        return len(old)

    def take_open(self):
        """开机补回用：上次运行收到了、还没走到模型那一步就关掉 / 崩了的 → 照 pending 的样子给记录（拿走），
        当成要重补的（照样受「同一条最多补两次」「它后来回过了」「最长补多久」管着）"""
        out = [{"key": k, "keys": [k], "t": t, "pid": k.partition(":")[0], "open": True}
               for k, t in sorted(self.prev_open.items(), key=lambda kv: kv[1])]
        if self.prev_open:
            self.prev_open = {}
            self.dirty = True
        return out

    def drop_prev_open(self):
        """不跑开机补回（热重载、秒重启、第一次装上、总开关关着、存档用了备份）：上次运行没等到结果的那几条算有结果了（宁少勿重）"""
        if self.prev_open:
            self.prev_open = {}
            self.dirty = True

    def conv(self, ck, t=None):
        """哪些对话有人说过话（问不到 NapCat 最近会话时才用；丢几秒不要紧，不催着存）"""
        self.convs[ck] = self.clock() if t is None else float(t)
        _trim(self.convs, CONV_MAX)

    def tries(self, key):
        v = self.done.get(key)
        return int(v[1]) if v else 0

    def mark_done(self, keys, now=None):
        now = self.clock() if now is None else now
        for k in keys:
            v = self.done.get(k)
            self.done[k] = [v[0] if v else now, (int(v[1]) if v else 0) + 1]
        _trim(self.done, DONE_MAX, key=lambda v: _f(v[0]))
        self.dirty = True

    def redo_keys(self, include_failed=True):
        """收到了但没回上的（重启打断的 + 模型出错的）→ 消息 id；include_failed=False：「模型出错也补」关了，只算重启打断的。
        并进正在回的那一轮的、别的补回占着的、延后着的不算（那一路自己会补）。
        open 里的不算（这次运行收到的还在走流程；上次运行的只给开机补回：take_open）"""
        out = set()
        held = self.held_keys()
        for r in self.pending + ([r for r in self.failed if not self._held(r, held=held)] if include_failed else []):
            out.update(r.get("keys") or [r.get("key")])
        return {k for k in out if k}

    # ───────── 占着（B4：交出去了、还没结局的补回）─────────
    def hold(self, keys, by, now=None) -> int:
        """这几条排进了一批补回 / 交出去了：先占着（不算补过；进了模型才 mark_done）。别人占着的不抢 → 这一下占上了几条"""
        now = self.clock() if now is None else float(now)
        by, n = str(by or ""), 0
        for k in keys or ():
            if not k:
                continue
            cur = self.held.get(k)
            if cur is not None and cur[0] != by and now - _f(cur[1]) < HOLD_TTL:
                continue
            self.held[k] = (by, now)
            n += 1
        _trim(self.held, HELD_MAX, key=lambda v: _f(v[1]))
        return n

    def unhold(self, keys=None, by=None) -> int:
        """撤掉占着的：by 给了只撤这个主人的（keys 不给 = 它占着的全部）→ 撤了几条"""
        if keys is None and by is None:
            return 0
        pool = list(self.held) if keys is None else [k for k in keys if k]
        n = 0
        for k in pool:
            cur = self.held.get(k)
            if cur is None or (by is not None and cur[0] != str(by)):
                continue
            self.held.pop(k, None)
            n += 1
        return n

    def holder(self, key, now=None) -> str:
        """谁占着这一条（'' = 没人）"""
        cur = self.held.get(key)
        if cur is None:
            return ""
        now = self.clock() if now is None else float(now)
        return str(cur[0]) if now - _f(cur[1]) < HOLD_TTL else ""

    def held_keys(self, now=None) -> set:
        """占着的 + 延后着的消息 id（别的路都不捡）"""
        now = self.clock() if now is None else float(now)
        out = {k for k, v in self.held.items() if now - _f(v[1]) < HOLD_TTL}
        return out | self.deferred_keys()

    def prune_holds(self, now=None) -> int:
        now = self.clock() if now is None else float(now)
        old = [k for k, v in self.held.items() if now - _f(v[1]) >= HOLD_TTL]
        for k in old:
            self.held.pop(k, None)
        return len(old)

    def _held(self, r, now=None, held=None) -> bool:
        """这条记录被占着（并进了正在回的那一轮 / 别的补回占着 / 延后着）"""
        if self._folding(r, now):
            return True
        hk = self.held_keys(now) if held is None else held
        return any(k in hk for k in _keys(r))

    # ───────── 延后的（B4：catchup-03）─────────
    def defer(self, rec) -> None:
        """放进延后队列（不算补过）：同一条消息已经在队里的，换成这一份（原因、行可能变了）。最多 DEFER_MAX 个对话，丢最早的"""
        if not isinstance(rec, dict):
            return
        keys = set(_keys(rec))
        self.deferred = [d for d in self.deferred if not (keys and set(_keys(d)) & keys)] + [rec]
        if len(self.deferred) > DEFER_MAX:
            self.deferred = self.deferred[-DEFER_MAX:]
        self._has_deferred = True
        self.dirty = True

    def take_deferred(self) -> list:
        """拿走延后队列里的全部（心跳里放行时用；放不行的再 defer 回去）"""
        out, self.deferred = self.deferred, []
        if out:
            self.dirty = True
        return out

    def deferred_keys(self) -> set:
        return {k for d in self.deferred for k in _keys(d)}

    # ───────── 直接记「没回上」（不经过 asking：B4）─────────
    def add_failed(self, rec, now=None, down=True):
        """一条没交给模型就没回上的记成「没回上」（请求还没发出去就失败了 / 探路失败、先停下的那几条）：
        跟 fail() 一样按消息 id 去重；down：这个会话记成挂着（等它回上一句再补）；先停下的那几条不记（任何一个会话回上了就放出来）"""
        if not isinstance(rec, dict):
            return None
        now = self.clock() if now is None else now
        keys = set(_keys(rec))
        r = dict(rec)
        r.setdefault("failed_at", now)
        self.failed = ([x for x in self.failed if not (set(_keys(x)) & keys)] + [r])[-FAILED_MAX:]
        if down:
            umo = str(r.get("umo") or "")
            md = self.sess_down.get(umo) or {"since": now, "n": 0}
            md["last"], md["n"] = now, int(md.get("n") or 0) + 1
            self.sess_down[umo] = md
            _trim(self.sess_down, SESS_MAX, key=lambda m: _f(m.get("last") or m.get("since")) if isinstance(m, dict) else 0.0)
        self.dirty = True
        return r

    def paused_failed(self, now=None) -> list:
        """探路失败、先停下的那几条（没被占着的）"""
        held = self.held_keys(now)
        return [r for r in self.failed if r.get("paused") and not self._held(r, now, held=held)]

    # ───────── 正在等模型回的 ─────────
    def ask(self, eid, rec):
        """找它的这一轮进了模型：记「正在等模型回」（存档时并进 asking，重启了就是「被打断的」）；它不再算 open"""
        self.asking[eid] = rec
        self.settle(*_keys(rec))
        _trim(self.asking, ASKING_MAX, key=lambda r: _f(r.get("t_req") or r.get("t")) if isinstance(r, dict) else 0.0)
        self.dirty = True

    def asking_rec(self, eid):
        return self.asking.get(eid)

    def ok(self, eid, unit, now=None, keys=()):
        """这个对话它回上了（并进这一轮的那几条算补过了）。keys：这一条自己的消息 id
        （没进模型、别的插件直接回出去的那种，也算有结果了：不再算 open）"""
        now = self.clock() if now is None else now
        r = self.asking.pop(eid, None)
        if r:
            self.settle(*_keys(r))
        if keys:
            self.settle(*keys)
        if r and r.get("folded"):
            self.fold_done(r["folded"], now)
        if unit:
            self.replied[unit] = now
            _trim(self.replied, REPLIED_MAX)
        self.dirty = True

    def drop(self, eid):
        """这一轮被别的插件拦了 / 不知道结果：不算没回上（并进这一轮的那几条放回去）"""
        r = self.asking.pop(eid, None)
        if r:
            self.settle(*_keys(r))
            self.dirty = True
        if r and r.get("folded"):
            self.fold_end(r["folded"])

    def fail(self, eid, why, now=None, cls=""):
        """这一轮模型出错没回上 → 记下来（等这个会话好了再补），这个会话记成挂着。
        cls（B6）：报错分类（core/errs.py classify）—— global 的别的会话回上了也补，session / unknown 只等它自己的会话"""
        now = self.clock() if now is None else now
        r = self.asking.pop(eid, None)
        if r is None:
            return None
        self.settle(*_keys(r))
        if r.get("folded"):
            self.fold_end(r["folded"])  # 并进来的那几条也没回上：放回去，下次跟这一条一起补
        r = dict(r, why=why, failed_at=now)
        if cls:
            r["cls"] = str(cls)
        r.pop("folded", None)
        keys = set(r.get("keys") or [r.get("key")])
        self.failed = ([x for x in self.failed if not (set(x.get("keys") or [x.get("key")]) & keys)] + [r])[-FAILED_MAX:]
        umo = str(r.get("umo") or "")
        md = self.sess_down.get(umo) or {"since": now, "n": 0}
        md["last"], md["n"] = now, int(md.get("n") or 0) + 1
        self.sess_down[umo] = md
        _trim(self.sess_down, SESS_MAX, key=lambda m: _f(m.get("last") or m.get("since")) if isinstance(m, dict) else 0.0)
        self.dirty = True
        return r

    def session_ok(self, umo, now=None):
        """这个会话回上了一句 → 它之前出错的记录（挂了多久）；本来就好好的 → None"""
        md = self.sess_down.pop(str(umo or ""), None)
        if md:
            self.dirty = True
        return md

    def failed_in(self, umo, now=None):
        """这个会话里等着补的（并进正在回的那一轮的、别的补回占着的、延后着的不算）"""
        held = self.held_keys(now)
        return [r for r in self.failed if str(r.get("umo") or "") == str(umo or "") and not self._held(r, now, held=held)]

    def drop_failed(self):
        """「模型出错没回上的也补」关了：记着的也不要了"""
        if self.failed or self.sess_down:
            self.failed, self.sess_down = [], {}
            self.dirty = True

    def replied_after(self, unit, t):
        return self.replied.get(unit, 0.0) > float(t)

    # ───────── 补完 ─────────
    def take_pending(self):
        """开机补回用：上次关掉时正在等模型回的（拿走）"""
        out, self.pending = self.pending, []
        self.dirty = True
        return out

    def _eligible(self, r, now, max_age):
        keys = r.get("keys") or [r.get("key")]
        if now - _f(r.get("t")) > max_age:
            return False
        if self.replied_after(r.get("unit") or "", _f(r.get("t"))):
            return False
        return not any(self.tries(k) >= MAX_TRIES for k in keys)

    def _global_of(self, r, also, before):
        """B6：这一条是 also 里那几个会话的全局故障（cls=global）、出错早于 before（那一句回上之前）"""
        if not also or r.get("cls") != "global" or str(r.get("umo") or "") not in also:
            return False
        return before is None or _f(r.get("failed_at"), _f(r.get("t"))) < float(before)

    def global_umos(self, before, max_age, exclude="", now=None) -> set:
        """B6（catchup-07）：别的会话里有全局故障（cls=global）没回上的、出错早于 before（这一句回上之前）、够格补的（没过期、
        它后来没回过、没补够次数、没被占着）→ 那几个会话。先停下的（paused）不算：它们本来就一起放出来"""
        now = self.clock() if now is None else float(now)
        held = self.held_keys(now)
        out = set()
        for r in self.failed:
            u = str(r.get("umo") or "")
            if not u or u == str(exclude or "") or r.get("paused") or r.get("cls") != "global":
                continue
            if _f(r.get("failed_at"), _f(r.get("t"))) >= float(before):
                continue
            if self._held(r, now, held=held) or not self._eligible(r, now, max_age):
                continue
            out.add(u)
        return out

    def take_failed(self, now, max_age, umo=None, paused=False, keep=False, also=None, before=None):
        """补回用：umo = 只拿这个会话的（它好了）；None = 都拿（手动补）。paused（B4）：探路失败、先停下的那几条不管是哪个会话的也一起拿
        （任何一个会话回上了一句就放出来）。没过期、它后来没回过、没补够次数的 → 拿走；拿的这几条里不够格的扔掉；
        别的会话的、并进正在回的那一轮的、别的补回占着的、延后着的留着。
        keep（B5：派发以后才删）：够格的只给出来、不拿走（main.py 交出去 / 放进延后 / 不补了的时候 forget_failed；
        补到一半被关掉、还没派的就还在这里），不够格的照样扔。
        also / before（B6：catchup-07）：另外几个会话（also）里全局故障的、出错早于 before 的也拿（那几个会话的 session 类照旧留着）"""
        kept, out = [], []
        held = self.held_keys(now)
        also = {str(u) for u in also or () if u}
        for r in self.failed:
            mine = (umo is None or str(r.get("umo") or "") == str(umo) or (paused and bool(r.get("paused")))
                    or self._global_of(r, also, before))
            if not mine or self._held(r, now, held=held):
                kept.append(r)
                continue
            if self._eligible(r, now, max_age):
                out.append(r)
                if keep:
                    kept.append(r)
        self.failed = kept
        self.dirty = True
        return out

    def forget_failed(self, keys) -> int:
        """这几条消息（main.py 交出去了 / 放进延后了 / 不补了）：「没回上」里带着它们的记录拿掉（B5：派发以后才删）→ 拿掉了几条"""
        ks = {k for k in keys or () if k}
        if not ks:
            return 0
        n0 = len(self.failed)
        self.failed = [r for r in self.failed if not (set(_keys(r)) & ks)]
        if len(self.failed) != n0:
            self.dirty = True
        return n0 - len(self.failed)

    # ───────── 撤回的 / 他后来重置了对话的（B6：catchup-10）─────────
    def forget_lines(self, keys, where=None) -> int:
        """这几条消息不补了（他撤回了）：没回上的、延后的、被打断的里按行删掉（同一条记录里别的行照补），
        收到了还没进模型的（open）、并进正在回那一轮的（folding）也划掉。where(记录)：只动它说是的那几条
        （多号部署：别的号那边同一个消息 id 的不动）→ 删掉了几行（open / folding 不算数）"""
        ks = {k for k in keys or () if k}
        if not ks:
            return 0

        def bad(_t, row_keys):
            return bool(set(row_keys) & ks)

        self.failed, a = _strip_list(self.failed, bad, where)
        self.deferred, b = _strip_list(self.deferred, bad, where)
        self.pending, c = _strip_list(self.pending, bad, where)
        n = a + b + c
        for k in ks:
            if self.open.pop(k, None) is not None or self.prev_open.pop(k, None) is not None:
                self.dirty = True
            self.folding.pop(k, None)
        if n:
            self.dirty = True
        return n

    def forget_unit(self, unit, before=None, pending=True) -> int:
        """他发了 reset / new（这个对话重来了）：他这个对话里 before 以前的（不给 = 全部）没回上的、延后的
        （pending=True 再加上被打断的）按行删掉 → 删掉了几行"""
        unit = str(unit or "")
        if not unit:
            return 0

        def mine(r):
            return str(r.get("unit") or "") == unit

        def bad(t, _keys_):
            return before is None or float(t) < float(before)

        self.failed, a = _strip_list(self.failed, bad, mine)
        self.deferred, b = _strip_list(self.deferred, bad, mine)
        c = 0
        if pending:
            self.pending, c = _strip_list(self.pending, bad, mine)
        if a + b + c:
            self.dirty = True
        return a + b + c

    # ───────── 被打断的（pending）：派发以后才删（B5）─────────
    def open_to_pending(self) -> int:
        """开机补回（B5）：上次 open 着的（收到了还没进模型）并进 pending —— 照样当成被打断的，这个对话翻完了才删
        （以前 take_open 拿走就没了：补到一半被关掉，下次就不补了）→ 并进去了几条"""
        recs = self.take_open()
        have = {k for r in self.pending for k in _keys(r)}
        add = [r for r in recs if not (set(_keys(r)) & have)]
        self.pending.extend(add)
        if add:
            self.dirty = True
        return len(add)

    def forget_pending(self, keys) -> int:
        """这几条被打断的已经补过了 / 翻完了不用补（B5）：从 pending 拿掉 → 拿掉了几条"""
        ks = {k for k in keys or () if k}
        if not ks:
            return 0
        n0 = len(self.pending)
        self.pending = [r for r in self.pending if not (_keys(r) and set(_keys(r)) <= ks)]
        if len(self.pending) != n0:
            self.dirty = True
        return n0 - len(self.pending)

    # ───────── 欠账（B5：catchup-C2）─────────
    def owe(self, pid, kind, frm, to=0.0, why="", *, scene="", peer="", froms=None, now=None, back=0.0) -> dict:
        """记一笔欠账（还没补完的一段）：平台、种类、从几点、到几点（0 = 还没连上：到连上为止）、原因；scene / peer：只欠这一个对话。
        同一个平台 + 种类 + 对话、而且没在补的那一笔：并进去（从几点取早的；到几点取晚的，有一边还没连上就算没连上；原因换成新的；
        再试的时间清掉 —— 有新的一段了，连上就补）。froms：开机那一笔（pid="*"）里各平台更早的起点 → 那一笔。
        back（B6）：它恢复的那一刻（只欠一个对话的那种记下来，下次再翻时「它后来回过了」照样只认这以前它说的话；并进去取晚的）"""
        now = self.clock() if now is None else float(now)
        pid, kind, scene, peer = str(pid or ""), str(kind or ""), str(scene or ""), str(peer or "")
        frm, to = float(frm or 0), float(to or 0)
        for e in self.owed:
            if e.get("id") in self.owed_busy:
                continue
            if (str(e.get("pid") or ""), str(e.get("kind") or ""), str(e.get("scene") or ""), str(e.get("peer") or "")) != (pid, kind, scene, peer):
                continue
            e["from"] = min(_f(e.get("from"), frm), frm)
            t0 = _f(e.get("to"))
            e["to"] = 0.0 if (not t0 or not to) else max(t0, to)
            if why:
                e["why"] = str(why)
            if back and float(back) > 0:
                e["back"] = max(_f(e.get("back")), float(back))
            e["at"], e["next"] = now, 0.0
            if froms:
                fs = dict(e.get("froms") or {}) if isinstance(e.get("froms"), dict) else {}
                for p, t in froms.items():
                    fs[str(p)] = min(_f(fs.get(p), float(t)), float(t))
                e["froms"] = fs
            self.dirty = True
            return e
        e = {"id": uuid.uuid4().hex[:12], "pid": pid, "kind": kind, "from": frm, "to": to, "why": str(why or ""), "at": now, "n": 0,
             "next": 0.0}
        if scene or peer:
            e["scene"], e["peer"] = scene, peer
        if back and float(back) > 0:
            e["back"] = float(back)
        if froms:
            e["froms"] = {str(p): float(t) for p, t in froms.items()}
        self.owed.append(e)
        if len(self.owed) > OWED_MAX:
            idle = sorted((x for x in self.owed if x.get("id") not in self.owed_busy), key=lambda x: _f(x.get("at")))
            drop = {id(x) for x in idle[: len(self.owed) - OWED_MAX]}
            self.owed = [x for x in self.owed if id(x) not in drop]
        self._has_owed = True
        self.dirty = True
        return e

    def owed_any(self):
        """开机那一笔（pid="*"：还没分给各平台的；正在补的不算）→ 那一笔 / None"""
        return next((e for e in self.owed if e.get("pid") == ANY_PID and e.get("id") not in self.owed_busy), None)

    def owed_of(self, pid, *, kinds=None, ready=False, idle=False, now=None, skip=()) -> list:
        """这个平台的欠账（不含 "*" 那一笔）。idle：不要正在补的；ready：只要现在就能补的（没在补、到了再试的时间、不在 skip 里）"""
        now = self.clock() if now is None else float(now)
        out = []
        for e in self.owed:
            if str(e.get("pid") or "") != str(pid) or (kinds and e.get("kind") not in kinds):
                continue
            busy = e.get("id") in self.owed_busy
            if (idle or ready) and busy:
                continue
            if ready and (e.get("id") in skip or _f(e.get("next")) > now):
                continue
            out.append(e)
        return out

    def take_owed(self, pid, now=None, skip=()) -> list:
        """拿这个平台现在能补的那几笔（标成正在补：别的路不再并进去，补完 settle_owed / 没补完 release_owed）"""
        out = self.owed_of(pid, ready=True, now=now, skip=skip)
        for e in out:
            self.owed_busy.add(e.get("id"))
        return out

    def settle_owed(self, ids) -> int:
        """补完了：划掉 → 划掉了几笔"""
        ids = {i for i in ids or () if i}
        n0 = len(self.owed)
        self.owed = [e for e in self.owed if e.get("id") not in ids]
        self.owed_busy -= ids
        if len(self.owed) != n0:
            self.dirty = True
        return n0 - len(self.owed)

    def release_owed(self, ids, *, why="", fail=False, delay=0.0, now=None) -> list:
        """没补完：放回去接着欠（why 给了换原因）。fail：这一次算试过没成（n + 1，OWED_RETRY 秒以后再试；试够 OWED_TRIES 次就不再试、划掉）；
        delay：不算试过，只是隔这么久再试（NapCat 连着但卡住了：别一直去敲它）→ 不再试了的那几笔"""
        now = self.clock() if now is None else float(now)
        ids = {i for i in ids or () if i}
        gone = []
        for e in self.owed:
            if e.get("id") not in ids:
                continue
            if why:
                e["why"] = str(why)
            if delay and float(delay) > 0:
                e["next"] = max(_f(e.get("next")), now + float(delay))
            if fail:
                e["n"] = int(_f(e.get("n"))) + 1
                e["next"] = now + OWED_RETRY
                if e["n"] >= OWED_TRIES:
                    gone.append(e)
        self.owed_busy -= ids
        if gone:
            g = {id(e) for e in gone}
            self.owed = [e for e in self.owed if id(e) not in g]
        if ids:
            self.dirty = True
        return gone

    def prune_owed(self, now=None, max_age=0) -> list:
        """过期的欠账清掉（跟「最长补多久」一起过期）：有终点的、终点比「最长补多久」还早 → 那一段里已经没有能补的了；
        还没终点的（还在等 QQ 连上）最多留 keep_for(max_age)（至少 2 天）。正在补的不动 → 清掉的那几笔"""
        now = self.clock() if now is None else float(now)
        try:
            ma = float(max_age or 0) or 7200.0
        except (TypeError, ValueError):
            ma = 7200.0
        gone, kept = [], []
        for e in self.owed:
            to = _f(e.get("to"))
            if e.get("id") not in self.owed_busy and ((to and now - to > ma) or now - _f(e.get("at"), now) > keep_for(ma)):
                gone.append(e)
            else:
                kept.append(e)
        if gone:
            self.owed = kept
            self.dirty = True
        return gone

    def _folding(self, r, now=None):
        now = self.clock() if now is None else now
        return any(now - self.folding.get(k, -1e18) < FOLD_HOLD for k in (r.get("keys") or [r.get("key")]) if k)

    def is_folding(self, key, now=None) -> bool:
        """这一条正并进他又来找它的那一轮（还没结果，最多 FOLD_HOLD 秒）"""
        now = self.clock() if now is None else now
        return bool(key) and now - self.folding.get(key, -1e18) < FOLD_HOLD

    def fold_for(self, unit, now, max_age):
        """他本人又来找它了：他之前没回上的那几条（够格的、没被别的那一轮占着的、不在途也不在延后队列里的）→ 并进这一轮"""
        held = self.held_keys(now)
        return [r for r in self.failed
                if (r.get("unit") or "") == unit and not self._held(r, now, held=held) and self._eligible(r, now, max_age)]

    def fold_start(self, keys, now=None):
        """并进这一轮了：先占着（不拿走：这一轮回上了才算补过）"""
        now = self.clock() if now is None else now
        for k in keys or ():
            if k:
                self.folding[k] = now

    def fold_end(self, keys):
        """那一轮没回上 / 被拦了：放回去，等下次"""
        for k in keys or ():
            self.folding.pop(k, None)

    def fold_done(self, keys, now=None):
        """并进去的那一轮回上了：这几条算补过了（B6：延后里并进去的那几行也划掉，同一条延后里没并进去的照旧等放行）"""
        keys = set(k for k in keys or () if k)
        if not keys:
            return
        self.fold_end(keys)
        self.failed = [r for r in self.failed if not (set(r.get("keys") or [r.get("key")]) & keys)]
        self.deferred, _ = _strip_list(self.deferred, lambda _t, ks: bool(set(ks) & keys))
        self.mark_done(keys, now)

    # ───────── 掉线记录 ─────────
    def log_outage(self, rec):
        self.outages = (self.outages + [rec])[-LOG_MAX:]
        self.dirty = True

    def prune(self, now=None, keep_sec=4 * 3600, max_age=0):
        """按时间清（心跳里每十分钟一次）：收到过、没回上的、被打断的、open 留 keep_sec 秒；
        补过的、它回过谁留 keep_for(max_age)（至少 2 天；max_age =「最长补多久」，秒）；对话留 7 天。再按条数封顶"""
        now = self.clock() if now is None else now
        keep_done = keep_for(max_age)
        self.seen = {k: v for k, v in self.seen.items() if now - v < keep_sec}
        self.done = {k: v for k, v in self.done.items() if now - _f(v[0]) < keep_done}
        self.replied = {k: v for k, v in self.replied.items() if now - v < keep_for(max_age, REPLIED_KEEP)}
        self.convs = {k: v for k, v in self.convs.items() if now - v < CONV_KEEP}
        self.failed = [r for r in self.failed if now - _f(r.get("t")) < keep_sec][-FAILED_MAX:]
        self.pending = [r for r in self.pending if now - _f(r.get("t")) < keep_sec][-200:]
        self.open = {k: t for k, t in self.open.items() if now - t < keep_sec}
        self.prev_open = {k: t for k, t in self.prev_open.items() if now - t < keep_sec}
        for eid in [e for e, r in self.asking.items() if now - _f(r.get("t_req") or r.get("t")) > 6 * 3600]:
            self.asking.pop(eid, None)
        self.folding = {k: t for k, t in self.folding.items() if now - t < FOLD_HOLD}
        self.prune_holds(now)
        # 延后的：心跳每 30 秒放行一次时就按「最长补多久」记「让路期间过期」拿掉了；这里只兜底（太老的、手改坏的）
        dl = [d for d in self.deferred if now - _f(d.get("t"), now) < keep_sec]
        if len(dl) != len(self.deferred):
            self.deferred = dl
        _trim(self.seen, SEEN_MAX)
        _trim(self.done, DONE_MAX, key=lambda v: _f(v[0]))
        _trim(self.replied, REPLIED_MAX)
        _trim(self.convs, CONV_MAX)
        _trim(self.sess_down, SESS_MAX, key=lambda m: _f(m.get("last") or m.get("since")) if isinstance(m, dict) else 0.0)
        _trim(self.qq_seen, SEEN_PLATS)
        self.dirty = True



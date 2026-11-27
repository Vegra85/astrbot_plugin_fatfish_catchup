# -*- coding: utf-8 -*-
"""翻聊天记录（B5：catchup-08 按复核缩过的部分 + catchup-C2 ③）。纯逻辑，不依赖 AstrBot：调接口的函数（call）、睡觉的函数（sleep）
由调用方传进来（main.py 给包了 fk.call_onebot 的那一层和 asyncio.sleep；单测给假的，不真等）。

  fetch(call, scene, peer, since, sleep=…) → Got：从最新的往回翻，翻到 since 以前为止
    - 每页失败重试 2 次，分别等 1 秒、2 秒（NapCat 刚连上时偶尔超时；以前一页出错整个对话就放弃，拉到的也扔）
    - 只在 ActionFailed（协议端收到了请求、但说不行）时换一种参数风格马上再试一次（一次 fetch 只换一次，不算在重试里）：
        napcat：message_seq + count + reverseOrder（游标取最早那条的 message_seq，没有就用 message_id）
        msgid ：message_id + count + reverse_order（SnowLuma、Lagrange 一类；第一页不带 message_id）
      换了以后后面几页接着用它；换了也不行就退回原来的风格照常重试
    - 按时间停：这一页最早的一条早于等于 since → 翻到了。空页、这一页全看过了、游标不动、游标绕回、没有游标 → 停；
      硬上限 PAGES 页（私聊、群一样）
    - 不再把「条数少于 count」当成翻到头（go-cqhttp 一类不认 count、固定返回一批，以前第一页就会停）
    - 重试完还拿不到：留着已经拿到的（ok=False；main.py 用它们照补，这个对话记一笔欠账、下次再试）
    停下的原因在 Got.stop（main.py 打码以后写日志）。
  secs(v)：时间戳 → 秒（大于 1e10 的当毫秒，折成秒）；拿不到 → default

协议端识别（get_version_info）不在这里：完整的识别放到 B8 的自检里，只用来展示。
"""

import asyncio
from types import SimpleNamespace

PAGES = 6  # 最多翻几页（私聊、群一样；以前 3 页）
WAITS = (1.0, 2.0)  # 一页失败以后重试：第一次等 1 秒、第二次等 2 秒
COUNT = {"private": 30, "group": 50}  # 每页要几条
NAPCAT, MSGID = "napcat", "msgid"
STYLE_NAME = {NAPCAT: "message_seq + reverseOrder", MSGID: "message_id + reverse_order"}

# 停下的原因
REACHED = "翻到了"
EMPTY = "空页（没有更早的了）"
SEEN_ALL = "这一页都看过了（到头了）"
STUCK = "游标不动"
LOOP = "游标绕回"
NO_CURSOR = "没有游标"
CAP = f"到页数上限（{PAGES} 页）"
FAILED = "重试完还拿不到"
NORMAL = frozenset({REACHED, EMPTY, SEEN_ALL})  # 正常停下的（main.py 只记 debug）；别的写 info / warning


def secs(v, default=0.0) -> float:
    """时间戳 → 秒：大于 1e10 的当毫秒（有的协议端给毫秒），折成秒；字符串也认；拿不到 → default"""
    try:
        t = float(v)
    except (TypeError, ValueError):
        return default
    if t != t:  # NaN
        return default
    return t / 1000.0 if t > 1e10 else t


def action_failed(e) -> bool:
    """aiocqhttp 的 ActionFailed（协议端收到了请求、但执行失败：参数不认、群不存在……）：按类名认，不 import aiocqhttp"""
    try:
        return any(getattr(c, "__name__", "") == "ActionFailed" for c in type(e).__mro__)
    except Exception:  # noqa: BLE001
        return False


def _id(x):
    s = str(x if x is not None else "").strip()
    return int(s) if s.isdigit() else s


def params(style, scene, peer, cursor=None, count=None) -> dict:
    """一页的参数。napcat：message_seq（0 = 最新）+ count + reverseOrder=False；msgid：count + reverse_order=True，有游标才带 message_id"""
    p = {"user_id": _id(peer)} if scene == "private" else {"group_id": _id(peer)}
    n = int(count or COUNT.get(scene, 30))
    if style == MSGID:
        p.update(count=n, reverse_order=True)
        if cursor:
            p["message_id"] = _id(cursor)
        return p
    p.update(message_seq=_id(cursor) if cursor else 0, count=n, reverseOrder=False)
    return p


def page_msgs(d) -> list:
    """接口回来的一页 → [消息]（{"messages": [...]} 或者直接是列表；别的都当空页）"""
    msgs = d.get("messages") if isinstance(d, dict) else (d if isinstance(d, list) else None)
    return [m for m in (msgs or []) if isinstance(m, dict)]


def cursor_of(m, style):
    """下一页的游标：从这一页最早的那条取（napcat：message_seq，没有就 message_id；msgid：message_id）→ 值 / None"""
    if not isinstance(m, dict):
        return None
    v = m.get("message_id") if style == MSGID else (m.get("message_seq") or m.get("message_id"))
    return None if v in (None, "", 0, "0") else v


def _mid(m) -> str:
    v = m.get("message_id") if isinstance(m, dict) else None
    return "" if v is None else str(v)


class _Failed(Exception):
    def __init__(self, err):
        super().__init__(repr(err))
        self.err = err


def _other(style):
    return MSGID if style == NAPCAT else NAPCAT


async def _page(call, api, scene, peer, oldest, count, st, sleep, waits, got):
    """取一页：失败重试 len(waits) 次（各等 waits[i] 秒）；ActionFailed 且这次 fetch 还没换过风格 → 换一种马上再试一次（不算在重试里）"""
    attempt = 0
    while True:
        try:
            got.calls += 1
            return await call(api, **params(st["style"], scene, peer, cursor_of(oldest, st["style"]), count))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            err = e
            if action_failed(e) and st["alt"]:
                st["alt"] = False
                alt = _other(st["style"])
                try:
                    got.calls += 1
                    d = await call(api, **params(alt, scene, peer, cursor_of(oldest, alt), count))
                    st["style"], got.style, got.switched = alt, alt, True
                    return d
                except asyncio.CancelledError:
                    raise
                except Exception as e2:  # noqa: BLE001  换了也不行：退回原来的风格照常重试
                    err = e2
            if attempt >= len(waits):
                raise _Failed(err)
            got.retries += 1
            await sleep(float(waits[attempt]))
            attempt += 1


async def fetch(call, scene, peer, since, *, sleep, style=NAPCAT, pages=PAGES, waits=WAITS, count=None):
    """从最新的往回翻 (scene, peer) 的聊天记录，翻到 since 以前为止 → Got：
      msgs      拿到的消息（原样的 OneBot 消息，按 message_id 去重；顺序随接口）
      ok        翻完了没有（False = 重试完还拿不到：msgs 是已经拿到的那些）
      stop      停下的原因（REACHED / EMPTY / SEEN_ALL / STUCK / LOOP / NO_CURSOR / CAP / FAILED）
      style     最后用的参数风格（换过就是 msgid；main.py 记下来，这个平台下次直接用它）；switched：这次换过
      pages     拿到了几页；calls：调了几次接口；retries：重试了几次；error：最后一次的错；oldest：拿到的最早一条的时间（秒）
    call(api, **params)：调接口（main.py 给 fk.call_onebot 包的那一层：带超时、多个号时带 self_id）；sleep(秒)：重试前等"""
    api = "get_friend_msg_history" if scene == "private" else "get_group_msg_history"
    st = {"style": style if style in STYLE_NAME else NAPCAT, "alt": True}
    out, ids, used = [], set(), set()
    got = SimpleNamespace(msgs=out, ok=True, stop="", style=st["style"], switched=False, pages=0, calls=0, retries=0, error=None,
                          oldest=0.0)
    oldest = None  # 上一页最早的那条（下一页的游标从它取：两种风格各取各的）
    prev = None
    while True:
        if got.pages >= max(1, int(pages)):
            got.stop = CAP
            break
        cur = cursor_of(oldest, st["style"]) if oldest is not None else None
        if oldest is not None:
            if cur is None:
                got.stop = NO_CURSOR
                break
            if prev is not None and str(cur) == str(prev):
                got.stop = STUCK
                break
            if str(cur) in used:
                got.stop = LOOP
                break
        try:
            d = await _page(call, api, scene, peer, oldest, count, st, sleep, waits, got)
        except _Failed as f:
            got.ok, got.stop, got.error = False, FAILED, f.err
            break
        got.pages += 1
        cur = cursor_of(oldest, st["style"]) if oldest is not None else None  # 换过风格的话，这一页用的是新风格的游标
        if cur is not None:
            used.add(str(cur))
            prev = cur
        msgs = page_msgs(d)
        if not msgs:
            got.stop = EMPTY
            break
        fresh = [m for m in msgs if _mid(m) and _mid(m) not in ids]
        if not fresh:
            got.stop = SEEN_ALL
            break
        ids.update(_mid(m) for m in fresh)
        out.extend(fresh)
        oldest = min(fresh, key=lambda m: secs(m.get("time")))
        t_old = secs(oldest.get("time"))
        got.oldest = t_old if not got.oldest else min(got.oldest, t_old)
        if t_old <= float(since):
            got.stop = REACHED
            break
    return got

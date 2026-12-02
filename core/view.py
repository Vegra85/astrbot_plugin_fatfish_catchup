# -*- coding: utf-8 -*-
"""给人看的那几样怎么组装（纯函数，不依赖 AstrBot）：/补回 的回复、面板 state 接口的数据、日志里带人和对话的那几句。

一律打码（统一做法一.2）：群号 → 群#xxxx、QQ 号 → 人#xxxx、名字只留第一个字、UMO 去号码；
原话预览面板 60 字（先打掉 5 位以上的数字再截：fishkit 的 clip / Masker.text）。日志里不放原话。
按谁在看过滤（core/fk.py 的 reply_scope）：群里只列本群的；私聊里的 AstrBot 管理员看全部；私聊里的普通人只看他自己的。
条数（这一次一共补了几个对话、没补的各类原因几条）照写全部的：只有数，没有人。
Masker（fishkit）由 main.py 当参数传进来（这里不 import fishkit）。

面板（B9：catchup-16 + 统一做法四；v0.3.0 起页面是 9 个插件共用的外壳 views/panel/fishkit_panel.js（统一做法十.2），
main.py 只取数，怎么拼都在这里，单测直接测）：
  panel_state    state 接口（GET，便宜，15 秒轮询）：snapshot（老的那几个键一个不少：outages[].kind、hooked、failed… e2e / 老单测在读）
                 + 顶栏（版本、AstrBot 版本、总开关）、状态块第二行的数（brief：今天补了几次、等着补的几个）、
                 「最有用的那一块」（recent：最近补回的几条）、最近一次掉线、协议端自检那几行、演习还剩几次
  doctor_view    doctor 接口：体检的三.2 结构（十.1：五级、headline、peers、要处理 / 建议带 faq）；时间戳换成「13:40」（JSON 里没有 5 位以上的数字）
  spend_view     spend 接口（十.2 的「花了多少」四列）：默认不额外调模型（brief.off）；补回那一轮（对话模型）的次数、token 今天 / 近 7 天；
                 不调模型的几样（演习、贴表情、私聊通知管理员）写在表下面的小字里
  parse_action   action 接口（四.6 / 十一）：op 白名单 run / drill / recheck / reveal / set_conf / conf_ack / hold / unhold，
                 参数检查；不认识的回一句人话
  holds_panel    「这一阵」（十一.4）：fishkit Holds.view() 去掉时间戳、还剩多久写成分钟
打码（四.4）：人 / 群一律给 Masker.panel_item 的编号（人#xxxx / 群#xxxx）和 ref（12 个字母，面板「显示完整号码」的 reveal 认它），
名字只留首字；原话、原因里出现的群友名字也换成首字（name_rx）；full=True（面板开了「显示完整号码」）才在同一条里加
raw_id / raw_name / raw_where（原号、全名）。最后整份过一遍 safe：字符串里 5 位以上的数字 →「[号]」、≥ 1 万的数写成「1.2万」，
raw_ 开头的字段原样。
"""

import math
import re
from datetime import date, timedelta
from types import SimpleNamespace

from .notes import (KIND_NAME, ago, defer_counts, gap_text, hhmm, mask_where, note_text, remask_text, skipped_text, span_text,
                    status_text, unit_where, where_of)

PREVIEW_PANEL = 60  # 面板里原话、原因最多几个字
OFF_NOTE = "（「开启 鱼力max · 掉线补回」关着：不补）"  # 十一.1：不写「总开关」，写配置页上真有的项名


# ───────── 谁能看到什么 ─────────
def sees_all(aud):
    """aud=None（日志、面板）或者私聊里的 AstrBot 管理员：看全部（照样打码）"""
    return aud is None or bool(aud.get("all_groups"))


def visible(r, aud):
    """一个对话 / 一条记录（带 scene、peer、uid）给不给这个人看：群里只给本群的；私聊里的普通人只给他自己的"""
    if sees_all(aud):
        return True
    if not isinstance(r, dict):
        return False
    if aud.get("where") == "group":
        gid = str(aud.get("only_group") or "")
        return bool(gid) and r.get("scene") == "group" and str(r.get("peer") or "") == gid
    uid = str(aud.get("only_user") or "")
    return bool(uid) and str(r.get("uid") or "") == uid


def note_visible(x, aud):
    """备注：不带对话的（「QQ 没连上」）谁都能看；带了的照 visible（私聊的备注 peer 就是那个人的号）"""
    if not isinstance(x, dict):
        return False
    if not x.get("scene") or sees_all(aud):
        return True
    if x.get("scene") == "private":
        return visible({"scene": "private", "peer": x.get("peer"), "uid": x.get("peer")}, aud)
    return visible({"scene": "group", "peer": x.get("peer"), "uid": ""}, aud)


def _notes_text(o, aud, m):
    notes = o.get("notes")
    if isinstance(notes, list):
        texts = [note_text(x, m) if x.get("what") else remask_text(x.get("text"), m)
                 for x in notes if note_visible(x, aud) and (x.get("what") or x.get("text"))]
        return "；".join(dict.fromkeys(t for t in texts if t))
    return remask_text(o.get("note"), m) if sees_all(aud) else ""  # 还没整理过的老记录（读存档时会整理，不该走到这）：只给看全部的人


def _skipped(o, m, field="skipped"):
    """掉线记录里的 {原因: 条数}（「没补」那一节；field="deferred"：「延后」那一节）→ 原因过一遍打码"""
    out = {}
    sk = o.get(field) if isinstance(o.get(field), dict) else {}
    for k, v in sk.items():
        try:
            v = int(v)
        except (TypeError, ValueError):
            continue
        kk = m.text(k, 0)
        out[kk] = out.get(kk, 0) + v
    return out


def outage_view(o, aud, m):
    """一条掉线记录 → 给这个人看的那份（打码、过滤；时间戳照留，status_text 要拿来算「几点到几点」）"""
    units = [u for u in (o.get("units") or []) if isinstance(u, dict)]
    out = {
        "kind": o.get("kind"), "from": o.get("from"), "to": o.get("to"), "at": o.get("at"),
        "units": [{"where": where_of(u, m), "n": u.get("n")} for u in units if visible(u, aud)],
        "skipped": _skipped(o, m), "deferred": _skipped(o, m, "deferred"), "note": _notes_text(o, aud, m),
    }
    if o.get("reacted"):
        out["reacted"] = o.get("reacted")  # B7：贴了几个表情（只有数）
    return out


def deferred_view(d, m):
    """延后队列里的一条 → 给人看的那份（打码；原因再过一遍打码：兄弟插件给的字）"""
    return {"scene": d.get("scene"), "peer": d.get("peer"), "uid": d.get("uid"), "lines": list(d.get("lines") or []),
            "why": m.text(d.get("why") or "延后", 60)}


# ───────── 欠账（B5：catchup-C2）─────────
OWED_MARGIN = {"restart": 60, "napcat": 30}  # 欠账里记的起点往前多看了这么久（跟 main.py _outage_rec 显示时加回去的一样）


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def owed_line(e, m, now=None, tz=None):
    """一笔欠账 → 给人看的一句（打码）：
    「AstrBot 重启那段（10:00 起，平台 napcat：QQ 一直没连上）」「群#k3fa（拿不到记录，试过 1 次）」"""
    if not isinstance(e, dict):
        return ""
    why = m.text(e.get("why") or "还没补完", 40)
    n = int(_f(e.get("n")))
    tail = f"，试过 {n} 次" if n > 0 else ""
    scene, peer = str(e.get("scene") or ""), str(e.get("peer") or "")
    if scene in ("private", "group") and peer:
        where = m.gid(peer) if scene == "group" else f"私聊 {m.uid(peer)}"
        return f"{where}（{why}{tail}）"
    kind = str(e.get("kind") or "")
    frm = _f(e.get("from"))
    since = f"{hhmm(frm + OWED_MARGIN.get(kind, 0), now, tz)} 起" if frm else ""
    pid = str(e.get("pid") or "")
    plat = f"平台 {m.text(pid, 24)}" if pid and pid != "*" else ""
    head = "，".join(x for x in (since, plat) if x)
    return f"{KIND_NAME.get(kind, kind)}那段（{head + '：' if head else ''}{why}{tail}）"


def owed_visible(e, aud):
    """欠账给不给这个人看：一整段的（不带对话）谁都能看（只有时间和平台）；只欠一个对话的照 note_visible"""
    if not isinstance(e, dict):
        return False
    if not e.get("scene"):
        return True
    return note_visible({"scene": e.get("scene"), "peer": e.get("peer")}, aud)


def owed_lines(owed, aud, m, now=None, tz=None):
    """欠账 → 给这个人看的那几句（按谁在看过滤、打码），先记的在前"""
    es = sorted((e for e in owed or () if isinstance(e, dict)), key=lambda e: _f(e.get("at")))
    return [s for s in (owed_line(e, m, now, tz) for e in es if owed_visible(e, aud)) if s]


# ───────── /补回 ─────────
def scope_of(aud, last, failed_total, deferred_total=0, owed_total=0):
    """status_text 的 scope：看全部的 → None（老样子）；群里 / 私聊的普通人 → 一个都没有时怎么说、为什么只列这些、全部的条数"""
    if sees_all(aud):
        return None
    group = aud.get("where") == "group"
    return {
        "none": "本群没有" if group else "没有你的",
        "why": "群里只列本群的，全部明细：AstrBot 管理员私聊发 /补回" if group else "只列你自己的",
        "units_total": len([u for u in ((last or {}).get("units") or []) if isinstance(u, dict)]),
        "failed_total": int(failed_total or 0),
        "deferred_total": int(deferred_total or 0),
        "owed_total": int(owed_total or 0),
    }


def reply_text(tr, conf, now, tz, version, on, aud, m, head=None):
    """/补回 的回复：最近一次掉线补了谁（按谁在看过滤、打码）、没补的各类原因几条（全部的）、延后的（原因）、模型出错等着补的、
    还欠着的（B5：QQ 一直没连上 / 拿不到记录）、设置。head（B8）：最前面的几行（体检汇总、协议端自检），不给 = 跟以前一样"""
    last = tr.outages[-1] if tr.outages and isinstance(tr.outages[-1], dict) else None
    dq = [d for d in (getattr(tr, "deferred", None) or []) if isinstance(d, dict)]
    ow = [e for e in (getattr(tr, "owed", None) or []) if isinstance(e, dict)]
    view = SimpleNamespace(
        outages=[outage_view(last, aud, m)] if last else [],
        failed=[r for r in tr.failed if visible(r, aud)],
        deferred=[deferred_view(d, m) for d in dq if visible(d, aud)],
        owed_lines=owed_lines(ow, aud, m, now, tz),
    )
    return status_text(view, conf, now, tz, version, on, scope=scope_of(aud, last, len(tr.failed), len(dq), len(ow)), head=head)


def run_line(rec, m, aud=None):
    """补完一次的那一行（日志、「/补回 现在」的回复、面板手动补的回执）：
    「AstrBot 重启：补了 2 个对话（私聊 阿*（2 条）、群#k3fa 阿*（2 条））；没补：太久以前 1 条…；群#x9pe 拿不到聊天记录」。
    aud=None：全部（日志、面板）；群里 / 私聊的普通人：只列他该看的对话和备注，几个对话照写全部的"""
    units = [u for u in (rec.get("units") or []) if isinstance(u, dict)]
    vis = [u for u in units if visible(u, aud)]
    kind = rec.get("kind")
    s = f"{KIND_NAME.get(kind, kind)}：补了 {len(units)} 个对话"
    if rec.get("owed"):
        s = "接着补欠着的（拿不到记录的那几个对话）· " + s  # B5：别跟原来那一次的「AstrBot 重启：补了…」混在一起
    inner = "、".join(where_of(u, m) + "（" + str(u.get("n")) + " 条）" for u in vis[:6])
    hide = ""
    if not sees_all(aud) and len(vis) < len(units):
        hide = "本群以外的不列" if aud.get("where") == "group" else "只列你自己的"
    if inner or hide:
        s += "（" + "；".join(x for x in (inner, hide) if x) + "）"
    sk = _skipped(rec, m)
    if sk:
        s += f"；没补：{skipped_text(sk)}"
    dsum = _skipped(rec, m, "deferred")
    if dsum:
        s += f"；延后：{skipped_text(dsum)}"  # B4：让路的不扔，放行了再补（格式跟「没补」一样）
    if _int(rec.get("reacted")) > 0:
        s += f"；贴了表情 {_int(rec.get('reacted'))} 个"  # B7（catchup-C6）：开了「没补的贴个表情」
    note = _notes_text(rec, aud, m)
    if note:
        s += f"；{note}"
    return s


def _int(v):
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


# ───────── 日志里带人 / 对话的那几句（main.py 再加 [掉线补回] 前缀、过一遍 fk.clip）─────────
def log_boot(version, on, prev, clean, boot, gap, prev_text, restored=False):
    """开机那一行：e2e 认「v」「第一次装上」「上次活着是」「中间空了」「不跑开机补回」这几处原文。时长写成「3 小时」（不写原始秒数）。
    restored：存档坏了、用的是备份（备份里的「收到过 / 补过」不全）→ 这次不跑开机补回"""
    if not prev:
        why = "：第一次装上，从现在开始记"
    elif restored and not boot:
        why = f"：上次活着是 {prev_text}（存档坏了、用的是备份，备份里的「收到过 / 补过」不全）→ 不跑开机补回（要补就 /补回 现在）"
    elif boot:
        why = f"：上次活着是 {prev_text}（中间空了 {gap_text(gap)}{'' if clean else '，上次没正常关'}）→ QQ 连上以后看看有没有要补的"
    else:
        why = f"：上次正常关、中间只空了 {gap_text(gap)}（热重载 / 改配置 / 秒重启）→ 不跑开机补回"
    return f"v{version} 已启用{'' if on else OFF_NOTE}{why}"


def log_rec(r, tail, m):
    """「群#k3fa 老* 这一轮模型出错没回上…」：r 带 scene、peer、uid、name（找它的那一条 / 补回那一轮的 extra / 没回上的记录）"""
    return f"{where_of(r, m)}{tail}"


def log_dispatch(u, first_text, m):
    return f"补 {where_of(u, m)}：{len(u.get('lines') or [])} 条（最早 {first_text}）→ 交给模型回"


def log_send_fail(u, err, m):
    return f"补 {where_of(u, m)} 没成：{m.text(repr(err), 120)}"


def log_history_fail(scene, peer, err, m):
    w = f"私聊 {m.uid(peer)}" if scene == "private" else m.gid(peer)
    return f"拿 {w} 的聊天记录失败：{m.text(repr(err), 120)}"


def log_back(umo, since_text, n, m):
    """e2e 认「回上了一句」。UMO 带着群号 / QQ 号：打成「napcat:群#k3fa」"""
    return f"{m.umo(umo)} 回上了一句（这个会话从 {since_text} 起出错）→ 15 秒后补这个会话没回上的 {n} 条"


def log_fold(rec, n, m, kind=""):
    """他本人又来找它：之前没回上的并进这一轮。kind（B6）：并进来的里有掉线时发的（补回还没轮到他，他先开口了）"""
    if kind and kind != "model":
        return f"{where_of(rec, m)} 先开口了（补回还没轮到他）：他之前没回上的 {n} 条并进这一轮一起回"
    return f"{where_of(rec, m)} 又来找它了：他之前没回上的 {n} 条并进这一轮一起回"


# ───────── B6：撤回 / 重置 / 全局故障跨会话补 ─────────
def log_recall(scene, peer, uid, n, m):
    """他撤回了一条：没回上 / 延后 / 被打断里对应的几行不补了"""
    return f"{mask_where(scene, peer, uid, '', m)} 撤回了一条 → 没回上 / 延后里对应的 {n} 条不补了"


def log_reset(r, n, m):
    """他发了 reset / new：他这个对话之前没回上 / 延后的不补了"""
    return f"{where_of(r, m)} 重置了对话（reset / new）→ 他这之前没回上 / 延后的 {n} 条不补了"


def log_back_global(umo, k, n, m):
    """任何一个会话回上了一句：别的会话里全局故障没回上的也排着补（每个会话 30 分钟最多一次）"""
    return (f"{m.umo(umo)} 回上了一句（模型好了）→ 15 秒后另外补 {k} 个会话里全局故障（超时 / 限流 / 欠费这类）没回上的 {n} 条"
            "（每个会话 30 分钟最多一次）")


# ───────── B4：派发流水线的几句 ─────────
def log_back_paused(umo, n, m):
    """任何一个会话回上了一句：先停下的那几条（探路失败）排着一起接着补"""
    return f"{m.umo(umo)} 回上了一句（模型好了）→ 15 秒后接着补之前先停下的 {n} 条（补的时候模型又出错，先停了）"


def log_hush(info, m):
    """补回那一轮模型又出错：不发报错、不 @（C1①）"""
    return f"{where_of(info, m)}：补回那一轮模型又出错 → 不发报错、不 @（等这个会话回上了一句再补）"


def log_cleared(info, m):
    """补回那一轮被别的插件清空了（C3）：不加 @，算处理过"""
    return f"{where_of(info, m)}：补的这句被别的插件清空了（比如输出增强的拦截词）→ 不加 @，算处理过"


def log_pause(n_conv, n_lines):
    """一批补回的第一条（探路）没回上：剩下的先停"""
    return f"补的第一条模型又出错了：剩下的 {n_conv} 个对话（{n_lines} 条）先不补，哪个会话回上了一句再一起接着补"


def log_pause_retry(n_conv, n_lines, minutes=5):
    """复查（11-27）：「模型出错没回上的也补」关着时探路失败 —— 剩下的（掉线那段翻来的、延后放出来的）不扔：放进延后，过几分钟再试一次"""
    return (f"补的第一条模型又出错了：剩下的 {n_conv} 个对话（{n_lines} 条）放进延后，{int(minutes)} 分钟后再试"
            "（「模型出错没回上的也补」关着：不等哪个会话回上了一句）")


def log_captured(r, m, kept=True):
    """复查（11-27）：补回那一轮在跑的时候，同一个会话里有人（他本人 / 群里别人）的话被 AstrBot 并进了这一轮，这一轮又出错了：
    kept → 他这句记成「没回上」（这个会话回上了一句再补）；不然（「模型出错没回上的也补」关着）→ 报错照常发出去（不 @、不引用）"""
    if kept:
        return f"{where_of(r, m)} 这一句被并进了补回那一轮、那一轮模型出错了 → 记成没回上（这个会话回上了一句再补）"
    return f"{where_of(r, m)} 这一句被并进了补回那一轮、那一轮模型出错了 → 报错照常发出去（不 @、不引用），不然他什么都收不到"


def log_yield(row):
    """装了让路表里的别家插件：开机说一次（core/yields.py 的一行）"""
    return f"装了{row.get('name')}：{row.get('what')}（要改：{row.get('fix')}）"


# ───────── B5：欠账、开机各等各的、翻记录 ─────────
def log_never(minutes, pids, m):
    """开机等满了 QQ 还没连上：不放弃，欠账留着（e2e 不认这一句）"""
    ps = "、".join(m.text(p, 24) for p in pids) if pids else "还没加载出来"
    return (f"开机 {int(minutes)} 分钟了 QQ 还没连上（平台：{ps}）：那段先记成欠账，"
            "之后第一次连上就补（仍按「最长补多久」算，太久以前的照样不补）")


def log_resume(lines):
    """热重载 / 秒重启起来、上次还欠着：接着补（不新开开机那段）"""
    shown = "；".join(lines[:4]) + (f" 等 {len(lines)} 笔" if len(lines) > 4 else "")
    return f"上次还欠着 {len(lines)} 笔（{shown}）→ QQ 连着就接着补（不新开开机那段）"


def log_history_owed(scene, peer, got, m):
    """一个对话的聊天记录重试完还拿不到：用已经拿到的，这个对话记一笔欠账"""
    n = len(getattr(got, "msgs", None) or [])
    return (log_history_fail(scene, peer, getattr(got, "error", None), m)
            + f"（重试了 {int(getattr(got, 'retries', 0) or 0)} 次）→ 用已经拿到的 {n} 条照补，这个对话记一笔欠账（下次再试）")


def log_history_stop(scene, peer, got, m):
    """翻一个对话的聊天记录停在哪（「翻到了」「空页」这种正常的 main.py 只记 debug）"""
    w = f"私聊 {m.uid(peer)}" if scene == "private" else m.gid(peer)
    return (f"翻 {w} 的聊天记录：{int(getattr(got, 'pages', 0) or 0)} 页 {len(getattr(got, 'msgs', None) or [])} 条，"
            f"停在「{getattr(got, 'stop', '') or '?'}」")


def log_style(pid, style_name, m):
    """协议端不认 NapCat 那一套参数（ActionFailed），换了一种问通了"""
    return f"平台 {m.text(pid, 24)} 的协议端不认 message_seq 那一套参数：翻聊天记录改用 {style_name}（这次运行接着用它）"


def log_owed_gone(e, why, m, now=None, tz=None):
    """一笔欠账不补了（过期 / 试够了次数）"""
    return f"欠账不补了（{why}）：{owed_line(e, m, now, tz)}"


# ───────── B7：私聊通知管理员（catchup-21）─────────
def notify_text(rec, m, now=None, tz=None, *, span=0.0, back=None, off_where=""):
    """掉线后私聊给 AstrBot 管理员的那一条（固定格式、打码、不带原话、不列人）：
    「鱼力max · 掉线补回：AstrBot 重启，掉线 3 小时（10:02–13:07）」/「补了 3 个对话」/「没补：太久以前 2 条…」/「延后：…」/
    「贴了表情 N 个」/ 备注（「群#k3fa 拿不到聊天记录」）/ 怎么看明细 / 不想收去哪关（off_where：main.py 用 fishkit 的位置表给）。
    span：掉线多久（秒）；back：它恢复的那一刻（不给用记录里的 to）"""
    rec = rec if isinstance(rec, dict) else {}
    kind = rec.get("kind")
    head = f"鱼力max · 掉线补回：{KIND_NAME.get(kind, kind)}"
    f, t = _f(rec.get("from")), _f(back) or _f(rec.get("to"))
    if _f(span) > 0:
        head += f"，掉线 {span_text(span)}"
        if f and t and t > f:
            head += f"（{hhmm(f, now, tz)}–{hhmm(t, now, tz)}）"
    units = [u for u in (rec.get("units") or []) if isinstance(u, dict)]
    out = [head, f"补了 {len(units)} 个对话"]
    sk = _skipped(rec, m)
    if sk:
        out.append("没补：" + skipped_text(sk))
    dsum = _skipped(rec, m, "deferred")
    if dsum:
        out.append("延后：" + skipped_text(dsum) + "（放行了再补）")
    if _int(rec.get("reacted")) > 0:
        out.append(f"贴了表情 {_int(rec.get('reacted'))} 个")
    note = _notes_text(rec, None, m)
    if note:
        out.append(note)
    out.append("明细：私聊发 /补回（这条是「掉线后私聊告诉管理员」开着才发的，30 分钟最多 1 条）")
    if off_where:  # 排查表 catchup 18：说清在哪关（这一项在「显示高级项」里）；跟体检「改：」一样的写法
        out.append(f"不想收：{off_where}" + ("→ 关掉" if str(off_where).endswith(("」", "）")) else " → 关掉"))
    return "\n".join(out)


def panel_conf(conf, m):
    """面板 state 里的配置：「不补这些 QQ 号」打码成「人#xxxx」（号码只放在配置里；面板「显示完整号码」也不给）"""
    c = dict(conf or {})
    if isinstance(c.get("skip_ids"), (list, tuple)):
        c["skip_ids"] = [m.uid(x) for x in c["skip_ids"]]
    return c


# ───────── 面板 state ─────────
def _note_raw(x):
    scene, peer, what = x.get("scene"), str(x.get("peer") or ""), str(x.get("what") or x.get("text") or "")
    if scene == "group" and peer:
        return f"群 {peer} {what}"
    if scene == "private" and peer:
        return f"私聊 {peer} {what}"
    return what


def _t_ago(t, now):
    try:
        return ago(now - float(t))
    except (TypeError, ValueError):
        return ""


def failed_view(r, now, tz, m, full=False, rx=None):
    """面板「待补」表的一行（模型出错没回上、等着补的；catchup-16 按复核缩过的那部分）：对话（打码）、几点 · 几分钟前、原话、原因；
    B9 另加 who / g（编号 + ref）、什么时候记下没回上的（failed_text）、探路失败先停下的（paused）、全局故障（global）"""
    t = r.get("t") or now
    d = {
        "where": where_of(r, m), "t_text": hhmm(t, now, tz), "ago": _t_ago(t, now),
        "text": ptext(r.get("text"), m, rx), "why": ptext(r.get("why"), m, rx),
    }
    d.update(_party(r, m, full))
    fa = r.get("failed_at")
    d["failed_text"] = hhmm(fa, now, tz) if _f(fa) > 0 else ""
    d["paused"] = bool(r.get("paused"))
    d["global"] = str(r.get("cls") or "") == "global"
    if full:
        d["raw_where"] = unit_where(r)
    return d


def _unit_panel(u, m, full=False, why=None):
    """掉线记录里的一个对话（补了的 units / 没补上的 later）→ 面板的一项：称呼（打码）、几条、结局（发出 / 被清空 / 延后…）"""
    x = {"where": where_of(u, m), "n": u.get("n")}
    if u.get("end"):
        x["end"] = m.text(u.get("end"), 20)  # B4：这个对话的结局（发出 / 被清空 / 出错 / 被并走…）
    if why:
        x["why"] = m.text(why, PREVIEW_PANEL)
    if u.get("scene") in ("private", "group"):
        x.update(_party(u, m, full))
        if full:
            x["raw_where"] = unit_where(u)
    return x


def outage_panel(o, now, tz, m, full=False):
    """面板里的一次掉线：时间都写成字（「14:32」「昨天 09:10」），JSON 里没有时间戳这种长数字。
    B9：later（没补上的那几个对话和结局：延后 / 先停了…）、n_units、owed（接着补欠着的那一次）、ago"""
    units = [u for u in (o.get("units") or []) if isinstance(u, dict)]
    later = [u for u in (o.get("later") or []) if isinstance(u, dict)]
    kind = o.get("kind")
    f, t = o.get("from"), o.get("to")
    span = ""
    try:
        if kind in ("restart", "napcat") and f and t and float(t) > float(f):
            span = span_text(float(t) - float(f))
    except (TypeError, ValueError):
        span = ""
    sk = _skipped(o, m)
    dsum = _skipped(o, m, "deferred")
    d = {
        "kind": kind, "kind_name": KIND_NAME.get(kind, kind),
        "at_text": hhmm(o.get("at") or now, now, tz),
        "from_text": hhmm(f, now, tz) if f else "", "to_text": hhmm(t, now, tz) if t else "", "span_text": span,
        "units": [_unit_panel(u, m, full) for u in units], "skipped": sk, "skipped_text": skipped_text(sk),
        "note": _notes_text(o, None, m), "deferred_text": skipped_text(dsum), "reacted": _int(o.get("reacted")),
        "later": [_unit_panel(u, m, full, why=u.get("why")) for u in later], "n_units": len(units),
        "owed": bool(o.get("owed")), "ago": _t_ago(o.get("at") or now, now),
    }
    if full and isinstance(o.get("notes"), list):
        d["raw_note"] = "；".join(dict.fromkeys(_note_raw(x) for x in o["notes"] if isinstance(x, dict)))
    return d


def deferred_panel(d, now, tz, m, full=False, rx=None):
    """面板里延后着的一条：称呼（打码）、几条、原因、什么时候延后的、原话预览（打码截短）。
    B9：t_text（第一条是几点发的；ago 是它几分钟前）、who / g、试了几次（tries：被并走放回来的次数）、原来那一次补回的种类"""
    lines = [x for x in (d.get("lines") or []) if isinstance(x, (list, tuple)) and len(x) >= 2]
    t0 = d.get("t") or (lines[0][0] if lines else now)
    x = {
        "where": where_of(d, m), "n": len(lines) or 1, "why": ptext(d.get("why") or "延后", m, rx),
        "at_text": hhmm(d.get("at") or now, now, tz), "ago": _t_ago(t0, now),
        "text": ptext(lines[-1][1] if lines else d.get("text"), m, rx),
        "t_text": hhmm(t0, now, tz), "tries": _int(d.get("tries")), "kind_name": KIND_NAME.get(d.get("kind"), "") if d.get("kind") else "",
    }
    x.update(_party(d, m, full))
    if full and d.get("scene") in ("private", "group"):
        x["raw_where"] = unit_where(d)
    return x


def owed_panel(e, now, tz, m, full=False):
    """面板「欠着」的一笔：那一句（打码）、哪种、原因、试过几次、什么时候记下的；只欠一个对话的另给打码的称呼（full 再给原号）"""
    scene, peer = str(e.get("scene") or ""), str(e.get("peer") or "")
    x = {"text": owed_line(e, m, now, tz), "kind": KIND_NAME.get(e.get("kind"), str(e.get("kind") or "")),
         "why": m.text(e.get("why") or "", PREVIEW_PANEL), "conv": bool(e.get("scene")), "tries": _int(e.get("n")),
         "at_text": hhmm(e.get("at"), now, tz) if _f(e.get("at")) > 0 else "", "ago": _t_ago(e.get("at"), now) if _f(e.get("at")) > 0 else ""}
    if scene in ("private", "group") and peer:
        x["where"] = m.gid(peer) if scene == "group" else f"私聊 {m.uid(peer)}"
        x["g" if scene == "group" else "who"] = group(m, peer, full) if scene == "group" else person(m, peer, "", full)
        if full:
            x["raw_where"] = f"群 {peer}" if scene == "group" else f"私聊 {peer}"
    return x


def _names_in(tr):
    """存档里出现过的群友名字（没回上的、延后的、掉线记录里的）：原话、原因里提到他们的换成首字"""
    out = []
    for r in list(getattr(tr, "failed", None) or []) + list(getattr(tr, "deferred", None) or []):
        if isinstance(r, dict):
            out.append(bare(r.get("name"), r.get("uid")))
    for o in getattr(tr, "outages", None) or []:
        if not isinstance(o, dict):
            continue
        for u in list(o.get("units") or []) + list(o.get("later") or []):
            if isinstance(u, dict):
                out.append(bare(u.get("name"), u.get("uid")))
    return [n for n in out if n]


def snapshot(tr, conf, now, tz, version, on, m, *, napcat=None, hooked=False, full=False, running=False):
    """面板 state 接口的数据。默认（四.4）：只有编号、名字首字、截短打码的原话，没有原号，也没有 5 位以上的数字（时间都写成字）；
    full=True（面板「显示完整号码」）才在同一条里加 raw_where / raw_note（原号、全名）。
    B4：deferred（延后着的，让路中）、deferred_text（「群管说了算：… 1 条」）、running（正在补：手动补的按钮会说「等这一次补完」）。
    B9：每一项多 who / g（编号 + ref；full 再加 raw_id / raw_name）；欠着的多几点记下的、试过几次（panel_state 在外面再加顶栏、卡片…）"""
    seen = []
    for p, t in (napcat or {}).items():
        try:
            seen.append({"pid": m.text(p, 40), "seen_text": hhmm(t, now, tz), "seen_ago": ago(now - float(t))})
        except (TypeError, ValueError):
            continue
    dq = [d for d in (getattr(tr, "deferred", None) or []) if isinstance(d, dict)]
    ow = sorted((e for e in (getattr(tr, "owed", None) or []) if isinstance(e, dict)), key=lambda e: _f(e.get("at")))
    rx = name_rx(_names_in(tr))
    return {
        "owed": [owed_panel(e, now, tz, m, full) for e in ow[-50:]],
        "owed_text": "；".join(owed_lines(ow, None, m, now, tz)),
        "version": version,
        "enabled": bool(on),
        "config": panel_conf(conf, m),
        "installed_text": hhmm(tr.installed, now, tz) if tr.installed else "",
        "napcat": seen,
        "hooked": bool(hooked),
        "sess_down": len(tr.sess_down),
        "failed_sessions": len({str(r.get("umo") or "") for r in tr.failed}),
        "failed": [failed_view(r, now, tz, m, full, rx) for r in tr.failed[-20:]],
        "outages": [outage_panel(o, now, tz, m, full) for o in tr.outages[::-1] if isinstance(o, dict)],
        "deferred": [deferred_panel(d, now, tz, m, full, rx) for d in dq[-50:]],
        "deferred_text": skipped_text({m.text(k, PREVIEW_PANEL): v for k, v in defer_counts(dq).items()}),
        "running": bool(running),
        "status": reply_text(tr, conf, now, tz, version, on, None, m),
        "full": bool(full),
    }


# ═════════ 面板（B9：catchup-16 + 统一做法四）═════════
PLUGIN = "astrbot_plugin_fatfish_catchup"
NAME = "鱼力max · 掉线补回"
# 面板 POST action 认的操作（别的回「不认识的操作」）；单独补 / 放弃某一条、预览：复核砍掉了。
# 十一（v0.3.0 第二步）：set_conf / conf_ack（面板就地改白名单里的配置，fishkit ConfEdit）、hold / unhold（「这一阵」先不补，fishkit Holds）
OPS = ("run", "drill", "recheck", "reveal", "set_conf", "conf_ack", "hold", "unhold")
FULL_TTL = 300  # 「显示完整号码」开着多久自动关（秒；页面计时）
FULL_RELOG = FULL_TTL + 60  # 上一次带 full=1 的请求过去这么久了，再来一次算「又打开了」（记一条不带号码的日志）
RECHECK_EVERY = 10  # 面板「重新检查」最快几秒真重查一次（更快的给上一次的结果）
SPEND_DAYS = 7  # 「花了多少」看近几天（十.2：近 7 天次数）
FEATURE = "replay"  # 账本里补回那一轮记在这个名字下（跟 core/fk.py 的 LEDGER_FEATURE 一样；这里不 import 它：它会顺带导入 fishkit）
FOOTER = "号码和群名默认打码；面板只给 AstrBot 管理员看"
SPEND_NOTE = ("补回那一轮是这个会话的对话模型回本来就该回的那句，跟在线时回一句一样（WebUI 左侧「数据与日志」→「统计」里也算着）："
              "这里单拎出来给你看，不设上限。")
REPLAY_USE = "补回那一轮"
CHAT_MODEL = "这个会话的对话模型（跟在线时回一句一样）"
AFTER_REPLAY = "不设上限：补的是本来就该回的那句；一次最多补「一次最多补几个对话」个对话、每个对话最多带「每个对话最多带几条」条"
NO_PRICE = "本插件没有价格项、不估钱（价钱看你的对话模型）；数据是每天一条汇总，只有数字、没有原话"
RECENT_MAX = 8  # 「最近补回的」最多列几条
DRILL_DEFAULT = 30  # 演习默认看最近几分钟（跟 core/checkup.py 的 DRILL_DEFAULT 一样）
_LONG = re.compile(r"\d{5,}")
_WS = re.compile(r"\s+")
_REF = re.compile(r"^[gub]:[a-z]{12}$")
_CODE = r"[人群号]#[a-z2-7?]{1,16}"  # 已经打过码的编号：按名字打码时整段跳过，不会被短名字从中间改坏
NAMES_RX_MAX = 400


# ───────── 小工具 ─────────
def truthy(v):
    """query / body 里的开关：1 / true / yes / on → True"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def scrub(s):
    """5 位以上的连续数字 →「[号]」（跟日志兜底一样的写法）"""
    return _LONG.sub("[号]", str(s if s is not None else ""))


def _num(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def count(n):
    """数量写给人看、不出现 5 位以上的连续数字：300 / 9999 / 1.2万 / 3.1亿"""
    x = _num(n)
    if x is None:
        return "?"
    if abs(x) < 10 ** 4:
        return str(int(x)) if x == int(x) else f"{x:.1f}"
    for unit, size in (("亿", 1e8), ("万", 1e4)):
        if abs(x) >= size:
            return (f"{x / size:.1f}".rstrip("0").rstrip(".")) + unit
    return str(int(x))


def kilo(tok):
    """token 数 →「约 12 千」「不到 1 千」「0」（千 token；再大写「万」）"""
    t = max(0, _int(tok))
    if t < 1000:
        return "不到 1 千" if t else "0"
    if t < 10 ** 7:
        return f"约 {count(round(t / 1000))} 千"
    return f"约 {count(round(t / 10 ** 4))} 万"


def safe(o):
    """最后整份兜一遍（四.4：默认的 JSON 里不出现 5 位以上的连续数字）：字符串里的长数字 →「[号]」、≥ 1 万的数 →「1.2万」、
    小数最多留 3 位、NaN / 无穷 → None；raw_ 开头的字段（full 才有）原样"""
    if isinstance(o, dict):
        return {scrub(k): (v if str(k).startswith("raw_") else safe(v)) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [safe(x) for x in o]
    if o is None or isinstance(o, bool):
        return o
    if isinstance(o, int):
        return o if abs(o) < 10 ** 4 else count(o)
    if isinstance(o, float):
        if not math.isfinite(o):
            return None
        x = round(o, 3)
        if abs(x) >= 10 ** 4:
            return count(x)
        return int(x) if x == int(x) else x
    if isinstance(o, str):
        return scrub(o)
    return scrub(str(o))


def bare(name, uid=""):
    """拿来显示的名字：空的、就是这个号本身、全是数字（没拿到名字时拿号码顶的）→ ''"""
    n = _WS.sub("", str(name if name is not None else ""))
    if not n or n == str(uid if uid is not None else "").strip() or n.isdigit():
        return ""
    return n


def name_rx(names):
    """出现过的群友名字（2 个字以上、不是纯数字）→ 一个正则（长的在前；最前面先认打过码的编号、原样留着）；没有 → None"""
    ns = {n for n in (_WS.sub("", str(x or "")) for x in names or ()) if len(n) >= 2 and not n.isdigit()}
    if not ns:
        return None
    ns = sorted(ns, key=lambda s: (-len(s), s))[:NAMES_RX_MAX]
    return re.compile(_CODE + "|" + "|".join(re.escape(n) for n in ns))


def ptext(s, m, rx=None, n=PREVIEW_PANEL):
    """面板上的一段原话 / 原因：认得的群友名字 → 首字 + *（打过码的编号不动），再交给 Masker.text（压空白、长数字 →「[号]」、截到 n 字）"""
    s = str(s if s is not None else "")
    if rx is not None and s:
        s = rx.sub(lambda g: g.group(0) if re.fullmatch(_CODE, g.group(0)) else m.name(g.group(0)), s)
    return m.text(s, n)


def person(m, uid, name="", full=False):
    """一个人 → {"ref", "show"(人#xxxx), "name"(首字 + *，没有 → '')}；full 再加 raw_id / raw_name（原号、全名）；没有号 → None。
    ref 是 Masker.panel_item 发的（这次运行里登记过：面板 POST {"op": "reveal", "refs": [...]} 认得回原号）"""
    uid = str(uid if uid is not None else "").strip()
    if not uid:
        return None
    try:
        it = m.panel_item("u", uid) or {}
    except Exception:  # noqa: BLE001
        it = {}
    n = bare(name, uid)
    out = {"ref": str(it.get("ref") or ""), "show": str(it.get("show") or "人#?"), "name": m.name(n) if n else ""}
    if full:
        out["raw_id"] = uid
        out["raw_name"] = n
    return out


def group(m, gid, full=False):
    """一个群 → {"ref", "show"(群#xxxx)}；full 再加 raw_id（群号）；没有 → None（本插件不记群名：没有群名要打码）"""
    gid = str(gid if gid is not None else "").strip()
    if not gid:
        return None
    try:
        it = m.panel_item("g", gid) or {}
    except Exception:  # noqa: BLE001
        it = {}
    out = {"ref": str(it.get("ref") or ""), "show": str(it.get("show") or "群#?")}
    if full:
        out["raw_id"] = gid
    return out


def _party(r, m, full=False):
    """一条记录（带 scene / peer / uid / name）→ {"who": 人, "g": 群 / None}；认不出 → {}"""
    scene = r.get("scene") if isinstance(r, dict) else None
    if scene not in ("private", "group"):
        return {}
    uid = str(r.get("uid") or (r.get("peer") if scene == "private" else "") or "")
    return {"who": person(m, uid, r.get("name"), full), "g": group(m, r.get("peer"), full) if scene == "group" else None}


# ───────── 状态块第二行、「最近补回的」（十.2）─────────
def last_outage(tr):
    """最近一次掉线（AstrBot 重启 / QQ 断开又连上；手动补、模型出错、延后放行的不算）→ 记录 / None"""
    for o in reversed(list(getattr(tr, "outages", None) or [])):
        if isinstance(o, dict) and o.get("kind") in ("restart", "napcat"):
            return o
    return None


def brief_of(tr, *, replays=None, inflight=0):
    """状态块第二行的两个数（十.2：「今天补了 1 次 · 等着补的 0 个」）+ 等着补的分开几样：
    replays：账本 replay 那一行今天的（calls = 补回那一轮几次）；等着补的 = 模型出错没回上的（按对话算）+ 延后的 + 欠着的"""
    rp = replays if isinstance(replays, dict) else {}
    failed = [r for r in getattr(tr, "failed", None) or [] if isinstance(r, dict)]
    dq = [d for d in getattr(tr, "deferred", None) or [] if isinstance(d, dict)]
    owed = [e for e in getattr(tr, "owed", None) or [] if isinstance(e, dict)]
    f_units = {str(r.get("unit") or r.get("umo") or i) for i, r in enumerate(failed)}
    n_def = sum(len(d.get("lines") or []) or 1 for d in dq)
    bits = [x for x in (f"模型出错没回上 {len(failed)} 条" if failed else "", f"延后 {n_def} 条" if dq else "",
                        f"欠着 {len(owed)} 笔" if owed else "", f"正在补 {count(inflight)} 个对话" if _int(inflight) else "") if x]
    return {"replays": _int(rp.get("calls")), "pending": len(f_units) + len(dq) + len(owed),
            "failed": len(failed), "deferred": n_def, "owed": len(owed), "inflight": _int(inflight), "pending_text": " · ".join(bits)}


def recent_of(tr, now, tz, m, full=False, limit=RECENT_MAX):
    """「最有用的那一块」：最近补回的几条（新的在前）→ [{t_text, ago, kind, kind_name, where, n, end, who, g, raw_where}]：
    每次掉线 / 手动补 / 模型出错补的那几个对话（units，这一次交出去了的），每个对话一行；结局（发出 / 被清空 / 出错…）照写"""
    out = []
    for o in reversed(list(getattr(tr, "outages", None) or [])):
        if not isinstance(o, dict):
            continue
        at = o.get("at") or now
        for u in [x for x in (o.get("units") or []) if isinstance(x, dict)]:
            x = _unit_panel(u, m, full)
            x.update(t_text=hhmm(at, now, tz), ago=_t_ago(at, now), kind=o.get("kind"), kind_name=KIND_NAME.get(o.get("kind"), o.get("kind")))
            out.append(x)
            if len(out) >= limit:
                return out
    return out


def last_text(tr, now, tz):
    """最近一次掉线一句话（「AstrBot 重启 · 14:02 补的 · 掉线 3 小时 · 补了 2 个对话」）；没掉过线 →「还没掉过线（装上以后…）」"""
    o = last_outage(tr)
    if not o:
        inst = hhmm(tr.installed, now, tz) if getattr(tr, "installed", 0) else ""
        return "还没掉过线：装上以后" + (f"（{inst}）" if inst else "") + "没遇到过重启 / QQ 断开"
    f, t = _f(o.get("from")), _f(o.get("to"))
    bits = [KIND_NAME.get(o.get("kind"), str(o.get("kind"))), f"{hhmm(o.get('at') or now, now, tz)} 补的"]
    if f and t > f:
        bits.append(f"掉线 {span_text(t - f)}")
    bits.append(f"补了 {len([u for u in o.get('units') or [] if isinstance(u, dict)])} 个对话")
    return " · ".join(bits)


def drill_info(used, cap, max_age_min):
    """演习（只读空跑）还剩几次、分钟数的范围（max_min 封在 9999 以内：JSON 里不出现 5 位以上的数；后端照样按「最长补多久」夹）"""
    mx = max(1, _int(max_age_min))
    return {"left": max(0, _int(cap) - _int(used)), "max": _int(cap), "default": min(DRILL_DEFAULT, mx), "max_min": min(9999, mx),
            "max_text": f"最多看「最长补多久以前的」那么久（{span_text(mx * 60)}）"}


def holds_panel(v):
    """fishkit Holds.view() → 面板「这一阵」的那几行（十一.4）：去掉 until / at 这两个时间戳（JSON 里不出现 5 位以上的数字），
    还剩多久写成分钟（left_min：页面乘 60 交给外壳的 P.until）→ {"rows": [{id, kind, what, where, show, gk, until_text, left_min, by, undo}], "n"}"""
    rows = []
    for r in (v or {}).get("rows") or () if isinstance(v, dict) else ():
        if not isinstance(r, dict):
            continue
        x = {k: r.get(k) for k in ("id", "kind", "what", "where", "show", "gk", "until_text", "by", "undo") if k in r}
        x["left_min"] = max(0, -(-_int(r.get("left")) // 60))  # 往上取整：还剩 30 秒也写「还有 1 分」，不写成 0
        rows.append(x)
    return {"rows": rows, "n": len(rows)}


def panel_state(tr, conf, now, tz, version, on, m, *, astrbot="", napcat=None, hooked=False, full=False, running=False,
                checkup=None, probes=(), replays=None, inflight=0, drill=None, last=None, holds=None, hold=None, conf_overridden=None):
    """面板 state 接口（GET，便宜，轮询用）：snapshot 的老键一个不少（e2e G 段读 outages[].kind、hooked；老单测读 failed / deferred /
    owed / status / config / checkup / selftest…）+ 顶栏（plugin / name / version / astrbot / on / enabled）、状态块第二行的数（brief）、
    「最近补回的」（recent）、最近一次掉线（last_outage）、协议端自检那几行（selftest）、演习（drill）、在途几个（inflight）、页脚（footer）；
    last：上一次手动补的回执（打码；同一句也放进 msg，面板外壳拿它弹一句）。
    十一（v0.3.0 第二步）：holds（「这一阵」现在临时生效的：fishkit Holds.view() 过一遍 holds_panel）、hold（「先不补」开着没有：
    {"on", "why", "until_text"}，面板「手动补一次」灰着说原因）、conf_overridden（fishkit ConfEdit.overridden()：面板改过、又被开着的配置弹窗
    盖回去的，外壳顶上挂一条）。最后整份过 safe（默认没有 5 位以上的数字；raw_ 开头的原样）"""
    snap = snapshot(tr, conf, now, tz, version, on, m, napcat=napcat, hooked=hooked, full=full, running=running)
    pl = [scrub(p) for p in probes or () if p]
    snap.update(
        plugin=PLUGIN, name=NAME, astrbot=str(astrbot or ""), on=bool(on),
        checkup=dict(checkup) if isinstance(checkup, dict) else None, selftest=pl,
        brief=brief_of(tr, replays=replays, inflight=inflight), recent=recent_of(tr, now, tz, m, full),
        last_outage=last_text(tr, now, tz), inflight=_int(inflight), drill=dict(drill) if isinstance(drill, dict) else None,
        footer=FOOTER, holds=holds_panel(holds), hold=dict(hold) if isinstance(hold, dict) else {"on": False, "why": "", "until_text": ""},
        conf_overridden=[{k: v for k, v in c.items() if k != "at"} for c in conf_overridden or () if isinstance(c, dict)],
    )
    if last:
        snap["last"] = str(last)
        snap["msg"] = str(last)
    return safe(snap)


# ───────── doctor ─────────
STATUS_ORDER = {"error": 0, "warn": 1, "info": 2, "ok": 3, "skip": 4}  # 要处理 → 建议 → 提示 → 正常 → 查不了（跟 core/checkup.py 的 ORDER 一样）


def doctor_view(rep, now=None, tz=None):
    """doctor 接口（十.1、十.2）：体检的三.2 结构（items 按 要处理 → 建议 → 提示 → 正常 → 查不了 排；summary 五级、headline、peers、
    要处理 / 建议的项带 faq —— 都是 core/checkup.py report 给的）；at（时间戳）换成 at_text「13:40」、ago「3 分钟前」（JSON 里没有
    5 位以上的数字）。整份过 safe"""
    rep = dict(rep) if isinstance(rep, dict) else {}
    at = rep.pop("at", None)
    now = _num(now) if now is not None else _num(at)
    items = [x for x in rep.get("items") or [] if isinstance(x, dict)]
    items = sorted(enumerate(items), key=lambda p: (STATUS_ORDER.get(p[1].get("status"), 9), p[0]))
    rep["items"] = [x for _i, x in items]
    if _num(at):
        rep["at_text"] = hhmm(at, now, tz)
        rep["ago"] = _t_ago(at, now or at)
    return safe(rep)


# ───────── spend（四.5）─────────
def last_days(today, n=SPEND_DAYS):
    """今天往前 n 天（含今天）的日期（「2026-11-27」这种，跟账本的键一样）；今天的写法认不出 → 只有今天"""
    try:
        d0 = date.fromisoformat(str(today))
    except Exception:  # noqa: BLE001
        return [str(today)]
    return [(d0 - timedelta(days=i)).isoformat() for i in range(max(1, int(n)))]


def total(days, keys, feature=FEATURE):
    """几天加起来（账本 CostLedger.stats(day=…) 的 by[功能]）：calls / fail / in / hit / out / est"""
    out = {"calls": 0, "fail": 0, "in": 0, "hit": 0, "out": 0, "est": 0}
    for k in keys:
        d = (days or {}).get(k) if isinstance(days, dict) else None
        b = ((d or {}).get("by") or {}).get(feature) if isinstance(d, dict) else None
        if not isinstance(b, dict):
            continue
        for f in out:
            out[f] += max(0, _int(b.get(f)))
    return out


def spend_view(days, today, *, feature=FEATURE, quota=None):
    """「花了多少（细账）」（十.2：用途 | 今天 次数 / 上限 | 今天 token | 近 7 天次数）。days：账本最近几天 {哪天: CostLedger.stats(day=…)}；
    today：今天（AstrBot 的时区）；quota：不调模型的那几样今天用了几次 {"drill": (用了, 上限), "react": (用了, 上限, 开没开),
    "notify": (用了, 上限, 开没开)}。本插件不额外调模型：补回那一轮是对话模型回本来就该回的那句（只记数给人看，不设上限）→
    brief.off（状态块写「默认不额外调模型」）；没有价格项 → 不估钱。整份过 safe"""
    days = days if isinstance(days, dict) else {}
    q = quota if isinstance(quota, dict) else {}
    t = total(days, [str(today)], feature)
    w7 = total(days, last_days(today, 7), feature)
    tok_t = t["in"] + t["hit"] + t["out"]
    today_text = f"{count(t['calls'])} 次 / 不设上限"
    if t["fail"]:
        today_text += f"（没回上 {count(t['fail'])} 次）"
    replay = {
        "use": REPLAY_USE, "model": CHAT_MODEL, "today_text": today_text, "paused": "",
        "tokens_text": kilo(tok_t) + ("（含估算）" if t["est"] else ""), "d7_text": f"{count(w7['calls'])} 次", "after_cap": AFTER_REPLAY,
    }

    def q3(k):
        v = q.get(k) or ()
        v = list(v) + [0, 0, False][len(v):]
        return _int(v[0]), _int(v[1]), bool(v[2])

    du, dc, _ = q3("drill")
    ru, rc, ron = q3("react")
    nu, nc, non = q3("notify")
    free = (f"不调模型的几样今天：演习 {count(du)} / {count(dc)} 次；没补的贴个表情 " + (f"{count(ru)} / {count(rc)} 个" if ron else "关着（默认）")
            + "；掉线后私聊告诉管理员 " + (f"{count(nu)} / {count(nc)} 条" if non else "关着（默认）"))
    return safe({
        "brief": {"calls": 0, "cap": 0, "money": "", "off": True},
        "note": SPEND_NOTE, "rows": [replay], "money": "", "notes": [free, NO_PRICE],
    })


# ───────── action（四.6）─────────
def _short_str(v, n=64):
    """面板带来的键名 / id：要是一段不长的字（别的一律当没给）"""
    return v.strip()[:n] if isinstance(v, str) else ""


def parse_action(body):
    """面板 POST 来的 {op, ...} → {"op", "full", "minutes"(drill), "refs"(reveal), "key" / "value"(set_conf), "key"(conf_ack),
    "kind" / "hours" / "until"(hold), "id"(unhold)} 或 {"error": 一句人话}。
    op 只认 OPS：run（手动补一次）、drill（演习，minutes 可不给 = 30）、recheck（重新体检）、reveal（显示完整号码：refs 是编号的列表）、
    set_conf（{key, value}：值只收开关 / 数 / 字，别的回「这一项不能这样改」；白名单、范围由 fishkit ConfEdit 再判）、conf_ack（{key}）、
    hold（{kind, hours | until: "morning"}；只有全局：scope 不看）、unhold（{id}）"""
    if not isinstance(body, dict):
        return {"error": "参数不对（要一个 JSON 对象）"}
    op = str(body.get("op") or "").strip()
    if op not in OPS:
        return {"error": "不认识的操作"}
    out = {"op": op, "full": truthy(body.get("full"))}
    if op in ("set_conf", "conf_ack"):
        key = _short_str(body.get("key"))
        if not key:
            return {"error": "没说改哪一项"}
        out["key"] = key
        if op == "set_conf":
            val = body.get("value")
            if val is None or isinstance(val, (dict, list, tuple, set)):
                return {"error": "这一项不能这样改：值要是开 / 关、一个数或者一段字"}
            out["value"] = val
    if op == "hold":
        out["kind"] = _short_str(body.get("kind"), 24)
        hours, until = body.get("hours"), body.get("until")
        if isinstance(hours, (dict, list, tuple, set)) or isinstance(until, (dict, list, tuple, set)):
            return {"error": "时长看不懂：选几小时，或者「到明早 8 点」"}
        out["hours"], out["until"] = hours, (str(until).strip()[:12] if until is not None else None)
    if op == "unhold":
        hid = _short_str(body.get("id"))
        if not hid:
            return {"error": "没说撤销哪一条（刷新一下页面再试）"}
        out["id"] = hid
    if op == "drill":
        mins = body.get("minutes")
        if isinstance(mins, (dict, list, tuple, set)):
            return {"error": "分钟要填一个数"}
        out["minutes"] = "" if mins is None else str(mins).strip()[:12]
    if op == "reveal":
        refs = body.get("refs")
        if isinstance(refs, str):
            refs = [refs]
        if not isinstance(refs, list) or not refs or not all(isinstance(r, str) and _REF.match(r) for r in refs):
            return {"error": "参数不对（refs 要是编号的列表）"}
        out["refs"] = refs[:50]
    return out


def full_opened(last, now, opened=False, relog=FULL_RELOG):
    """这次带 full=1 的请求算不算「打开了完整号码显示」（记一条不带号码的日志）：页面说刚打开的（open=1），
    或者上一次带 full=1 是好久以前（页面 5 分钟自动关；再来就是又打开了）"""
    last = _num(last)
    return bool(opened) or not last or float(now) - last >= float(relog)

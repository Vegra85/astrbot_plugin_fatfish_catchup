# -*- coding: utf-8 -*-
"""从 NapCat 拿回来的聊天记录里挑出「冲着它说的、它还没回的」，按对话合成一份。不依赖 AstrBot。

一个「对话」：私聊 = 那个人；群里 = 找过它的那个人（群里三个人 @ 了它，就是三个对话，各回各的、各 @ 各的）。
挑的规矩（别补错）：
  - 只看掉线那段时间里来的；太久以前的不补（默认 2 小时）
  - 补过的不补；在线时收到过的不补（收到过 = 当时处理过：回了，或者被别的插件故意拦了 —— 比如群管让它安静）
    例外：收到了但没回上的（重启打断的、模型出错的、收到了还没走到模型那一步就崩了的）照样补
  - 同一条最多补两次：补够了的那几行去掉，同一个对话里别的照补（drop_tried）
  - 别人家的 AI 发的不补；它自己发的不算
  - 群里只补冲着它说的（@ 它 / 引用它 / 叫它名字），和他紧跟着补充的几句；群里别人之间聊天不补
  - 它在那之后已经回过的不补：私聊里它后来说过话；群里它后来 @ 了他、引用了他、或者没 @ 谁但他是最后一个找它的
  - 每个对话最多几条（留最近的，冲它说的那句一定留）
  - 指令不补、也不拼进去：以唤醒前缀 / 指令前缀开头的（「/reset」「/new」），和一开头就是 AstrBot 认的指令名的
    （@ 了它、私聊的时候不带「/」也算指令）—— 拼成「/reset\n在吗」交回 AstrBot 会被当成指令执行
  - 同一条消息只进一个对话（聊天记录和「模型出错没回上」两条路都捡到了也只补一次）
B6 收紧的几条（都是可选参数，不传跟以前一样）：
  - covered_until（catchup-05）：重启 / 断线那段，「它后来回过了」只认这个时间（它恢复的那一刻）以前它说的话 ——
    它从没收到过掉线时那几条，恢复以后回别人「在」不算回过他；补过的、并进过的照旧在 done 里（「补过了」）。
    他恢复以后又说了的几句另外给出来（对话的 after），事实段写一行「他恢复后又说了：…」。
    QQ 消息的时间只到秒：按秒比，恢复那一秒里它说的话、他说的话都算恢复以后（e2e 11-27 查出来的：连上 1 秒内他说「在吗」、它回了，
    以前那句回复的时间取整以后比恢复的那一刻早，盖住了掉线时那句）
  - recalled（catchup-10）：撤回了的不补（「他撤回了」）
  - reset_names（catchup-10）：他发了 reset / new（掉线时发的、在线时收到过的都算）→ 他这条之前的几行不补（「他后来重置了对话」），
    这条本身照旧记「指令（不补）」，它后面的照补
  - wake（catchup-14）：不是符号的唤醒前缀（「小鱼」）—— 剥掉以后剩下的以指令名开头才算指令（「小鱼 在吗」照补、「小鱼 reset」不补）；
    prefixes 的意思不变（以它们开头的一律算指令，「/」这种符号前缀放这里）
    复查（11-27）：唤醒词只在一句话的开头才算「叫了你」（跟 AstrBot 一样：waking_check 看 message_str.strip().startswith）——
    「我家小鱼又不吃东西了」「this bot is slow」不算找它（wake_called）；不再并进按任意位置认的名字表
  - 名字：纯字母数字的名字按词边界认（「bot」不算「robot」），中文照旧按子串
  - 复查（11-27）：重启 / 断线那段（covered_until 给了）同一段再翻一遍时（拿不到记录整段放回、只欠一个对话的重试、开机两笔重叠），
    他补过的那一条（done）之前的几行 —— 上次被「每个对话最多几条」截掉的、上次没翻到的更早几页 —— 算并进了上一次（MERGED_WHY），
    不另补一遍（B6 以后恢复以后它说的话不算「回过他了」，补回自己那句也不算，得靠这一条挡住「同一个人补两遍」）
B7 多带的几样（都是可选参数，不传跟以前一样）：
  - 每行多带原始消息段的要点（catchup-13）：addr（这一行是不是冲它说的）、imgs（图的 url / file / summary）、reply（他引用的消息 id）、
    faces（QQ 表情 id）—— 合成那条消息时（core/payload.py）带上图和引用；text 照旧（图还是写成「[图片]」/ summary）
  - 群里多带一段 group_after（catchup-12）：他第一句冲它说的话之后，群里别人说的最近 after_n 句（排除它自己、他本人、别家 AI、
    skip_ids 里的号、指令、撤回的）；每句压成一行、截到 GROUP_AFTER_CHARS 字，名字 + 原话一共不超过 GROUP_AFTER_TOTAL 字；
    别人原话里 5 位以上的数字用 scrub 换掉（main.py 给 fk.scrub_digits：4.30 的临时段也会写进对话事件日志）。after_n=0 = 不带
  - n_after（catchup-20）：他第一句冲它说的话之后，别人（它自己也算）又发了几条 —— 到了 5 条，补回的那句在 @ 前面引用他的原话
  - skip_ids（catchup-C5）：配置里不补的号（「配置里不补的号」，跟认 AI 的「别人家的 AI」分开记）
  - react_out（catchup-C6）：给一个 list 就填上「太久以前、这个人这次一条都没补上」的那几位最后一条找它的消息（main.py 贴表情用）
"""

import re

FOLLOW_SEC = 120  # 群里冲它说完，这么久里他紧跟着补的几句也算（「@它 在吗」「帮我看个东西」）
RECALL_WHY = "他撤回了"  # 没补的原因（B6：catchup-10）
RESET_WHY = "他后来重置了对话"  # 没补的原因：他后来发了 reset / new，这之前的几行不补（B6：catchup-10）
RESET_CMDS = ("reset", "new")  # AstrBot 自带的重置 / 新对话指令（main.py 从指令表取它们的完整名字和别名，拿不到就只认这两个字面的）
AFTER_MAX = 3  # 「他恢复后又说了」最多带几句（B6：catchup-05）
SKIP_WHY = "配置里不补的号"  # 没补的原因：配置「不补这些 QQ 号」里的（B7：catchup-C5；跟认 AI 的「别人家的 AI」分开记）
OLD_WHY = "太久以前"
MERGED_WHY = "补过了（并进上一次）"  # 复查（11-27）：他后来那条补过了，这几行（上次截掉的 / 没翻到的）算并进那一次，不另补
CAUSES = ("restart", "napcat", "model", "manual", "mixed")  # 事实段认得的几种来源（core/notes.py CAUSE + mixed）
GROUP_AFTER_MAX = 20  # 「之后群里的几句」最多几句（配置 group_after_lines 的上限，跟滑块一样）
GROUP_AFTER_CHARS = 60  # 每句最多几个字
GROUP_AFTER_TOTAL = 400  # 名字 + 原话一共最多几个字（从最近的往前留）
GROUP_NAME_CHARS = 16  # 「之后群里的几句」里名字最多几个字
_DIG = re.compile(r"\d{5,}")  # 跟 fishkit.scrub_digits 一样（main.py 传 fk.scrub_digits 进来；没传用这个）
_PLACE = {
    "image": "[图片]", "mface": "[表情]", "face": "[表情]", "record": "[语音]", "video": "[视频]",
    "file": "[文件]", "forward": "[聊天记录]", "json": "[卡片]", "xml": "[卡片]", "poke": "[戳一戳]",
    "dice": "[骰子]", "rps": "[猜拳]", "location": "[位置]", "music": "[音乐]", "share": "[链接]",
    "contact": "[名片]",
}
_CQ = re.compile(r"\[CQ:([a-z_]+)((?:,[^\]]*)?)\]")
_CQ_ESC = (("&#44;", ","), ("&#91;", "["), ("&#93;", "]"), ("&amp;", "&"))
IMG_KEYS = ("url", "file", "summary")  # 一张图带哪几样（B7：catchup-13）
IMGS_PER_LINE = 4  # 一行最多记几张图（合成时还要按 media_max 再挑）


def _cq_unescape(v):
    """CQ 码参数里的转义（url 里的 & 写成 &amp;）还原"""
    v = str(v or "")
    for a, b in _CQ_ESC:
        v = v.replace(a, b)
    return v


def _cq_segs(s):
    """老格式（字符串 + CQ 码）→ 消息段列表"""
    out, pos = [], 0
    for m in _CQ.finditer(s or ""):
        if m.start() > pos:
            out.append({"type": "text", "data": {"text": s[pos:m.start()]}})
        data = {}
        for kv in (m.group(2) or "").lstrip(",").split(","):
            if "=" in kv:
                k, _, v = kv.partition("=")
                data[k] = _cq_unescape(v)
        out.append({"type": m.group(1), "data": data})
        pos = m.end()
    if pos < len(s or ""):
        out.append({"type": "text", "data": {"text": s[pos:]}})
    return out


def seg_info(msg, self_id):
    """一条 OneBot 消息 → {"text", "at_me", "at_all", "at": [@ 了谁], "reply": 引用的消息 id 或 "",
    "imgs": [{"url", "file", "summary"}]（B7：图的要点，有什么记什么）, "faces": [QQ 表情 id]}"""
    segs = msg.get("message") if isinstance(msg, dict) else None
    if isinstance(segs, str):
        segs = _cq_segs(segs)
    if not isinstance(segs, list):
        segs = [{"type": "text", "data": {"text": str((msg or {}).get("raw_message") or "")}}]
    parts, at, at_me, at_all, reply, imgs, faces = [], [], False, False, "", [], []
    self_id = str(self_id or "")
    for s in segs:
        if not isinstance(s, dict):
            continue
        t, d = s.get("type"), s.get("data") or {}
        if not isinstance(d, dict):
            d = {}
        if t == "text":
            parts.append(str(d.get("text") or ""))
        elif t == "at":
            q = str(d.get("qq") or "")
            if self_id and q == self_id:
                at_me = True
            elif q == "all":
                at_all = True
            elif q:
                at.append(q)
                parts.append(f"@{d.get('name') or q} ")
        elif t == "reply":
            reply = str(d.get("id") or "")
        elif t == "markdown":
            parts.append(str(d.get("content") or d.get("markdown") or ""))
        elif t == "image":
            parts.append(str(d.get("summary") or "").strip() or "[图片]")
            img = {k: str(d.get(k) or "").strip() for k in IMG_KEYS if str(d.get(k) or "").strip()}
            if img and len(imgs) < IMGS_PER_LINE:
                imgs.append(img)
        elif t in _PLACE:
            parts.append(_PLACE[t])
            if t == "face" and str(d.get("id") or "").strip():
                faces.append(str(d.get("id")).strip())
    return {"text": re.sub(r"[ \t]+", " ", "".join(parts)).strip(), "at_me": at_me, "at_all": at_all, "at": at, "reply": reply,
            "imgs": imgs, "faces": faces}


def split_wake(prefixes):
    """AstrBot 的唤醒前缀 → (符号的, 不是符号的)：「/」「#」「!」这种一个字母数字汉字都没有的算符号（以它们开头的一律当指令，保守）；
    「小鱼」「bot」这种是唤醒词（B6：catchup-14 —— 剥掉以后再看是不是指令）。空的、全是空白的不要"""
    syms, words = [], []
    for p in prefixes or ():
        p = str(p or "")
        if not p.strip():
            continue
        (words if re.search(r"\w", p) else syms).append(p)
    return tuple(dict.fromkeys(syms)), tuple(dict.fromkeys(words))


def _head_name(s, names):
    """剥掉前缀以后剩下的 → 它开头的指令名（整句就是它、或者它后面跟空格；多个都对得上取最长的）/ ''"""
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    best = ""
    for n in names or ():
        n = str(n or "")
        if n and (s == n or s.startswith(n + " ")) and len(n) > len(best):
            best = n
    return best


def cmd_head(text, prefixes=("/",), names=(), wake=()):
    """是不是指令、怎么认出来的 → (是不是, 怎么认的 prefix / wake / name / '', 开头的指令名 / '')。
    prefixes：以它们开头的一律算指令（「/x」不认识也算：保守，免得交回去被执行）；
    wake（B6：catchup-14）：不是符号的唤醒前缀 —— AstrBot 剥掉它以后再看指令名（waking_check：「小鱼reset」= reset、「小鱼 在吗」交给模型），
      这里每个对得上的都剥一遍试（照「先剥掉最长的那个」，另外几个也看：前缀互相包含时 AstrBot 剥的是配置里排前面的那个，哪种剥法是指令都算）；
    names：一开头就是 AstrBot 认的指令名（交回去的那条 @ 着它 / 是私聊，不带「/」也会被当成指令：「reset 在吗」）"""
    t = str(text or "").lstrip()
    for p in prefixes or ():
        if p and t.startswith(p):
            return True, "prefix", _head_name(t[len(p):], names)
    ws = sorted((w for w in wake or () if w and t.startswith(w)), key=len, reverse=True)
    if ws:
        for w in ws:
            n = _head_name(t[len(w):], names)
            if n:
                return True, "wake", n
        return False, "", ""
    n = _head_name(t, names)
    return bool(n), ("name" if n else ""), n


def is_cmd(text, prefixes=("/",), names=(), wake=()):
    """是指令 → 不补：以唤醒前缀 / 指令前缀开头（「/reset」「/new」）；或者一开头就是 AstrBot 认的指令名
    （names；交回 AstrBot 的那条 @ 着它 / 是私聊，不带「/」也会被当成指令：「reset 在吗」）。
    wake（B6）：不是符号的唤醒前缀，剥掉以后剩下的以指令名开头才算（见 cmd_head）；不传跟以前一样"""
    return cmd_head(text, prefixes, names, wake)[0]


def wants_open(text, prefixes=("/",), names=(), *, command=False, blocked=False, wake=()):
    """收到的这一条要不要记进 open（「收到了、还没进模型」：这期间崩了 / 重启了，开机照补）：
    指令（AstrBot 认出来的 command=True，或者看着像：is_cmd）、已经被别的插件拦下默认链路的（blocked）→ 不记，收到就算有结果了
    （指令本来就不补；记进去的话，重启以后开机补回会多一条要重补的）"""
    return not (command or blocked or is_cmd(text, prefixes, names, wake))


def drop_tried(u, tries, max_tries):
    """一个对话 → 去掉补够了次数的那几行（每行看它自己的消息 id），别的照补
    （catchup-15 ⑥：以前只要有一行补够了，整个对话都不补）。tries(消息 id) → 补过几次。
    → (剩下的对话 / None（一行都不剩）, 去掉了几行)；一行都没去掉时原样返回同一个对话"""
    lines = list(u.get("lines") or []) if isinstance(u, dict) else []
    keep = [ln for ln in lines if not any(tries(k) >= max_tries for k in (ln.get("keys") or []) if k)]
    n = len(lines) - len(keep)
    if not keep:
        return None, n
    if not n:
        return u, 0
    return dict(u, lines=keep, first=keep[0]["t"], last=keep[-1]["t"]), n


def bot_names(cfg_names, nick="", nick_counts=False, wake=()):
    """「叫它名字」认哪些名字：配置里填的；QQ 昵称默认不算（「机器人又挂了」这种只是提到它，不是在找它），配置开了才算。
    wake（B6：catchup-14）：不是符号的唤醒前缀（至少 2 个字）也并进来 —— 只是「它认哪些名字」的清单。
    复查（11-27）：按任意位置认的那张表（pick / names_called 用的）别传 wake：唤醒词只在开头才算叫它（wake_called），
    main.py 认人时传 wake=()"""
    out = [str(n).strip() for n in (cfg_names or ()) if str(n or "").strip()]
    if nick_counts and str(nick or "").strip():
        out.append(str(nick).strip())
    for w in wake or ():
        w = str(w or "").strip()
        if len(w) >= 2 and w not in out:
            out.append(w)
    return out


def dedupe_units(units):
    """同一条消息只进一个对话（先来的留着）；去掉以后空了的对话不要 → [对话]"""
    used, out = set(), []
    for u in units:
        lines = []
        for ln in u.get("lines") or []:
            ks = [k for k in (ln.get("keys") or []) if k]
            if ks and any(k in used for k in ks):
                continue
            used.update(ks)
            lines.append(ln)
        if lines:
            u = dict(u, lines=lines, first=lines[0]["t"], last=lines[-1]["t"])
            out.append(u)
    return out


_ASCII_NAME = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ._-]*[A-Za-z0-9])?")


def name_hit(text, name) -> bool:
    """这句话里有没有叫这个名字（不分大小写）：纯字母数字的名字（可以夹空格 . _ -）按词边界认 ——
    「bot」不算「robot」、「AI」不算「said」（B6：catchup-14）；带汉字的照旧按子串（「小鱼你在吗」）"""
    n = str(name or "").strip()
    if not n:
        return False
    t = str(text or "")
    if _ASCII_NAME.fullmatch(n):
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(n) + r"(?![A-Za-z0-9])", t, re.I) is not None
    return n.lower() in t.lower()


def names_called(text, names):
    """叫没叫它的名字（名字至少 2 个字，一个字太容易误认）"""
    return any(len(str(n or "").strip()) >= 2 and name_hit(text, n) for n in names or ())


def wake_called(text, wake=()):
    """以不是符号的唤醒词开头 → 那个唤醒词 / ''（复查 11-27：catchup-14 的唤醒词只在开头才算叫它）。
    跟 AstrBot 一样（两版 waking_check/stage.py：message_str.strip().startswith(唤醒前缀)，区分大小写）：
    text 是去掉 @它、引用以后的字（seg_info / main.py _event_info 拼的）；群里开头先 @ 了别人的，字的开头是「@名字 」→ 不算（AstrBot 也不唤醒）"""
    t = str(text or "").strip()
    for w in wake or ():
        w = str(w or "")
        if w.strip() and t.startswith(w):
            return w
    return ""


def norm(msgs, self_id, names=()):
    """聊天记录 → 按时间排好的 [{"mid", "t", "uid", "name", "self", "info", "addr"}]（同一条只留一次）。
    time 大于 1e10 的当毫秒（有的协议端给毫秒），折成秒（B5：catchup-08 ③）"""
    out, seen = [], set()
    for m in msgs or ():
        if not isinstance(m, dict):
            continue
        if m.get("post_type") not in (None, "message", "message_sent"):
            continue
        mid = str(m.get("message_id") if m.get("message_id") is not None else "")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        try:
            t = float(m.get("time") or 0)
        except (TypeError, ValueError):
            continue
        if t > 1e10:
            t = t / 1000.0
        sender = m.get("sender") if isinstance(m.get("sender"), dict) else {}
        uid = str(m.get("user_id") or sender.get("user_id") or "")
        info = seg_info(m, self_id)
        out.append(
            {
                "mid": mid,
                "t": t,
                "uid": uid,
                "name": str(sender.get("card") or sender.get("nickname") or uid),
                "role": str(sender.get("role") or ""),
                "self": bool(self_id) and uid == str(self_id),
                "info": info,
            }
        )
    out.sort(key=lambda x: (x["t"], x["mid"]))
    return out


def _addressed(x, bot_mids, names, wake=()):
    inf = x["info"]
    return bool(inf["at_me"] or (inf["reply"] and inf["reply"] in bot_mids) or names_called(inf["text"], names)
                or wake_called(inf["text"], wake))


def pick(msgs, scene, self_id, t_from, t_to, now, max_age, max_lines=5, names=(), done=(),
         seen=(), redo=(), is_ai=None, bot_mids=(), cmd_prefixes=("/",), cmd_names=(), holding=(),
         covered_until=None, recalled=None, reset_names=(), wake=(), reset_at=None,
         skip_ids=(), after_n=0, scrub=None, react_out=None):
    """一个对话的聊天记录 → (要补的 [对话], 没补的 {原因: 条数})

    t_from / t_to：掉线那段时间；max_age：太久以前的不补（秒）；done：补过的消息 id；seen：在线时收到过的；
    redo：收到了但没回上的（照样补）；is_ai(QQ) → 别人家的 AI；bot_mids：已知是它发的消息 id（引用它认得出）；
    cmd_prefixes / cmd_names：唤醒前缀 / 指令前缀、AstrBot 认的指令名（这些开头的不补、不拼）；
    holding（B4）：别的补回正占着的、延后着的消息 id —— 不捡、也不记进「没补」（那一路会补）
    B6（都不传 = 老样子）：
      covered_until：它恢复的那一刻（重启 / 断线那段才给）—— 这以后它说的话不算「回过他了」；他这以后又说的几句放进对话的 after
      recalled(消息 id) → 撤回了没有（「他撤回了」）
      reset_names：AstrBot 的 reset / new 指令名（含别名）；他发了就把他这之前的几行丢掉（「他后来重置了对话」）
      wake：不是符号的唤醒前缀（见 cmd_head）
      reset_at：给一个 dict 就填上 {QQ: 他最后一次发 reset / new 的时间}（main.py 拿它清掉他更早的「没回上」/ 延后的）
    B7（都不传 = 老样子）：
      skip_ids：配置里不补的号（「配置里不补的号」，在「别人家的 AI」之前判；「之后群里的几句」里也不要他们的）
      after_n：群里多带「之后群里的几句」最多几句（0 = 不带）；scrub：别人原话里的长数字怎么换（不给 = 换成 [号]）
      react_out：给一个 list 就填上 {"uid", "name", "mid", "t", "why"}：这个对话里太久以前、这一次一条都没补上（它后来也没回过）、
        不是指令 / 别家 AI / 不补的号 / 撤回的 —— 他最后一条找它的消息（main.py 开了「没补的贴个表情」时贴）
    对话：{"uid", "name", "role", "lines": [{"mid", "t", "text", "addr", ("imgs", "reply")}], "first", "last", "how"}
      （B6：有 after 时多一个 "after": [[时间, 原话]]，最多 AFTER_MAX 句；B7：群里多 "n_after"，after_n 给了、有的话多
      "group_after": [[时间, 名字, 原话]]）"""
    items = norm(msgs, self_id, names)
    bots = [x for x in items if x["self"]]
    bot_ids = {x["mid"] for x in bots} | {str(b) for b in bot_mids or ()}
    redo = set(redo or ())
    holding = set(holding or ())
    skip_ids = {str(s) for s in skip_ids or () if str(s or "")}
    resets = {str(n) for n in reset_names or () if n}
    all_names = tuple(cmd_names or ()) + tuple(n for n in sorted(resets) if n not in set(cmd_names or ()))
    skipped = {}
    old = {}  # QQ -> 他太久以前的那几条里最后一条找它的（B7：贴表情用）

    def skip(why, n=1):
        skipped[why] = skipped.get(why, 0) + n

    for x in items:
        x["addr"] = (not x["self"]) and (scene == "private" or x["mid"] in redo or _addressed(x, bot_ids, names, wake))
    # e2e（11-27）：QQ 消息的时间只到秒（OneBot 的 time 是整数），恢复的那一刻是带小数的 —— 连上以后同一秒里它回的话（int 以后比 back 小）
    # 以前被当成「恢复以前回的」盖住了掉线时那句（断线 1 秒内他说「在吗」、它回了 → 掉线时问的那句就不补了）。按秒比：恢复那一秒里的算恢复以后
    # （那一秒里 back 之前它说不了话：重启那段它还没起来、断线那段连接是断的）
    cu = None if covered_until is None else float(int(float(covered_until)))
    # 复查（11-27）：重启 / 断线那段（covered_until 给了）：他补过的那一条（done）之前的几行算并进了上一次（MERGED_WHY）——
    # 恢复以后它说的话（补回那句也在内）不算「回过他了」，同一段再翻一遍时只有靠这个才不会给同一个人再补一次更早的几句
    merged = {}
    if covered_until is not None and done:
        for x in items:
            if not x["self"] and x["mid"] in done:
                merged[x["uid"]] = max(merged.get(x["uid"], 0.0), x["t"])
    # 它后来回过谁：群里它的一句话「盖住」谁之前的话
    covered = {}  # QQ -> 它最后一次回他的时间
    covered_all = {}  # 同上，恢复以后它说的也算（B7：贴表情之前看「它后来到底回没回过他」，宁少勿扰）
    last_bot = last_bot_all = 0.0
    by_mid = {x["mid"]: x for x in items}
    for b in bots:
        late = cu is not None and b["t"] >= cu  # 恢复以后它说的（按秒比）：它没收到过掉线时那几条，回别的不算回过他（B6）
        last_bot_all = max(last_bot_all, b["t"])
        if not late:
            last_bot = max(last_bot, b["t"])
        if scene == "private":
            continue
        inf = b["info"]
        whom = set(inf["at"])
        q = by_mid.get(inf["reply"]) if inf["reply"] else None
        if q is not None and not q["self"]:
            whom.add(q["uid"])
        if not whom:
            # 没 @ 谁、没引用谁：算它回的是在它之前最后一个找它的人
            prev = [x for x in items if not x["self"] and x["addr"] and x["t"] <= b["t"]]
            if prev:
                whom.add(prev[-1]["uid"])
        for u in whom:
            covered_all[u] = max(covered_all.get(u, 0.0), b["t"])
            if not late:
                covered[u] = max(covered.get(u, 0.0), b["t"])

    units = {}
    for x in items:
        if x["self"]:
            continue
        if x["t"] < t_from or x["t"] > t_to:
            continue  # 不在掉线那段时间里
        if x["mid"] in holding:
            continue  # 别的补回正占着 / 延后着（那一路会补）
        inf = x["info"]
        cmd, how, cname = cmd_head(inf["text"], cmd_prefixes, all_names, wake)
        if cmd and cname in resets and (scene == "private" or how in ("prefix", "wake") or inf["at_me"]
                                        or (inf["reply"] and inf["reply"] in bot_ids)):
            # 他发了 reset / new（掉线时发的、在线时收到过的都算；群里得是真唤醒了它的那种）：他这之前的几行不补了（B6：catchup-10）
            u0 = units.pop(x["uid"], None)
            if u0 is not None and u0["lines"]:
                skip(RESET_WHY, len(u0["lines"]))
            if reset_at is not None:
                reset_at[x["uid"]] = max(float(reset_at.get(x["uid"]) or 0.0), x["t"])
            old.pop(x["uid"], None)  # 他重来了：更早的不贴表情
        if x["t"] < now - max_age:
            skip(OLD_WHY)
            if (react_out is not None and x["addr"] and not cmd and x["mid"] not in done
                    and (x["mid"] not in seen or x["mid"] in redo) and x["uid"] not in skip_ids
                    and not (is_ai is not None and is_ai(x["uid"])) and not (recalled is not None and recalled(x["mid"]))):
                old[x["uid"]] = x  # 按时间先后来的：留最后一条
            continue
        if x["mid"] in done:
            skip("补过了")
            continue
        if x["mid"] in seen and x["mid"] not in redo:
            continue  # 在线时收到过（当时处理过）：不算漏掉的
        if x["uid"] in skip_ids:
            skip(SKIP_WHY)  # 配置里写了不补的号（B7：catchup-C5；没装认 AI 时靠它挡别家机器人）
            continue
        if is_ai is not None and is_ai(x["uid"]):
            skip("别人家的 AI")
            continue
        if cmd:
            skip("指令（不补）")
            continue
        u = units.get(x["uid"])
        if scene == "group":
            if not x["addr"]:
                # 群里没冲它说：只有紧跟在他冲它说的那句后面的补充才算
                if u is None or x["t"] - u["lines"][-1]["t"] > FOLLOW_SEC:
                    continue
        if recalled is not None and recalled(x["mid"]):
            skip(RECALL_WHY)  # 他撤回了（只算本来要补的那几条：群友之间聊天撤回的不记）
            continue
        if x["t"] < merged.get(x["uid"], 0.0):
            skip(MERGED_WHY)  # 他后来那条补过了：上次截掉的 / 上次没翻到的更早几行算并进那一次（复查 11-27）
            continue
        if u is None:
            u = units[x["uid"]] = {"uid": x["uid"], "name": x["name"], "role": x["role"], "lines": [], "hows": set()}
        line = {"mid": x["mid"], "t": x["t"], "text": x["info"]["text"] or "[只 @ 了你]", "addr": x["addr"]}
        if x["info"].get("imgs"):
            line["imgs"] = [dict(i) for i in x["info"]["imgs"]]
        if x["info"].get("reply"):
            line["reply"] = str(x["info"]["reply"])
        if x["info"].get("faces"):
            line["faces"] = list(x["info"]["faces"])
        u["lines"].append(line)
        if scene == "group" and x["addr"]:
            inf = x["info"]
            u["hows"].add("@ 了你" if inf["at_me"] else "引用了你的话" if inf["reply"] in bot_ids else "叫了你的名字")

    out = []
    for uid, u in units.items():
        after = last_bot if scene == "private" else covered.get(uid, 0.0)
        keep = [ln for ln in u["lines"] if ln["t"] > after]
        if len(keep) < len(u["lines"]):
            skip("它后来回过了", len(u["lines"]) - len(keep))
        if scene == "group" and keep and not any(ln["addr"] for ln in keep):
            skip("它后来回过了", len(keep))  # 冲它说的那句回过了，剩下的是他跟着补的
            keep = []
        if not keep:
            continue
        if len(keep) > max(1, int(max_lines)):
            n = max(1, int(max_lines))
            tail = keep[-n:]
            if scene == "group" and not any(ln["addr"] for ln in tail):
                last_addr = [ln for ln in keep if ln["addr"]][-1]
                tail = [last_addr] + tail[1:]
            skip("一个对话最多补几条（多的没带上）", len(keep) - len(tail))
            keep = tail
        one = {
            "uid": uid,
            "name": u["name"],
            "role": u["role"],
            "lines": [_out_line(ln) for ln in keep],
            "first": keep[0]["t"],
            "last": keep[-1]["t"],
            "how": "、".join(sorted(u["hows"])),
        }
        if cu is not None:
            aft = _after(items, uid, scene, cu, {ln["mid"] for ln in keep}, bot_ids, names, cmd_prefixes, all_names, wake,
                         recalled)
            if aft:
                one["after"] = aft
        if scene == "group":
            # 他第一句冲它说的（引用原话、「之后群里的几句」都从它算起）：之后别人（它自己也算）又发了几条 —— 原话被刷上去多远
            t_ask = min(ln["t"] for ln in keep if ln["addr"])
            one["n_after"] = sum(1 for x in items if x["uid"] != uid and x["t"] > t_ask)
            ga = group_after(items, uid, t_ask, after_n, skip_ids=skip_ids, is_ai=is_ai, prefixes=cmd_prefixes, cmd_names=all_names,
                             wake=wake, recalled=recalled, scrub=scrub)
            if ga:
                one["group_after"] = ga
        out.append(one)
    out.sort(key=lambda u: u["last"])
    if react_out is not None:
        got = {u["uid"] for u in out}
        for uid, x in sorted(old.items(), key=lambda kv: kv[1]["t"]):
            replied = last_bot_all if scene == "private" else covered_all.get(uid, 0.0)
            if uid in got or x["t"] <= replied:
                continue  # 这一次补上了他别的话 / 它后来回过他：不贴
            react_out.append({"uid": uid, "name": x["name"], "mid": x["mid"], "t": x["t"], "why": OLD_WHY})
    return out, skipped


def _out_line(ln):
    """pick 给出的一行：mid / t / text / addr；有图、有引用、有 QQ 表情才带 imgs / reply / faces（B7）。
    faces 只记下来（合成的那条不带表情段：字里本来就有「[表情]」，模型也看不到 QQ 表情）"""
    out = {"mid": ln["mid"], "t": ln["t"], "text": ln["text"], "addr": bool(ln.get("addr"))}
    if ln.get("imgs"):
        out["imgs"] = [dict(i) for i in ln["imgs"]]
    if ln.get("reply"):
        out["reply"] = str(ln["reply"])
    if ln.get("faces"):
        out["faces"] = list(ln["faces"])
    return out


def scrub_text(text, scrub=None):
    """别人原话里 5 位以上的数字换掉（scrub：main.py 给 fk.scrub_digits；不给 / 出错用本地的同一条规则 → [号]）"""
    if scrub is not None:
        try:
            return str(scrub(str(text or "")))
        except Exception:  # noqa: BLE001  换不了就用本地的
            pass
    return _DIG.sub("[号]", str(text or ""))


def clip_line(text, n):
    """压成一行、截到 n 个字（截了的最后一个字换成「…」）"""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= n else s[: max(1, n - 1)] + "…"


def group_after(items, uid, since, n, *, skip_ids=(), is_ai=None, prefixes=("/",), cmd_names=(), wake=(), recalled=None, scrub=None):
    """他第一句冲它说的话（since）之后群里别人说的最近 n 句（B7：catchup-12）→ [[时间, 名字, 原话]]（按时间先后）。
    不要：它自己、他本人、skip_ids 里的号、别家 AI、指令、撤回的、一个字都没有的。每句压成一行、截到 GROUP_AFTER_CHARS 字；
    从最近的往前留，名字 + 原话一共不超过 GROUP_AFTER_TOTAL 字。名字、原话里 5 位以上的数字换掉（名字就是号码的写「群友」）。
    n <= 0 → []"""
    try:
        n = min(int(n or 0), GROUP_AFTER_MAX)
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return []
    skip_ids = set(skip_ids or ())
    rows = []
    for x in items or ():
        if x.get("self") or x.get("uid") == uid or float(x.get("t") or 0) <= float(since or 0):
            continue
        if x.get("uid") in skip_ids or (is_ai is not None and is_ai(x.get("uid"))):
            continue
        text = str((x.get("info") or {}).get("text") or "")
        if not text.strip() or is_cmd(text, prefixes, cmd_names, wake):
            continue
        if recalled is not None and recalled(x.get("mid")):
            continue
        name = re.sub(r"\s+", "", str(x.get("name") or ""))
        if not name or name == str(x.get("uid") or "") or name.isdigit():
            name = "群友"
        rows.append([float(x["t"]), clip_line(scrub_text(name, scrub), GROUP_NAME_CHARS),
                     clip_line(scrub_text(text, scrub), GROUP_AFTER_CHARS)])
    rows = rows[-n:]
    keep, total = [], 0
    for r in reversed(rows):
        cost = len(r[1]) + len(r[2])
        if keep and total + cost > GROUP_AFTER_TOTAL:
            break
        keep.append(r)
        total += cost
    return keep[::-1]


def _after(items, uid, scene, since, used, bot_ids, names, prefixes, cmd_names, wake, recalled):
    """他恢复以后（since 那一秒起：pick 传进来的已经按秒取整）又说的几句（B6：catchup-05）→ [[时间, 原话]]，最多 AFTER_MAX 句：
    私聊里他说的都算；群里只算冲它说的（@ / 引用 / 叫名字）。指令、撤回了的、本来就在要补的那几行里的不算。
    在线时收到过的照算（这正是要告诉模型的）"""
    out = []
    for x in items:
        if x["self"] or x["uid"] != uid or x["t"] < since or x["mid"] in used:
            continue
        if scene == "group" and not _addressed(x, bot_ids, names, wake):
            continue
        text = x["info"]["text"]
        if is_cmd(text, prefixes, cmd_names, wake):
            continue
        if recalled is not None and recalled(x["mid"]):
            continue
        out.append([x["t"], text or "[只 @ 了你]"])
    return out[-AFTER_MAX:]


def unit_key(pid, scene, peer, uid):
    """对话的名字：私聊「平台|private|QQ」，群里「平台|group|群|QQ」"""
    if scene == "private":
        return f"{pid}|private|{uid or peer}"
    return f"{pid}|group|{peer}|{uid}"


def rec_lines(r):
    """一条「没回上」的记录 → [(时间, 原话, 消息 id 们)]。
    补回的那一轮又没回上的：记录里带着那一轮的几条（不只最后一句），每条各带各的消息 id"""
    keys = [k for k in (r.get("keys") or [r.get("key")]) if k]
    ls = r.get("lines")
    if isinstance(ls, list) and ls:
        lk = r.get("line_keys") if isinstance(r.get("line_keys"), list) else []
        out = []
        for i, x in enumerate(ls):
            try:
                t, text = float(x[0]), str(x[1])
            except (TypeError, ValueError, IndexError):
                continue
            ks = lk[i] if i < len(lk) and isinstance(lk[i], list) else []
            out.append((t, text, [k for k in ks if k]))
        if out:
            if not any(ks for _, _, ks in out):
                out[-1] = (out[-1][0], out[-1][1], keys)
            return out
    try:
        t = float(r.get("t") or 0)
    except (TypeError, ValueError):
        t = 0.0
    return [(t, str(r.get("text") or "[只 @ 了你]"), keys)]


def _num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def rec_cause(r):
    """一条「没回上」的记录原来是哪种（复查 11-27）：replay 里存着的（补回那一轮又没回上 / 探路失败先停下的：重启 / 断线 / 手动补那段的）；
    没有（在线时模型出错的那种）、认不出 → model"""
    k = str((r or {}).get("replay") or "")
    return k if k in CAUSES else "model"


def merge_failed(recs, max_lines=5, cmd_prefixes=("/",), cmd_names=(), wake=()):
    """模型出错没回上的几条（自己记的）→ 按对话合成 [对话]（同 pick 的格式，多一个 key / scene / peer）；指令不补（wake 见 cmd_head）。
    复查（11-27）：对话带上原来的种类 cause（rec_cause；几条来源不一样 → mixed）和掉线那段 t_from / t_to（记录里存了 from / to 才有；
    是重启 / 断线那段、又没存的 → 0，事实段就不写「你掉线的那段」，不拿这一次补回的时间窗冒充）"""
    units = {}
    for r in sorted(recs or (), key=lambda r: float(r.get("t") or 0)):
        k = r.get("unit") or unit_key(r.get("pid"), r.get("scene"), r.get("peer"), r.get("uid"))
        u = units.get(k)
        if u is None:
            u = units[k] = {
                "key": k, "pid": r.get("pid"), "scene": r.get("scene"), "peer": str(r.get("peer") or ""),
                "uid": str(r.get("uid") or ""), "name": r.get("name") or str(r.get("uid") or ""),
                "role": r.get("role") or "", "lines": [], "how": r.get("how") or "", "self_id": r.get("self_id") or "",
                "_kinds": set(), "_spans": [],
            }
        got = False
        for t, text, ks in rec_lines(r):
            if is_cmd(text, cmd_prefixes, cmd_names, wake):
                continue
            mid = ks[-1].rpartition(":")[2] if ks else ""
            u["lines"].append({"mid": mid or str(r.get("mid") or ""), "t": t, "text": text, "keys": ks})
            got = True
        if got:
            u["_kinds"].add(rec_cause(r))
            f, t2 = _num(r.get("from")), _num(r.get("to"))
            if f > 0 and t2 > f:
                u["_spans"].append((f, t2))
    out = []
    for u in units.values():
        kinds, spans = u.pop("_kinds", set()), u.pop("_spans", [])
        if not u["lines"]:
            continue
        u["lines"].sort(key=lambda ln: ln["t"])
        u["lines"] = u["lines"][-max(1, int(max_lines)):]
        u["first"], u["last"] = u["lines"][0]["t"], u["lines"][-1]["t"]
        u["cause"] = next(iter(kinds)) if len(kinds) == 1 else ("mixed" if kinds else "model")
        if u["cause"] in ("restart", "napcat", "mixed"):
            u["t_from"] = min(f for f, _ in spans) if spans else 0.0
            u["t_to"] = max(t for _, t in spans) if spans else 0.0
        out.append(u)
    out.sort(key=lambda u: u["last"])
    return out

# -*- coding: utf-8 -*-
"""补回那一轮合成的那条消息长什么样、补回的那句要不要引用他的原话（B7：catchup-13 / 20）。纯函数，不依赖 AstrBot。

合成的那条（交给 AstrBot 的适配器 convert_message，跟真收到的一样走一遍）：
  群里：[@ 它] + 各行文字（一行一句）+ 图（有 url、这一行 MEDIA_AGE 以内的，最多 media_max 张）+ 冲它说的那一行原本带的引用
  私聊：各行文字 + 图 + 引用
  - 图：QQ 的图片链接会过期、下载会失败，所以只带 2 小时以内的；media_max=0 = 只写「[图片]」（文字里本来就有占位）。
    AstrBot 照常处理（跟在线时收到这张图一样：下载失败两版都换成「[Image unavailable]」，模型不支持看图时它自己去掉）。
    「没回上」的记录只存文字：这一轮要是因为图出错没回上，第二次补自动只带字
  - 引用：只取冲它说的那几行（addr，私聊每行都算）里最后一个带着的；跟着补充的几句里引用的不带。
    AstrBot 的 aiocqhttp 适配器收到 reply 段会自己调 get_msg 拉回原文（两版 aiocqhttp_platform_adapter.py:303-343），拉不到就只留 id
补回的那句引用他的原话（群里；私聊不引用）：
  - quote_original 开着：他第一句冲它说的话之后已经有 ≥ QUOTE_MIN 条别人的消息（原话早被刷上去了）、QUOTE_AGE 以内、没撤回 → 引它
  - AstrBot 的「回复时引用」开着：也引冲它说的那一句（以前引的是最后一行）；那一句太旧 / 撤回了 → 退回最后一行（同样要 2 小时以内、没撤回）
  - 要发的链里已经有引用（别的插件加的）→ 不加（让路）
"""

MEDIA_AGE = 2 * 3600  # 只带这么久以内的图（QQ 图片链接会过期）
MEDIA_HARD_MAX = 4  # media_max 再大也只带这么多（配置滑块 0–4）
QUOTE_MIN = 5  # 他那句之后至少这么多条别人的消息才引用原话
QUOTE_AGE = 2 * 3600  # 只引用这么久以内的（太旧的、撤回了的，QQ 可能整条发不出去）


def _f(v, d=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def _lines(u):
    return [ln for ln in ((u or {}).get("lines") or []) if isinstance(ln, dict)]


def _is_url(s):
    s = str(s or "").strip().lower()
    return s.startswith("http://") or s.startswith("https://")


def pick_images(lines, now, media_max=2, age=MEDIA_AGE):
    """几行里能带的图 → [{"url", "file", "summary"}]：有 http(s) 的 url、这一行在 age 秒以内的；留最近的 media_max 张（按原来的先后）"""
    try:
        k = min(int(media_max or 0), MEDIA_HARD_MAX)
    except (TypeError, ValueError):
        k = 0
    if k <= 0:
        return []
    got = []
    for ln in lines or ():
        if not isinstance(ln, dict) or now - _f(ln.get("t"), -1e18) > age:
            continue
        for img in ln.get("imgs") or ():
            if isinstance(img, dict) and _is_url(img.get("url")):
                got.append(img)
    return got[-k:]


def reply_id(lines):
    """冲它说的那几行（addr；没标的当是）里最后一个带着的引用 id（他引用了谁的话）→ str / ''。跟着补充的几句（addr=False）不算"""
    rid = ""
    for ln in lines or ():
        if isinstance(ln, dict) and ln.get("addr", True) and str(ln.get("reply") or "").strip():
            rid = str(ln.get("reply")).strip()
    return rid


def ask_of(lines):
    """他第一句冲它说的（addr；没标的当是）→ (消息 id, 时间) / ("", 0.0)。引用原话引的就是它"""
    for ln in lines or ():
        if isinstance(ln, dict) and ln.get("addr", True):
            mid = str(ln.get("mid") or "")
            if not mid:
                ks = [k for k in (ln.get("keys") or []) if k]
                mid = ks[-1].rpartition(":")[2] if ks else ""
            return mid, _f(ln.get("t"))
    return "", 0.0


def build(u, self_id, *, group, now, media_max=2):
    """一个对话 → {"segs": OneBot 消息段, "text": 各行文字（raw_message 用）, "n_imgs": 带了几张图, "reply": 带的引用 id / ''}"""
    lines = _lines(u)
    text = "\n".join(str(ln.get("text") or "") for ln in lines)
    if group:
        segs = [{"type": "at", "data": {"qq": str(self_id or "")}}, {"type": "text", "data": {"text": " " + text}}]
    else:
        segs = [{"type": "text", "data": {"text": text}}]
    imgs = pick_images(lines, now, media_max)
    for img in imgs:
        d = {"file": str(img.get("url")), "url": str(img.get("url"))}
        if str(img.get("summary") or "").strip():
            d["summary"] = str(img.get("summary"))
        segs.append({"type": "image", "data": d})
    rid = reply_id(lines)
    if rid:
        segs.append({"type": "reply", "data": {"id": rid}})
    return {"segs": segs, "text": text, "n_imgs": len(imgs), "reply": rid}


def has_reply(chain):
    """要发的链里有没有引用（按类名认，不 import AstrBot）"""
    return any(type(c).__name__ == "Reply" for c in chain or ())


def _ok_target(mid, t, now, recalled, age):
    if not mid or t <= 0 or now - t > age:
        return False
    try:
        return not (recalled is not None and recalled(mid))
    except Exception:  # noqa: BLE001  查不了撤回：保守，不引
        return False


def quote_target(info, now, *, want=True, astr_quote=False, recalled=None, chain=(), min_after=QUOTE_MIN, age=QUOTE_AGE):
    """补回的那句在 @ 前面引用哪一条 → 消息 id / ''（不引）。只管群里；链里已经有引用 → ''。
    want（quote_original）：他第一句冲它说的（ask_mid / ask_t）之后已经有 ≥ min_after 条别人的消息（n_after）、age 以内、没撤回 → 引它；
    astr_quote（AstrBot 开着「回复时引用」）：引冲它说的那一句；它不行（太旧 / 撤回了 / 没有）→ 退回最后一行（mid，同样的条件）；
    recalled(消息 id) → 撤回了没有"""
    info = info if isinstance(info, dict) else {}
    if info.get("scene") != "group" or has_reply(chain):
        return ""
    ask, t_ask = str(info.get("ask_mid") or ""), _f(info.get("ask_t"))
    ask_ok = _ok_target(ask, t_ask, now, recalled, age)
    try:
        n_after = int(info.get("n_after") or 0)
    except (TypeError, ValueError):
        n_after = 0
    if want and ask_ok and n_after >= int(min_after):
        return ask
    if astr_quote:
        if ask_ok:
            return ask
        last = str(info.get("mid") or "")
        lines = info.get("lines") or []
        try:
            t_last = float(lines[-1][0]) if lines else 0.0
        except (TypeError, ValueError, IndexError):
            t_last = 0.0
        if _ok_target(last, t_last, now, recalled, age):
            return last
    return ""

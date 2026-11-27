# -*- coding: utf-8 -*-
"""读配置：开关认「开 / on / 1」这些写法，数字写坏了用默认，名单认逗号 / 空格分开的字符串。不依赖 AstrBot。
parse_conf 是 main.py 的 _conf()（挪到这里，单测才能拿它的键跟 _conf_schema.json 对）。"""

import re


def truthy(v, default=True):
    if v is None:
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "开")


def num(v, default, lo=None, hi=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return float(default)
    if x != x:  # NaN
        return float(default)
    if lo is not None:
        x = max(lo, x)
    if hi is not None:
        x = min(hi, x)
    return x


def str_list(v):
    """["小鱼", "鱼鱼"] 或 "小鱼，鱼鱼" → ["小鱼", "鱼鱼"]"""
    if v is None:
        return []
    if isinstance(v, str):
        v = re.split(r"[,，、\s]+", v)
    try:
        return [str(x).strip() for x in v if str(x).strip()]
    except TypeError:
        return []


# 代码里的夹值范围（不跟着配置页的滑块收紧：滑块只管界面、保存时不校验，范围以外的老值照样按这里夹）
# B7 新加的两项：夹值范围就是滑块的范围（group_after_lines 0–20、media_max 0–4）
CLAMP = {"max_age_min": (1, 7 * 1440), "max_lines": (1, 20), "gap_sec": (0, 120), "max_convs": (1, 100),
         "group_after_lines": (0, 20), "media_max": (0, 4)}


def id_list(v):
    """「不补这些 QQ 号」→ 只留纯数字的（「10001，20002」这种也认；带别的字的不认，免得填错了挡错人）"""
    return list(dict.fromkeys(x for x in str_list(v) if x.isdigit()))


def parse_conf(c):
    """插件配置 → 一份干净的 dict（键跟 _conf_schema.json 一一对应，show_advanced 只管界面、不算）。
    写坏的数字用默认值、越界的夹到 CLAMP 里；开关认「开 / on / 1」这些写法；名单认逗号 / 空格分开的字符串"""
    c = c if hasattr(c, "get") else {}
    return {
        "enabled": truthy(c.get("enabled"), True),
        "names": str_list(c.get("names")),
        "max_age_min": num(c.get("max_age_min", 120), 120, *CLAMP["max_age_min"]),
        "model_fail": truthy(c.get("model_fail"), True),
        "private": truthy(c.get("private"), True),
        "group": truthy(c.get("group"), True),
        "max_lines": int(num(c.get("max_lines", 5), 5, *CLAMP["max_lines"])),
        "gap_sec": num(c.get("gap_sec", 5), 5, *CLAMP["gap_sec"]),
        "max_convs": int(num(c.get("max_convs", 10), 10, *CLAMP["max_convs"])),
        "nick_counts": truthy(c.get("nick_counts"), False),
        # B6（catchup-07）：超时、限流、欠费这类全局故障修好以后（任何一个会话回上了一句），别的会话里因为它没回上的也补
        "model_fail_global": truthy(c.get("model_fail_global"), True),
        # B7（catchup-12）：群里补回时多给模型「之后群里的几句（别人说的）」最多几句；0 = 不带
        "group_after_lines": int(num(c.get("group_after_lines", 6), 6, *CLAMP["group_after_lines"])),
        # B7（catchup-13）：合成的那条最多带几张掉线时发的图（2 小时以内、有链接的）；0 = 只写「[图片]」
        "media_max": int(num(c.get("media_max", 2), 2, *CLAMP["media_max"])),
        # B7（catchup-20）：群里补回、他那句之后已经有 5 条以上别人的消息 → 在 @ 前面引用他的原话
        "quote_original": truthy(c.get("quote_original"), True),
        # B7（catchup-C5）：这些号找它的不补（填群里别的机器人；号码只在配置里，日志 / 面板打码）
        "skip_ids": id_list(c.get("skip_ids")),
        # B7（catchup-C6）：太久以前 / 一次补不完而没补的，在他最后一条找它的消息上贴个表情（默认关）
        "react_skipped": truthy(c.get("react_skipped"), False),
        # B7（catchup-21）：重启 / 断线满 10 分钟或有没补的，私聊 AstrBot 管理员一条打码的摘要（默认关）
        "notify_admin": truthy(c.get("notify_admin"), False),
    }

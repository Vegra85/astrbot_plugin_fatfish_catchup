#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""配置分层的单测（不用装 AstrBot）：python tests/test_config.py [插件目录 默认上一层]

  A 键只增不减：老的 10 个键都在、默认值一个没改；顺序照统一做法二.4
  B 新手默认看得到的（按 WebUI 的 condition 规则算）正好是 names / max_age_min / model_fail / private / group（v0.3.0 照十.3：
    「开启」总开关收进高级项）；‼️ 只给默认露出的第一项 names（「第一次用」那句挪到这里），配了 hint；其余挂 show_advanced
  C hint ≤120 字、不写版本号；slider 的 default 在范围里、范围不比代码夹值宽
  D core/conf.py 解析出的键 = schema 的键（不算 show_advanced）；写坏 / 越界的照老规矩夹
  E metadata.yaml 的 version = main.py 的 VERSION（正则读，不 import main）
"""

import importlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
C = importlib.import_module("core.conf")
RES = []


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:600]}"))
    return bool(cond)


SCHEMA = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8-sig"))
# 上一版（v0.1.0）的 10 个键和默认值：只增不减、默认值不改（改了老用户的行为就变了）
OLD = {"enabled": True, "max_age_min": 120, "max_lines": 5, "private": True, "group": True, "gap_sec": 5,
       "model_fail": True, "max_convs": 10, "names": [], "nick_counts": False}
ORDER = ["names", "max_age_min", "model_fail", "private", "group", "show_advanced", "enabled",
         "max_lines", "gap_sec", "max_convs", "nick_counts", "model_fail_global",
         "group_after_lines", "media_max", "quote_original", "skip_ids", "react_skipped", "notify_admin"]
# 这一版新加的键（只增不减）：show_advanced（B1）、model_fail_global（B6：全局故障好了也补别的会话，默认开、高级项）、
# B7 的六项（都是高级项，接着往后加）：之后群里的几句 6、最多带几张图 2、引用原话 开、不补的号 空、没补的贴表情 关、私聊告诉管理员 关
NEW = {"show_advanced": False, "model_fail_global": True, "group_after_lines": 6, "media_max": 2, "quote_original": True,
       "skip_ids": [], "react_skipped": False, "notify_admin": False}
SHOWN = {"names", "max_age_min", "model_fail", "private", "group"}  # 十.3：「开启」收进高级项以后的 5 项
TYPE_DEFAULT = {"bool": False, "int": 0, "float": 0.0, "string": "", "text": "", "list": [], "object": {}, "dict": {},
                "template_list": [], "file": []}  # 没写 default 时 AstrBot 按类型补的（config/default.py 的 DEFAULT_VALUE_MAP）


def same(a, b):
    """照 WebUI 的 !== 比：true 不等于 1，也不等于 "true" """
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return type(a) is type(b) and a == b


def shown_keys(items):
    """新手默认看得到的（WebUI 的规则：invisible 不显示；condition 只在同一层找，拿被比的键的默认值全等比，全都对上才显示）"""
    out = []
    for k, v in items.items():
        if v.get("invisible"):
            continue
        ok = True
        for ck, cv in (v.get("condition") or {}).items():
            node = items.get(ck)
            if not isinstance(node, dict):
                ok = False
                break
            dv = node["default"] if "default" in node else TYPE_DEFAULT.get(node.get("type"))
            if not same(dv, cv):
                ok = False
        if ok and k != "show_advanced":
            out.append(k)
    return out


print("[A 键只增不减、默认值不改、顺序]")
check(set(OLD) <= set(SCHEMA), "老的 10 个键都还在（改名 / 删掉 = 老用户这一项的值丢了）", sorted(set(OLD) - set(SCHEMA)))
bad = {k: (SCHEMA.get(k, {}).get("default"), v) for k, v in OLD.items() if k in SCHEMA and SCHEMA[k].get("default") != v}
check(not bad, "老键的默认值一个没改", bad)
check(set(SCHEMA) - set(OLD) == set(NEW) and all(same(SCHEMA[k].get("default"), v) for k, v in NEW.items()),
      "这一版只多了 show_advanced、model_fail_global（B6）和 B7 的六项，默认值照计划", sorted(set(SCHEMA) - set(OLD)))
check(list(SCHEMA) == ORDER, "显示顺序：常用的 5 项在前，show_advanced 后面是高级项、「开启」排高级项第一个（同一层换顺序不丢值）", list(SCHEMA))
check(all(not isinstance(v.get("items"), dict) and v.get("type") != "object" for v in SCHEMA.values()),
      "平铺（没挪进分组：挪了组老值也会丢）")
sa = SCHEMA.get("show_advanced") or {}
check(sa.get("type") == "bool" and sa.get("default") is False and "照样生效" in str(sa.get("hint")),
      "show_advanced：bool、默认 false，hint 说清「关着只是收起来、照样生效」", sa)

print("\n[B 新手默认看得到几项、‼️ 给谁]")
shown = shown_keys(SCHEMA)
check(set(shown) == SHOWN and len(shown) <= 8, f"默认看得到的正好是这 5 项（按 WebUI 的 condition 规则算，≤8）：{'、'.join(shown)}", shown)
adv = [k for k in SCHEMA if k not in SHOWN and k != "show_advanced"]
check(adv and all(SCHEMA[k].get("condition") == {"show_advanced": True} for k in adv),
      "其余各项都挂 {\"show_advanced\": true}", {k: SCHEMA[k].get("condition") for k in adv})
check(all("condition" not in SCHEMA[k] for k in SHOWN), "常用的 5 项不挂 condition")
obv = [k for k in shown if SCHEMA[k].get("obvious_hint")]
check(obv == ["names"] and shown[0] == "names", "‼️ 只给默认露出的第一项 names（十.3：「第一次用」的 ‼️ 挪到这里）", obv)
check(len([k for k in SCHEMA if SCHEMA[k].get("obvious_hint")]) <= 3 and all(SCHEMA[k].get("hint") for k in obv),
      "‼️ 一共不超过 3 处，都配了 hint（没 hint 的 ‼️ WebUI 不显示）")
en = SCHEMA["enabled"]
check(en.get("condition") == {"show_advanced": True} and not en.get("obvious_hint") and "停用" in str(en.get("hint"))
      and list(SCHEMA).index("enabled") == list(SCHEMA).index("show_advanced") + 1,
      "「开启」总开关收进高级项（挂 show_advanced、排高级项第一个、不再带 ‼️），hint 说也可以在插件列表里停用", en)
nh = str(SCHEMA["names"].get("hint", ""))
check("第一次用：" in nh and not nh.startswith("第一次用") and "正常" in nh and "WebUI 左侧「扩展功能」→「掉线补回面板」" in nh
      and "最该填" not in nh and len(nh) <= 80,
      "names 的 hint（十一.7）：先说这一项管什么，再说「第一次用：」（不填也能用、面板写着「正常」）；面板在哪照统一的写法；80 字以内", nh)
long80 = {k: len(str(v.get("hint") or "")) for k, v in SCHEMA.items() if len(str(v.get("hint") or "")) > 80}
check(not long80, "说明都在 80 字以内（十一.7：超过的拆短，细节挪进 docs）", long80)
check("分钟" in str(SCHEMA["max_age_min"].get("hint")) and "7 天" in str(SCHEMA["max_age_min"].get("hint"))
      and "秒" in str(SCHEMA["gap_sec"].get("hint")) and "两次" in str(SCHEMA["model_fail"].get("hint")),
      "藏着的规则写明（十一.7）：最长补多久单位是分钟、最多按 7 天算；对话之间隔的是秒；每条最多补两次",
      {k: SCHEMA[k].get("hint") for k in ("max_age_min", "gap_sec", "model_fail")})
mf = str(SCHEMA["model_fail"].get("hint", ""))
check("回退对话模型" in mf, "「模型出错没回上的也补」的 hint 提了一句 AstrBot 的「回退对话模型」（十.7）", mf)
check("hint" not in SCHEMA, "没有叫 hint 的配置项（WebUI 会把它当提示藏掉）")
fake = [k for k, v in SCHEMA.items() if v.get("type") == "text" or v.get("invisible")]
check(not fake, "没加只读说明这种假字段（统一做法二.2）", fake)

print("\n[C hint、slider]")
long_ = {k: len(str(v.get("hint") or "")) for k, v in SCHEMA.items() if len(str(v.get("hint") or "")) > 120}
check(not long_, "hint 都不超过 120 字（细节写 README）", long_)
check(all(v.get("hint") and v.get("description") for v in SCHEMA.values()), "每一项都有 description 和 hint")
ver = {k: v.get("hint") for k, v in SCHEMA.items()
       if re.search(r"v\d+\.\d+|\d+\.\d+\.\d+|版本", str(v.get("hint") or "") + str(v.get("description") or ""))}
check(not ver, "描述和 hint 里不写版本号", ver)
SLIDE = {"max_age_min": (10, 1440, 10), "max_lines": (1, 20, 1), "gap_sec": (0, 60, 1), "max_convs": (1, 50, 1),
         "group_after_lines": (0, 20, 1), "media_max": (0, 4, 1)}  # 后两项是 B7 加的（夹值范围 = 滑块范围）
for k, (lo, hi, st) in SLIDE.items():
    sl = SCHEMA.get(k, {}).get("slider") or {}
    d = SCHEMA.get(k, {}).get("default")
    check(sl.get("min") == lo and sl.get("max") == hi and sl.get("step") == st and lo <= d <= hi,
          f"{k}：滑块 {lo}–{hi}（步长 {st}），默认 {d} 在范围里", sl)
    clo, chi = C.CLAMP[k]
    check(clo <= lo and hi <= chi, f"{k}：滑块范围不比代码夹值（{clo}–{chi}）宽 —— 代码照旧夹，滑块只管界面", (sl, C.CLAMP[k]))
check(all(SCHEMA[k].get("type") in ("int", "float") for k in SLIDE), "slider 只用在 int / float 上")

print("\n[D core/conf.py 解析出的键 = schema 的键]")
p = C.parse_conf({})
check(set(p) == set(SCHEMA) - {"show_advanced"}, "parse_conf 的键 = schema 的键（不算 show_advanced：它只管界面）",
      (sorted(set(p) ^ (set(SCHEMA) - {"show_advanced"}))))
check(all(p[k] == v for k, v in OLD.items()), "什么都没填：跟 schema 的默认值一样", {k: (p[k], v) for k, v in OLD.items() if p[k] != v})
q = C.parse_conf({"max_age_min": 99999, "max_lines": 0, "gap_sec": 500, "max_convs": 999, "enabled": "关", "names": "小鱼，鱼鱼"})
check(q["max_age_min"] == 7 * 1440 and q["max_lines"] == 1 and q["gap_sec"] == 120 and q["max_convs"] == 100,
      "越界的照老规矩夹（最长补 7 天、每个对话 1～20 条、隔 0～120 秒、一次 1～100 个对话）：滑块范围以外的老值照样生效", q)
check(q["enabled"] is False and q["names"] == ["小鱼", "鱼鱼"], "开关认「关」、名单认逗号分开的字符串", q)
r = C.parse_conf({"max_age_min": "abc", "max_lines": None, "gap_sec": float("nan"), "private": "off", "nick_counts": "开"})
check(r["max_age_min"] == 120 and r["max_lines"] == 5 and r["gap_sec"] == 5 and r["private"] is False and r["nick_counts"] is True,
      "写坏的数字用默认值；开关认 off / 开", r)
check(C.parse_conf(None)["enabled"] is True and C.parse_conf("乱写")["max_convs"] == 10, "配置整个是坏的：按默认")
check(isinstance(p["max_lines"], int) and isinstance(p["max_convs"], int), "条数、对话数是整数")

print("\n[E 版本号三处里的两处一致]")
meta = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
mv = re.search(r"^version:\s*[\"']?v?([0-9][^\s\"']*)", meta, re.M)
cv = re.search(r"^VERSION\s*=\s*[\"']([^\"']+)[\"']", (ROOT / "main.py").read_text(encoding="utf-8"), re.M)
check(mv and cv and mv.group(1) == cv.group(1).lstrip("v"), "metadata.yaml 的 version = main.py 的 VERSION",
      (mv and mv.group(1), cv and cv.group(1)))

ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文档和发版材料的单测（统一做法六、七、五.1；不用装 AstrBot，也不用 PyYAML）：python tests/test_docs.py [插件目录 默认上一层]

  A 版本号三处一致：metadata.yaml 的 version = main.py 的 VERSION = CHANGELOG 第一节（读文件，不 import main）；
    写法 vX.Y.Z；README 里不写本插件的版本号、不写「试用版」
  B metadata.yaml：必填项、category 是分类 ID（ai_context）、tags 3～6 个且第一个是「鱼力max」、short_desc 不超过 30 字、
    desc 不写「细节和配置见 README」、astrbot_version 不带 v、只支持 aiocqhttp、没声明 views / pages
  C README 第一屏四块：一句话（40 字以内）→ 效果对比（没装 / 装了）→ 3 步上手 → 常见问题；第一屏不写版本号、系列介绍；
    后面的章节顺序照模板；每个「## 」标题前一行是 <a id>
  D README 跟代码同一份：常见问题那张表 = core/checkup.py faq_markdown()；「和别的插件一起装」那张表 = core/yields.py markdown()；
    配置表里每个配置项（中文名 + 键 + 默认值）都在、常用 / 高级分得跟 _conf_schema.json 一样；main.py 认的指令都写了
  E 号码、链接、图：README 里 6 位以上的数字只在「反馈」一节（作者定的公开反馈群号），别的文档一个都没有；外链只有作者自己的 GitHub；
    图用 https://github.com/<作者>/<仓库>/raw/… 完整地址、docs/ 里真有这张图、是 PNG、不超过 300KB
  F CHANGELOG 第一节：「## vX.Y.Z（YYYY-MM-DD）」、一句话 → 升级须知（放最前）→ 各块、有「默认行为变了的」「要你动手的」「测试」；
    大改版 v0.2.0 那一节：七.2 的各块都在、「修了」写了差距编号；整个文件没有 5 位以上的数字
  G i18n：zh-CN / en-US / ja-JP / ru-RU 四个文件、合法 JSON、嵌套写法（没有点号键）；views / pages 两套面板标题都在、一样；
    zh-CN、ja-JP、ru-RU 只写面板标题；en-US 的 metadata 三项都在，config 正好是默认露出来的几项 + show_advanced、都有 description 和 hint
  H 发版材料：.gitattributes 的 tests/ .github/ docs/ export-ignore（老的 text=auto 还在）；.github/workflows/test.yml 在，
    旁边有主副本（astrbot_plugins/_fishkit/ci_test.yml）时逐字节一样
测试里没有号码（这个文件里没有 6 位以上的数字）。
"""

import importlib
import json
import re
import sys
from pathlib import Path


class _HideAstrBot:
    """没造的 astrbot.* 一律当没装（机器上装了也藏起来：真 AstrBot 一导入就建 data/）"""

    def find_spec(self, name, path=None, target=None):
        if name == "astrbot" or name.startswith("astrbot."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, _HideAstrBot())
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
sys.path.insert(0, str(ROOT))
CK = importlib.import_module("core.checkup")
Y = importlib.import_module("core.yields")
RES = []
AUTHOR_GH = "https://github.com/Vegra85"
REPO = "astrbot_plugin_fatfish_catchup"
CATS = {"utility", "ai_context", "entertainment", "game", "media", "productivity", "integration", "platform_adapter", "provider_adapter", "other"}
CJK = re.compile("[" + chr(0x4E00) + "-" + chr(0x9FFF) + "]")


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:700]}"))
    return bool(cond)


def read(rel):
    p = ROOT / rel
    return p.read_text(encoding="utf-8-sig") if p.is_file() else ""


def load_meta(text):
    """metadata.yaml 的简易读法（单测不装 PyYAML：只认「键: 值」和「  - 项」，跟契约检查没装 PyYAML 时一样）"""
    d, key = {}, None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*?)\s*$", raw)
        if m:
            key, val = m.group(1), m.group(2)
            d[key] = val.strip("\"'") if val else []
            continue
        m = re.match(r"^\s+-\s*(.*?)\s*$", raw)
        if m and key and isinstance(d.get(key), list):
            d[key].append(m.group(1).strip("\"'"))
    return d


def sections(md):
    """README →「## 标题」和那一节的字（到下一个「## 」为止，「### 」算在里面），按顺序"""
    out, cur, buf = [], None, []
    for ln in md.splitlines():
        if ln.startswith("## "):
            if cur is not None:
                out.append((cur, "\n".join(buf)))
            cur, buf = ln[3:].strip(), []
        elif cur is not None:
            buf.append(ln)
    if cur is not None:
        out.append((cur, "\n".join(buf)))
    return out


def sec(secs, head):
    return next((body for h, body in secs if h.startswith(head)), "")


def shown(v):
    """配置表「默认」那一列的写法：开 / 关、空、数字（整数不带 .0）"""
    if isinstance(v, bool):
        return "开" if v else "关"
    if isinstance(v, (list, dict)) and not v:
        return "空"
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)


META_TXT = read("metadata.yaml")
META = load_meta(META_TXT)
README = read("README.md")
CHANGELOG = read("CHANGELOG.md")
MAIN = read("main.py")
SCHEMA = json.loads(read("_conf_schema.json") or "{}")
VER = str(META.get("version") or "")
SECS = sections(README)

# ═════════ A 版本号 ═════════
print("\n[A 版本号三处一致]")
mv = re.search(r"(?m)^VERSION\s*=\s*[\"']([^\"']+)[\"']", MAIN)
cl = re.search(r"(?m)^##\s+(v?\d+\.\d+\.\d+)\s*（(\d{4}-\d{2}-\d{2})）\s*$", CHANGELOG)
check(re.fullmatch(r"v\d+\.\d+\.\d+", VER), "metadata.yaml 的 version 写成 vX.Y.Z（鱼力max 统一写法）", VER)
check(mv and mv.group(1).lstrip("v") == VER.lstrip("v"), "main.py 的 VERSION = metadata.yaml 的 version（VERSION 不带 v：日志、体检自己加）",
      (mv and mv.group(1), VER))
first_h2 = next((ln for ln in CHANGELOG.splitlines() if ln.startswith("## ")), "")
check(cl and first_h2.startswith(f"## {cl.group(1)}") and cl.group(1) == VER, "CHANGELOG 第一节是「## 这个版本（YYYY-MM-DD）」", first_h2)
check(VER and VER not in README and VER.lstrip("v") not in README and "试用版" not in README,
      "README 里不写本插件的版本号、不写「试用版」（版本号只在 metadata / main.py / CHANGELOG 三处）")

# ═════════ B metadata.yaml ═════════
print("\n[B metadata.yaml]")
check(META.get("name") == REPO and META.get("display_name") == "鱼力max · 掉线补回" and META.get("author") == "Vegra85"
      and META.get("desc") and META.get("repo") == f"{AUTHOR_GH}/{REPO}", "必填项：name、display_name、desc、version、author、repo",
      {k: META.get(k) for k in ("name", "display_name", "author", "repo")})
cat = str(META.get("category") or "")
check(re.fullmatch(r"[a-z0-9][a-z0-9_]*", cat) and cat in CATS and cat == "ai_context",
      "category 是分类 ID：ai_context（改对话的插件；中文分类 4.30 的市场认不出）", cat)
tags = META.get("tags") or []
check(isinstance(tags, list) and 3 <= len(tags) <= 6 and tags[0] == "鱼力max" and {"掉线", "补回"} <= set(tags)
      and not ({"插件", "AI", "机器人"} & set(tags)), "tags 3～6 个：第一个「鱼力max」，有用户会搜的功能词，没有空词", tags)
sd = str(META.get("short_desc") or "")
check(sd and len(sd) <= 30 and not re.search(r"\d+\.\d+", sd) and "大肥鱼" not in sd and "补" in sd,
      "short_desc：一句效果、30 字以内、不写版本和老名字", (sd, len(sd)))
desc = str(META.get("desc") or "")
check("细节和配置见 README" not in desc and "补回" in desc.split("。")[0] and "让路" in desc and not re.search(r"v?\d+\.\d+\.\d+", desc),
      "desc：第一句讲效果、写了「一起装自动让路」、不写「细节和配置见 README」、不写版本号", desc[:120])
check(META.get("astrbot_version") == ">=4.29,<5" and META.get("support_platforms") == ["aiocqhttp"]
      and "views" not in META and "pages" not in META and META.get("license") == "MIT" and META.get("social_link") == AUTHOR_GH,
      "astrbot_version「>=4.29,<5」（不带 v、不收紧）、只支持 aiocqhttp、没声明 views / pages、license / social_link 照旧",
      {k: META.get(k) for k in ("astrbot_version", "support_platforms", "license", "social_link")})

# ═════════ C README 第一屏、章节顺序 ═════════
print("\n[C README 第一屏、章节顺序]")
lines = README.splitlines()
body = [ln for ln in lines if ln.strip()]
check(lines and lines[0] == "# 鱼力max · 掉线补回", "第一行是标题「# 鱼力max · 掉线补回」", lines[:1])
one = body[1] if len(body) > 1 else ""
inner = one.strip("*").strip()
check(one.startswith("**") and one.endswith("**") and 0 < len(inner) <= 40 and "补回" in inner,
      "标题下面一句话（加粗、40 字以内、讲效果）", (inner, len(inner)))
rows = []
for b in body[4:]:
    if not b.startswith("| "):
        break
    rows.append(b)
check(len(body) > 4 and body[2] == "| 没装 | 装了 |" and body[3] == "|---|---|" and 2 <= len(rows) <= 3 and all(r.count(" | ") == 1 for r in rows),
      "接着是「没装 / 装了」的效果对比（2～3 行，每行两格）", body[2:8])
heads = [h for h, _ in SECS]
want = ["3 步上手", "常见问题", "它具体做什么", "花多少钱", "和别的插件一起装", "配置", "指令", "面板", "隐私", "已知限制", "测试",
        "鱼力max 系列", "反馈"]
check(len(heads) == len(want) and all(h.startswith(w) for h, w in zip(heads, want)),
      "章节顺序照模板：3 步上手 → 常见问题 → 它具体做什么 → 花多少钱 → 和别的插件一起装 → 配置 → 指令 → 面板 → 隐私 → 已知限制 → 测试 → 系列 → 反馈",
      heads)
first_screen = README.split("\n## 它具体做什么", 1)[0]
check(not re.search(r"\bv?\d+\.\d+\.\d+\b", first_screen) and "试用版" not in first_screen and "系列" not in first_screen
      and "集齐" not in first_screen, "第一屏（到「常见问题」为止）不写版本号、「试用版」、系列介绍")
steps = sec(SECS, "3 步上手")
check(all(s in steps for s in ("1. **装**", "2. **填**", "3. **体检**", "/补回 体检", "/补回 演习", "显示高级项", "它的名字 / 外号")),
      "3 步上手：装 → 填「它的名字 / 外号」→ 发 /补回 体检；当场看效果用 /补回 演习；其余收在「显示高级项」", steps[:200])
no_anchor = []
for i, ln in enumerate(lines):
    if ln.startswith("## "):
        prev = next((lines[j] for j in range(i - 1, -1, -1) if lines[j].strip()), "")
        if not re.fullmatch(r'<a id="[a-z0-9-]+"></a>', prev):
            no_anchor.append(ln)
check(not no_anchor, "每个「## 」标题前一行是 <a id=\"…\"></a>（市场页的标题没有锚点）", no_anchor)

# ═════════ D README 跟代码同一份 ═════════
print("\n[D README 跟代码同一份]")
faq = sec(SECS, "常见问题")
check(CK.faq_markdown() in faq, "「常见问题」那张表 = core/checkup.py 的 faq_markdown()（面板「哪里不对」、体检的「改」同一份）",
      CK.faq_markdown()[:200])
check(faq.lstrip().startswith("先发「/补回 体检」") and CK.FAQ[0]["symptom"].startswith("装了没反应") and "体检" in CK.FAQ[-1]["look"],
      "表前一句叫先发体检；第一行「装了没反应」、最后一行指向体检")
co = sec(SECS, "和别的插件一起装")
check(Y.markdown() in co and all(r["name"] in co for r in Y.rows()), "「和别的插件一起装」那张表 = core/yields.py 的 markdown()（体检的「让路」同一份）",
      Y.markdown()[:200])
conf_sec = sec(SECS, "配置")
common_txt = conf_sec.split("### 高级", 1)[0]
adv_txt = conf_sec.split("### 高级", 1)[1] if "### 高级" in conf_sec else ""
common = [k for k, v in SCHEMA.items() if "condition" not in v]
adv = [k for k, v in SCHEMA.items() if v.get("condition") == {"show_advanced": True}]
check(set(common) | set(adv) == set(SCHEMA) and set(common) == {"enabled", "names", "max_age_min", "model_fail", "private", "group", "show_advanced"},
      "schema 里每一项不是常用就是高级（高级的都挂 show_advanced）", (common, adv))
bad_c = [k for k in common if f"| {SCHEMA[k]['description']}（`{k}`） | {shown(SCHEMA[k].get('default'))} |" not in common_txt]
bad_a = [k for k in adv if f"| {SCHEMA[k]['description']}（`{k}`） | {shown(SCHEMA[k].get('default'))} |" not in adv_txt]
check(not bad_c and not bad_a, "配置表：每一项「中文名（`键`）| 默认」都在，中文名跟 schema 一字不差，常用 / 高级分得对", (bad_c, bad_a))
n_rows = len([ln for ln in conf_sec.splitlines() if re.match(r"^\|.*（`[a-z_]+`）", ln)])
check(n_rows == len(SCHEMA), "配置表不多不少：schema 有几项就几行", (n_rows, len(SCHEMA)))
cmd = sec(SECS, "指令")
ops = re.search(r'if op in \("现在", "马上", "立刻"\)', MAIN) and re.search(r'if op in \("体检", "自检"\)', MAIN) and 'if op == "演习"' in MAIN
check(ops and all(s in cmd for s in ("`/补回`", "`/补回 体检`", "「自检」", "`/补回 演习 [分钟]`", "`/补回 现在`", "「马上」「立刻」")),
      "main.py 认的指令（/补回、体检 / 自检、演习、现在 / 马上 / 立刻）README 都写了", cmd[:200])

# ═════════ E 号码、链接、图 ═════════
print("\n[E 号码、链接、图]")
LONG = re.compile(r"(?<![\d.])\d{6,}(?![\d.])")
outside = [(h, m.group(0)[:2] + "…") for h, b in SECS if "反馈" not in h for m in LONG.finditer(b)]
outside += [("开头", m.group(0)[:2] + "…") for m in LONG.finditer(README.split("\n## ", 1)[0])]
check(not outside, "README 里 6 位以上的数字只在「反馈」一节（作者定的公开反馈群号；别处一个都没有）", outside)
docs = {"metadata.yaml": META_TXT, "CHANGELOG.md": CHANGELOG, ".gitattributes": read(".gitattributes"), "tests/test_docs.py": read("tests/test_docs.py")}
for p in sorted((ROOT / ".astrbot-plugin" / "i18n").glob("*.json")):
    docs[f".astrbot-plugin/i18n/{p.name}"] = p.read_text(encoding="utf-8-sig")
check(not [f for f, t in docs.items() if LONG.search(t)], "metadata、CHANGELOG、i18n、.gitattributes、这个文件里都没有 6 位以上的数字",
      [f for f, t in docs.items() if LONG.search(t)])
urls = re.findall(r"https?://[^\s)>\]」，。；]+", README + CHANGELOG + META_TXT)
check(urls and all(u.startswith(AUTHOR_GH + "/") or u == AUTHOR_GH for u in urls), "外链只有作者自己的 GitHub",
      [u for u in urls if not u.startswith(AUTHOR_GH)][:5])
imgs = re.findall(r"!\[[^\]]*\]\(([^)]+)\)", README)
pre = f"{AUTHOR_GH}/{REPO}/raw/main/docs/"
bad_img = []
for u in imgs:
    f = ROOT / "docs" / u[len(pre):] if u.startswith(pre) else None
    if f is None or not f.is_file() or f.stat().st_size > 300 * 1024 or f.read_bytes()[:4] != b"\x89PNG":
        bad_img.append(u)
check(imgs and not bad_img, "图：https://github.com/<作者>/<仓库>/raw/main/docs/… 完整地址（WebUI 读本地 README，相对路径显示不出来）、"
      "docs/ 里真有、PNG、不超过 300KB", bad_img or imgs)
check(not re.search(r"!\[[^\]]*\]\((?!https?://)", README), "没有相对路径的图")

# ═════════ F CHANGELOG ═════════
print("\n[F CHANGELOG 第一节]")
parts = re.split(r"(?m)^## ", CHANGELOG)
top = parts[1] if len(parts) > 1 else ""
# 统一做法七.2：每一节「一句话 → 升级须知 → 各块」，没有的块不写；大改版那一节（v0.2.0）各块都在、「修了」带差距编号。
# 以前这几条只查第一节，补丁版（v0.2.1 只改了盐放哪）没有体检 / 面板 / 4.30 这些块 → 照六.5 改成：结构查第一节，各块查 v0.2.0 那一节
big = next((p for p in parts[1:] if p.startswith("v0.2.0（")), "")
for label, sec_txt in (("第一节", top), ("v0.2.0 那一节", big)):
    i_one, i_up = sec_txt.find("一句话："), sec_txt.find("**升级须知**")
    i_first = sec_txt.find("- **")
    check(0 < i_one < i_up < i_first, f"{label}：一句话 → **升级须知**（默认行为变了的、要动手的放最前）→ 各块", (i_one, i_up, i_first))
check(all(s in top for s in ("**测试**", "默认行为变了的", "要你动手的")), "第一节：有「默认行为变了的」「要你动手的」「测试」")
check(all(s in big for s in ("**修了**", "**测试**", "**隐私**", "**体检**", "**面板**", "**AstrBot 4.30**", "默认行为变了的", "要你动手的")),
      "v0.2.0 那一节各块都在：默认行为变了的、要你动手的、体检、面板、隐私、AstrBot 4.30、修了、测试")
ids = set(re.findall(r"catchup-(?:\d{2}|C\d)", big))
check(len(ids) >= 20 and all(re.fullmatch(r"catchup-(?:\d{2}|C\d)", x) for x in ids), "v0.2.0 的「修了」带差距编号（catchup-NN）", sorted(ids))
check(not re.search(r"\d{5,}", CHANGELOG), "CHANGELOG 里没有 5 位以上的数字（不贴号码）")

# ═════════ G i18n ═════════
print("\n[G i18n]")
idir = ROOT / ".astrbot-plugin" / "i18n"
loc = {}
for name in ("zh-CN", "en-US", "ja-JP", "ru-RU"):
    try:
        loc[name] = json.loads((idir / f"{name}.json").read_text(encoding="utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        loc[name] = e
check(all(isinstance(v, dict) for v in loc.values()), "zh-CN / en-US / ja-JP / ru-RU 四个文件都在、都是合法 JSON 对象",
      {k: repr(v)[:60] for k, v in loc.items() if not isinstance(v, dict)})


def dotted(o, path=""):
    if isinstance(o, dict):
        for k, v in o.items():
            if "." in str(k):
                yield path + str(k)
            yield from dotted(v, f"{path}{k}.")


check(not [k for v in loc.values() if isinstance(v, dict) for k in dotted(v)], "嵌套写法：没有带点号的键（AstrBot 只认嵌套）")


def title(d, pre):
    return ((d.get(pre) or {}).get("panel") or {}).get("title") if isinstance(d, dict) else None


check(all(title(d, "views") and title(d, "views") == title(d, "pages") for d in loc.values()),
      "面板标题：views.panel.title 和 pages.panel.title 都写了、一样（4.29.4 的插件卡片读 pages.，4.30 先读 views.）",
      {k: (title(d, "views"), title(d, "pages")) for k, d in loc.items()})
zh, en = loc.get("zh-CN"), loc.get("en-US")
check(isinstance(zh, dict) and set(zh) == {"views", "pages"} and "掉线补回" in str(title(zh, "views")),
      "zh-CN 只写面板标题（配置的中文以 _conf_schema.json 为准，不重复写）", zh)
check(all(isinstance(loc.get(k), dict) and set(loc[k]) == {"views", "pages"} for k in ("ja-JP", "ru-RU")),
      "ja-JP / ru-RU 只写面板标题（不然 4.29.4 的日语、俄语界面里显示成「panel」）")
em = (en or {}).get("metadata") or {} if isinstance(en, dict) else {}
check(str(em.get("display_name") or "").startswith("FatFish") and em.get("short_desc") and em.get("desc")
      and not CJK.search(str(em.get("display_name")) + str(em.get("short_desc")) + str(em.get("desc"))),
      "en-US 的 metadata：display_name「FatFish · …」、short_desc、desc 都在，是英文", em)
ec = (en or {}).get("config") or {} if isinstance(en, dict) else {}
check(set(ec) == set(common) and all(set(v) <= {"description", "hint", "labels", "subtitles"} and v.get("description") and v.get("hint")
                                     for v in ec.values()),
      "en-US 的 config 正好是默认露出来的几项 + show_advanced（高级项先不翻），每项都有 description 和 hint", sorted(ec))

# ═════════ H 发版材料 ═════════
print("\n[H .gitattributes、CI]")
ga = read(".gitattributes")
check(all(re.search(rf"(?m)^{re.escape(x)}\s+export-ignore\s*$", ga) for x in ("tests/", ".github/", "docs/"))
      and re.search(r"(?m)^\*\s+text=auto\s*$", ga), "市场下载包不带 tests/、.github/、docs/（export-ignore）；老的 text=auto 还在", ga)
wf = ROOT / ".github" / "workflows" / "test.yml"
wft = wf.read_text(encoding="utf-8") if wf.is_file() else ""
check(wft and all(s in wft for s in ("name: test", "contract:", "unit:", "e2e:", "tests/test_*.py", "tests/e2e*.py")),
      ".github/workflows/test.yml 在：契约检查、单测、e2e 三个任务都有", wf)
master = ROOT.parent / "_fishkit" / "ci_test.yml"
if master.is_file():
    check(wf.is_file() and wf.read_bytes() == master.read_bytes(), "跟主副本 _fishkit/ci_test.yml 逐字节一样（9 个插件一字不改）")
else:
    print("  [没测] 旁边没有主副本 _fishkit/ci_test.yml（插件自己的仓库里）：不比逐字节")
check((ROOT / "logo.png").is_file() and (ROOT / "LICENSE").is_file(), "logo.png、LICENSE 还在")

ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

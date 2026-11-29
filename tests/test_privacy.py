#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""隐私（打码、按谁在看过滤）的单测（不用装 AstrBot）：python tests/test_privacy.py [插件目录 默认上一层]

  A 编号：同一个号两次编码一样、换个实例（重启）也一样、换了盐就不一样；编号里没有原号；盐只存本插件自己的数据目录
    （老的 fatfish_common 不读、不动；plugin_data 下不多建东西），写不了只在内存里
  B 称呼打码：群「群#xxxx 小*」、私聊「私聊 阿*」、没名字「人#xxxx」；新记录存结构化的原值 + 算好的打码 where
  C 老记录重打一遍码：「群 7001 小橙」→「群#xxxx 小*」、「私聊 阿木」→「私聊 阿*」、note 里的号码；再跑一遍结果不变（幂等）
  D 按 fk.reply_policy 过滤：群里只见本群、私聊的 AstrBot 管理员见全部、私聊的普通人只见自己的（外加条数）；
    「/补回 现在」只认 AstrBot 管理员（群名片写「管理员」、群主都不算）
  E /补回 的回复、面板快照 JSON、日志那几句：fk.find_raw_ids 为空，测试用的名字只剩第一个字；没补原因的原文一个字不动
测试里的号码、名字都是编的（5 位以内的数，「阿木」「小橙」这类）。
"""

import importlib
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


class _HideAstrBot:
    """按「没装 AstrBot」测（机器上装了也藏起来：fishkit 导入时会去拿 astrbot.api 的 logger，真 AstrBot 一导入就建 data/）"""

    def find_spec(self, name, path=None, target=None):
        if name == "astrbot" or name.startswith("astrbot."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, _HideAstrBot())
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
# 插件版本号读 metadata.yaml（统一做法六.5：单测里不写死版本号，升版本不用改单测）
VER = next((ln.split(":", 1)[1].strip().strip("\"'").lstrip("vV") for ln in (ROOT / "metadata.yaml").read_text(encoding="utf-8").splitlines()
            if ln.startswith("version:")), "0.0.0")
sys.path.insert(0, str(ROOT))
FKW = importlib.import_module("core.fk")  # 单测里走「import fishkit」那一路（core 是顶层包）
fk = FKW.fk
N = importlib.import_module("core.notes")
V = importlib.import_module("core.view")
T = importlib.import_module("core.track")
RES = []


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:700]}"))
    return bool(cond)


M = fk.Masker("catchup-unit-test-salt")
NOW = 1.8e9  # 一个固定的时间戳（不写成长数字）
CONF = {"max_age_min": 120.0, "max_lines": 5, "private": True, "group": True, "gap_sec": 5.0, "model_fail": True, "max_convs": 10}
NAMES = ("阿木", "小橙", "老王", "阿珍", "阿乐")

print("[A 编号]")
check(fk.__name__ == "fishkit" and hasattr(fk, "Masker"), "core/fk.py：单测里 core 是顶层包，退回 import fishkit", fk.__name__)
check(M.gid("70001") == M.gid("70001") and M.uid("20002") == M.uid("20002"), "同一个号两次编码一样")
check(fk.Masker("catchup-unit-test-salt").gid("70001") == M.gid("70001"), "同一份盐（重启以后）编码还是一样")
check(fk.Masker("another-salt-for-test").gid("70001") != M.gid("70001"), "换了盐编码就变（盐只在这台机器上）")
check(M.gid("70001") != M.gid("70002") and M.gid("70001").startswith("群#") and M.uid("20002").startswith("人#"), "不同的号不同的编码；群#、人#")
codes = [M.gid("70001"), M.uid("20002"), M.umo("napcat:GroupMessage:70001"), M.umo("napcat:FriendMessage:10001")]
check(not any(fk.find_raw_ids(c) for c in codes) and not any(x in c for c in codes for x in ("70001", "20002", "10001")),
      "编码里没有原号（也没有 5 位以上的数字）", codes)
MAIN_SRC = (ROOT / "main.py").read_text(encoding="utf-8")
check("shared_dir" not in MAIN_SRC and "fatfish_common" not in MAIN_SRC and "data_dir.parent" not in MAIN_SRC
      and "Masker.from_dir(self.data_dir)" in MAIN_SRC,
      "main.py：盐只用本插件的数据目录（Masker.from_dir(self.data_dir)；不传 shared_dir、不碰 data_dir.parent：插件市场规则）")
with tempfile.TemporaryDirectory() as td:
    pd = Path(td) / "plugin_data"
    d = pd / "astrbot_plugin_fatfish_catchup"
    d.mkdir(parents=True)
    old = pd / "fatfish_common"  # 老版本九个插件共用的盐：留着不读、不删、不迁移
    old.mkdir()
    (old / "fishkit_mask_salt.txt").write_text("old-shared-salt-for-unit-test", encoding="utf-8")
    m1 = fk.Masker.from_dir(d)
    m2 = fk.Masker.from_dir(d)
    check((d / "fishkit_mask_salt.txt").is_file() and not m1.ephemeral and m1.gid("70001") == m2.gid("70001"),
          "盐存在本插件自己的数据目录（fishkit_mask_salt.txt），再读一次还是那份（重启以后编号不变）", [p.name for p in d.iterdir()])
    check(m1.gid("70001") != fk.Masker("old-shared-salt-for-unit-test").gid("70001")
          and (old / "fishkit_mask_salt.txt").read_text(encoding="utf-8") == "old-shared-salt-for-unit-test",
          "老的 fatfish_common 那份盐：不读（编号换了一套）、也不动它（不删、不改、不迁移）")
    check(sorted(p.name for p in pd.iterdir()) == ["astrbot_plugin_fatfish_catchup", "fatfish_common"]
          and sorted(p.name for p in old.iterdir()) == ["fishkit_mask_salt.txt"],
          "plugin_data 下没多出别的目录或文件（只写本插件自己的目录）", sorted(p.name for p in pd.iterdir()))
    blocker = Path(td) / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    m3 = fk.Masker.from_dir(blocker / "sub")
    check(m3.ephemeral and m3.gid("70001").startswith("群#") and sorted(p.name for p in Path(td).iterdir()) == ["not_a_dir", "plugin_data"],
          "本插件的目录写不了：盐只在内存里（照样打码，重启后编号会变），不往别处找地方写", sorted(p.name for p in Path(td).iterdir()))

print("\n[B 称呼打码]")
g = N.mask_where("group", "70001", "20002", "小橙", M)
check(g == f"{M.gid('70001')} 小*", "群里：「群#xxxx 小*」", g)
p = N.mask_where("private", "10001", "10001", "阿木", M)
check(p == "私聊 阿*", "私聊：「私聊 阿*」", p)
check(N.mask_where("private", "10001", "10001", "", M) == f"私聊 {M.uid('10001')}"
      and N.mask_where("group", "70001", "20002", "20002", M) == f"{M.gid('70001')} {M.uid('20002')}",
      "没名字 / 名字就是号码：写成「人#xxxx」，不露号码")
check(N.mask_where("group", "70001", "20002", "小", M).endswith(" *"), "一个字的名字只显示「*」")
u = {"pid": "napcat", "scene": "group", "peer": "70001", "uid": "20002", "name": "小橙", "lines": [{"t": NOW, "text": "在吗"}] * 2}
ur = N.unit_rec(u, M)
check(ur == {"pid": "napcat", "scene": "group", "peer": "70001", "uid": "20002", "name": "小橙", "n": 2, "where": g},
      "新记录：存结构化的原值（scene / peer / uid / name / n，plugin_data 里可以存原号）+ 算好的打码 where", ur)
nr = N.note_rec("group", "70001", "拿不到聊天记录", M)
check(nr["text"] == f"{M.gid('70001')} 拿不到聊天记录" and nr["peer"] == "70001", "备注：原值 + 打码的一句", nr)

print("\n[C 老记录重打一遍码（幂等）]")
old = {"kind": "restart", "from": NOW - 1500, "to": NOW - 120, "at": NOW - 60,
       "units": [{"where": "私聊 阿木", "n": 2}, {"where": "群 7001 小橙", "n": 1}, {"where": "群 7002 30003", "n": 1}],
       "skipped": {"太久以前": 1, "群管说了算：群 70003 让它静音": 2},
       "note": "QQ 没连上；群 7001 拿不到聊天记录；私聊 10001 拿不到聊天记录"}
new, changed = N.migrate_outage(old, M)
ws = [x["where"] for x in new["units"]]
check(changed and ws[0] == "私聊 阿*" and ws[1] == f"{M.gid('7001')} 小*" and ws[2] == f"{M.gid('7002')} {M.uid('30003')}",
      "「私聊 阿木」→「私聊 阿*」、「群 7001 小橙」→「群#xxxx 小*」、名字是号码的 →「人#xxxx」", ws)
check(new["units"][1]["scene"] == "group" and new["units"][1]["peer"] == "7001" and new["units"][1]["name"] == "小橙"
      and new["units"][0]["scene"] == "private",
      "拆出结构化的原值（以后群里发 /补回 能按群认出是不是本群的）", new["units"])
check(new["note"] == f"QQ 没连上；{M.gid('7001')} 拿不到聊天记录；私聊 {M.uid('10001')} 拿不到聊天记录",
      "note 里的号码打成编号（「群 7001 拿不到聊天记录」→「群#xxxx 拿不到聊天记录」）", new["note"])
check(not fk.find_raw_ids(json.dumps(new["skipped"], ensure_ascii=False)) and new["skipped"].get("太久以前") == 1,
      "没补的原因里（群管说了算给的原因）的长数字也打掉，条数不变", new["skipped"])
shown = json.dumps({k: new[k] for k in ("units", "note")}, ensure_ascii=False)
check(not any(x in json.dumps([w for w in ws] + [new["note"]], ensure_ascii=False) for x in ("7001", "7002", "10001", "30003", "阿木", "小橙")),
      "打码后的称呼、备注里：原号、全名都没了", shown)
again, changed2 = N.migrate_outage(new, M)
check(not changed2 and again == new, "再跑一遍：结果不变（幂等），不会再标脏", (again, new))
again2, _ = N.migrate_outage(again, M)
check(again2 == new, "跑第三遍也一样")
odd = {"kind": "manual", "units": [], "notes": [{"scene": "group", "peer": "7001", "text": "群 7001 拿不到聊天记录"}]}
o1, _ = N.migrate_outage(odd, M)
o2, ch2 = N.migrate_outage(o1, M)
check(o1["note"] == f"{M.gid('7001')} 拿不到聊天记录" and o2 == o1 and not ch2, "手改过的存档（备注只有一句 text）：只重打码、不拼出两遍编号，也幂等", o1)
check(N.remask_text(N.remask_text("群 70001 小橙；私聊 10001", M), M) == N.remask_text("群 70001 小橙；私聊 10001", M)
      and not fk.find_raw_ids(N.remask_text("群 70001 小橙；私聊 10001；电话 13800", M)), "拼好的老字符串重打码：幂等、不剩长数字")
check(N.where_of({"where": "私聊 阿木", "n": 1}, M) == "私聊 阿*" and N.where_of({"where": "群 7001 小橙"}, M) == f"{M.gid('7001')} 小*",
      "没整理过的老记录（读存档那一步万一没做成）：显示的时候照样拆开打码，不露全名")
masked = [f"私聊 {M.uid('10001')}", "私聊 阿*", f"{M.gid('7001')} 小*", "私聊 *"]
check([N.where_of({"where": w}, M) for w in masked] == masked, "已经打过码的称呼再过一遍：不变（「人#xxxx」不会被打成「人*」）",
      [N.where_of({"where": w}, M) for w in masked])
tr0 = T.Tracker({"outages": [old, dict(old, kind="napcat")], "hb": NOW - 60})
outs = [N.migrate_outage(o, M)[0] for o in tr0.outages]
tr0.outages = outs
dump = json.loads(json.dumps(T.Tracker(tr0.dump()).dump(), ensure_ascii=False))
check([o["units"][1]["where"] for o in dump["outages"]] == [f"{M.gid('7001')} 小*"] * 2 and "hb" in dump and "outages" in dump,
      "存回去再读回来：还是打码过的，state.json 的顶层键没变", [o["units"] for o in dump["outages"]])

print("\n[D 按 reply_policy 过滤]")


class Ev:
    """假事件：fishkit 的 reply_policy / is_astrbot_admin 读的那几样（走过唤醒阶段：extra 里有 activated_handlers）"""

    def __init__(self, gid="", uid="", admin=False, role="member", card=""):
        self.gid, self.uid, self.admin = str(gid), str(uid), admin
        self.unified_msg_origin = f"napcat:GroupMessage:{gid}" if gid else f"napcat:FriendMessage:{uid}"
        self.extra = {"activated_handlers": []}
        self.message_obj = SimpleNamespace(raw_message={"post_type": "message", "sender": {"user_id": uid, "role": role, "card": card}})

    def get_group_id(self):
        return self.gid

    def get_sender_id(self):
        return self.uid

    def is_private_chat(self):
        return not self.gid

    def is_admin(self):
        return self.admin

    def get_extra(self, k, default=None):
        return self.extra.get(k, default)


class Ctx:
    def get_config(self, umo=None):
        return {"admins_id": ["astrbot", "30009", "20002"]}


G1, G2 = "70001", "70002"
A, B, C, D, E, ADMIN = "10001", "20002", "30003", "40004", "50005", "30009"
rec = {
    "kind": "restart", "from": NOW - 1500, "to": NOW - 120, "at": NOW - 60,
    "units": [
        N.unit_rec({"scene": "private", "peer": A, "uid": A, "name": "阿木", "lines": [1, 2]}, M),
        N.unit_rec({"scene": "group", "peer": G1, "uid": B, "name": "小橙", "lines": [1]}, M),
        N.unit_rec({"scene": "group", "peer": G2, "uid": E, "name": "阿乐", "lines": [1, 2]}, M),
    ],
    "skipped": {"太久以前": 1, "它后来回过了": 2}, "notes": [N.note_rec("", "", "QQ 没连上", M), N.note_rec("group", G2, "拿不到聊天记录", M)],
}
rec["note"] = "；".join(x["text"] for x in rec["notes"])
tr = T.Tracker({})
tr.log_outage(rec)
tr.failed = [
    {"scene": "group", "peer": G1, "uid": C, "name": "老王", "text": "帮我查 13800 的快递", "t": NOW - 300, "umo": f"napcat:GroupMessage:{G1}", "why": "模型报错：402"},
    {"scene": "private", "peer": D, "uid": D, "name": "阿珍", "text": "人呢", "t": NOW - 200, "umo": f"napcat:FriendMessage:{D}", "why": "模型什么都没回"},
]
w_a, w_b, w_e = N.mask_where("private", A, A, "阿木", M), N.mask_where("group", G1, B, "小橙", M), N.mask_where("group", G2, E, "阿乐", M)

aud_g1 = FKW.reply_scope(Ev(G1, B), None)
check(aud_g1["where"] == "group" and aud_g1["only_group"] == G1 and not aud_g1["all_groups"] and not aud_g1["only_user"],
      "群里发：只给本群的（fk.reply_policy）", aud_g1)
s = V.reply_text(tr, CONF, NOW, None, VER, True, aud_g1, M)
check(w_b in s and w_a not in s and w_e not in s and M.gid(G2) not in s, "群 1 里发 /补回：只列本群的对话（别的群、私聊的都不列）", s)
check("这一次一共补了 3 个对话" in s and "群里只列本群的" in s and "太久以前 1 条" in s and "它后来回过了 2 条" in s,
      "外加全局的条数：一共补了几个对话、没补的各类原因几条（只有数，没有人）", s)
check("等着补的：1 条" in s and "一共 2 条" in s, "模型出错等着补的：本群的 1 条，外加全部的条数", s)
check(V.run_line(rec, M, aud_g1).startswith("AstrBot 重启：补了 3 个对话") and "QQ 没连上" in V.run_line(rec, M, aud_g1)
      and M.gid(G2) not in V.run_line(rec, M, aud_g1) and "本群以外的不列" in V.run_line(rec, M, aud_g1),
      "「/补回 现在」的回执在群里也只列本群的（别的群的备注也不列；「QQ 没连上」这种不带群的照列）", V.run_line(rec, M, aud_g1))
s3 = V.reply_text(tr, CONF, NOW, None, VER, True, FKW.reply_scope(Ev("70003", B), None), M)
check("补了：本群没有（这一次一共补了 3 个对话" in s3 and "等着补的：" not in s3.split("（模型出错")[0],
      "本群一个都没有：说「本群没有」，外加一共几个", s3)
aud_adm = FKW.reply_scope(Ev("", ADMIN, admin=True), None)
s = V.reply_text(tr, CONF, NOW, None, VER, True, aud_adm, M)
check(aud_adm["all_groups"] and w_a in s and w_b in s and w_e in s and "等着补的：2 条" in s and "只列" not in s,
      "私聊里的 AstrBot 管理员：看全部（照样打码）", s)
aud_adm_g = FKW.reply_scope(Ev(G2, ADMIN, admin=True), None)
s = V.reply_text(tr, CONF, NOW, None, VER, True, aud_adm_g, M)
check(w_e in s and w_a not in s and w_b not in s, "AstrBot 管理员在群里发：也只列本群的（跨群明细只在私聊给）", s)
aud_a = FKW.reply_scope(Ev("", A), None)
s = V.reply_text(tr, CONF, NOW, None, VER, True, aud_a, M)
check(aud_a["only_user"] == A and not aud_a["all_groups"] and w_a in s and w_b not in s and w_e not in s and "只列你自己的" in s,
      "私聊里的普通人：只见他自己的，外加一共几个", s)
s = V.reply_text(tr, CONF, NOW, None, VER, True, FKW.reply_scope(Ev("", "11011"), None), M)
check("补了：没有你的（这一次一共补了 3 个对话" in s and "等着补的：" not in s.split("（模型出错")[0] and "一共 2 条" in s,
      "私聊里的普通人、没补过他：「没有你的」，外加条数", s)
s = V.reply_text(tr, CONF, NOW, None, VER, True, FKW.reply_scope(Ev("", D), None), M)
check("等着补的：1 条" in s, "私聊里的普通人：模型出错等着补的也只算他自己的", s)
check(not V.visible({"scene": "private", "uid": A}, {"where": "private", "all_groups": False, "only_user": ""})
      and not V.visible({"scene": "group", "peer": G1}, {"where": "group", "only_group": "", "all_groups": False}),
      "认不出是谁 / 哪个群：什么都不给看（宁少勿漏）")
check(not V.visible({"where": "私聊 阿*"}, aud_a), "老记录里认不出是谁的那一项：只给管理员看")
fake_owner = Ev(G1, "12012", role="owner", card="管理员")
check(not FKW.can_run_now(fake_owner, Ctx()) and FKW.can_run_now(Ev("", ADMIN, admin=True), Ctx()),
      "「/补回 现在」只认 AstrBot 管理员：群主、群名片写「管理员」的都不行（一.8 防冒充）")
check(not FKW.can_run_now(Ev(G1, B), Ctx()), "名单里有他、但 AstrBot 这条消息判他不是管理员：不补认（只信 AstrBot 的判断）")

print("\n[E 输出里没有原号、名字只剩首字]")


def clean(text, label):
    raw = fk.find_raw_ids(text)
    names = [n for n in NAMES if n in text]
    return check(not raw and not names, f"{label}：没有 5 位以上的数字，测试名字只剩第一个字", (raw, names, text[-400:]))


outs = []
for aud in (None, aud_g1, aud_adm, aud_a):
    outs.append(V.reply_text(tr, CONF, NOW, None, VER, True, aud, M))
clean("\n".join(outs), "/补回 的回复（全部 / 群里 / 管理员私聊 / 普通人私聊）")
check("阿*" in outs[0] and "小*" in outs[0], "名字留了第一个字（看得出大概是谁）", outs[0])
snap = V.snapshot(tr, CONF, NOW, None, VER, True, M, napcat={"napcat": NOW - 30}, hooked=True)
js = json.dumps(snap, ensure_ascii=False)
clean(js, "面板快照 JSON（默认）")
check("raw_" not in js and not snap["full"], "默认不带原号字段（raw_where / raw_note）")
check(snap["failed"][0]["text"] == "帮我查 [号] 的快递" and snap["failed"][0]["where"] == N.mask_where("group", G1, C, "老王", M),
      "面板里没回上的原话：先打掉长数字再截（60 字），称呼打码", snap["failed"][0])
check([o["kind"] for o in snap["outages"]] == ["restart"] and snap["hooked"] and snap["outages"][0]["units"][1]["where"] == w_b
      and snap["outages"][0]["at_text"] and snap["napcat"][0]["seen_text"], "面板照样有掉线记录的种类、补了谁、时间（写成字）", snap["outages"])
full = V.snapshot(tr, CONF, NOW, None, VER, True, M, full=True)
fj = json.dumps(full, ensure_ascii=False)
check(full["full"] and f"群 {G1} 小橙" in fj and f"群 {G2} 拿不到聊天记录" in fj,
      "full=True（面板「显示完整号码」）：同一条里加原号和全名（raw_where / raw_note）", fj[:300])
lines = [
    V.run_line(rec, M),
    V.run_line(dict(rec, skipped={"群管说了算：群 70003 让它静音着": 1}), M),
    V.log_boot(VER, True, NOW - 10800, False, True, 10800, "11:00"),
    V.log_boot(VER, True, NOW - 20, True, False, 20, "13:59"),
    V.log_rec(tr.failed[0], " 这一轮模型出错没回上（框架报错）→ 这个会话回上了一句再补", M),
    V.log_rec(tr.failed[1], " 这一轮模型报错没回上 → 这个会话回上了一句再补", M),
    V.log_rec({"scene": "group", "peer": G1, "uid": B, "name": "小橙"}, "：补回的这期间它已经回过他了 → 补的这句不发", M),
    V.log_dispatch(dict(u, name="小橙"), "13:40", M),
    V.log_send_fail(u, RuntimeError("ActionFailed group_id=70001 user_id=20002"), M),
    V.log_history_fail("group", G1, TimeoutError("70001"), M),
    V.log_history_fail("private", A, ValueError(f"user {A}"), M),
    V.log_back(f"napcat:GroupMessage:{G1}", "13:40", 2, M),
    V.log_back(f"napcat:GroupMessage:{B}_{G1}", "13:40", 1, M),
    V.log_fold({"scene": "private", "peer": D, "uid": D, "name": "阿珍"}, 2, M),
]
clean("\n".join(lines), "日志那几句（补完一次、开机、没回上、交给模型、出错、会话好了、并进那一轮）")
check(lines[0].startswith("AstrBot 重启：补了 3 个对话（") and "太久以前 1 条" in lines[0] and f"{M.gid(G2)} 拿不到聊天记录" in lines[0],
      "补完一次那一行：几个对话、谁（打码）、没补的原因、备注都在", lines[0])
check("中间空了 3 小时" in lines[2] and "上次活着是 11:00" in lines[2] and lines[2].startswith(f"v{VER} 已启用")
      and "中间只空了 20 秒" in lines[3] and "不跑开机补回" in lines[3],
      "开机那一行：时长写成「3 小时」「20 秒」（不写原始秒数，兜底不会把它换成 [号]）；e2e 认的原文都在", lines[2:4])
check("这一轮模型出错没回上" in lines[4] and "这一轮模型报错没回上" in lines[5] and "回上了一句" in lines[11]
      and lines[11].startswith("napcat:群#"), "e2e 认的那几句原文没变；UMO 打成「napcat:群#xxxx」", lines[4:6] + lines[11:12])
check(N.gap_text(12) == "12 秒" and N.gap_text(10800) == "3 小时" and N.gap_text(90061) == "25 小时 1 分钟" and N.gap_text("x") == "?",
      "时长：不到 2 分钟写秒，再长写成小时 / 分钟")
KEEP = ["太久以前", "补过了", "别人家的 AI", "指令（不补）", "它后来回过了", "一个对话最多补几条（多的没带上）",
        "一次最多补几个对话（多的没补）", "两条路都捡到了（只补一次）", "群管说了算：群管让它静音着"]
kept = V.run_line({"kind": "manual", "units": [], "skipped": {k: 1 for k in KEEP}}, M)
check(all(f"{k} 1 条" in kept for k in KEEP) and kept.startswith("手动补一次：补了 0 个对话"),
      "没补原因的原文一个字不动（单测和 e2e 按原文对）", kept)

ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

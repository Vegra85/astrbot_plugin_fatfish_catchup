#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
端到端测试（规矩那一面）：真的 AstrBot（4.29.4 / 4.30.0b2）+ 这个插件 + 假 QQ 端 + 假模型（tests/fakes.py）
  A 开机：开机体检只把问题行写进日志（要处理 / 建议各一行 + 一行汇总，提示、正常的不写）；刚装好时体检没有要处理和建议（十.1），
      假 NapCat 照 NapCat 的格式回最近会话 → 协议端自检不报「问不到最近会话」；回退对话模型没配只是一条提示（十.7）
  B /补回 体检：普通群友被拒、群名片改成「群主」的普通群友照样被拒、群主在本群能看、私聊的普通人被拒（给去路）、
      AstrBot 管理员私聊看全部；回复里没有测试号码和名字
  C /补回 演习 30：只给 AstrBot 管理员；不发消息、不调模型（假模型的请求数不变）；回复打码，列出会补谁、不补的原因
  D NapCat 断开又连上：他先发了「在吗」、它也回了 → 他断线时问的那句照补，事实段里写着「他恢复后又说了」
  E 撤回 + /reset：断线时发的、连上以后撤回了（group_recall / friend_recall）的不补；/reset 之前的不补；日志写明原因
  F 会话开关：4.30 的会话覆盖 disabled_plugins / 4.29.4 的 session_plugin_config 关掉了本插件的群 → 不往那个群补，日志写原因
  G 面板：state / doctor / spend / action（op=run / drill / recheck / reveal）都通；state 里还有 outages[].kind 和 hooked；
      没登录读不到；默认的 JSON 里没有测试号码、名字、群名（full=1 和 reveal 那两次除外）
  G2 面板操控（统一做法十一）：set_conf 改了以后插件没重载（开机那一行没再出现、内存里的「最后一次收到 NapCat 的东西」还是同一份）、
      配置文件里是新值、WebUI 读配置的接口（GET /api/v1/plugins/config?plugin_id=…）拿到的也是新值、日志记了审计；
      「这一阵」先不补：设完马上写盘、NapCat 断开又连上那段的私聊真的不补（没叫模型、没发，日志写「没补：面板设了先不补」）、
      重载插件以后还在、撤销以后断线那段照补（先不补那段的不回头补）
  H 报错识别：4.30 这个群把回复语言设成英文（会话覆盖 platform_settings.locale）→ 402 认成没回上（on_agent_done 的 run_end_reason）；
      再给人格配上自定义报错回复 → 402 照样认成没回上、人格的报错文案不算「回过他」；这个群回上一句以后两条都补（@ 各自的人）。
      4.29.4 跑同一段：中文报错 + 人格文案（发送前认文字那一路）
  I 打开流式输出（重启）：补回那一轮照样 @ 人（这一轮按非流式发：假模型收到的请求不带 stream）；4.29.4 上 /补回 体检 报「流式输出」
      建议，4.30 上是提示（已经自动避开了：聊天里只数个数，体检明细里看得到）
  最后两条：日志里没有本插件的 Traceback；隐私守护（本插件的日志行、它发出去的每条、面板 state / doctor / spend 的 JSON：
      搜不到测试号码、名字、群名）；AstrBot 停了以后再看一眼：data/plugin_data 下除了本插件的目录没有别的（只写自己的目录，盐也在里面）
用法：python tests/e2e_rules.py [插件目录 默认上一层] [--keep] [--alone（没有兄弟插件逻辑，忽略）]
  需要装了 astrbot 的 Python（先找 python 旁边的 astrbot，没有再找 PATH）；只在临时文件夹里跑，不连外网，端口随机；等待乘 E2E_SLOW
"""

import asyncio
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes as F  # noqa: E402
from fakes import GROUP_HEAD, HEAD, PNAME, SLOW, V430  # noqa: E402

R = F.Res()
check = R.check

# 号码、名字、群名都是编的（号码 5 位以内）
ADMIN, OWNER, M1, M2, U1, U2, U3, U4, V1 = 21001, 21002, 21003, 21004, 21005, 21006, 21007, 21008, 21009
W1, W2, W3, X1, X2, Y1, Y2, Y3, Z1, A0 = 21010, 21011, 21012, 21013, 21014, 21015, 21016, 21017, 21018, 21019
H1, H2 = 21020, 21021  # G2「这一阵」先不补那段用
G1, G2, G3, G4, G5, G6 = 7101, 7102, 7103, 7104, 7105, 7106
NAMES = {F.SELF: "测试鱼", ADMIN: "大刘", OWNER: "群主阿强", M1: "阿木", M2: "群主", U1: "小橙", U2: "阿珍", U3: "老王", U4: "阿乐",
         V1: "阿飞", W1: "阿凯", W2: "阿亮", W3: "阿梅", X1: "阿宝", X2: "阿星", Y1: "阿福", Y2: "阿彩", Y3: "阿吉", Z1: "阿秀",
         A0: "阿杰", H1: "阿雪", H2: "阿云"}
ROLES = {OWNER: "owner"}  # M2 的群名片写着「群主」，QQ 给的身份是普通群员
GROUP_NAMES = {G1: "测试一群", G2: "演习二群", G3: "撤回三群", G4: "关插件四群", G5: "报错五群", G6: "流式六群"}
CUSTOM_ERR = "小鱼走神了，等下再来问我"  # 人格的自定义报错回复（编的）
NUMBERS = [x for x in NAMES if x != F.SELF] + list(GROUP_NAMES)
PEOPLE = [v for k, v in NAMES.items() if k not in (F.SELF, M2)]  # 「群主」是身份词（体检的字里本来就有），不当名字搜


def umo_g(gid):
    return f"napcat:GroupMessage:{gid}"


async def ask(qq, scene, peer, uid, text, at_bot=False, timeout=12.0):
    """他说一句（推给 AstrBot）→ 它回的那一条的文字（没回 → ''）"""
    t0 = time.time()
    await qq.say(scene, peer, uid, text, at_bot=at_bot)
    got = await qq.wait_sent(t0, scene, peer, timeout=timeout)
    return got[-1][2] if got else ""


def replayed_part(text):
    """补回那一轮的请求里「补的那几条」那部分（「之后群里的几句」那一段是给模型的事实，不是补他们）"""
    return text.split(GROUP_HEAD)[0]


async def session_rule(bot, umo, changes):
    """按会话改 AstrBot 的设置：4.30 写会话覆盖（config_overrides），4.29.4 写 sp 规则（只认 session_plugin_config 这种整份的）"""
    if V430:
        return await bot.api("POST", "/sessions/rules", {"umo": umo, "rule_key": "config_overrides", "rule_value": changes})
    return await bot.api("POST", "/sessions/rules", {"umo": umo, "rule_key": "session_plugin_config", "rule_value": changes})


async def main():
    model = F.FakeModel()
    qq = F.FakeQQ(NAMES, ROLES, GROUP_NAMES)
    bot = F.Bot(model, qq, plugin_conf={"gap_sec": 1.0, "names": ["小鱼"]}, prefix="astrbot-e2e-cu-rules-")
    bot.setup(admins=[ADMIN])
    await model.start()
    panel_json = []  # (出处, JSON 文字)：隐私守护要搜的面板返回（full=1 / reveal 那两次不进来）
    try:
        # ═════════ A 开机 ═════════
        print(f"\n[A 开机（AstrBot {F.AB_VERSION}）：开机体检只写问题行]")
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        check(await bot.wait_loaded(), "AstrBot 起来了、插件加载了", bot.log_text()[-1500:])
        await F.until(lambda: any("体检：" in ln for ln in bot.plugin_lines()), 30)
        await asyncio.sleep(3)
        ck = [ln.split("[掉线补回]", 1)[1].strip() for ln in bot.plugin_lines() if "体检" in ln.split("[掉线补回]", 1)[1][:6]]
        bad = [ln for ln in ck if not re.match(r"^体检(【(要处理|建议)】|：)", ln)]
        check(ck and any(ln.startswith("体检：") for ln in ck) and not bad,
              "开机体检：日志里只有问题行（【要处理】 / 【建议】一条一行）和一行汇总，提示、正常的不写", (ck[:6], bad[:3]))
        # 4.29.4 先加载插件、再初始化提供商：插件 initialize 那一次问对话模型一定拿不到（这一轮 e2e 查出来的假警告，main.py _ck_input 改了）
        check(not [ln for ln in ck if "拿不到对话模型" in ln], "配好了对话模型：开机日志里没有假的「拿不到对话模型」警告", ck[:6])
        # 十.1：刚装好（AstrBot 出厂设置 + 本插件只填了名字 + 管理员 ID + 照 NapCat 格式回话的假 QQ）体检是绿的；
        # 体验调研里「问不到最近会话」那条是别的假 QQ 没有 get_recent_contact 造成的：协议端自检跑完以后看一眼
        dd, sel = {}, []
        for _ in range(int(20 * SLOW)):
            st, d = await bot.panel("doctor", params={"refresh": "1"})
            dd = ((d or {}).get("data") or {}) if isinstance(d, dict) else {}
            sel = [x for x in dd.get("items") or [] if str(x.get("id") or "").startswith("qq.selftest")]
            if sel and all(x.get("status") != "skip" for x in sel):
                break
            await asyncio.sleep(3)
        panel_json.append(("doctor", json.dumps(dd, ensure_ascii=False)))
        summ, items = dd.get("summary") or {}, dd.get("items") or []
        check(summ.get("error") == 0 and summ.get("warn") == 0 and dd.get("headline") == "正常",
              "刚装好：体检没有要处理、没有建议，一句话状态「正常」（状态条是绿的）",
              (summ, [(x.get("status"), x.get("title")) for x in items if x.get("status") in ("error", "warn")]))
        check(sel and sel[0].get("status") == "ok" and "最近会话 ✓" in str(sel[0].get("now")) and not [x for x in items if "问不到最近会话" in str(x.get("title"))],
              "协议端（照 NapCat 的格式回 get_recent_contact）：自检过了，不报「问不到最近会话」", sel)
        fb = [x for x in items if x.get("id") == "astr.fallback"]
        go = (fb[0].get("go") or {}) if fb else {}
        check(fb and fb[0].get("status") == "info" and fb[0].get("title") == "AstrBot 的回退对话模型没配"
              and fb[0].get("where") == "配置文件 → AI → AstrBot 内置 AI → 模型 →「回退对话模型」" and go.get("kind") == "link"
              and go.get("hash") == "/config" and go.get("steps"),
              "AstrBot 的回退对话模型没配（出厂就是空的）：只是一条提示，写清去哪配（WebUI 上真有的点法，带复制直达地址和点法）", fb)
        nogo = [x.get("id") for x in items if x.get("ref") and not x.get("go")]
        check(not nogo, "十一.2：体检每一条有 ref 的都带「去改」（doctor 接口出去之前 fk.check_attach）", nogo)

        # ═════════ B /补回 体检 ═════════
        print("\n[B /补回 体检：谁能看]")
        s1 = await ask(qq, "group", G1, M1, "/补回 体检")
        check("体检只给群主、群管理员和 AstrBot 管理员看" in s1, "普通群友在群里发：被拒", s1)
        s2 = await ask(qq, "group", G1, M2, "/补回 体检")
        check("体检只给群主、群管理员和 AstrBot 管理员看" in s2, "群名片改成「群主」的普通群友：照样被拒（只认 QQ 给的群身份）", s2)
        s3 = await ask(qq, "group", G1, OWNER, "/补回 体检")
        check("体检（AstrBot" in s3 and "只读，没改任何设置" in s3 and ("项正常" in s3 or "全过" in s3),
              "群主在本群发：能看（只读、汇总在第一行）", s3[:400])
        s4 = await ask(qq, "private", U1, U1, "/补回 体检")
        check("体检只给群主、群管理员和 AstrBot 管理员看" in s4 and "私聊里只认 AstrBot 管理员" in s4,
              "私聊里的普通人：被拒，给一条去路", s4)
        s5 = await ask(qq, "private", ADMIN, ADMIN, "/补回 体检")
        check("体检（AstrBot" in s5 and "只读，没改任何设置" in s5, "AstrBot 管理员私聊：看全部", s5[:400])
        hit = F.leaks([("体检回复", x) for x in (s1, s2, s3, s4, s5)], NUMBERS, PEOPLE + list(GROUP_NAMES.values()))
        check(not hit, "体检的回复里没有测试号码、名字、群名", hit)

        # ═════════ C /补回 演习 30 ═════════
        print("\n[C /补回 演习 30：只读空跑]")
        now = time.time()
        qq.make_msg("private", U2, U2, "演习里会补的一句", t=now - 5 * 60)  # 没推给 AstrBot（假装那时候漏了）
        qq.make_msg("group", G2, U3, "演习里群里问的", t=now - 6 * 60, at_bot=True)
        qq.make_msg("private", U4, U4, "/help", t=now - 4 * 60)  # 指令：不补
        n0, k0 = len(model.calls), len(qq.sent)
        d1 = await ask(qq, "private", U1, U1, "/补回 演习 30")
        check("演习只给 AstrBot 管理员用" in d1, "普通人：演习被拒（给去路）", d1)
        d2 = await ask(qq, "private", ADMIN, ADMIN, "/补回 演习 30", timeout=30)
        check(d2.startswith("演习（只读：不补、不发消息、不调模型）：如果最近 30 分钟") and "会补 2 个对话" in d2
              and re.search(r"私聊 阿\*（1 条）", d2) and re.search(r"群#[a-z2-7]{4} 老\*（1 条）", d2) and "指令（不补）" in d2,
              "管理员 /补回 演习 30：列出会补谁（打码）、不补的原因", d2)
        await asyncio.sleep(2 * SLOW)
        others = [s for s in qq.sent[k0:] if not (s[0] == "private" and s[1] in (U1, ADMIN))]
        check(len(model.calls) == n0 and not others, "演习：没调模型（假模型的请求数没变）、没给别人发消息",
              (len(model.calls) - n0, [(s[0], s[2][:30]) for s in others]))
        hit = F.leaks([("演习回复", d1), ("演习回复", d2)], NUMBERS, PEOPLE + list(GROUP_NAMES.values()))
        check(not hit, "演习的回复里没有测试号码、名字、群名", hit)

        # ═════════ D NapCat 断开又连上：他先发了「在吗」 ═════════
        print("\n[D NapCat 断开又连上：他先发了「在吗」、它也回了 → 断线时问的那句照补]")
        await qq.close()
        await asyncio.sleep(2)
        qq.make_msg("private", V1, V1, "断线时问的问题", t=time.time() - 1)
        n0, l0 = len(model.calls), len(bot.log_text())
        await qq.connect()
        t1 = time.time()
        await qq.say("private", V1, V1, "在吗")
        got = await qq.wait_sent(t1, "private", V1, timeout=15)
        check(got and not got[0][2].startswith("（"), "连上以后他先说「在吗」：它照常回了", got)
        t2 = got[-1][4] + 0.01 if got else t1
        got2 = await qq.wait_sent(t2, "private", V1, timeout=45)
        rq = [c["text"] for c in model.replays(n0) if "断线时问的问题" in c["text"]]
        check(got2 and len(rq) == 1 and "他恢复后又说了" in rq[0] and "在吗" in rq[0].split("他恢复后又说了", 1)[1],
              "他断线时问的那句照补（它恢复以后回他的那句不算「回过他了」）；事实段里写着「他恢复后又说了：在吗」", (got2, [x[-500:] for x in rq]))
        check("NapCat 重新连上" in bot.log_text()[l0:], "日志：NapCat 重新连上 → 看看那段时间有没有漏掉的")

        # ═════════ E 撤回 + /reset ═════════
        print("\n[E 断线时发的：连上以后撤回了的不补；/reset 之前的不补]")
        await qq.close()
        await asyncio.sleep(2)
        t = time.time() - 1
        r1 = qq.make_msg("group", G3, W1, "要撤回的那句", t=t, at_bot=True)
        qq.make_msg("group", G3, W1, "留着的那句", t=t, at_bot=True)
        r3 = qq.make_msg("private", W2, W2, "私聊要撤回的", t=t)
        qq.make_msg("private", W2, W2, "私聊留着的", t=t)
        qq.make_msg("private", W3, W3, "重置前的话", t=t)
        qq.make_msg("private", W3, W3, "/reset", t=t)
        qq.make_msg("private", W3, W3, "重置后的话", t=t)
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        await qq.connect()
        await qq.recall(r1)  # 连上以后马上撤回（插件 8 秒后才翻记录）
        await qq.recall(r3)
        await F.until(lambda: "QQ（NapCat）断开又连上：补了" in bot.log_text()[l0:], 60)
        await asyncio.sleep(2)
        rq = [replayed_part(c["text"]) for c in model.replays(n0)]
        line = next((ln for ln in bot.log_text()[l0:].splitlines() if "QQ（NapCat）断开又连上：补了" in ln), "")
        check(any("留着的那句" in x for x in rq) and any("私聊留着的" in x for x in rq) and any("重置后的话" in x for x in rq)
              and qq.sent_to("group", G3, t0) and qq.sent_to("private", W2, t0) and qq.sent_to("private", W3, t0),
              "没撤回的、/reset 之后的照补（三个对话）", ([x[-200:] for x in rq], line))
        check(not any(w in x for x in rq for w in ("要撤回的那句", "私聊要撤回的", "重置前的话", "/reset")),
              "撤回了的（群里 group_recall、私聊 friend_recall）、/reset 之前的、/reset 本身：都没补", [x[-300:] for x in rq])
        check("他撤回了 2 条" in line and "他后来重置了对话 1 条" in line and "指令（不补） 1 条" in line,
              "日志一行写明没补的原因（他撤回了 / 他后来重置了对话 / 指令）", line)

        # ═════════ F 会话开关 ═════════
        print(f"\n[F 会话开关（{'4.30 会话覆盖 disabled_plugins' if V430 else '4.29.4 sp 的 session_plugin_config'}）：关了本插件的群不补]")
        st, d = await session_rule(bot, umo_g(G4), {"disabled_plugins": [PNAME]})
        check(st == 200, f"面板里按会话关掉本插件（{st}）", str(d)[:300])
        await qq.close()
        await asyncio.sleep(2)
        qq.make_msg("group", G4, X1, "关了插件的群里问的", t=time.time() - 1, at_bot=True)
        qq.make_msg("private", X2, X2, "对照：私聊照补", t=time.time() - 1)
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        await qq.connect()
        got = await qq.wait_sent(t0, "private", X2, timeout=40)
        await F.until(lambda: "QQ（NapCat）断开又连上：补了" in bot.log_text()[l0:], 30)
        await asyncio.sleep(3 * SLOW)
        line = next((ln for ln in bot.log_text()[l0:].splitlines() if "QQ（NapCat）断开又连上：补了" in ln), "")
        check(got, "对照：同一段断线里的私聊照补", line)
        check(not qq.sent_to("group", G4, t0) and not model.with_word("关了插件的群里问的", n0) and "这个会话关了掉线补回" in line,
              "关了本插件的那个群：不补、没叫模型；日志写着「这个会话关了掉线补回」", (line, qq.sent_to("group", G4, t0)))

        # ═════════ G 面板 ═════════
        print("\n[G 面板接口]")
        st, d = await bot.panel("state")
        data = (d or {}).get("data") if isinstance(d, dict) else {}
        data = data or {}
        kinds = [o.get("kind") for o in data.get("outages") or []]
        check(st == 200 and d.get("status") == "ok" and "napcat" in kinds and data.get("hooked") is True,
              "GET state：通；还有 outages[].kind（NapCat 那几次）和 hooked", (st, kinds, data.get("hooked")))
        panel_json.append(("state", json.dumps(d, ensure_ascii=False)))
        st, d = await bot.panel("doctor")
        dd = (d or {}).get("data") if isinstance(d, dict) else {}
        check(st == 200 and d.get("status") == "ok" and (dd or {}).get("items") and (dd or {}).get("summary") is not None,
              "GET doctor：通（体检的统一结构）", (st, str(d)[:300]))
        panel_json.append(("doctor", json.dumps(d, ensure_ascii=False)))
        st, d = await bot.panel("spend")
        check(st == 200 and isinstance(d, dict) and d.get("status") == "ok" and d.get("data"), "GET spend：通（花费页）", (st, str(d)[:300]))
        panel_json.append(("spend", json.dumps(d, ensure_ascii=False)))
        st, d = await bot.panel("action", "POST", {"op": "recheck"})
        check(st == 200 and d.get("status") == "ok" and (d.get("data") or {}).get("items"), "POST action op=recheck：重新体检", (st, str(d)[:300]))
        panel_json.append(("recheck", json.dumps(d, ensure_ascii=False)))
        n0, k0 = len(model.calls), len(qq.sent)
        st, d = await bot.panel("action", "POST", {"op": "drill", "minutes": 30})
        check(st == 200 and d.get("status") == "ok" and "演习" in str((d.get("data") or {}).get("text")),
              "POST action op=drill：演习（只读）", (st, str(d)[:300]))
        panel_json.append(("drill", json.dumps(d, ensure_ascii=False)))
        check(len(model.calls) == n0 and len(qq.sent) == k0, "面板演习：没调模型、没发消息")
        st, d = await bot.panel("action", "POST", {"op": "run"})
        check(st == 200 and d.get("status") == "ok", "POST action op=run：手动补一次", (st, str(d)[:300]))
        panel_json.append(("run", json.dumps(d, ensure_ascii=False)))
        st, d = await bot.panel("action", "POST", {"op": "nope"})
        check(isinstance(d, dict) and d.get("status") == "error", "POST action 不认识的 op：回一句人话", (st, str(d)[:200]))
        st, d = await bot.panel("state")
        refs = sorted(set(re.findall(r'"ref":\s*"([a-z]:[a-z]+)"', json.dumps(d, ensure_ascii=False))))
        st2, d2 = await bot.panel("action", "POST", {"op": "reveal", "refs": refs[:5]})
        ids = ((d2 or {}).get("data") or {}).get("ids") or {} if isinstance(d2, dict) else {}
        check(refs and st2 == 200 and ids and all(str(v).isdigit() for v in ids.values())
              and {str(v) for v in ids.values()} & {str(x) for x in NUMBERS},
              "POST action op=reveal：拿 state 里的编号换回原号（显示完整号码）", (refs[:5], st2, str(d2)[:200]))
        st, d = await bot.panel("state", params={"full": "1"})
        raw = json.dumps(d, ensure_ascii=False)
        check(st == 200 and '"raw_id"' in raw, "GET state?full=1：同一条里带原号（raw_id）", raw[:200])
        st, _ = await bot.panel("state", auth=False)
        check(st in (401, 403), f"没登录读不到（{st}）")

        # ═════════ G2 面板操控（统一做法十一）═════════
        print("\n[G2 面板改配置（set_conf：save_config，不重载插件）；「这一阵」先不补（真不补、重载插件以后还在、撤销以后照补）]")
        cfg_file = bot.root / "data" / "config" / f"{PNAME}_config.json"
        boot_rx = r"\[掉线补回\] v\d"
        n_boot = len(re.findall(boot_rx, bot.log_text()))
        st, d0 = await bot.panel("state")
        seen0 = [x.get("seen_text") for x in (((d0 or {}).get("data") or {}).get("napcat") or [])]
        st, d = await bot.panel("action", "POST", {"op": "set_conf", "key": "max_convs", "value": 7})
        dd = ((d or {}).get("data") or {}) if isinstance(d, dict) else {}
        panel_json.append(("set_conf", json.dumps(d, ensure_ascii=False)))
        check(st == 200 and d.get("status") == "ok" and str(dd.get("msg", "")).startswith("改好了：「一次最多补几个对话」10 → 7")
              and dd.get("undo") == {"op": "set_conf", "key": "max_convs", "value": 10},
              "POST action op=set_conf：改好了（回执写原来是多少、带撤销）", str(d)[:300])
        await asyncio.sleep(1.5 * SLOW)
        try:
            on_disk = json.loads(cfg_file.read_text(encoding="utf-8-sig"))
        except Exception as e:  # noqa: BLE001
            on_disk = {"err": repr(e)}
        check(on_disk.get("max_convs") == 7, "配置文件 data/config/<插件名>_config.json 里是新值（AstrBot 自己的 save_config 写的）",
              {k: on_disk.get(k) for k in ("max_convs", "err")})
        st, wd = await bot.api("GET", "/plugins/config", params={"plugin_id": PNAME})
        wcfg = (((wd or {}).get("data") or {}).get("config") or {}) if isinstance(wd, dict) else {}
        check(st == 200 and wcfg.get("max_convs") == 7, "WebUI 读本插件配置的接口（配置弹窗打开时读的就是它）拿到的也是新值", (st, str(wd)[:300]))
        st, d1 = await bot.panel("state")
        seen1 = [x.get("seen_text") for x in (((d1 or {}).get("data") or {}).get("napcat") or [])]
        check(len(re.findall(boot_rx, bot.log_text())) == n_boot and seen0 and seen1 == seen0,
              "插件没重载：开机那一行没再出现，内存里的「最后一次收到 NapCat 的东西」还是同一份（同一个实例）",
              (len(re.findall(boot_rx, bot.log_text())), n_boot, seen0, seen1))
        check("面板里改了配置「一次最多补几个对话」：10 → 7" in bot.log_text(), "审计：日志里记了改了什么、原来是什么")
        st, d = await bot.panel("action", "POST", dd.get("undo") or {})
        await asyncio.sleep(1.5 * SLOW)
        check(st == 200 and (d or {}).get("status") == "ok" and json.loads(cfg_file.read_text(encoding="utf-8-sig")).get("max_convs") == 10,
              "撤销：改回 10", str(d)[:200])

        st, d = await bot.panel("action", "POST", {"op": "hold", "kind": "noreplay", "hours": 1})
        dd = ((d or {}).get("data") or {}) if isinstance(d, dict) else {}
        rows = (dd.get("holds") or {}).get("rows") or []
        panel_json.append(("hold", json.dumps(d, ensure_ascii=False)))
        check(st == 200 and d.get("status") == "ok" and str(dd.get("msg", "")).startswith("好了：所有对话先不补，到 ")
              and rows and rows[0].get("where") == "所有对话" and (dd.get("hold") or {}).get("on") is True,
              "POST action op=hold（接下来 1 小时先不补）：设上了，「现在临时生效的」列出来", str(dd.get("msg"))[:200])
        check("noreplay|all" in (bot.state().get("holds") or {}), "设完马上写盘：state.json 里已经有了（设完常常马上就要重启）")
        await qq.close()
        await asyncio.sleep(2)
        qq.make_msg("private", H1, H1, "先不补的时候问的", t=time.time() - 1)
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        await qq.connect()
        await F.until(lambda: "QQ（NapCat）断开又连上：补了" in bot.log_text()[l0:], 60)
        await asyncio.sleep(3 * SLOW)
        line = next((ln for ln in bot.log_text()[l0:].splitlines() if "QQ（NapCat）断开又连上：补了" in ln), "")
        # 「没补：」后面按原因列（这段断线还会翻到前面几段测过的老消息：补过了 N 条、他撤回了 N 条……），先不补那条不一定排第一
        miss = line.split("没补：", 1)[1] if "没补：" in line else ""
        check("面板设了先不补（到 " in miss and not model.with_word("先不补的时候问的", n0) and not qq.sent_to("private", H1, t0),
              "先不补：断开又连上那段的私聊真的不补（没叫模型、没发），日志写着「没补：面板设了先不补（到 …）」", line)
        l1 = len(bot.log_text())
        st, _ = await bot.api("POST", f"/plugins/{PNAME}/reload")
        check(st == 200 and await bot.wait_loaded(l1, 30 * SLOW), f"重载插件（跟配置弹窗点保存一样，新的实例读存档）（{st}）")
        await asyncio.sleep(2 * SLOW)
        st, d = await bot.panel("state")
        dd = ((d or {}).get("data") or {}) if isinstance(d, dict) else {}
        check(((dd.get("holds") or {}).get("n") or 0) == 1 and (dd.get("hold") or {}).get("on") is True, "重载插件以后：先不补还在", str(dd.get("holds"))[:200])
        st, d = await bot.panel("action", "POST", {"op": "unhold", "id": "noreplay|all"})
        dd = ((d or {}).get("data") or {}) if isinstance(d, dict) else {}
        check(st == 200 and d.get("status") == "ok" and str(dd.get("msg", "")).startswith("撤销了：所有对话先不补") and not (dd.get("hold") or {}).get("on"),
              "POST action op=unhold：撤销了", str(dd.get("msg"))[:200])
        await qq.close()
        await asyncio.sleep(2)
        qq.make_msg("private", H2, H2, "撤销以后问的", t=time.time() - 1)
        n1, l2, t1 = len(model.calls), len(bot.log_text()), time.time()
        await qq.connect()
        got = await qq.wait_sent(t1, "private", H2, timeout=45)
        check(got and model.with_word("撤销以后问的", n1) and not model.with_word("先不补的时候问的", n1) and not qq.sent_to("private", H1, t0),
              "撤销以后：断开又连上那段照补；先不补那段的不回头补", (got, bot.log_text()[l2:][-400:]))
        lt = bot.log_text()
        check("这一阵：面板设了先不补" in lt and "这一阵：面板撤销了「先不补」" in lt, "设、撤都记了一行日志（只有「所有对话」和到几点，没有号码）")

        # ═════════ H 报错识别 ═════════
        print(f"\n[H 报错识别（{'4.30：回复语言英文 + 人格自定义报错' if V430 else '4.29.4：中文报错 + 人格自定义报错'}）]")
        if V430:
            st, d = await session_rule(bot, umo_g(G5), {"platform_settings.locale": "en-US"})
            check(st == 200, f"这个群的回复语言设成英文（会话覆盖 platform_settings.locale，{st}）", str(d)[:300])
        l0 = len(bot.log_text())
        e1 = await ask(qq, "group", G5, Y1, "FAILNOW 头一回出错时问的", at_bot=True)
        want = "LLM response error" if V430 else "LLM 响应错误"
        check(want in e1, f"模型 402：AstrBot 发出来的是「{want}…」", e1)
        check(await bot.wait_log("这一轮模型出错没回上", l0, 10), "插件认成这一轮没回上（" + ("on_agent_done 的 run_end_reason）" if V430 else "发送前认文字）"))
        st, d = await bot.api("PUT", "/personas/by-id", {"persona_id": "default", "custom_error_message": CUSTOM_ERR})
        check(st == 200, f"默认人格配上自定义报错回复（{st}）", str(d)[:300])
        l1 = len(bot.log_text())
        e2 = await ask(qq, "group", G5, Y2, "FAILNOW 人格报错时问的", at_bot=True)
        check(e2.strip() == CUSTOM_ERR, "模型 402：AstrBot 发出来的是人格的报错文案", e2)
        check(await bot.wait_log("这一轮模型出错没回上", l1, 10), "人格的报错文案照样认成没回上（不靠报错原文）")
        n0, t3 = len(model.calls), time.time()
        ok = await ask(qq, "group", G5, Y3, "我来问一句", at_bot=True)
        check(ok.startswith("收到第"), "这个群有人 @ 它：回上了（这个群好了）", ok)
        got = await qq.wait_sent(t3 + 0.01, "group", G5, timeout=60, n=3)
        ats = [F.first_at(s[3])[1] for s in got[1:]]
        rq = model.replays(n0)
        check(len(got) >= 3 and set(ats) == {str(Y1), str(Y2)} and len(rq) == 2 and all("出了错，没回上" in c["text"] for c in rq),
              "这个群回上一句以后：两条都补了（各 @ 各的人，请求里只写事实：当时出了错没回上）", (ats, [c["text"][-300:] for c in rq]))
        check(any("人格报错时问的" in c["text"] for c in rq), "人格的报错文案发出去了也不算「回过他」：他那句照补")
        st, d = await bot.api("PUT", "/personas/by-id", {"persona_id": "default", "custom_error_message": None})
        check(st == 200, f"人格的自定义报错回复清掉（{st}）", str(d)[:200])

        # ═════════ I 流式输出（重启） ═════════
        print("\n[I 打开流式输出（重启 AstrBot）：补回那一轮照样 @ 人；体检：4.29.4 建议、4.30 提示]")
        bot.stop()
        await asyncio.sleep(1)
        bot.edit_config(lambda cfg: cfg.setdefault("provider_settings", {}).update(streaming_response=True))
        bot.set_hb(200)  # 假装 200 秒前掉线
        qq.make_msg("group", G6, Z1, "流式时掉线问的", t=time.time() - 100, at_bot=True)
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        check(await bot.wait_loaded(l0), "AstrBot 重启了（流式输出开着）")
        got = await qq.wait_sent(t0, "group", G6, timeout=60)
        rq = [c for c in model.replays(n0) if "流式时掉线问的" in c["text"]]
        check(got and F.first_at(got[0][3])[1] == str(Z1) and rq and not rq[-1]["stream"],
              "流式开着：补回那一轮照样 @ 了他（这一轮按非流式发：假模型收到的请求不带 stream）", (got, [(c["stream"], c["text"][-100:]) for c in rq]))
        n1 = len(model.calls)
        live = await ask(qq, "group", G6, A0, "流式时在线问的", at_bot=True, timeout=20)
        lq = model.with_word("流式时在线问的", n1)
        check(live and lq and lq[-1]["stream"], "对照：真人那一轮走的是流式（假模型收到 stream=true，回的照样发出来了）",
              (live, [(c["stream"], c["status"]) for c in lq]))
        await asyncio.sleep(1)
        s6 = await ask(qq, "private", ADMIN, ADMIN, "/补回 体检", timeout=20)
        st, d = await bot.panel("doctor", params={"refresh": "1"})
        sx = [x for x in (((d or {}).get("data") or {}).get("items") or []) if str(x.get("id") or "").startswith("astr.streaming")]
        panel_json.append(("doctor", json.dumps(d, ensure_ascii=False)))
        if V430:  # 4.30：补回那一轮照样按非流式发、真人那一轮在模型回完那一步记「回过他了」→ 已经自动避开了：提示
            probs = [ln for ln in s6.splitlines() if ln.startswith(("【要处理】", "【建议】"))]
            check(sx and sx[0].get("status") == "info" and "「流式输出」开着" in sx[0].get("title", "")
                  and not [ln for ln in probs if "流式输出" in ln] and ("【提示】" in s6 or "条提示" in s6),
                  "4.30：「流式输出」开着是提示（体检明细里看得到；/补回 体检 里不算建议，顶多列在最要紧的两条提示里）", (sx, s6[:400]))
        else:
            check("【建议】" in s6 and "「流式输出」开着" in s6 and sx and sx[0].get("status") == "warn",
                  "4.29.4：/补回 体检 报「流式输出」开着（建议：真人那一轮的报错认不出）", s6[:600])

        # ═════════ 最后两条：Traceback、隐私守护 ═════════
        print("\n[最后：Traceback、隐私守护]")
        st, d = await bot.panel("state")
        panel_json.append(("state", json.dumps(d, ensure_ascii=False)))
        st, d = await bot.panel("doctor")
        panel_json.append(("doctor", json.dumps(d, ensure_ascii=False)))
        st, d = await bot.panel("spend")
        panel_json.append(("spend", json.dumps(d, ensure_ascii=False)))
        text = bot.log_text()
        core = [("AstrBot 日志", ln) for ln in text.splitlines() if "[掉线补回]" not in ln]
        check(F.leaks(core, NUMBERS, PEOPLE), "对照：AstrBot 自己打的日志行里搜得到测试号码和名字（守护真在搜，只是本插件那几行没有）")
        bad_tb = [c[:900] for c in F.tracebacks(text) if "Insufficient Balance" not in c and ("fatfish" in c or PNAME in c)]
        check(not bad_tb, "整个过程日志里没有本插件的 Traceback（故意 402 的不算）", bad_tb[:1] or "")
        texts = [("插件日志", ln) for ln in bot.plugin_lines()] + [("它发的", s[2]) for s in qq.sent] + panel_json
        hit = F.leaks(texts, NUMBERS, PEOPLE + list(GROUP_NAMES.values()))
        check(not hit, "隐私守护：本插件的日志行、它发出去的每一条、面板 state / doctor / spend 的 JSON 里没有测试号码、名字、群名"
                       "（full=1 和 reveal 那两次除外）", hit[:8])
    finally:
        bot.close()
        await model.stop()
    # 只写自己的目录（插件市场规则：插件只写 data/plugin_data/<插件名>/）：AstrBot 停了以后看 data/plugin_data
    stray = F.stray_plugin_data(bot.root)
    check(not stray and F.own_salt(bot.root),
          f"只写自己的目录：跑完以后 data/plugin_data 下除了 {PNAME} 没有别的目录或文件（没建 fatfish_common），打码的盐在本插件目录里", stray)
    R.finish(bot.root)


asyncio.run(main())

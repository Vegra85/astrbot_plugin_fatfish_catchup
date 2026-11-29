#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
端到端测试（派发流水线、恢复不丢）：真的 AstrBot（4.29.4 / 4.30.0b2）+ 这个插件 + 假 QQ 端 + 假模型（tests/fakes.py）
  B 同一个群 3 个人掉线时都 @ 过它，假模型每句等 --latency 秒（默认 8）：重启以后 3 个人各补一次、各 @ 各的，
      后一个等前一个回完才派发（假模型收到第 2 条的时候第 1 条已经回完），没有被并进上一轮（一共正好 3 个请求）；日志写「补了 3 个对话」
  C 补回到点时，这个群正有一轮在回（真人 @ 它、模型有延迟）：补回等这一轮回完再派发，没被并进去（真人那一轮的请求里没有补的那句、
      一共正好 2 个请求）。4.30 上追加输入会把同一个会话的消息并进正在跑的那一轮，这条在 4.30 上最要紧；4.29.4 同一场景照常补
  D 补回那一轮模型又出错（模型整个挂了）：不发报错原文、不 @；同一批里第一个（探路）失败以后其余不派发；
      模型好了（别的会话回上一句）以后接着补（3 个都补上、群里那个 @ 了他）
  E 收到了、还没等到模型回就被杀（假模型有延迟时 SIGKILL AstrBot）→ 重启以后把那条补上
  F 开机以后 QQ 晚连上（这期间面板显示「还欠着」），补到一半热重载（改了一下本插件配置）：欠着的照补、不丢、不重复
  G 他那句之后群里已经有 ≥5 条别人的话 → 补回带引用（reply 段在 @ 前面）；掉线时发的那条带图 → 补回那一轮带上图（假模型收到 image_url）
  最后两条：日志里没有本插件的 Traceback；隐私守护（本插件的日志行、它发出去的每一条、面板 state / doctor / spend 的 JSON：
      搜不到测试号码、名字、群名）；AstrBot 停了以后再看一眼：data/plugin_data 下除了本插件的目录没有别的（只写自己的目录，盐也在里面）
用法：python tests/e2e_dispatch.py [插件目录 默认上一层] [--keep] [--alone（没有兄弟插件逻辑，忽略）] [--latency 秒]
  需要装了 astrbot 的 Python（先找 python 旁边的 astrbot，没有再找 PATH）；只在临时文件夹里跑，不连外网，端口随机；等待乘 E2E_SLOW
"""

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fakes as F  # noqa: E402
from fakes import GROUP_HEAD, PNAME, SLOW, V430  # noqa: E402

R = F.Res()
check = R.check
LAT = F.arg_num("--latency", 8)

# 号码、名字、群名都是编的（号码 5 位以内）
ADMIN, P0, P1, P2, P3, Q1, Q2, R1, R2, R3 = 22001, 22002, 22003, 22004, 22005, 22006, 22007, 22008, 22009, 22010
K1, S1, S2, S3, T1, O1, O2 = 22011, 22012, 22013, 22014, 22015, 22016, 22017
G1, G2, G3, G4, G5 = 7201, 7202, 7203, 7204, 7205
NAMES = {F.SELF: "测试鱼", ADMIN: "大刘", P0: "阿木", P1: "小橙", P2: "老王", P3: "阿珍", Q1: "阿乐", Q2: "路人甲", R1: "阿飞",
         R2: "阿凯", R3: "阿亮", K1: "阿梅", S1: "阿宝", S2: "阿星", S3: "阿福", T1: "阿彩", O1: "阿吉", O2: "阿秀"}
GROUP_NAMES = {G1: "三人一群", G2: "正忙二群", G3: "出错三群", G4: "晚连四群", G5: "带图五群"}
NUMBERS = [x for x in NAMES if x != F.SELF] + list(GROUP_NAMES)
PEOPLE = [v for k, v in NAMES.items() if k != F.SELF]


def replayed_part(text):
    """补回那一轮的请求里「补的那几条」那部分（「之后群里的几句」那一段是给模型的事实，不是补他们）"""
    return text.split(GROUP_HEAD)[0]


def run_line(bot, since, head="AstrBot 重启：补了"):
    return next((ln for ln in bot.log_text()[since:].splitlines() if head in ln), "")


async def restart(bot, qq, hb_ago=1800, connect=True):
    """停掉 AstrBot（SIGTERM）→ 心跳改成 hb_ago 秒以前 → 再起来（connect：马上连上假 QQ）→ 这次起来时日志的位置"""
    bot.stop()
    await asyncio.sleep(1)
    if hb_ago:
        bot.set_hb(hb_ago)
    l0 = len(bot.log_text())
    bot.start()
    if connect:
        await qq.connect(tries=int(120 * SLOW))
    return l0


async def main():
    model = F.FakeModel()
    qq = F.FakeQQ(NAMES, {}, GROUP_NAMES)
    bot = F.Bot(model, qq, plugin_conf={"gap_sec": 1.0, "names": ["小鱼"]}, modalities=("text", "image"),
                prefix="astrbot-e2e-cu-dispatch-")
    bot.setup(admins=[ADMIN])
    await model.start()
    print(f"AstrBot {F.AB_VERSION}，假模型延迟 {LAT:g} 秒，E2E_SLOW={SLOW:g}")
    try:
        # ═════════ A 开机 ═════════
        print("\n[A 开机]")
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        check(await bot.wait_loaded(), "AstrBot 起来了、插件加载了（第一次装上）", bot.log_text()[-1500:])
        t0 = time.time()
        await qq.say("private", P0, P0, "你好呀")
        check(await qq.wait_sent(t0, "private", P0, timeout=15), "在线时私聊照常回")

        # ═════════ B 同一个群 3 个人 ═════════
        print(f"\n[B 同一个群 3 个人掉线时都 @ 过它（模型每句 {LAT:g} 秒）→ 一个一个补]")
        now = time.time()
        bot.stop()
        await asyncio.sleep(1)
        bot.set_hb(3600)
        for i, (uid, txt) in enumerate(((P1, "第一个人的问题"), (P2, "第二个人的问题"), (P3, "第三个人的问题"))):
            qq.make_msg("group", G1, uid, txt, t=now - (10 - i) * 60, at_bot=True)
        model.latency = LAT
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        got = await qq.wait_sent(t0, "group", G1, timeout=40 + 3 * (LAT + 6), n=3)
        await F.until(lambda: run_line(bot, l0), 30)
        model.latency = 0
        await asyncio.sleep(2)
        ats = [F.first_at(s[3])[1] for s in got]
        check(ats == [str(P1), str(P2), str(P3)], "3 个人各补了一次，各 @ 各的（按他们说话的先后）", ats)
        rq = sorted(model.replays(n0), key=lambda c: c["t0"])
        parts = [replayed_part(c["text"]) for c in rq]
        one_each = len(rq) == 3 and all(sum(w in p for w in ("第一个人的问题", "第二个人的问题", "第三个人的问题")) == 1 for p in parts)
        check(one_each and len(model.calls) - n0 == 3 and "被并进了别的回合" not in bot.log_text()[l0:],
              "一共正好 3 个请求，每个只补一个人（没有被并进上一轮再生成一遍）", ([p[-160:] for p in parts], len(model.calls) - n0))
        serial = len(rq) == 3 and all(rq[i + 1]["t0"] >= rq[i]["t1"] for i in range(2))
        check(serial, "后一个等前一个回完才派发（假模型收到下一条时上一条已经回完）",
              [(round(c["t0"] - t0, 1), round(c["t1"] - t0, 1)) for c in rq])
        check("补了 3 个对话" in run_line(bot, l0), "日志写「补了 3 个对话」", run_line(bot, l0))

        # ═════════ C 这个群正有一轮在回 ═════════
        print("\n[C 补回到点时这个群正有一轮在回（真人 @ 它、模型有延迟）→ 等这一轮回完再补]")
        now = time.time()
        bot.stop()
        await asyncio.sleep(1)
        bot.set_hb(1800)
        qq.make_msg("group", G2, Q1, "掉线时在二群问的", t=now - 5 * 60, at_bot=True)
        busy = 10 + 4 * SLOW  # 真人那一轮模型要这么久：补回本来 8 秒后就该派了
        model.slow = {"正在问的问题": busy}
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        t1 = time.time()
        await qq.say("group", G2, Q2, "正在问的问题", at_bot=True)
        got = await qq.wait_sent(t1, "group", G2, timeout=busy + 60, n=2)
        model.slow = {}
        await asyncio.sleep(2)
        live = [c for c in model.calls[n0:] if "正在问的问题" in c["text"] and F.HEAD not in c["text"]]
        rq = [c for c in model.replays(n0) if "掉线时在二群问的" in c["text"]]
        hist = qq.history_calls("group", G2, t1)
        overlap = bool(live and hist and hist[0] < live[0]["t1"])
        check(len(got) >= 2 and F.first_at(got[-1][3])[1] == str(Q1) and rq,
              "掉线时那句补上了（@ 了他）", ([(s[2][:20], F.first_at(s[3])) for s in got], len(rq)))
        check(live and not any("掉线时在二群问的" in replayed_part(c["text"]) for c in live) and len(model.calls) - n0 == 2
              and "被并进了别的回合" not in bot.log_text()[l0:],
              "没被并进正在回的那一轮（真人那一轮的请求里没有补的那句；一共正好 2 个请求；补回那条事件上没有 _follow_up_captured）",
              ([c["text"][-200:] for c in live], len(model.calls) - n0))
        if V430:
            if overlap:
                check(rq and live and rq[0]["t0"] >= live[0]["t1"], "4.30：补回等真人那一轮回完才派发（插件翻记录的时候那一轮还在回）",
                      (round(rq[0]["t0"] - t1, 1) if rq else None, round(live[0]["t1"] - t1, 1) if live else None))
            else:
                R.skip("4.30：补回等真人那一轮回完", "这次插件翻记录的时候真人那一轮已经回完了，没对上时机")
        else:
            check(True, "4.29.4：同一场景照常补（追加输入只并同一个人的，不会把补回并进去）")

        # ═════════ D 补回那一轮模型又出错 ═════════
        print("\n[D 补回那一轮模型又出错（模型整个挂了）：不发报错、不 @、其余不派；模型好了接着补]")
        now = time.time()
        bot.stop()
        await asyncio.sleep(1)
        bot.set_hb(1800)
        qq.make_msg("private", R1, R1, "私聊第一个", t=now - 6 * 60)
        qq.make_msg("private", R2, R2, "私聊第二个", t=now - 5 * 60)
        qq.make_msg("group", G3, R3, "群里第三个", t=now - 4 * 60, at_bot=True)
        model.down = True
        n0, l0, t0 = len(model.calls), len(bot.log_text()), time.time()
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        await F.until(lambda: "补的第一条模型又出错了" in bot.log_text()[l0:], 60)
        await asyncio.sleep(4 * SLOW)
        tl = bot.log_text()[l0:]
        sent_d = qq.sent_to("private", R1, t0) + qq.sent_to("private", R2, t0) + qq.sent_to("group", G3, t0)
        check(len(model.replays(n0)) == 1 and "补的第一条模型又出错了：剩下的 2 个对话" in tl,
              "同一批里第一个（探路）出错以后，其余两个不派发（只叫了一次模型）", (len(model.replays(n0)), tl[-600:]))
        check(not sent_d and "补回那一轮模型又出错 → 不发报错、不 @" in tl, "补回那一轮出错：报错原文不发、也不 @（什么都没发）", sent_d)
        model.down = False
        l1, t1 = len(bot.log_text()), time.time()
        await qq.say("private", P0, P0, "现在好了吗")
        check(await qq.wait_sent(t1, "private", P0, timeout=15), "模型好了：别的会话（阿木私聊）回上了一句")
        g1 = await qq.wait_sent(t1, "private", R1, timeout=70)
        g2 = await qq.wait_sent(t1, "private", R2, timeout=30)
        g3 = await qq.wait_sent(t1, "group", G3, timeout=30)
        await asyncio.sleep(2)
        bad = [s for s in g1 + g2 + g3 if "LLM" in s[2] or "Insufficient" in s[2] or "402" in s[2]]
        check(len(g1) == 1 and len(g2) == 1 and len(g3) == 1 and F.first_at(g3[0][3])[1] == str(R3) and not bad,
              "接着补：3 个都补上了（各一次，群里那个 @ 了他，没有报错原文）", ([s[2][:20] for s in g1 + g2 + g3], bad))
        check("回上了一句（模型好了）" in bot.log_text()[l1:], "日志：回上了一句（模型好了）→ 接着补先停下的")

        # ═════════ E 被杀 ═════════
        print("\n[E 收到了、还没等到模型回就被杀（SIGKILL）→ 重启以后补上]")
        model.slow = {"被杀之前问的": 60}
        n0 = len(model.calls)
        await qq.say("private", K1, K1, "被杀之前问的")
        got_req = await F.until(lambda: model.with_word("被杀之前问的", n0), 20)
        await asyncio.sleep(4)  # 存档循环 3 秒一次：「正在等模型回」落了盘
        bot.kill()
        model.slow = {}
        await asyncio.sleep(1)
        n1, l1, t1 = len(model.calls), len(bot.log_text()), time.time()
        bot.start()
        await qq.connect(tries=int(120 * SLOW))
        got = await qq.wait_sent(t1, "private", K1, timeout=60)
        await F.until(lambda: run_line(bot, l1), 30)
        await asyncio.sleep(2)
        rq = [c for c in model.replays(n1) if "被杀之前问的" in c["text"]]
        check(got_req, "（准备）那句进了 AstrBot、模型那边正在等")
        check(len(got) == 1 and len(rq) == 1 and len(qq.sent_to("private", K1)) == 1, "重启以后：被杀时没等到回的那句补上了（就补了一次）",
              (got, len(rq), run_line(bot, l1)))

        # ═════════ F QQ 晚连上 + 补到一半热重载 ═════════
        print("\n[F 开机以后 QQ 晚连上（面板「还欠着」）、补到一半热重载：欠着的照补、不丢、不重复]")
        now = time.time()
        for i, (uid, txt) in enumerate(((S1, "晚连上第一个"), (S2, "晚连上第二个"), (S3, "晚连上第三个"))):
            qq.make_msg("group", G4, uid, txt, t=now - (7 - i) * 60, at_bot=True)
        await qq.close()
        n0, t0 = len(model.calls), time.time()
        l0 = await restart(bot, qq, hb_ago=1800, connect=False)
        check(await bot.wait_loaded(l0), "AstrBot 重启了（QQ 还没连上）")
        await asyncio.sleep(6 * SLOW)
        st, d = await bot.panel("state")
        data = (d or {}).get("data") if isinstance(d, dict) else {}
        data = data or {}
        check(st == 200 and data.get("owed") and "还欠着" in str(data.get("status")),
              "QQ 还没连上：面板 state 显示「还欠着」（重启那段，等 QQ 连上）", (st, data.get("owed_text"), str(data.get("status"))[-300:]))
        model.latency = LAT
        await qq.connect()
        first = await F.until(lambda: [c for c in model.replays(n0) if "晚连上" in c["text"]], 60)
        check(first, "QQ 连上了：开始补（第一条进了模型）")
        l1 = len(bot.log_text())
        mid = (len([c for c in model.replays(n0) if "晚连上" in c["text"]]), len(qq.sent_to("group", G4, t0)))
        st, d = await bot.put_plugin_conf({"gap_sec": 1.0, "names": ["小鱼"], "max_convs": 10})
        check(st == 200 and "热重载" in str(d) and mid == (1, 0),
              "补到一半（第一条还在模型那边、一条都还没发出去）：面板里改了一下本插件配置（热重载）", (mid, str(d)[:300]))
        got = await qq.wait_sent(t0, "group", G4, timeout=150 + 3 * LAT, n=3)
        model.latency = 0
        await asyncio.sleep(3)
        ats = sorted(F.first_at(s[3])[1] for s in qq.sent_to("group", G4, t0))
        rq = [replayed_part(c["text"]) for c in model.replays(n0)]
        counts = [sum(w in p for p in rq) for w in ("晚连上第一个", "晚连上第二个", "晚连上第三个")]
        check(ats == sorted([str(S1), str(S2), str(S3)]), "热重载以后：3 个人都补上了（各 @ 各的，一个不丢、一个不重复）", ats)
        check(counts == [1, 1, 1], "每个人那句只交给模型补了一次", counts)
        check("不跑开机补回" in bot.log_text()[l1:], "热重载起来：不跑开机补回（没补完的接着补）")

        # ═════════ G 引用原话 + 带图 ═════════
        print("\n[G 他那句之后群里已经有 5 条以上别人的话 → 补回带引用；掉线时发的图 → 补回那一轮带上图]")
        now = time.time()
        ev = qq.make_msg("group", G5, T1, "带图的问题", t=now - 12 * 60, at_bot=True, img=model.img_url())
        for i in range(6):
            qq.make_msg("group", G5, (O1, O2)[i % 2], f"群里别人聊的第{i + 1}句", t=now - (11 - i) * 60)
        n0, t0 = len(model.calls), time.time()
        l0 = await restart(bot, qq, hb_ago=1800)
        got = await qq.wait_sent(t0, "group", G5, timeout=60)
        await asyncio.sleep(2)
        rid, at = F.first_at(got[0][3]) if got else ("", "")
        check(got and rid == str(ev["message_id"]) and at == str(T1), "补回带引用：reply 段在 @ 前面、引的是他那句原话",
              [s[3] for s in got][:1])
        rq = [c for c in model.replays(n0) if "带图的问题" in c["text"]]
        check(rq and rq[-1]["imgs"] >= 1 and "其中 1 张图是掉线时发的" in rq[-1]["text"],
              "掉线时发的图：补回那一轮带上了（假模型收到 image_url，事实段写着「其中 1 张图是掉线时发的」）",
              [(c["imgs"], c["text"][-200:]) for c in rq])

        # ═════════ 最后两条：Traceback、隐私守护 ═════════
        print("\n[最后：Traceback、隐私守护]")
        panel_json = []
        for ep in ("state", "doctor", "spend"):
            st, d = await bot.panel(ep)
            panel_json.append((ep, json.dumps(d, ensure_ascii=False)))
        check(all('"status": "ok"' in t for _, t in panel_json), "GET state / doctor / spend 都通", [t[:120] for _, t in panel_json])
        text = bot.log_text()
        core = [("AstrBot 日志", ln) for ln in text.splitlines() if "[掉线补回]" not in ln]
        check(F.leaks(core, NUMBERS, PEOPLE), "对照：AstrBot 自己打的日志行里搜得到测试号码和名字（守护真在搜，只是本插件那几行没有）")
        bad_tb = [c[:900] for c in F.tracebacks(text) if "Insufficient Balance" not in c and ("fatfish" in c or PNAME in c)]
        check(not bad_tb, "整个过程日志里没有本插件的 Traceback（故意 402 的不算）", bad_tb[:1] or "")
        texts = [("插件日志", ln) for ln in bot.plugin_lines()] + [("它发的", s[2]) for s in qq.sent] + panel_json
        hit = F.leaks(texts, NUMBERS, PEOPLE + list(GROUP_NAMES.values()))
        check(not hit, "隐私守护：本插件的日志行、它发出去的每一条、面板 state / doctor / spend 的 JSON 里没有测试号码、名字、群名", hit[:8])
    finally:
        bot.close()
        await model.stop()
    # 只写自己的目录（插件市场规则：插件只写 data/plugin_data/<插件名>/）：AstrBot 停了以后看 data/plugin_data
    stray = F.stray_plugin_data(bot.root)
    check(not stray and F.own_salt(bot.root),
          f"只写自己的目录：跑完以后 data/plugin_data 下除了 {PNAME} 没有别的目录或文件（没建 fatfish_common），打码的盐在本插件目录里", stray)
    R.finish(bot.root)


asyncio.run(main())

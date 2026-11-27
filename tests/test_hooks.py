#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""main.py 的钩子串起来测（B3）：只造 main.py 用到的那几样假的 AstrBot，不装 AstrBot 也能跑：python tests/test_hooks.py [插件目录]

  A 4.29.4 接口报错：on_llm_response / on_agent_done 都不来，发送前认文字 → 没回上（日志「这一轮模型出错没回上」），发完不算回过他
  B 4.30 接口报错：on_agent_done（run_end_reason=error）记上；发送前、发完都不再记一遍（只有一行日志）
  C 4.29.4 runner 抛异常：on_llm_response（role=err）+ on_agent_done 都来 → 只记一次
  D 人格自定义的报错文案、英文「LLM response error:」：认得出；on_agent_done 说回上了的，人格文案跟正常回话一样也不误判
  E 4.30 completed 空 → 有意不回（不记）；4.29.4 空 → 照旧等超时再看；补回那一轮空回两版都不记失败（on_agent_done 没来也一样）
  F 「模型出错没回上的也补」关着：不记、日志一个字都没有
  G 回上了 → 这个会话好了（这个会话之前没回上的排着去补）；流式那一轮在 on_agent_done 记「回过他了」，日志每个会话每天一次；
    「正在回」：on_agent_begin 记上、on_agent_done 清掉
  H 4.29.4 WebUI 按会话关了本插件（sp 的 session_plugin_config）：钩子都不跑
  I 交出去之前（_dispatch）：会话开关不让 → 不补、记进「没补」、不记「补过」；让 → 关了流式再交（B4：只占位，进了模型才记「补过」）；
    _run 里关了的对话不翻聊天记录
  J 注入：补回那一轮加临时段，contexts / system_prompt 不变；TextPart 拿不到 → 不加、他之前没回上的那几条也不占着
  K 开机：能力检测存进 self.caps；流式开着写一行日志；日志里没有号码
测试里的号码、名字都是编的（5 位以内的数，「阿木」这类）。
"""

import asyncio
import copy
import importlib
import re
import sys
import tempfile
import time
import types
from pathlib import Path
from types import SimpleNamespace


class _HideAstrBot:
    """没造的 astrbot.* 一律当没装（机器上装了也藏起来：真 AstrBot 一导入就建 data/）"""

    def find_spec(self, name, path=None, target=None):
        if name == "astrbot" or name.startswith("astrbot."):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, _HideAstrBot())
ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent).resolve()
TMP = tempfile.TemporaryDirectory(prefix="catchup-hooks-")
RES, LOG = [], []
DATA = [Path(TMP.name) / "p0"]


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:700]}"))
    return bool(cond)


# ───────── 假的 AstrBot（main.py 用到的那几样）─────────
class _Logger:
    def __getattr__(self, level):
        return lambda m, *a, **k: LOG.append((level, str(m)))


class FakeSP:
    def __init__(self):
        self.data = {}

    async def get_async(self, scope, scope_id, key, default=None):
        return copy.deepcopy(self.data.get((scope_id, key), default))


SP = FakeSP()


class _Filter:
    class EventMessageType:
        ALL = "all"

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def deco(*a, **kw):
            return lambda f: f

        return deco


class Plain:
    def __init__(self, text="", **kw):
        self.text = text


class At:
    def __init__(self, qq="", name="", **kw):
        self.qq, self.name = qq, name


class Reply:
    def __init__(self, id="", sender_id="", **kw):
        self.id, self.sender_id = id, sender_id


class Image:
    def __init__(self, url="", **kw):
        self.url = url


class Record:
    def __init__(self, text="", **kw):
        self.text = text


class MessageEventResult:
    def __init__(self, chain=None):
        self.chain = list(chain or [])

    def message(self, text):
        self.chain.append(Plain(text))
        return self


class TextPart:
    def __init__(self, text=""):
        self.text = text
        self._no_save = False

    def mark_as_temp(self):
        self._no_save = True
        return self


class Star:
    def __init__(self, context, config=None):
        self.context = context


class StarTools:
    @staticmethod
    def get_data_dir(name):
        p = DATA[0] / "plugin_data" / name
        p.mkdir(parents=True, exist_ok=True)
        return p


class FakeEvent:  # aiocqhttp.Event
    @staticmethod
    def from_payload(p):
        return SimpleNamespace(payload=p)


def _mod(name, **attrs):
    m = types.ModuleType(name)
    m.__dict__.update(attrs)
    m.__path__ = []
    sys.modules[name] = m
    return m


_mod("astrbot")
_mod("astrbot.api", logger=_Logger(), AstrBotConfig=dict, sp=SP)
_mod("astrbot.api.event", AstrMessageEvent=object, MessageEventResult=MessageEventResult, filter=_Filter())
_mod("astrbot.api.provider", LLMResponse=object, ProviderRequest=object)
_mod("astrbot.api.star", Context=object, Star=Star, StarTools=StarTools)
_mod("astrbot.api.message_components", Plain=Plain, At=At, Reply=Reply, Image=Image, Record=Record)
_mod("astrbot.core")
_mod("astrbot.core.agent")
_mod("astrbot.core.agent.message", TextPart=TextPart)
_mod("aiocqhttp", Event=FakeEvent)
pkg = types.ModuleType("fishcatchup")
pkg.__path__ = [str(ROOT)]
sys.modules["fishcatchup"] = pkg
MAIN = importlib.import_module("fishcatchup.main")
fk = MAIN.fk
PICK = importlib.import_module("fishcatchup.core.pick")
CAPS = importlib.import_module("fishcatchup.core.caps")
NAME = MAIN.PLUGIN_NAME
SELF = "9999"
NAMES = {"10001": "阿木", "10002": "小橙", "10003": "老王", "10004": "阿珍", "10005": "阿乐", "10006": "阿凯", "10007": "阿亮",
         "10008": "阿梅", "10009": "阿飞", "10010": "大刘", "10011": "路人"}
MID = [300]


class Ctx:
    def __init__(self, conf=None, per=None, agent=None):
        self.conf, self.per = dict(conf or {}), dict(per or {})
        if agent is not None:
            self.agent = agent
        self.platform_manager = SimpleNamespace(platform_insts=[])

    def get_config(self, umo=None):
        c = copy.deepcopy(self.conf)
        if umo and umo in self.per:
            c.update(copy.deepcopy(self.per[umo]))
        return c

    def get_registered_star(self, name):
        return None

    def register_web_api(self, *a, **k):
        pass


class MainRT:
    def __init__(self):
        self.active = {}

    def active_turn(self, umo):
        return self.active.get(umo)


def ctx430(**kw):
    return Ctx(agent=SimpleNamespace(_runtimes={"astrbot": MainRT()}), **kw)


class Ev:
    def __init__(self, uid="10001", scene="private", gid="", text="在吗", at_me=False, pid="napcat", mid=None, extra=None):
        MID[0] += 1
        self.pid, self.uid, self.gid, self.scene = pid, uid, gid, scene
        chain = ([At(qq=SELF)] if at_me else []) + [Plain(text)]
        self.chain = chain
        raw = {"post_type": "message", "message_type": scene, "sender": {"user_id": uid, "role": "member"}}
        self.message_obj = SimpleNamespace(message_id=str(mid or MID[0]), timestamp=time.time(), message_str=text, raw_message=raw,
                                           self_id=SELF, message=chain)
        self.unified_msg_origin = f"{pid}:{'GroupMessage' if scene == 'group' else 'FriendMessage'}:{gid if scene == 'group' else uid}"
        self.platform_meta = SimpleNamespace(support_streaming_message=False)
        self._extra, self._result, self._stopped = dict(extra or {}), None, False
        self._has_send_oper, self.call_llm, self.is_at_or_wake_command = False, False, True

    def get_platform_id(self):
        return self.pid

    def get_platform_name(self):
        return "aiocqhttp"

    def get_self_id(self):
        return SELF

    def get_sender_id(self):
        return self.uid

    def get_group_id(self):
        return self.gid

    def is_private_chat(self):
        return self.scene == "private"

    def get_messages(self):
        return self.chain

    def get_sender_name(self):
        return NAMES.get(self.uid, "")

    def get_extra(self, k=None, default=None):
        return self._extra if k is None else self._extra.get(k, default)

    def set_extra(self, k, v):
        self._extra[k] = v

    def get_result(self):
        return self._result

    def set_result(self, r):
        self._result = r

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped


def req():
    return SimpleNamespace(contexts=[{"role": "user", "content": "之前的话"}], system_prompt="人设", prompt="", extra_user_content_parts=[])


def resp(text="", role="assistant"):
    return SimpleNamespace(role=role, completion_text=text, result_chain=None, tools_call_name=[], reasoning_content="", usage=None)


def rc430(reason, err=None):
    return SimpleNamespace(run_end_reason=reason, run_error=err)


RC429 = SimpleNamespace()  # 4.29.4 的 ContextWrapper 没有 run_end_reason


def result(text):
    return MessageEventResult().message(text)


def replay_info(uid, scene="private", peer=None, mid="401", cause="restart"):
    now, peer = time.time(), peer or uid
    return {"cause": cause, "scene": scene, "peer": peer, "uid": uid, "name": NAMES[uid], "role": "",
            "how": "" if scene == "private" else "@ 了你", "lines": [[now - 600, "掉线时第一句"]], "from": now - 3600, "to": now - 60,
            "unit": PICK.unit_key("napcat", scene, peer, uid), "keys": [f"napcat:{mid}"], "mid": mid, "at": now,
            "line_keys": [[f"napcat:{mid}"]]}


PLUGINS = []


async def plugin(ctx, conf=None):
    DATA[0] = Path(TMP.name) / f"p{len(PLUGINS)}"
    p = MAIN.FatfishCatchup(ctx, config=dict(conf or {}))
    await p.initialize()
    PLUGINS.append(p)
    return p


def logs_since(mark):
    return "\n".join(m for _, m in LOG[mark:])


async def ask_turn(p, ev, r=None):
    """一条找它的消息走到模型那一步：收到 → 回话请求（记「正在等模型回」）→ agent 开跑"""
    await p.on_message(ev)
    await p.on_llm_req(ev, r or req())
    await p.on_agent_begin(ev, None)


async def main():
    print("\n[A 4.29.4 接口报错：只有发送前认文字这一路]")
    p = await plugin(Ctx())
    m = len(LOG)
    ev = Ev("10001", text="FAILNOW 帮我查天气")
    await ask_turn(p, ev)
    eid = MAIN.eid_of(ev)
    check(eid in p.tr.asking and p._busy.busy(ev.unified_msg_origin), "进了模型：记「正在等模型回」、这个会话正在回")
    ev.set_result(result("LLM 响应错误: Insufficient Balance"))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    t = logs_since(m)
    check("这一轮模型出错没回上（框架报错）" in t, "日志：这一轮模型出错没回上（e2e 两版都搜这一句）", t[-300:])
    check(len(p.tr.failed) == 1 and p.tr.failed[0]["why"].startswith("框架报错：LLM 响应错误"), "记进「没回上」，原因过了 clip", p.tr.failed)
    check(not p.tr.replied and eid not in p.tr.asking, "发完那一步：发出去的是报错，不算回过他")
    check(not p._busy.busy(ev.unified_msg_origin), "报错那一轮 on_agent_done 不来：认出报错时清掉「正在回」")

    print("\n[B 4.30 接口报错：on_agent_done 记上，后面几路不重复]")
    p = await plugin(ctx430())
    m = len(LOG)
    ev = Ev("10002", text="FAILNOW 订个闹钟")
    await ask_turn(p, ev)
    await p.on_agent_done(ev, rc430("error", "ProviderError: 402 Insufficient Balance"), resp("x", role="err"))
    ev.set_result(result("LLM response error: 402 Insufficient Balance"))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    t = logs_since(m)
    check(t.count("这一轮模型出错没回上") == 1 and "（模型报错）" in t, "on_agent_done（run_end_reason=error）记上；发送前不再记一遍：只有一行", t[-400:])
    check(len(p.tr.failed) == 1 and p.tr.failed[0]["why"].startswith("模型报错：ProviderError"), "原因用 run_error", p.tr.failed)
    check(not p.tr.replied, "发出去的是英文报错：不算回过他（以前认不出，记成回过了）")
    check(not p._busy.busy(ev.unified_msg_origin), "on_agent_done：清掉「正在回」")
    ev = Ev("10003", text="FAILNOW 再问一次")
    await ask_turn(p, ev)
    await p.on_agent_done(ev, rc430("error", "ProviderError: 402"), resp("x", role="err"))
    ev.set_result(result("（系统提示）刚才没接上，稍后再试"))  # 活人感的兜底把报错换成了一句系统提示
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    check(not p.tr.replied and len(p.tr.failed) == 2, "4.30 报错那一轮、发出去的是活人感换上的系统提示：也不算回过他（这一轮记成了没回上）",
          (p.tr.replied, len(p.tr.failed)))

    print("\n[C 4.29.4 runner 抛异常：on_llm_response + on_agent_done 都来，只记一次]")
    p = await plugin(Ctx())
    m = len(LOG)
    ev = Ev("10003", text="帮我算一下")
    await ask_turn(p, ev)
    err = resp("Error occurred during AI execution.\nError Type: KeyError\nError Message: 'x'", role="err")
    await p.on_llm_resp(ev, err)
    await p.on_agent_done(ev, RC429, err)
    ev.set_result(result(err.completion_text))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    t = logs_since(m)
    check(t.count("这一轮模型出错没回上") == 1 and len(p.tr.failed) == 1 and not p.tr.replied, "只记一次、日志一行、不算回过他", t[-400:])

    print("\n[D 人格自定义的报错文案 / 英文报错；on_agent_done 说回上了的不误判]")
    p = await plugin(Ctx())
    custom = "呜呜我脑子短路了，等会儿再来找我"
    ev = Ev("10004", text="FAILNOW 在吗", extra={"persona_custom_error_message": custom})
    await ask_turn(p, ev)
    ev.set_result(result(custom))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    check(len(p.tr.failed) == 1 and p.tr.failed[0]["why"] == "框架报错（人格自定义的报错文案）" and not p.tr.replied,
          "4.29.4 人格自定义的报错文案：认成没回上（以前当成回过了）", p.tr.failed)
    ev = Ev("10005", text="FAILNOW hi")
    await ask_turn(p, ev)
    ev.set_result(result("LLM response error: Insufficient Balance"))
    await p.on_decorate_first(ev)
    check(len(p.tr.failed) == 2, "英文「LLM response error:」：认成没回上")
    ev = Ev("10006", text="你在吗", extra={"persona_custom_error_message": "……"})
    await ask_turn(p, ev)
    await p.on_llm_resp(ev, resp("……"))
    await p.on_agent_done(ev, RC429, resp("……"))
    ev.set_result(result("……"))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    check(len(p.tr.failed) == 2 and PICK.unit_key("napcat", "private", "10006", "10006") in p.tr.replied,
          "人格的报错文案恰好跟正常回话一样（「……」）、on_agent_done 说回上了：不误判，记成回过他了")
    check(not p._busy.busy(ev.unified_msg_origin), "正常回完：on_agent_done 清掉「正在回」")
    ev = Ev("10007", text="今天怎么样")
    await ask_turn(p, ev)
    await p.on_llm_resp(ev, resp("RateLimitError 是一种限流报错"))
    await p.on_agent_done(ev, RC429, resp("RateLimitError 是一种限流报错"))
    ev.set_result(result("RateLimitError 是一种限流报错"))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    check(len(p.tr.failed) == 2 and PICK.unit_key("napcat", "private", "10007", "10007") in p.tr.replied, "正常回话讲到 RateLimitError：不算报错")

    print("\n[E 什么都没说：4.30 有意不回；4.29.4 等超时；补回那一轮两版都不记失败]")
    p = await plugin(ctx430())
    m = len(LOG)
    ev = Ev("10001", text="嗯")
    await ask_turn(p, ev)
    await p.on_llm_resp(ev, resp(""))
    await p.on_agent_done(ev, rc430("completed"), resp(""))
    p._settle(time.time() + 300)
    check(MAIN.eid_of(ev) not in p.tr.asking and not p.tr.failed and "没回上" not in logs_since(m),
          "4.30 completed 但什么都没说 → 有意不回：不记失败、不打「没回上」")
    p = await plugin(Ctx())
    ev = Ev("10001", text="嗯")
    await ask_turn(p, ev)
    await p.on_llm_resp(ev, resp(""))
    await p.on_agent_done(ev, RC429, resp(""))
    check(MAIN.eid_of(ev) in p.tr.asking and p.tr.asking[MAIN.eid_of(ev)].get("empty"), "4.29.4 completed 空的：先记着（分不清有意不回）")
    m = len(LOG)
    p._settle(time.time() + 300)
    check(len(p.tr.failed) == 1 and p.tr.failed[0]["why"] == "模型什么都没回" and "这一轮没回上：模型什么都没回" in logs_since(m),
          "4.29.4：超时了也没人替它发 → 照旧算没回上（老判断不变）", logs_since(m)[-200:])
    for label, c in (("4.29.4", Ctx()), ("4.30", ctx430())):
        p = await plugin(c)
        ev = Ev("10002", text="掉线时第一句", extra={MAIN.EXTRA: replay_info("10002")})
        await p.on_llm_req(ev, req())
        check(p.tr.asking.get(MAIN.eid_of(ev), {}).get("replay") == "restart", f"{label} 补回那一轮：记「正在等模型回」时标上是补回")
        await p.on_llm_resp(ev, resp(""))
        await p.on_agent_done(ev, RC429 if label == "4.29.4" else rc430("completed"), resp(""))
        p._settle(time.time() + 300)
        check(MAIN.eid_of(ev) not in p.tr.asking and not p.tr.failed, f"{label} 补回那一轮空回：有意不回，不记失败")
    p = await plugin(Ctx())
    ev = Ev("10003", text="掉线时第一句", extra={MAIN.EXTRA: replay_info("10003", mid="402")})
    await p.on_llm_req(ev, req())
    await p.on_llm_resp(ev, resp(""))
    p._settle(time.time() + 300)
    check(MAIN.eid_of(ev) not in p.tr.asking and not p.tr.failed, "补回那一轮空回、on_agent_done 没来：超时那一步照样不记失败")
    ev = Ev("10004", text="停一下")
    await ask_turn(p, ev)
    await p.on_llm_resp(ev, resp("Output stopped."))
    await p.on_agent_done(ev, RC429, resp("Output stopped."))
    r = p.tr.asking.get(MAIN.eid_of(ev)) or {}
    p._settle(time.time() + 300)
    check(r and not r.get("empty") and not p.tr.failed, "被叫停（Output stopped.）：不算回上、也不算「什么都没回」")

    print("\n[F 「模型出错没回上的也补」关着：不记、日志一个字都没有]")
    for label, c in (("4.29.4", Ctx()), ("4.30", ctx430())):
        p = await plugin(c, {"model_fail": False})
        m = len(LOG)
        ev = Ev("10005", text="FAILNOW 在吗")
        await ask_turn(p, ev)
        if label == "4.30":
            await p.on_agent_done(ev, rc430("error", "ProviderError"), resp("x", role="err"))
        ev.set_result(result("LLM 响应错误: Insufficient Balance"))
        await p.on_decorate_first(ev)
        await p.after_sent(ev)
        t = logs_since(m)
        check(not p.tr.failed and "没回上" not in t and MAIN.eid_of(ev) not in p.tr.asking, f"{label}：不记、不打日志", t[-300:])

    print("\n[G 回上了 → 这个会话好了；流式那一轮在 on_agent_done 记「回过他了」]")
    p = await plugin(Ctx())
    ev = Ev("10003", scene="group", gid="7001", text="FAILNOW 帮我查一下", at_me=True)
    await ask_turn(p, ev)
    ev.set_result(result("LLM 响应错误: Insufficient Balance"))
    await p.on_decorate_first(ev)
    m = len(LOG)
    ev2 = Ev("10002", scene="group", gid="7001", text="我也问一句", at_me=True)
    await ask_turn(p, ev2)
    await p.on_llm_resp(ev2, resp("好的"))
    await p.on_agent_done(ev2, RC429, resp("好的"))
    t = logs_since(m)
    check(t.count("回上了一句") == 1 and ev.unified_msg_origin in p._sess_tasks, "这个群回上了一句 → 排着补这个群没回上的（on_llm_response、on_agent_done 都来也只排一次）", t[-300:])
    check("7001" not in t and "群#" in t, "日志里的会话打了码", t[-200:])
    sctx = ctx430(conf={"provider_settings": {"streaming_response": True}})
    m0 = len(LOG)
    p = await plugin(sctx)
    check("开着「流式输出」：补回那一轮按非流式发" in logs_since(m0) and p.caps.get("streaming"), "开机发现开着流式：写一行日志", logs_since(m0)[-300:])
    m = len(LOG)
    for uid in ("10008", "10008", "10009"):
        ev = Ev(uid, text="流式那一轮")
        await ask_turn(p, ev)
        await p.on_llm_resp(ev, resp("好的"))
        await p.on_agent_done(ev, rc430("completed"), resp("好的"))
        check(PICK.unit_key("napcat", "private", uid, uid) in p.tr.replied and MAIN.eid_of(ev) not in p.tr.asking,
              f"流式那一轮（人#{uid[-2:]}）：发完那一步不来，在 on_agent_done 记了「回过他了」")
    t = logs_since(m)
    check(t.count("这一轮是流式输出") == 2 and "10008" not in t and "10009" not in t, "日志每个会话每天只说一次、UMO 打码", t[-400:])
    ev = Ev("10010", text="非流式", extra={"enable_streaming": False})
    await ask_turn(p, ev)
    await p.on_agent_done(ev, rc430("completed"), resp("好的"))
    check(PICK.unit_key("napcat", "private", "10010", "10010") not in p.tr.replied, "这一轮关了流式：照旧等发完那一步记")

    print("\n[H 4.29.4 WebUI 按会话关了本插件：钩子都不跑]")
    p = await plugin(Ctx())
    off = "napcat:FriendMessage:10011"
    SP.data[(off, "session_plugin_config")] = {off: {"disabled_plugins": [NAME]}}
    m = len(LOG)
    ev = Ev("10011", text="FAILNOW 在吗")
    await p.on_message(ev)
    r0 = req()
    await p.on_llm_req(ev, r0)
    ev.set_result(result("LLM 响应错误: x"))
    await p.on_decorate_first(ev)
    await p.after_sent(ev)
    check(MAIN.eid_of(ev) not in p.tr.asking and not p.tr.failed and not p.tr.replied and "没回上" not in logs_since(m),
          "这个会话关了本插件：不记「正在等模型回」、不记没回上、不记回过他")
    ev = Ev("10011", text="掉线时第一句", extra={MAIN.EXTRA: replay_info("10011")})
    r0 = req()
    await p.on_llm_req(ev, r0)
    check(not r0.extra_user_content_parts, "这个会话关了本插件：不往请求里加东西")

    print("\n[I 交出去之前：会话开关、关流式]")
    now = time.time()

    class Bot:
        def __init__(self):
            self.calls = []

        async def call_action(self, action, **params):
            self.calls.append((action, dict(params)))
            if action == "get_login_info":
                return {"user_id": int(SELF), "nickname": "测试鱼"}
            if action == "get_recent_contact":
                return [{"chatType": 2, "peerUin": "7001", "msgTime": time.time()}, {"chatType": 2, "peerUin": "7002", "msgTime": time.time()}]
            return {"messages": []}

    class Plat:
        def __init__(self):
            self.bot, self.committed = Bot(), []

        def meta(self):
            return SimpleNamespace(name="aiocqhttp", id="napcat")

        async def convert_message(self, e):
            return SimpleNamespace(payload=e.payload)

        def create_event(self, abm):
            pl = abm.payload
            scene = "group" if pl["message_type"] == "group" else "private"
            return Ev(str(pl["user_id"]), scene=scene, gid=str(pl.get("group_id") or ""), text=pl["raw_message"], mid=str(pl["message_id"]))

        def commit_event(self, e):
            self.committed.append(e)

    def unit(gid, uid, mid):
        return {"pid": "napcat", "scene": "group", "peer": gid, "uid": uid, "name": NAMES[uid], "role": "member", "how": "@ 了你",
                "self_id": SELF, "first": now - 600, "last": now - 600, "key": PICK.unit_key("napcat", "group", gid, uid),
                "lines": [{"t": now - 600, "text": "掉线时找你", "mid": mid, "keys": [f"napcat:{mid}"]}]}

    c = ctx430(per={"napcat:GroupMessage:7001": {"disabled_plugins": [NAME]}})
    plat = Plat()
    c.platform_manager.platform_insts = [plat]
    p = await plugin(c)
    sk = {}
    got = await p._dispatch("restart", unit("7001", "10005", "501"), now - 3600, now, skipped=sk)
    check(got is None and not plat.committed and sk == {CAPS.GATE_OFF: 1} and p.tr.tries("napcat:501") == 0,
          "这个群关了掉线补回：不交出去、记进「没补」（按条数）、不记「补过」", (got, sk, len(plat.committed)))
    got = await p._dispatch("restart", unit("7002", "10005", "502"), now - 3600, now, skipped=sk)
    ev = plat.committed[-1] if plat.committed else None
    # B4（catchup-01 ②）：交出去只占位，进了模型才记「补过」（B3 这一条原来断言的是交出去就记 —— 正是这一批要修的 P0）
    check(got and ev is not None and ev.get_extra("enable_streaming") is False and ev.get_extra(MAIN.EXTRA)
          and p.tr.tries("napcat:502") == 0 and p.tr.holder("napcat:502"),
          "别的群：关了这一轮的流式再交出去（enable_streaming=False）；交出去只占位、还不算补过（B4）", (got, ev and ev._extra))
    if ev is not None:
        await p.on_llm_req(ev, req())
    check(p.tr.tries("napcat:502") == 1, "进了模型（on_llm_request 看到补回标记）：才记「补过」一次", p.tr.done)
    c.per["napcat:GroupMessage:7003"] = {"provider_settings": {"enable": False}}
    sk = {}
    await p._dispatch("model", unit("7003", "10006", "503"), now - 3600, now, skipped=sk)
    check(sk == {CAPS.GATE_AI: 1}, "这个群关了 AI：不补（「这个会话关了 AI」）", sk)
    m = len(LOG)
    n, line, rec = await p._run("manual", now - 3600, now)
    hist = [x[1].get("group_id") for x in plat.bot.calls if x[0] == "get_group_msg_history"]
    check(7001 not in hist and 7002 in hist, "_run：关了掉线补回的群，聊天记录都不翻", plat.bot.calls)
    check(rec and any(x.get("what") == CAPS.GATE_OFF and x.get("peer") == "7001" for x in rec.get("notes") or [])
          and CAPS.GATE_OFF in line and "7001" not in line, "没补的原因写进这一次的记录（打码）", line)

    print("\n[J 注入：只用临时段；拿不到就这一轮不加]")
    p = await plugin(Ctx())
    ev = Ev("10007", text="掉线时第一句", extra={MAIN.EXTRA: replay_info("10007", mid="601")})
    r0 = req()
    before = (copy.deepcopy(r0.contexts), r0.system_prompt, r0.prompt)
    await p.on_llm_req(ev, r0)
    parts = r0.extra_user_content_parts
    check(len(parts) == 1 and parts[0]._no_save and parts[0].text.startswith("# 补回（系统记录，不是谁说的话）"),
          "补回那一轮：加了一段临时段（第一行照旧是「# 补回（系统记录，不是谁说的话）」）", [getattr(x, "text", "")[:40] for x in parts])
    check((r0.contexts, r0.system_prompt, r0.prompt) == before, "contexts、system_prompt、prompt 一点没变")
    # 先让阿亮之前有一条没回上的（模型报错），再让 TextPart 拿不到
    ev = Ev("10008", text="FAILNOW 之前那句")
    await ask_turn(p, ev)
    ev.set_result(result("LLM 响应错误: x"))
    await p.on_decorate_first(ev)
    saved = MAIN.TextPart
    MAIN.TextPart = None
    try:
        m = len(LOG)
        ev = Ev("10008", text="人呢")
        r1 = req()
        await p.on_message(ev)
        await p.on_llm_req(ev, r1)
        check(not r1.extra_user_content_parts and not p.tr.folding and "并进这一轮" not in logs_since(m) and len(p.tr.failed) == 1,
              "TextPart 拿不到：他之前没回上的不并进来、也不占着（照旧等补）")
        ev = Ev("10009", text="掉线时第一句", extra={MAIN.EXTRA: replay_info("10009", mid="602")})
        r2 = req()
        await p.on_llm_req(ev, r2)
        check(not r2.extra_user_content_parts and r2.system_prompt == "人设" and MAIN.eid_of(ev) in p.tr.asking,
              "TextPart 拿不到：补回那一轮什么都不加（不退回 system_prompt），照样记「正在等模型回」")
    finally:
        MAIN.TextPart = saved

    print("\n[K 开机：能力检测]")
    p = await plugin(Ctx())
    check(p.caps.get("session_switch") == "4.29.4" and p.caps.get("temp_part") and "busy_probe" in p.caps and "fishkit" in p.caps,
          "4.29.4：能力存进 self.caps（fk.host_caps + 本插件的几行）", p.caps)
    p2 = await plugin(ctx430())
    check(p2.caps.get("session_switch") == "4.30" and str(p2.caps.get("busy_probe")).startswith("4.30"), "4.30：会话开关、正在回都走 4.30 那一路", p2.caps)
    rows = {r["id"]: r for r in p.caps_rows()}
    check({"caps.temp_part", "caps.busy", "caps.errors", "caps.session", "caps.web", "caps.meta"} <= set(rows), "能力行：临时段、正在回、报错识别、会话开关、面板、元事件", list(rows))
    b = p2._busy_now("napcat:FriendMessage:10001")
    check(b["state"] == CAPS.IDLE and b["how"].startswith("4.30"), "「正在回」：4.30 主 runtime 说闲 → 闲", b)
    p2.context.agent._runtimes["astrbot"].active["napcat:FriendMessage:10001"] = object()
    check(p2._busy_now("napcat:FriendMessage:10001")["state"] == CAPS.BUSY, "主 runtime 有正在跑的一轮 → 忙")
    p3 = await plugin(Ctx())
    check(p3._busy_now("napcat:FriendMessage:10001")["state"] == CAPS.UNKNOWN and not p3.caps.get("busy_probe"),
          "两条都拿不到（这里没有 AstrBot 的 follow_up 模块）→ 不知道（= 当正在回）")
    t = "\n".join(m for _, m in LOG)
    check("查不到「这个会话是不是正在回」" in t, "两条都拿不到：开机写一行提醒")
    raw = [x for x in re.findall(r"\d{5,}", t)]
    leaked = [u for u in NAMES if u in t] + [nm for nm in NAMES.values() if nm in t]
    check(not raw and not leaked and "[号]" not in t, "整个过程的日志里没有号码、没有全名（都在拼字之前打了码）", (raw[:3], leaked[:3]))

    for q in PLUGINS:
        await q.terminate()


asyncio.run(main())
TMP.cleanup()
ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

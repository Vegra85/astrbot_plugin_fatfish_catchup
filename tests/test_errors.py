#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""报错识别分版本 + 4.30 兼容 + 流式降级 + 会话开关 + 「正在回」的探测（B3）的单测（不用装 AstrBot）：
python tests/test_errors.py [插件目录 默认上一层]

  A 认「发出来的是报错」（core/errs.py reply_error）：_llm_error_code、人格自定义报错文案、「LLM 响应错误：」「LLM response error:」、
    本插件补充的开头（AstrBot 请求失败 / Traceback / 异常名后面紧跟「:」或换行）都认；「RateLimitError 是一种…」、正常回话不认
  B 记进「没回上」的原因过 fk.clip（长数字打掉、截短）；人格文案不当原因写
  C on_llm_response → 记账动作（resp_action）：role=err → 没回上；有内容 → 这个会话好了；空 → 先记着；「Output stopped.」→ 不动
  D on_agent_done → 记账动作（fk.agent_outcome + turn_action）：4.30 error → 没回上、completed 空 → 有意不回（不记）、
    completed 有内容 → 这个会话好了；4.29 role=err → 没回上、completed 空 → 先记着（老判断）；补回那一轮空回两版都不记失败
  E 流式降级：fk.force_non_streaming 在假事件上设了 enable_streaming=False、别人先设过的不抢；设上以后这一轮不算流式
  F 会话开关（core/caps.py session_gate / fk.hook_allows）：假配置 / 假 sp 分别覆盖 disabled_plugins、id_blacklist、
    provider_settings.enable、session_plugin_config（还有 plugin_set、白名单、停用）；读不到当开着
  G 「正在回」的解读：假的 agent._runtimes（有 / 没有 active_turn、基类默认实现、出错）、假的 _ACTIVE_AGENT_RUNNERS、
    两样都拿不到 → 不知道 → 不派发；自己的信号（BusyTracker、asking）
  H 注入（add_temp）：加了以后 contexts、system_prompt 不变；TextPart 拿不到时什么都不加
  I 能力行（boot_caps / caps_rows）：两版各走哪一路；拿不到时写退回什么；没有长数字
  J main.py 的几处写法（源码检查）：不碰 req.contexts / system_prompt；交出去之前先过会话开关、关流式；记账的钩子开头问 hook_allows
测试里的号码、名字都是编的（5 位以内的数，「阿木」这类）。
"""

import asyncio
import copy
import importlib
import re
import sys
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
sys.path.insert(0, str(ROOT))
FKW = importlib.import_module("core.fk")
fk = FKW.fk
E = importlib.import_module("core.errs")
C = importlib.import_module("core.caps")
RES = []
PLUGIN = "astrbot_plugin_fatfish_catchup"


def check(cond, msg, why=""):
    RES.append((bool(cond), msg))
    print(("  [过]   " if cond else "  [没过] ") + msg + ("" if cond or not why else f"\n           {str(why)[:700]}"))
    return bool(cond)


def run(coro):
    return asyncio.run(coro)


UMO_A = "napcat:FriendMessage:10001"
LONG = "7" * 9  # 像号码的长数字（源码里不写 6 位以上的连续数字）
UMO_G = "napcat:GroupMessage:7001"


# ───────── 假的 AstrBot 东西（fishkit 按类名认组件）─────────
class Plain:
    def __init__(self, text=""):
        self.text = text


class Image:
    def __init__(self, url=""):
        self.url = url


class Res:
    def __init__(self, chain, typ=None):
        self.chain = chain
        self.type = typ


class Ev:
    def __init__(self, text=None, extra=None, umo=UMO_A, chain=None, typ=None):
        self._extra = dict(extra or {})
        if chain is None and text is not None:
            chain = [Plain(text)]
        self._res = Res(chain, typ) if chain is not None else None
        self.unified_msg_origin = umo
        self.platform_meta = SimpleNamespace(support_streaming_message=False)

    def get_extra(self, k, default=None):
        return self._extra.get(k, default)

    def set_extra(self, k, v):
        self._extra[k] = v

    def get_result(self):
        return self._res


def resp(text="", role="assistant", chain=None, tools=None):
    return SimpleNamespace(role=role, completion_text=text, result_chain=SimpleNamespace(chain=chain) if chain else None,
                           tools_call_name=tools or [], reasoning_content="")


print("\n[A 认「发出来的是报错」：fk.error_reply_reason 先认，再看本插件补充的开头]")
check(E.reply_error(Ev("好的，明天晴", extra={"_llm_error_code": "noProvider"})).startswith("error_code:"),
      "4.30 的 _llm_error_code：字看着再正常也算报错（请求前就失败的那几种）")
custom = "呜呜我脑子短路了，等会儿再来找我"
check(E.reply_error(Ev(custom, extra={"persona_custom_error_message": custom})) == "persona_custom_error",
      "人格自定义的报错文案（整句一样）：算报错（以前认不出，被记成回过了）")
check(not E.reply_error(Ev("呜呜我脑子短路了，不过明天晴", extra={"persona_custom_error_message": custom})),
      "跟人格的报错文案不是整句一样：不算")
check(E.reply_error(Ev("LLM 响应错误: Insufficient Balance")).startswith("core_error:"), "「LLM 响应错误: 」开头（4.29.4 的报错）：算")
check(E.reply_error(Ev("LLM 响应错误：Insufficient Balance")).startswith("core_error:"), "全角冒号「LLM 响应错误：」：算")
check(E.reply_error(Ev("LLM response error: Insufficient Balance")).startswith("core_error:"),
      "「LLM response error:」（4.30 系统语言切成英文）：算（以前认不出）")
check(E.reply_error(Ev("LLM response error : x")).startswith("extra:"), "冒号前多个空格的英文写法：本插件补充的开头兜住")
check(E.reply_error(Ev("RateLimitError: Error code: 429")).startswith("extra:"), "「RateLimitError: …」：算报错")
check(E.reply_error(Ev("openai.RateLimitError: Error code: 429")).startswith("extra:"), "带模块名的「openai.RateLimitError: …」：算")
check(E.reply_error(Ev("APIConnectionError\nConnection error.")).startswith("extra:"), "异常名后面紧跟换行：算")
check(not E.reply_error(Ev("RateLimitError 是一种限流报错，等一会儿再试就好")), "「RateLimitError 是一种…」（正常回话讲这个词）：不算")
check(not E.reply_error(Ev("RateLimitError")), "只有一个异常名、后面什么都没有：不算（要紧跟「:」或换行）")
check(not E.reply_error(Ev("刚才遇到了 RateLimitError: 稍等")), "不在开头：不算")
check(E.reply_error(Ev("AstrBot 请求失败。\n错误类型: X")).startswith("extra:"), "「AstrBot 请求失败」开头：算（老规矩没丢）")
check(E.reply_error(Ev("Traceback (most recent call last):\n  File ...")).startswith("extra:"), "Traceback 开头：算")
check(E.reply_error(Ev("Error occurred while processing agent: boom")), "「Error occurred while processing agent」：算（老规矩没丢）")
check(E.reply_error(Ev("Error occurred during AI execution.\nError Type: X")), "「Error occurred during AI execution.」：算")
check(not E.reply_error(Ev("好的，明天晴，记得带伞")), "正常回话：不算")
check(not E.reply_error(Ev(chain=[])) and not E.reply_error(Ev()), "没有结果 / 结果是空的：不算")
check(E.reply_error(Ev(chain=[Plain("x")], typ="chatui_error")) == "chatui_error", "webchat 的报错卡片：算")
check(E.reply_error(Ev("好的"), "LLM response error: x") and not E.reply_error(Ev("LLM 响应错误: x"), "好的"),
      "给了 text 就按给的字认（发完那一步用）")
check(E.extra_head("  rateLimitError: x") and not E.extra_head("RateLimitErrors: x"), "大小写不敏感；名字后面多一个字母不算")

print("\n[B 记进「没回上」的原因：过 fk.clip（长数字打掉、截短）]")
w = E.why_of("core_error:LLM 响应错误:", "LLM 响应错误: user " + LONG + " Insufficient Balance " + "x" * 200)
check(w.startswith("框架报错：") and "[号]" in w and not fk.find_raw_ids(w) and len(w) < 90, "框架报错：长数字打掉、截到 60 字", w)
check(E.why_of("persona_custom_error", custom) == "框架报错（人格自定义的报错文案）", "人格自定义的报错文案：只写是哪一种，不抄台词")
check(E.why_of("error_code:noProvider", "Error occurred during AI execution.").startswith("框架报错（noProvider）："), "带 _llm_error_code 的写上代码")
m = E.model_why("Error occurred during AI execution.\nError Type: RateLimitError\nError Message: " + LONG)
check(m.startswith("模型报错：") and "\n" not in m and not fk.find_raw_ids(m), "模型报错：压成一行、长数字打掉", m)
check(E.model_why("") == "模型报错", "没有原因：只写「模型报错」")

print("\n[C on_llm_response → 记账动作]")
a, why = E.resp_action(resp("Error occurred during AI execution.\nError Type: X", role="err"))
check(a == E.FAIL and why.startswith("模型报错："), "role=err（4.29.4 runner 抛异常）：没回上", (a, why))
check(E.resp_action(resp("收到"))[0] == E.OK, "有内容：这个会话好了")
check(E.resp_action(resp(""))[0] == E.EMPTY, "空的：先记「什么都没回」（完成了没有交给 on_agent_done 定）")
check(E.resp_action(resp("Output stopped."))[0] == E.NONE, "「Output stopped.」（被叫停）：不动（以前当成回上了）")
check(E.resp_action(resp("", chain=[Image("x")]))[0] == E.OK, "只有图（结果链）：算有内容")
check(E.resp_action(resp("", tools=["search"]))[0] == E.OK, "工具调用：算有内容")
check(E.resp_action(resp("<think>嗯……</think>"))[0] == E.EMPTY, "只有 <think>：算空的")

print("\n[D on_agent_done → 记账动作：4.30 看 run_end_reason，4.29 看 role]")
rc430 = lambda reason, err=None: SimpleNamespace(run_end_reason=reason, run_error=err)  # noqa: E731
rc429 = SimpleNamespace()  # 4.29.4 的 ContextWrapper 没有 run_end_reason


def act(rc, r, replay=False, ev=None):
    out = fk.agent_outcome(rc, r, ev)
    return E.turn_action(out, replay=replay, content=E.has_content(r), has_resp=r is not None), out


a, out = act(rc430("error", "ProviderError: 402 Insufficient Balance " + LONG), resp("LLM 响应错误", role="err"))
check(a == E.FAIL and out["how"] == "4.30", "4.30 error → 没回上", out)
check(E.agent_why(out).startswith("模型报错：ProviderError") and not fk.find_raw_ids(E.agent_why(out)), "原因用 run_error（过 clip）", E.agent_why(out))
check(act(rc430("error", "boom"), None)[0] == E.FAIL, "4.30 error、拿不到回复（runner 抛异常）：照样没回上")
check(act(rc430("completed"), resp(""))[0] == E.DROP, "4.30 completed 但什么都没说 → 有意不回：不记失败")
check(act(rc430("completed"), resp("好的"))[0] == E.OK, "4.30 completed 有内容 → 这个会话好了")
check(act(rc430("completed"), None)[0] == E.NONE, "4.30 completed 但拿不到回复：不动（不知道）")
check(act(rc430("cancelled"), resp("Output stopped."))[0] == E.CANCEL, "4.30 cancelled → 被叫停")
check(act(rc430("max_steps"), resp("查到了"))[0] == E.OK and act(rc430("max_steps"), resp(""))[0] == E.EMPTY,
      "4.30 max_steps：有内容算好了；什么都没说先记着（不是有意不回）")
a, out = act(rc429, resp("Error occurred during AI execution.\nError Type: X", role="err"))
check(a == E.FAIL and out["how"] == "4.29", "4.29 role=err → 没回上", out)
check(act(rc429, resp(""))[0] == E.EMPTY, "4.29 completed 空的（不是补回那一轮）：先记着，照旧等超时再看（分不清有意不回）")
check(act(rc429, resp("好的"))[0] == E.OK, "4.29 completed 有内容 → 这个会话好了")
check(act(rc429, resp("Output stopped."))[0] == E.CANCEL, "4.29「Output stopped.」→ 被叫停")
check(act(rc429, resp(""), ev=Ev(extra={"agent_user_aborted": True}))[0] == E.CANCEL, "4.29 agent_user_aborted → 被叫停")
check(act(rc429, None)[0] == E.NONE, "4.29 拿不到回复：不动")
check(act(rc429, resp(""), replay=True)[0] == E.DROP and act(rc430("completed"), resp(""), replay=True)[0] == E.DROP,
      "补回那一轮（带 EXTRA）空回：两版都当有意不回、不记失败")
check(act(rc429, resp("LLM 响应错误: x"))[0] == E.EMPTY, "正文就是 AstrBot 的报错开头：不算有内容")
check(E.turn_action(None) == E.NONE and E.turn_action({"reason": "weird"}) == E.NONE, "认不出的结果：不动")

print("\n[E 流式降级：补回那一轮不走流式]")


class Ctx:
    def __init__(self, conf=None, per=None, agent=None):
        self.conf, self.per = dict(conf or {}), dict(per or {})
        if agent is not None:
            self.agent = agent
        self.fail = False

    def get_config(self, umo=None):
        if self.fail:
            raise RuntimeError("读不了")
        c = copy.deepcopy(self.conf)
        if umo and umo in self.per:
            c.update(copy.deepcopy(self.per[umo]))
        return c


stream_ctx = Ctx({"provider_settings": {"streaming_response": True}})
ev = Ev("x")
check(fk.turn_streaming(stream_ctx, ev), "开着流式、QQ 不支持流式（默认「实时分段回复」）：这一轮算流式")
check(fk.force_non_streaming(ev) and ev.get_extra("enable_streaming") is False, "force_non_streaming：在假事件上设了 enable_streaming=False")
check(not fk.turn_streaming(stream_ctx, ev), "设上以后这一轮不算流式（@ 人、「这期间回过就不发」照常在发送前钩子里做）")
ev2 = Ev("x", extra={"enable_streaming": True})
check(not fk.force_non_streaming(ev2) and ev2.get_extra("enable_streaming") is True, "别的插件先设过的不抢")
check(not fk.turn_streaming(Ctx({"provider_settings": {"streaming_response": True, "unsupported_streaming_strategy": "turn_off"}}), Ev("x")),
      "「不支持流式的平台」选了关闭：不算流式")

print("\n[F 会话开关：跟着 AstrBot 自己的开关让路]")


class SP:
    def __init__(self, data=None, fail=False):
        self.data, self.fail = dict(data or {}), fail

    async def get_async(self, scope, scope_id, key, default=None):
        if self.fail:
            raise RuntimeError("库读不了")
        return copy.deepcopy(self.data.get((scope_id, key), default))


def gate(ctx, umo=UMO_G, sp=False):
    return run(C.session_gate(ctx, umo, PLUGIN, sp=sp))


agent = SimpleNamespace(_runtimes={})
check(gate(Ctx(agent=agent)) == (True, ""), "什么都没关：照补")
check(gate(Ctx(per={UMO_G: {"disabled_plugins": [PLUGIN]}}, agent=agent)) == (False, C.GATE_OFF),
      "4.30 会话覆盖 disabled_plugins 有本插件 →「这个会话关了掉线补回」")
check(gate(Ctx(per={UMO_G: {"disabled_plugins": ["别的插件"]}}, agent=agent)) == (True, ""), "关的是别的插件：照补")
check(gate(Ctx(per={UMO_G: {"platform_settings": {"id_blacklist": [UMO_G]}}}, agent=agent)) == (False, C.GATE_BLACK),
      "id_blacklist 有这个会话 →「被 AstrBot 拉黑了」")
check(gate(Ctx(per={UMO_G: {"platform_settings": {"id_blacklist": ["7001"]}}}, agent=agent)) == (False, C.GATE_BLACK),
      "id_blacklist 写的是群号：也认")
check(gate(Ctx(per={UMO_G: {"provider_settings": {"enable": False}}}, agent=agent)) == (False, C.GATE_AI),
      "provider_settings.enable 关了 →「这个会话关了 AI」")
check(gate(Ctx({"plugin_set": ["别的插件"]})) == (False, C.GATE_OFF), "配置档案的 plugin_set 没有本插件：也算关了")
check(gate(Ctx({"plugin_set": ["*"]})) == (True, ""), "plugin_set 是 *：照补")
wl = {"platform_settings": {"enable_id_white_list": True, "id_whitelist": ["napcat:GroupMessage:7002"]}}
check(gate(Ctx(wl)) == (False, C.GATE_WHITE), "开了白名单、这个会话不在里面 →「不在 AstrBot 的白名单里」")
check(gate(Ctx({"platform_settings": {"enable_id_white_list": True, "id_whitelist": ["7001"]}})) == (True, ""), "白名单里有这个群号：照补")
sp_off = SP({(UMO_G, "session_plugin_config"): {UMO_G: {"disabled_plugins": [PLUGIN]}}})
check(gate(Ctx(), sp=sp_off) == (False, C.GATE_OFF), "4.29.4 sp 的 session_plugin_config 关了本插件 →「关了掉线补回」")
check(gate(Ctx(), umo=UMO_A, sp=sp_off) == (True, ""), "别的会话不受影响")
check(gate(Ctx(), sp=SP({(UMO_G, "session_service_config"): {"llm_enabled": False}})) == (False, C.GATE_AI),
      "4.29.4 session_service_config 关了 AI →「关了 AI」")
check(gate(Ctx(), sp=SP({(UMO_G, "session_service_config"): {"session_enabled": False}})) == (False, C.GATE_STOP),
      "4.29.4 整个会话停用了 →「被停用了」")
bad = Ctx()
bad.fail = True
check(gate(bad) == (True, "") and gate(Ctx(), sp=SP(fail=True)) == (True, ""), "配置 / 库读不到：当开着（只有明确关了才不补）")
check(C.gate_reason("这个会话关了 AI", "session_service_config") == C.GATE_AI and C.gate_reason("", "plugin_set") == C.GATE_OFF
      and C.gate_reason("别的什么 " + LONG + " 原因", "x") == "别的什么 [号] 原因", "原因归成四种；认不出的照抄（过 clip）")
check(C.umo_for("napcat", "group", "7001") == UMO_G and C.umo_for("napcat", "private", "10001") == UMO_A, "对话 → UMO")
# 钩子：4.30 AstrBot 自己按会话过滤（直接放行）；4.29.4 查 sp 的 session_plugin_config
check(run(fk.hook_allows(Ctx(agent=agent), "napcat:GroupMessage:7101", PLUGIN, sp=SP(fail=True))), "4.30 钩子：直接放行（不查库）")
sp_h = SP({("napcat:GroupMessage:7102", "session_plugin_config"): {"napcat:GroupMessage:7102": {"disabled_plugins": [PLUGIN]}}})
check(not run(fk.hook_allows(Ctx(), "napcat:GroupMessage:7102", PLUGIN, sp=sp_h)), "4.29.4 钩子：WebUI 按会话关了本插件 → 不跑")
check(run(fk.hook_allows(Ctx(), "napcat:GroupMessage:7103", PLUGIN, sp=sp_h)), "4.29.4 钩子：别的会话照跑")

print("\n[G 「这个会话是不是正在回」：两条内部探测 + 自己的信号；不知道 = 当正在回]")


class AgentRuntime:  # 基类（agent/runtime.py:564）：active_turn 一律返回 None，不支持查
    def active_turn(self, umo):
        return None


class ThirdParty(AgentRuntime):  # 没重写 active_turn 的 runtime
    pass


class MainRT(AgentRuntime):
    def __init__(self, active=None):
        self.active = dict(active or {})

    def active_turn(self, umo):
        return self.active.get(umo)


class BrokenRT(AgentRuntime):
    def active_turn(self, umo):
        raise RuntimeError("坏了")


def ctx430(**rts):
    return Ctx(agent=SimpleNamespace(_runtimes=rts))


turn = object()
check(C.host_busy(ctx430(astrbot=MainRT({UMO_G: turn})), UMO_G, follow_up=False) == (C.BUSY, "4.30:astrbot.active_turn"),
      "4.30：主 runtime 有这个会话正在跑的一轮 → 忙")
st, how = C.host_busy(ctx430(astrbot=MainRT({UMO_G: turn})), UMO_A, follow_up=False)
check(st == C.IDLE and how.startswith("4.30:"), "4.30：别的会话 → 闲", (st, how))
check(C.host_busy(ctx430(astrbot=MainRT(), x=ThirdParty()), UMO_A, follow_up=False)[0] == C.IDLE,
      "4.30：没重写 active_turn 的 runtime 不算数（主 runtime 说闲就是闲）")
check(C.host_busy(ctx430(x=ThirdParty()), UMO_A, follow_up=False)[0] == C.UNKNOWN, "4.30：只有基类默认实现（一律 None）→ 不知道（None 不等于没在回）")
check(C.host_busy(ctx430(b=BrokenRT()), UMO_A, follow_up=False)[0] == C.UNKNOWN, "4.30：active_turn 出错 → 当拿不到")
check(C.host_busy(ctx430(b=BrokenRT(), astrbot=MainRT({UMO_A: turn})), UMO_A, follow_up=False)[0] == C.BUSY, "一个出错、另一个说忙 → 忙")
check(C.host_busy(Ctx(agent=SimpleNamespace()), UMO_A, follow_up=False)[0] == C.UNKNOWN, "4.30：没有 _runtimes（内部结构改了）→ 不知道")
fu = SimpleNamespace(_ACTIVE_AGENT_RUNNERS={UMO_G: object()})
check(C.host_busy(Ctx(), UMO_G, follow_up=fu) == (C.BUSY, "4.29.4:_ACTIVE_AGENT_RUNNERS"), "4.29.4：_ACTIVE_AGENT_RUNNERS 里有 → 忙")
check(C.host_busy(Ctx(), UMO_A, follow_up=fu) == (C.IDLE, "4.29.4:_ACTIVE_AGENT_RUNNERS"), "4.29.4：没有 → 闲")
check(C.host_busy(ctx430(astrbot=MainRT()), UMO_G, follow_up=fu)[1].startswith("4.30"), "两条都有：先信 4.30 那条")
check(C.host_busy(ctx430(x=ThirdParty()), UMO_G, follow_up=fu)[0] == C.BUSY, "4.30 那条答不了：再看 4.29.4 那条")
st, how = C.host_busy(Ctx(), UMO_A, follow_up=False)
check(st == C.UNKNOWN and how, "两样都拿不到 → 不知道（写明原因）", (st, how))
check(C.host_busy(Ctx(), UMO_A, follow_up=SimpleNamespace())[0] == C.UNKNOWN, "4.30 的 follow_up 模块（变量删了）→ 拿不到")
b = C.session_busy(Ctx(), UMO_A, follow_up=False)
check(b["state"] == C.UNKNOWN and not C.may_start(b), "不知道 = 当正在回：不派发", b)
check(C.may_start(C.session_busy(Ctx(), UMO_A, follow_up=SimpleNamespace(_ACTIVE_AGENT_RUNNERS={}))), "确定闲：才派发")
check(not C.may_start(C.session_busy(Ctx(), UMO_G, follow_up=fu)), "正在回：不派发")
bt = fk.BusyTracker(ttl=180)
bt.begin(UMO_A, "e1", now=1000.0)
idle_fu = SimpleNamespace(_ACTIVE_AGENT_RUNNERS={})
b = C.session_busy(Ctx(), UMO_A, tracker=bt, now=1010.0, follow_up=idle_fu)
check(b["state"] == C.BUSY and b["own"] == "agent" and b["host"] == C.IDLE,
      "AstrBot 说闲、自己记的 on_agent_begin 还没 on_agent_done → 忙（AstrBot 登记得比钩子晚）", b)
check(C.session_busy(Ctx(), UMO_A, tracker=bt, now=1300.0, follow_up=idle_fu)["state"] == C.IDLE, "on_agent_done 没来：超过 180 秒算结束")
bt.end(UMO_A, "e1")
check(C.session_busy(Ctx(), UMO_A, tracker=bt, now=1010.0, follow_up=idle_fu)["state"] == C.IDLE, "on_agent_done 来了：清掉")
asking = {"e2": {"umo": UMO_G, "t_req": 1000.0}, "e3": "坏的一条"}
b = C.session_busy(Ctx(), UMO_G, asking=asking, now=1100.0, follow_up=idle_fu)
check(b["state"] == C.BUSY and b["own"] == "asking", "asking 里有这个会话、进了模型还没结果 → 忙", b)
check(C.session_busy(Ctx(), UMO_G, asking=asking, now=1200.0, follow_up=idle_fu)["state"] == C.IDLE, "asking 里的超过 150 秒：交给超时判断，不算忙")
check(C.session_busy(Ctx(), UMO_A, asking=asking, now=1100.0, follow_up=idle_fu)["state"] == C.IDLE, "asking 里是别的会话：不算")
check(C.session_busy(Ctx(), UMO_G, asking=asking, now=1100.0, follow_up=False)["state"] == C.BUSY,
      "AstrBot 那边不知道、自己的信号说忙 → 忙（反正都不派发）")

print("\n[H 注入：只用临时段；拿不到就这一轮不加；永远不碰 contexts / system_prompt]")


class TextPart:
    def __init__(self, text=""):
        self.text = text
        self._no_save = False

    def mark_as_temp(self):
        self._no_save = True
        return self


class BadPart:
    def __init__(self, text=""):
        raise RuntimeError("构造不了")


def fake_req():
    return SimpleNamespace(contexts=[{"role": "user", "content": "之前的话"}], system_prompt="人设",
                           extra_user_content_parts=[], prompt="这一轮")


req = fake_req()
before = (copy.deepcopy(req.contexts), req.system_prompt, req.prompt)
check(C.add_temp(req, "# 补回（系统记录，不是谁说的话）\n- 14:32「在吗」", TextPart) and len(req.extra_user_content_parts) == 1
      and req.extra_user_content_parts[0]._no_save, "加了一段临时段（mark_as_temp：不进对话记录）")
check((req.contexts, req.system_prompt, req.prompt) == before, "注入以后 contexts、system_prompt、prompt 一点没变")
req = fake_req()
check(not C.add_temp(req, "# 补回", None) and req.extra_user_content_parts == [] and req.system_prompt == "人设"
      and req.contexts == before[0], "TextPart 拿不到：什么都不加（不退回 system_prompt）")
check(not C.add_temp(req, "# 补回", BadPart) and req.extra_user_content_parts == [], "TextPart 出错：什么都不加")
check(not C.add_temp(req, "  ", TextPart) and req.extra_user_content_parts == [], "空的：不加")
nreq = SimpleNamespace(contexts=[], system_prompt="")
check(not C.add_temp(nreq, "# 补回", TextPart) and not hasattr(nreq, "extra_user_content_parts"), "请求上没有 extra_user_content_parts：不加、也不新建")

print("\n[I 能力行：两版各走哪一路]")
c430 = C.boot_caps(ctx430(astrbot=MainRT()), {"astrbot": "4.30.0-beta.2", "run_end_reason": True, "agent_service": True},
                   temp_part=True, web=True, streaming=True, follow_up=False)
check(c430["error_path"] == "4.30" and c430["session_switch"] == "4.30" and c430["busy_probe"].startswith("4.30")
      and c430["temp_part"] and c430["web"] and c430["streaming"], "4.30：报错认 run_end_reason、会话开关读会话配置、正在回读 active_turn", c430)
c429 = C.boot_caps(Ctx(), {"astrbot": "4.29.4", "run_end_reason": False, "agent_service": False},
                   temp_part=True, follow_up=SimpleNamespace(_ACTIVE_AGENT_RUNNERS={}))
check(c429["error_path"] == "4.29.4" and c429["session_switch"] == "4.29.4" and c429["busy_probe"].startswith("4.29.4"),
      "4.29.4：报错认文字 + on_agent_done、会话开关读 sp、正在回读 _ACTIVE_AGENT_RUNNERS", c429)
cnone = C.boot_caps(Ctx(), {}, follow_up=False)
rows = {r["id"]: r for r in C.caps_rows(cnone, hooked=False)}
check(cnone["busy_probe"] == "" and not rows["caps.busy"]["ok"] and "当正在回" in rows["caps.busy"]["now"],
      "两条探测都拿不到：能力行写「当正在回、不发起补回」", rows.get("caps.busy"))
check(not rows["caps.temp_part"]["ok"] and "不加事实段" in rows["caps.temp_part"]["now"], "没有临时段：写退回什么")
check(not rows["caps.meta"]["ok"] and not rows["caps.web"]["ok"], "NapCat 元事件没挂上、没有面板接口：标出来")
rows430 = {r["id"]: r for r in C.caps_rows(c430, hooked=True)}
check(not rows430["caps.streaming"]["ok"] and "非流式" in rows430["caps.streaming"]["now"] and rows430["caps.meta"]["ok"],
      "流式开着：写「补回那一轮按非流式发」")
check("caps.meta" not in {r["id"] for r in C.caps_rows(c430)}, "不给 hooked：不写元事件那一行")
allrows = str(C.caps_rows(c430, hooked=True)) + str(C.caps_rows(c429, hooked=False)) + str(C.caps_rows(cnone, hooked=False))
check(not fk.find_raw_ids(allrows), "能力行里没有 5 位以上的数字")

print("\n[J main.py 的几处写法（源码检查）]")
src = (ROOT / "main.py").read_text(encoding="utf-8")
check("req.contexts" not in src and "req.system_prompt" not in src and "inject_facts" not in src,
      "main.py 不碰 req.contexts / system_prompt，也不用 fk.inject_facts（它拿不到临时段时会退回 system_prompt）")
check(".mark_as_temp()" not in src and "caps.add_temp(" in src, "注入一律走 core/caps.py add_temp（TextPart 拿不到这一轮就不加）")
# B4（catchup-01 ②）把交出去拆成 _prep（建事件、会话开关）→ _launch（几道闸、正在回）→ _commit（关流式、占位、commit）：
# 交出去只占位，不再 mark_done（进了模型、on_llm_request 看到补回标记才记「补过」）。B3 这一条原来断言 _dispatch 里先 mark_done 再 commit
mp = re.search(r"\n    async def _prep\(.*?\n    async def ", src, re.S)
mc = re.search(r"\n    def _commit\(.*?\n    async def ", src, re.S)
md = re.search(r"\n    async def _dispatch\(.*?\n    # ─", src, re.S)
prep, body, disp = (mp.group(0) if mp else ""), (mc.group(0) if mc else ""), (md.group(0) if md else "")
i_commit = body.find("p.plat.commit_event(event)")
check(mp and mc and md and "self._session_gate(" in prep and 0 < body.find("fk.force_non_streaming(event)") < i_commit
      and 0 < body.find("self.tr.hold(") < i_commit and "self.tr.mark_done(" not in body + disp + prep
      and "self._prep(" in disp and "self._launch(" in disp,
      "交出去：先过会话开关（_prep）、关流式、只占位再 commit（_commit）；交出去不记「补过」（B4：进了模型才算）")
mq = re.search(r"\n    async def on_llm_req\(.*?(?=\n    @|\n    def |\n    async def |\Z)", src, re.S)
check(mq and "self.tr.mark_done(" in mq.group(0) and "entered(" in mq.group(0), "on_llm_request 看到补回标记才记「补过」（一条只算一次）")
m = re.search(r"\n    async def _run\(.*?\n    def _failed_units", src, re.S)
body = m.group(0) if m else ""
check(m and 0 < body.find("self._session_gate(") < body.find("self._history("), "_run：翻聊天记录之前先按对话粗查一次会话开关")


def hook_body(name):
    mm = re.search(r"\n    async def " + name + r"\(.*?(?=\n    @|\n    def |\n    async def |\Z)", src, re.S)
    return mm.group(0) if mm else ""


for h in ("on_llm_req", "on_llm_resp", "on_agent_done", "on_decorate_first", "on_decorate_late", "after_sent"):
    check("await self._hook_ok(event)" in hook_body(h), f"{h}：开头问 hook_allows（4.29.4 按会话关了本插件就不跑）")
check("@_hook(\"on_agent_done\")" in src and "@_hook(\"on_agent_begin\")" in src, "挂了 on_agent_done / on_agent_begin")
check("ERR_HEAD.match" not in src and "re.compile" not in src and "errs.reply_error(event)" in src,
      "main.py 里不再自己认报错开头（都走 core/errs.py reply_error）")
for f in ("core/errs.py", "core/caps.py", "tests/test_errors.py"):
    t = (ROOT / f).read_text(encoding="utf-8")
    check(not re.search(r"\d{6,}", t), f"{f} 里没有 6 位以上的连续数字")

ok = sum(1 for c, _ in RES if c)
bad = [m for c, m in RES if not c]
print("\n" + "=" * 60 + f"\n  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过"))
for m in bad:
    print("    -", m)
print("=" * 60)
sys.exit(1 if bad else 0)

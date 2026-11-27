# -*- coding: utf-8 -*-
"""认「这一轮模型出错、没回上」+「这一轮怎么结束 → 怎么记账」（B3：catchup-02）。不依赖 AstrBot；fishkit 经 core/fk.py 拿。

两版 AstrBot 认法不一样（统一做法一.5「模型报错怎么认」）：
  4.30：报错不走 on_llm_response，走 on_agent_done：run_context.run_end_reason == "error"（原因在 run_error）。不靠报错文字 ——
        文案跟着系统语言变（「LLM 响应错误: 」/「LLM response error: 」），还可能是人格自定义的。
  4.29.4：接口报错（所有模型都失败）时 on_llm_response、on_agent_done 都不来，AstrBot 把报错当普通消息发出来
        （GENERAL_RESULT —— 所以别加 is_llm_result 的限制）→ 照旧在 on_decorating_result 认要发的字：reply_error 先过
        fk.error_reply_reason（_llm_error_code、人格自定义报错文案、ERROR_HEADS，含「LLM response error:」），
        再看本插件补充的开头 EXTRA_HEAD（AstrBot 请求失败 / 处理失败、Traceback、异常名后面紧跟「:」或换行）。
        on_agent_done 在 4.29.4 上只兜 runner 抛异常（role=err）这一路；那一路的 on_llm_response 是 on_agent_done 里顺带发的。
几路信号记同一轮（on_llm_response / on_agent_done / 发送前 / 发完 / 超时）：tr.fail / tr.drop / tr.ok 都把 asking 里这一轮弹掉
（键是 B2 的事件 id：eid_of），第二路再来就是空操作 —— 不重复记、不重复打日志。

记账动作（turn_action / resp_action 的返回值）：
  FAIL    没回上：记下来，等这个会话回上了一句再补
  DROP    有结果了、不算没回上：4.30 完成了但什么都没说（有意不回）；补回那一轮空回（两版都这样：B7 给了「之后群里的几句」以后，
          模型可能看了决定不回）
  OK      这个会话回上了一句 = 它好了（这个会话之前没回上的去补）
  EMPTY   先记「什么都没回」，ASK_TIMEOUT 以后再看有没有别人替它发出去（4.29.4 没有 run_end_reason，分不清有意不回还是坏了：老判断）
  CANCEL  被叫停（/stop、关机打断）：不算「什么都没回」；这一轮照旧等超时（关机时还在 asking 里 = 下次开机当成被打断的照补）
  NONE    不知道 / 不动

报错分类（B6：catchup-07，classify）：没回上的那条记下 cls —— 全局故障（global：超时、连不上、429、5xx、401/402/403、余额不足 / 欠费、
「All chat models failed」「All available chat models are unavailable」）修好以后，任何一个会话回上了一句就跨会话补；
这个会话自己的问题（session：内容审核、上下文太长、400 / invalid request）和认不出的（unknown，按 session 算）照旧只等它自己的会话回上。
文字优先用 4.30 的 run_error（main.py on_agent_done 取原文，不用截过的）；人格自定义的报错文案说不出是什么错 → unknown。
"""

import re

from .fk import fk

FAIL, DROP, OK, EMPTY, CANCEL, NONE = "fail", "drop", "ok", "empty", "cancel", ""
CLS_GLOBAL, CLS_SESSION, CLS_UNKNOWN = "global", "session", "unknown"

# 先认「这个会话自己的问题」里最具体的两种：内容审核、上下文太长（被包在「All chat models failed: …」里也算这个会话的）。
# GLM 的审核码 1301 / 1302、千帆的审核码（3360 后面跟 03）写成 3360{2}3：源码里不放 6 位以上的连续数字
_SESSION_FIRST = re.compile(
    r"content[_ ]?(?:filter|policy|moderation|management|exists risk)|moderation|data_inspection_failed|inappropriate|\bviolat|"
    r"prompt[_ ]?blocked|response was blocked|\bSAFETY\b|HARM_CATEGORY|"
    r"内容审核|审核(?:未通过|不通过|失败)|敏感(?:词|内容|信息)?|违规|不合规|"
    r"(?<!\d)(?:130[12]|3360{2}3)(?!\d)|"
    r"context[_ ]length|context window|maximum context|too many tokens|tokens? limit|"
    r"(?:prompt|input|message|messages|request|string|content) (?:is |are )?too long|reduce the length|exceeds? (?:the )?(?:max|maximum|limit)|"
    r"上下文(?:过长|太长|超(?:出|过|长)|长度)|超(?:出|过)(?:了)?(?:最大)?(?:长度|上下文|token)",
    re.I,
)
# 全局故障：模型那头整个不行了（修好了谁来都能回）
_GLOBAL = re.compile(
    r"insufficient[_ ]?(?:balance|quota|credit|credits|funds)|exceeded your (?:current )?quota|quota (?:exceeded|exhausted)|"
    r"out of credits?|billing|arrear|payment required|余额不足|余额|欠费|额度(?:不足|已?用完|用尽|耗尽)|"
    r"(?<!\d)(?:401|402|403|429)(?!\d)|(?<!\d)5(?:0\d|2\d)(?!\d)|"
    r"AuthenticationError|PermissionDeniedError|unauthori[sz]ed|forbidden|invalid[_ ]?(?:api[_ ]?)?key|incorrect api key|"
    r"鉴权|认证失败|无效的?\s*(?:api\s*)?key|"
    r"RateLimitError|rate[_ ]?limit|too many requests|请求(?:过于)?频繁|频率(?:超|过)限|限流|"
    r"time[ds]?[ _-]?out|timeout|APITimeoutError|deadline exceeded|超时|"
    r"APIConnectionError|ConnectError|connection (?:error|refused|reset|aborted|closed|failed)|connect(?:ion)? timeout|"
    r"ECONNREFUSED|ECONNRESET|network (?:is )?unreachable|name or service not known|getaddrinfo|name resolution|"
    r"server disconnected|RemoteProtocolError|网络(?:错误|异常|不可用|不通)|连(?:接)?不上|连接(?:失败|错误|被拒绝|中断|超时)|"
    r"InternalServerError|internal server error|bad gateway|service unavailable|gateway time-?out|overloaded|server error|"
    r"服务器(?:错误|繁忙|内部错误|异常)|服务(?:繁忙|不可用|暂时不可用)|系统繁忙",
    re.I,
)
# 这个会话的请求本身有问题（400 / invalid request）：放在全局那几种后面认（「402 … invalid_request_error」算欠费）
_SESSION_400 = re.compile(
    r"(?<!\d)400(?!\d)|BadRequestError|bad request|invalid[_ ]?request|invalid (?:argument|parameter)|请求(?:参数)?(?:错误|无效|非法)|参数错误",
    re.I,
)
# AstrBot 自己的总括报错（所有模型都失败 / 都不可用、一个模型都没配）：里面认不出更具体的就算全局
_GLOBAL_WRAP = re.compile(
    r"All chat models failed|All available chat models are unavailable|未找到任何可用的对话模型|No available chat model",
    re.I,
)


def classify(text) -> str:
    """一段报错文字 → global / session / unknown（unknown 按 session 算）。顺序：内容审核、上下文太长（session）→
    欠费、401/402/403、429、超时、连不上、5xx（global）→ 400 / invalid request（session）→ AstrBot 的总括报错（global）→ unknown。
    分错了最多让一个其实还挂着的会话多试一次（同一条最多补两次、每个会话 30 分钟最多跨会话补一次）"""
    t = str(text or "")
    if not t.strip():
        return CLS_UNKNOWN
    if _SESSION_FIRST.search(t):
        return CLS_SESSION
    if _GLOBAL.search(t):
        return CLS_GLOBAL
    if _SESSION_400.search(t):
        return CLS_SESSION
    if _GLOBAL_WRAP.search(t):
        return CLS_GLOBAL
    return CLS_UNKNOWN


def raw_error_text(run_context=None, resp=None) -> str:
    """on_agent_done / on_llm_response 拿报错原文给 classify：4.30 的 run_error（没截过的）优先，没有就用回复里的字"""
    try:
        if run_context is not None and hasattr(run_context, "run_end_reason"):
            err = getattr(run_context, "run_error", None)
            if err:
                return str(err)
    except Exception:  # noqa: BLE001
        pass
    return str(getattr(resp, "completion_text", "") or "")


def decorate_cls_text(event, reason, text) -> str:
    """发送前认出来的报错 → 给 classify 的文字：要发的字 + 事件上的 _llm_error_code / _llm_error_message（4.30 请求前就失败的那几种）。
    人格自定义的报错文案（主人写的台词）说不出是什么错 → ''（= unknown，按这个会话自己的算）"""
    if str(reason or "") == "persona_custom_error":
        return ""
    parts = [str(text or "")]
    try:
        code, msg = fk.pre_request_error(event)
    except Exception:  # noqa: BLE001
        code, msg = "", ""
    if code and code != "error":
        parts.append(str(code))
    if msg:
        parts.append(str(msg))
    return " ".join(p for p in parts if p)

# 本插件补充的报错开头（fk.ERROR_HEADS 以外的，fk.error_reply_reason 先认）：老的 ERR_HEAD 认过的一样不少，
# 另加两种系统语言的「LLM response error / LLM request failed」宽松写法（冒号前带空格、全角冒号）。
# 异常名后面必须紧跟「:」或换行：「RateLimitError: …」算报错，「RateLimitError 是一种…」（正常回话里讲这个词）不算
ERROR_NAMES = (
    "APIConnectionError", "APITimeoutError", "APIStatusError", "RateLimitError", "AuthenticationError",
    "PermissionDeniedError", "BadRequestError", "InternalServerError",
)
EXTRA_HEAD = re.compile(
    r"^\s*(?:"
    r"Error occurred during AI execution|Error occurred while processing agent(?: request)?|"
    r"LLM (?:响应错误|请求失败)\s*[:：]|LLM (?:response error|request failed)\s*[:：]|All chat models failed|"
    r"AstrBot (?:请求|处理)失败|Traceback \(most recent call last\)|"
    r"(?:[A-Za-z_]\w*\.)*(?:" + "|".join(ERROR_NAMES) + r")(?:[:：]|\r?\n)"
    r")",
    re.I,
)


def extra_head(text) -> str:
    """本插件补充的报错开头（只认开头，正常回话里提到这些词不算）→ 命中的那段 / ''"""
    m = EXTRA_HEAD.match(str(text or ""))
    return m.group(0).strip() if m else ""


def result_text(event) -> str:
    """这一轮要发的 / 发出去的结果里的字（fk.chain_text：Plain、TTS 换成的语音原文、合并转发里的字）；拿不到 → ''"""
    try:
        res = event.get_result()
    except Exception:  # noqa: BLE001
        return ""
    try:
        return fk.chain_text(getattr(res, "chain", None) or [])
    except Exception:  # noqa: BLE001
        return ""


def reply_error(event, text=None) -> str:
    """要发的 / 发出去的这条是不是 AstrBot 的报错 → 原因（'' = 不是）：
    先 fk.error_reply_reason（4.30 的 _llm_error_code、webchat 的 chatui_error 卡片、人格自定义报错文案整句比、ERROR_HEADS），
    再看本插件补充的开头（extra:…）。text=None：从这一轮的结果链里取字"""
    try:
        why = fk.error_reply_reason(event, text)
    except Exception:  # noqa: BLE001
        why = ""
    if why:
        return str(why)
    h = extra_head(result_text(event) if text is None else text)
    return f"extra:{h}" if h else ""


def reason_label(reason) -> str:
    """reply_error 的原因 → 给人看的几个字"""
    r = str(reason or "")
    if r.startswith("error_code:"):
        return f"框架报错（{fk.clip(r.split(':', 1)[1], 30)}）"
    if r == "persona_custom_error":
        return "框架报错（人格自定义的报错文案）"
    if r == "chatui_error":
        return "框架报错（网页对话的报错卡片）"
    return "框架报错"


def why_of(reason, text, n=60) -> str:
    """发送前认出来的报错 → 记进「没回上」的原因（面板「没回上的」那一栏）：「框架报错：LLM 响应错误: Insufficient…」。
    过 fk.clip：压空白、5 位以上的数字先打掉、再截。人格自定义的报错文案不当原因写（那是主人写的台词，不是出了什么错）"""
    label = reason_label(reason)
    if str(reason or "") == "persona_custom_error":
        return label
    t = fk.clip(text, n)
    return f"{label}：{t}" if t else label


def model_why(text, n=60) -> str:
    """模型 / runner 报错（role=err 的 completion_text、4.30 的 run_error）→「模型报错：…」（过 fk.clip）"""
    t = fk.clip(text, n)
    return f"模型报错：{t}" if t else "模型报错"


def has_content(resp) -> bool:
    """模型这一条回复有没有能发的东西：正文（fk.response_text：去掉 <think>；role=err、「Output stopped.」、AstrBot 的报错开头都不算）、
    结果链（图片…）、工具调用"""
    if resp is None:
        return False
    try:
        if fk.response_text(resp):
            return True
    except Exception:  # noqa: BLE001
        pass
    chain = getattr(resp, "result_chain", None)
    if getattr(chain, "chain", None):
        return True
    return bool(getattr(resp, "tools_call_name", None))


def resp_action(resp) -> tuple:
    """on_llm_response → (动作, 原因)。4.29.4：这一轮结束时在 on_agent_done 里顺带来一次（runner 抛异常时 role=err）；
    4.30：每次不带工具调用的回复都来、报错时不来。这里不判 DROP：4.30 一轮里后面可能还有（运行中追加），
    「完成了但什么都没说」交给 on_agent_done 说了算"""
    role = str(getattr(resp, "role", "") or "")
    text = str(getattr(resp, "completion_text", "") or "")
    if role == "err":
        return FAIL, model_why(text)
    if text.strip() == fk.INTERRUPTED_TEXT:
        return NONE, ""  # 被叫停（「Output stopped.」）：不是回上了，也不是什么都没回
    if has_content(resp):
        return OK, ""
    return EMPTY, ""


def turn_action(out, *, replay=False, content=False, has_resp=True) -> str:
    """on_agent_done 里 fk.agent_outcome(run_context, resp, event) 的结果 → 记账动作：
      error（4.30 run_end_reason；4.29.4 role=err）→ FAIL（拿没拿到回复都算）
      cancelled → CANCEL
      completed / max_steps 有内容 → OK
      completed 没内容：补回那一轮（两版）→ DROP；4.30（有 run_end_reason）→ DROP（有意不回）；4.29.4 → EMPTY（照旧等超时再看）
      max_steps 没内容 → EMPTY（工具循环到头了什么都没说：不是有意不回）
      别的（unknown、拿不到回复）→ NONE
    提案里按 finish_reason 区分的那半句做不了：LLMResponse 两版都没有这个字段"""
    o = out if isinstance(out, dict) else {}
    reason = str(o.get("reason") or "unknown")
    if reason == "error":
        return FAIL
    if reason == "cancelled":
        return CANCEL
    if reason not in ("completed", "max_steps") or not has_resp:
        return NONE
    if content:
        return OK
    if reason == "max_steps":
        return EMPTY
    if replay or o.get("how") == "4.30":
        return DROP
    return EMPTY


def agent_why(out, resp=None) -> str:
    """on_agent_done 记成没回上时的原因：4.30 的 run_error（agent_outcome 已截到 60 字），没有就用回复里的字"""
    err = str((out or {}).get("error") or "") if isinstance(out, dict) else ""
    return model_why(err or str(getattr(resp, "completion_text", "") or ""))

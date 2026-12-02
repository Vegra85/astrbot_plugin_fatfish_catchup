# -*- coding: utf-8 -*-
"""
鱼力max · 掉线补回（AstrBot 插件）

痛点：AstrBot 重启、NapCat 掉线、模型挂了的那段时间，别人私聊它、群里 @ 它的话石沉大海 —— 对方以为它不理人。

认出掉线：
  ① AstrBot 重启：插件每 30 秒记一次心跳；开机时拿上次的心跳比，中间空了多久就是掉线的那段
  ② NapCat 断开又连上：AstrBot 的 aiocqhttp 适配器自己不发「连上了」的事件（只在日志里打一句），
     插件挂在它底下的 aiocqhttp（CQHttp.subscribe("meta_event")）收元事件：lifecycle.connect = 重新连上；心跳隔了一大截 = 中间断过
  ③ 模型挂了：找它的这一轮模型报错 / 什么都没回（逐条自己记；活人感拦下的报错本插件排在它前面先看到）
     → 按会话算「好了没有」：这个会话回上了一句再补这个会话的；他本人又来找它，之前没回上的并进那一轮
     （v0.1.0 复查：以前是全局的，一个会话一直挂、别处正常 → 每条再试一遍、往群里发报错）
恢复以后补：get_recent_contact 看哪些对话在那段时间有新消息 → get_friend_msg_history / get_group_msg_history 拿聊天记录
  → 挑出冲着它说的、它还没回的（core/pick.py）→ 每个对话合成一条，当成他刚发来的交给 AstrBot 正常走一遍
  （人设、对话记录、别的插件的钩子都照常；群管说了算让它安静着、被禁言着也照样管得住）
  → 这一轮给模型一段事实（这是你掉线 / 没回上的时候他发的，几分钟前、哪几条）→ 群里回的时候 @ 他

钩子（顺序写死在这里）：
  每条消息（max-3）     记「收到过」（在线时收到过的不补）+「收到了、还没进模型」（open：这期间崩了开机照补；指令不记）、
                        哪些对话有人说话、它的 QQ 号
  回话请求（30）        补回的这一轮：加那段事实（临时段，不进对话记录）；找它的这一轮：记「正在等模型回」，
                        他之前模型出错没回上的几条并进这一轮（也是临时段）
  agent 开跑（max-5）   记「这个会话正在回」（自己的信号；跟 AstrBot 的两条内部探测一起给后面的批次用：core/caps.py）
  模型回完（max-5）     on_llm_response：回上了 → 这个会话好了（这个会话之前没回上的去补）；runner 抛异常（role=err）→ 记下来
  agent 跑完（max-5）   on_agent_done：这一轮怎么结束（core/errs.py turn_action）。4.30：error → 没回上、完成了但什么都没说 → 有意不回；
                        两版：补回那一轮空回 = 有意不回（不记失败）；流式那一轮（发完那一步可能不来）在这里记「回过他了」
  发送前（max）         框架把报错发出来了 → 这一轮没回上（4.29.4 接口报错只有这一路看得到；排在活人感兜底前面：它拦下之前先看到）；
                        补回的那一轮出错：记下来、替天使之心收口、清空结果 + stop_event（不发报错、不 @，C1①）
  发送前（100）         补回的这一轮：这期间它已经回过他了就不发（排在输出增强（15）这类先把前几段发出去的插件前面，C3）
  发送前（-1000）       补回的这一轮：链里没有真内容（被别的插件清空了）→ 不加 @、算处理过；有 → 算发出去了、群里 @ 他
                        （B7：要引用原话的在 @ 前面加引用：core/payload.py quote_target）
  发完（-1000）         回上了：记下它刚回过这个对话
  几路信号记同一轮靠 B2 的事件 id 去重（fail / drop / ok 都把 asking 里这一轮弹掉）。4.29.4 上会改请求、改回复、记账的钩子开头
  先问 fk.hook_allows（WebUI 按会话关了本插件，4.29.4 只挡消息 handler、钩子照跑；4.30 AstrBot 自己挡）。
补回那一轮交出去之前：跟着 AstrBot 的会话开关让路（关了本插件 / 关了 AI / 被拉黑 / 不在白名单 → 不补，记进「没补」）、
  关掉这一轮的流式（@ 人、「这期间回过就不发」都在发送前钩子里做，流式时那一步拿不到全文）。
派发流水线（B4：catchup-01 / 03 / C1 / C3 / 15⑤；状态机和排队规则在 core/flight.py）：
  锁只包住「收集要补的」（翻聊天记录、拿模型出错的、去重、占位）；派发在锁外，同一个会话一轮一轮来（上一条有了结局再派，最多等 2 分钟），
  不同会话照旧隔 gap_sec；一批先补一个探路，没回上就停（剩下的记成「补的时候模型又出错，先停了」，任何一个会话回上了一句再一起补）。
  派之前按顺序判：会话开关（不行 = 不补）→ 兄弟插件（fk.family_may_speak：群管说了算静音 / 禁言…）→ 活人感免打扰 + 被 @ 也不回
  → QQ 连着没有（NapCat 没动静就现问一次 get_login_info）→ 这个会话正在回没有（忙就每 2 秒看一次，最多 2 分钟）；
  后面四样不行 = 放进延后队列（不算补过、存进 state.json），心跳每 30 秒重问一次，放行了照补（按原消息的时间算过期）。
  「补过」分两段：交出去只占位，进了模型（on_llm_request 看到补回标记）才 mark_done；结局：发出 / 被清空 / 出错 / 有意不回 /
  已经回过 / 被并进别的回合（放回延后，最多 3 次）/ 45 秒没进模型（算处理过）/ 2 分钟没结局（不再等）。
恢复不丢（B5：catchup-C2 / 08 / 18，记账在 core/track.py 的 owed，翻记录在 core/history.py）：
  没补完的都记成欠账（state.json 的 owed），补完了才划掉 —— 开补之前写下，每个对话派发以后才算补完：
  - 开机：先记一笔「重启那段」（还不知道有哪几个平台：pid="*"，看到平台时分给每个平台一份，各从各的起点 = min(上次心跳,
    这个平台最后一次收到 NapCat 东西的时间（qq_seen，落盘）) 再往前 60 秒）；每个 aiocqhttp 平台各等各的，问得通 get_login_info
    的那个先补（_recover），别的接着等。等满 BOOT_WAIT 还没连上不放弃：欠账留着（「QQ 一直没连上」），之后第一次连上
    （lifecycle.connect、NapCat 的心跳、心跳里现问 get_login_info 问得通都算；_napcat_seen 为 0 也算）再补，仍按「最长补多久」算
  - NapCat 断开又连上：记一笔「NapCat 那段」，B2 的 go() 循环（core/track.py drain）按欠账一轮一轮补；补的时候又闪断，新的那段另记一笔
  - 某个对话的聊天记录重试完还拿不到：用已经拿到的照补，这个对话记一笔欠账（心跳里隔 5 分钟再试，最多 3 次）
  - 热重载 / 关机：terminate 先等各个补回把没派的放回去（被打断的留在 pending、模型出错的留在 failed、翻记录来的放进延后）再存；
    pending / failed 都改成派发以后才删。热重载起来（不跑开机补回）照样接着补欠账，但不新开开机那段
  - 所有 OneBot 接口走 fk.call_onebot（一个适配器连着好几个号时才带 self_id）
  /补回、面板多一行「还欠着：…（QQ 一直没连上 / 拿不到记录）」。
挑选规则再收紧（B6：catchup-05 / 10 / 14 / 07）：
  - 恢复以后它的回复不算「回过他了」（欠账记下它恢复的那一刻 back：重启那段 = 这次开机、断线那段 = 连上的时间；core/pick.py covered_until）；
    他恢复以后又说的几句写进事实段一行「他恢复后又说了：…」。补回还没轮到他、他先开口了：排着队 / 延后着的他的那几条并进他这一轮
    （_fold：先挪进延后、占着，回上了才算补过；没回上照旧放行）
  - 撤回（on_message 最前面认 group_recall / friend_recall，记进 fk.RecallBook：留「最长补多久」那么久、按号 + 群分开、存进 state.json
    的 recalled）：没回上的、延后的、被打断的、在途的都不补（「他撤回了」）；他发了 reset / new（指令表里的名字和别名，拿不到只认字面的）：
    他这之前的不补（「他后来重置了对话」），在线时看到就清掉他这个对话的没回上 / 延后
  - 唤醒词：不是符号的唤醒前缀（「小鱼」）剥掉以后剩下的以指令名开头才算指令，也算「叫它名字」；纯字母数字的名字按词边界认
  - 全局故障（core/errs.py classify：超时、限流、欠费、5xx…）：任何一个会话回上了一句，别的会话里出错早于这一句的也排进补回
    （每个会话 30 分钟最多一次，走 B4 的流水线；model_fail_global 关了 = 老样子只等各自的会话）
补回的内容更像当时在场 + 单装补位 + 两个可选功能（B7：catchup-12 / 13 / 20 / C5 / C6 / 21）：
  - 群里补回多给模型一段「之后群里的几句（别人说的）」（core/pick.py group_after：排除它自己、他本人、别家 AI、不补的号、指令、撤回的；
    默认 6 句、每句 60 字、一共 400 字；group_after_lines=0 关掉；别人原话里的长数字用 fk.scrub_digits 换掉）
  - 合成的那条带上掉线时发的图（2 小时以内、有 url 的，最多 media_max 张）和冲它说的那一行原本带的引用（core/payload.py build）；
    事实段写「其中 N 张图是掉线时发的」。「没回上」的记录只存文字：这一轮因为图出错，第二次补自动只带字
  - 引用原话（quote_original，默认开；core/payload.py quote_target）：群里补回、他那句之后已经有 5 条以上别人的消息、2 小时以内、
    没撤回、链里还没有引用 → 在 @ 前面加 Reply；AstrBot 开着「回复时引用」也改成引冲它说的那句（以前引的是最后一行）
  - 单独装：配置「不补这些 QQ 号」（skip_ids，原因「配置里不补的号」，跟认 AI 分开记，日志 / 面板打码）；没装群管说了算时
    群里补之前自己查禁言（core/standalone.py：get_group_member_info 查它自己 + get_group_info 查全员禁言，缓存 5 分钟，
    查不到当没禁言）→ 禁言中进延后队列「被禁言（到 HH:MM）」
  - 没补的贴个表情（react_skipped，默认关）：太久以前 / 一次补不完的，每个对话在他最后一条找它的消息上贴一个（set_msg_emoji_like）；
    别家 AI、指令、不补的号、被静音 / 禁言的群不贴；接口报错这次运行不再试；每天最多 30 个（state.json 的 quota）
  - 掉线后私聊告诉管理员（notify_admin，默认关）：重启 / 断线满 10 分钟或有没补的 → 私聊 admins_id 里每个数字 QQ 一条打码的摘要
    （不带原话，context.send_message）；30 分钟最多 1 条、每天最多 10 条（quota），发不出去记一条打码的日志
  这一批不新增模型调用：图交给 AstrBot 照常处理，跟在线时一样。
体检 + 演习（B8：catchup-09；规则、拼字、常见问题表在 core/checkup.py，一项一个纯函数，输出三.2 的统一结构；v0.3.0 起照十.1 分四级）：
  - /补回 体检（只读：不调模型、不改设置）：fk.authority 判权限 —— 群主、群管理员在本群（只看全局项和本群的），AstrBot 管理员哪里都能用
    （私聊里看全部），别人回「体检只给群主、群管理员和 AstrBot 管理员看」；同一个群 30 秒只回一次；结果缓存 60 秒（指令用 10 秒以内的）
  - 开机（initialize、on_platform_loaded 之后）各跑一次：只把要处理和建议写进日志（一条一行，同一行不写两遍；提示不写成警告）+ 一行汇总；
    /补回 第一行写「体检：正常」/「体检：有 1 件事要处理、2 条建议（发 /补回 体检 看）」（fishkit.check_status_line），再一行协议端自检
  - 协议端自检：QQ 连上以后（NapCat 的 lifecycle.connect / 这次运行第一个元事件 / 第一条消息；只在挂着元事件的平台上跑，
    5 分钟里最多一次）get_version_info → get_recent_contact(count=1) → 最近一个群 / 好友各翻一条聊天记录 → 60 秒内有没有元事件 →
    「最近会话 ✓ · 群记录 ✓ · 私聊记录 ✓ · 断线识别 ✓ · 协议端 NapCat x.y」，写一行日志、存在内存里给体检 / 面板 / /补回
  - /补回 演习 [分钟]（只给 AstrBot 管理员）：照常 _convs / _history / pick，seen 传空（done 照用）；不派发、不调模型、不给别人发消息；
    回复按 reply_policy 打码（群里只列本群的）；每天 20 次、两次之间隔 1 分钟（state.json 的 quota）
  - 面板多一个 doctor 接口（三.2 的结构；十.1 起带 headline、peers，要处理 / 建议的项带 faq）；state 里多 checkup / selftest；
    on_plugin_loaded / on_plugin_unloaded 重算让路表
面板（B9：catchup-16 + 统一做法四、十.2；拼法在 core/view.py 的 panel_state / doctor_view / spend_view / parse_action，
页面 views/panel/index.html 用 9 个插件共用的外壳 fishkit_panel.js：状态块 + 「最近补回的」+ 折叠块，没有页签）：
  - 四个接口（只在有 astrbot.api.web 时注册）：state（GET，便宜，页面 15 秒轮询；老键 outages[].kind、hooked、failed… 一个不少）、
    doctor（GET，体检，缓存 60 秒；出去之前 fk.check_attach 给每一项补上「去改」）、spend（GET，「花了多少」：默认不额外调模型，
    补回那一轮几次、多少 token）、action（POST，op 白名单：run 手动补一次 / drill 演习 / recheck 重新体检 / reveal 显示完整号码 /
    set_conf、conf_ack 面板就地改白名单里的配置 / hold、unhold「这一阵」先不补）；返回 {status, data} / {status: error, message}
  - 默认只给编号和名字首字；带 full=1 才在同一条里加 raw_id / raw_name / raw_where；打开那一下记一条不带号码的日志
  - 不做：单独补 / 放弃某一条、预览（复核砍掉了，预览由演习代替）
面板操控（统一做法十一，v0.3.0 第二步）：
  - 去哪改：体检、常见问题、日志、指令回复、面板里的「去哪改」一律用 fishkit 1.3.0 的位置表（core/checkup.py where_of），不再自己抄一份
  - 面板就地改配置（fk.ConfEdit，白名单 CONF_PANEL：体检 warn 指着的开关、带范围的数字）：save_config()，两版都不重载插件
  - 「这一阵」（fk.Holds，存在 state.json 的 holds 一节）：接下来 N 小时先不补（所有对话）—— 这段时间里本来要补的（重启、QQ 掉线、
    模型出错没回上的、延后的放行了）都不补，记成「没补：面板设了先不补（到 16:00）」，过后也不再补；到点自己恢复（撤销只管之后的）。
    设 / 撤以后马上写盘（设完常常马上就要重启）。拦在派发流水线的 _prep / _launch（兄弟插件那几道闸之前），他本人又来找它时也不并进去；
    手动补、/补回 现在先拒（说清去「这一阵」撤销）；演习照样能跑（备注一句）
复查（11-27，三个角度：正确性 / 规矩 / 兼容）以后：
  - 来源（fk.event_origin）：自己合成的补回最先 return、不算 NapCat 的动静；「NapCat 还活着」只认 raw_message 是 OneBot dict 的；
    收到过 / 对话 / 正在等 / 没回上 / 回过他了只认真人（4.30 的定时任务、后台任务、子代理、别的插件唤醒、伪造的主动消息都不算）
  - 派发前看连接：反向 WS 的连接表见过有号、现在空了 = 断了（马上认得出）；群里那条转好以后 @ 段被丢了 → 先现问连接，再决定延后哪几条
  - 这次没建成（平台在重载、事件建不出来、@ 段丢了）→ 放回延后（最多 3 次）；「模型出错也补」关着时探路失败 → 放进延后、5 分钟后再试
  - 会话隔离：没隔离的群 UMO 和「QQ号_群号」两个会话开关都问；4.29.4 这个会话没有对话模型 → 先延后（报错会被直接发出去）
  - 补回那一轮：进模型之前就撤回了 / 回过他了 → on_llm_request 里就停；出错时被并进这一轮的别人的话记成没回上（开关关着就照常发报错、不 @）；
    会转语音 / 会被包成合并转发 → 不 @、不引用
  - 挑选：唤醒词只在开头才算叫它；重启 / 断线那段再翻一遍时，他补过的那条之前的几行算并进了上一次；「没回上」的记录带着原来的种类和掉线那段
判断逻辑在 core/（不依赖 AstrBot，可以单独测）。

隐私（统一做法一.2）：日志、面板、/补回 一律打码（fishkit 的 Masker：群号 → 群#xxxx、QQ → 人#xxxx、名字只留首字、UMO 去号码），
拼字在 core/view.py；日志再装一层兜底（5 位以上的数字换成 [号]）。编号的盐只存本插件自己的数据目录（v0.2.1 起；同一个群在各插件里编号不一样）。/补回 群里只列本群的，私聊里的 AstrBot 管理员看全部，私聊里的普通人只看他自己的。

存档（统一做法一.5）：data/plugin_data/<插件>/state.json，fishkit 的 JsonStore（临时文件 + fsync + 原子替换、每天一份 .bak、
读坏了改名 .broken 留着、带 schema 版本号）；有变化最多 3 秒存一次（写盘放进线程），补完一次 / 关掉时马上存。
花费账本（一.3）在同一个文件的 ledger 那一节：本插件不额外调模型，只给补回那一轮记一笔（花费页看得到补回花了多少）。
时间跟 AstrBot 的 timezone 走（fk.Clock：4.30 按会话读，4.29.4 读默认配置；认不出 = 北京时间）。
"""

import asyncio
import importlib.util
import os
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageEventResult, filter
from astrbot.api.provider import LLMResponse, ProviderRequest
from astrbot.api.star import Context, Star, StarTools
import astrbot.api.message_components as Comp

try:  # 这一轮临时加给模型的段落（不进对话记录）；导入失败 → 这一轮不注入（core/caps.py add_temp：不退回 system_prompt、不碰 contexts）
    from astrbot.core.agent.message import TextPart
except Exception:  # pragma: no cover
    TextPart = None

from . import fishkit as fk
from .core import caps, checkup, errs, flight, history, standalone, view, yields
from .core import payload as compose  # 合成那条消息 / 引用原话（_make_event 里的 payload 是 OneBot 的那个 dict）
from .core.angel import release_angel
from .core.conf import parse_conf
from .core.fk import LEDGER_FEATURE, can_run_now, eid_of, open_state, recall_scope_for, record_replay, reply_scope
from .core.notes import (BEIJING, PAUSE_WHY, defer_counts, gap_text, hhmm, migrate_outage, model_note, note_rec, unit_rec,
                         where_of)
from .core.pick import (RECALL_WHY, RESET_CMDS, RESET_WHY, SKIP_WHY, bot_names, cmd_head, dedupe_units, drop_tried, is_cmd,
                        merge_failed, names_called, pick, rec_lines, split_wake, unit_key, wake_called, wants_open)
from .core.track import (ANY_PID, HISTORY_WHY, MAX_TRIES, NEVER_WHY, OPEN_SETTLE, OWED_RETRY, WAIT_WHY, TTLMap, Tracker, alive_says,
                         drain, should_boot, strip_rec)

PLUGIN_NAME = "astrbot_plugin_fatfish_catchup"
VERSION = "0.3.0"  # 跟 metadata.yaml 的 version（v0.3.0）、CHANGELOG 第一节一样（契约检查、tests/test_docs.py 对；这里不带 v：日志、体检自己加）
TAG = "[掉线补回]"
AIGUARD = "astrbot_plugin_fatfish_aiguard"
ALIVE = "astrbot_plugin_fatfish_alive"
GROUPADMIN = "astrbot_plugin_fatfish_groupadmin"
EXTRA = "fatfish_catchup"
BARE = "fatfish_catchup_bare"  # 补回那一轮出错、有人的话被并进了这一轮、「模型出错也补」关着：报错照常发，发送前钩子不加 @ / 引用（复查 11-27）
HB_SEC = 30  # 心跳：多久记一次「还活着」
WAIT_SEC = 8  # 连上以后等几秒再拉记录（让 QQ 把离线消息同步下来）
ASK_TIMEOUT = 150  # 找它的这一轮这么久都没结果：看看是不是没回上
BOOT_WAIT = 600  # 开机后每个平台各等 QQ 连上最多这么久（每 2 秒问一次）；等不到不放弃：欠账留着，心跳里接着看（B5）
TERM_WAIT = 3.0  # 关掉 / 热重载时最多等这么久，让正在补的那几次把没派的放回去（pending / failed / 延后）再存
INFLIGHT_SEC = 600  # 热重载起来的头这么久：上次正在等模型回的那几条多半还在 AstrBot 的流水线里，接着补欠账时不拿它们当要重补的
CONVS_MAX = 120  # 一次补回最多翻几个对话的聊天记录（NapCat 的最近会话 100 个 ∪ 自己记的 ∪ 上次被打断的）
RECENT_COUNT = 100  # get_recent_contact 要几个（以前 50）
OWN_EXTRA = 30  # NapCat 的最近会话回齐了（没到 RECENT_COUNT 个、或者已经早到这段之前）：自己记的对话最多再并进来几个（兜一下底）
DRAIN_ROUNDS = 10  # 补一个平台的欠账最多几轮（NapCat 一直来回闪断也有个头，剩下的等下次）
HIST_BREAK = 3  # 一次补回里同一个平台连着这么多个对话都拿不到记录（NapCat 连着但卡住了）：剩下的这次先不翻，记成欠账下次再试
BREAK_WHY = "连着几个对话都拿不到记录（先停了）"
EID_TTL = 600  # 「这一轮记成了没回上」「模型什么都没回的那几轮」在内存里最多留这么久（心跳里清，catchup-15 ②）
TRIED = "补够两次了（不再补）"  # 没补的原因：同一条最多补两次（MAX_TRIES），补够了的那几行去掉，同一个对话里别的照补
BUSY_TTL = 180  # 自己记的「这个会话正在回」（on_agent_begin 记上、on_agent_done 清掉）：4.29.4 接口报错那一轮 on_agent_done 不来，最多算这么久
BACK_WAIT = 15  # 这个会话回上了一句：等这么久（让这一轮先发完）再补它之前没回上的
PAUSED_TASK = "*paused*"  # _sess_tasks 里「先停下的那几条」排着的那一次补回（任何一个会话回上了一句就排）
RUNNING_TEXT = "正在补，等这一次补完"  # 手动补的时候已经有一次在收集要补的（/补回 现在、面板一样）
WEB_WAIT = 25  # 面板「手动补一次」最多等这么久就先回（还没补完的在后台接着补）
GLOBAL_TASK = "*global*"  # _sess_tasks 里「别的会话回上了一句、跨会话补全局故障」排着的那一次补回（B6：catchup-07）
GLOBAL_EVERY = 1800  # 同一个会话最多隔这么久才因为别的会话回上了、跨会话补一次它的全局故障（B6：catchup-07）
SELFTEST_EVERY = 300  # 同一个平台两次协议端自检至少隔这么久（NapCat 来回闪断时别一直问；B8：catchup-09②）
SELFTEST_META_WAIT = 60  # 自检不是元事件叫起来的（收到消息 / 体检指令）：最多等这么久看有没有 NapCat 的元事件
SELFTEST_RECENT = 20  # get_recent_contact(count=1) 只给了群 / 好友里的一种、自己记的对话里也没有另一种：再要这么多个找另一种
CK_CMD_AGE = 10  # 「/补回 体检」用这么多秒以内的体检结果（面板刚查过的）；更老的重查（/补回 第一行、面板用 checkup.CACHE_SEC）
DRILL_DAILY = 20  # 「/补回 演习」每天最多几次（落盘：state.json 的 quota）
DRILL_EVERY = 60  # 两次演习之间至少隔这么久
# 「这一阵」（统一做法十一.4）：面板设的「接下来 N 小时先不补」。只有全局一种（不按群：按群的长期不补用 AstrBot 的会话开关，
# 群管说了算的静音本来就会让补回往后放）；fk.Holds 的群键写「all」，显示「所有对话」（私聊也算在里面，不写成「所有群」）
HOLD_KIND = "noreplay"
HOLD_KINDS = {HOLD_KIND: "先不补"}
HOLD_GK, HOLD_SHOW = "all", "所有对话"
# 面板能就地改的配置（十一.3 白名单）：体检 warn 指着的单个开关（「开启 鱼力max · 掉线补回」「没补的贴个表情」）、
# 体检 warn 指着的带范围的数字（范围就是配置页滑块的范围）。本插件没有选模型的项、没有花钱的开关；号码名单（不补这些 QQ 号）、名字不在面板改
CONF_PANEL = {"enabled": {}, "react_skipped": {}, "max_age_min": {}, "max_lines": {}, "gap_sec": {}, "max_convs": {},
              "group_after_lines": {}, "media_max": {}}
# 认「AstrBot 把报错发出来了」：fk.error_reply_reason（_llm_error_code、人格自定义报错文案、ERROR_HEADS）+ 本插件补充的开头 errs.EXTRA_HEAD
# （以前写在这里的 ERR_HEAD 挪进了 core/errs.py：异常名后面要紧跟「:」或换行，正常回话里讲到「RateLimitError 是一种…」不算）


def _hook(name):
    """filter 上有这个钩子就挂；没有（很老的 AstrBot）→ 不挂（方法照样在，只是没人调）。on_agent_begin / on_agent_done 两版都有"""
    deco = getattr(filter, name, None)
    return deco if callable(deco) else (lambda **kw: (lambda f: f))


def _num(v, default=0.0):
    """存档里的数（时间、起点）→ float；写坏了 / 没有 → default"""
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default or 0)


class FatfishCatchup(Star):
    """掉线补回：/补回 看最近一次掉线补了什么；管理员 /补回 现在：手动补一次"""

    def __init__(self, context: Context, config: AstrBotConfig = None):
        super().__init__(context)
        self.config = config if config is not None else {}
        try:
            self.data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        except Exception:
            self.data_dir = Path(os.getcwd()) / "data" / "plugin_data" / PLUGIN_NAME
        self.data_dir.mkdir(parents=True, exist_ok=True)
        # 打码用的盐：只存本插件自己的数据目录（插件市场规则：插件只写 data/plugin_data/<插件名>/；v0.2.1 起），
        # 同一个群在各插件里编号不一样；写不了就只在内存里（重启后编号会变）。老版本放在共用目录里的那份盐不读、不删、不迁移
        self.mask = fk.Masker.from_dir(self.data_dir)
        self.clock = fk.Clock(context)  # 跟 AstrBot 的 timezone 走：日志 / 面板里的几点、每日备份、账本按它分天
        self.state_file = self.data_dir / "state.json"
        # 存档（core/fk.py open_state）：原子写 + 每日 .bak + 坏档改名留着 + schema 迁移（v0.1.0 的先备份再迁移）
        self.store, self._store_info = open_state(self.state_file, clock=self.clock)
        self.tr = Tracker(self.store.data)
        # 花费账本：同一个存档里的 ledger 那一节（存档时用 update 并进去，不整个替换，这一节留着）
        self.ledger = fk.CostLedger(self.store, section="ledger", clock=self.clock)
        # 「这一阵」（十一.4）：面板设的先不补，存在同一个存档的 holds 一节（到点懒失效，重启照算；Tracker 用 update 并进存档，这一节留着）
        self.holds = fk.Holds(self.store, kinds=HOLD_KINDS, clock=self.clock, on_change=self._hold_log)
        self._conf_ed = None  # fk.ConfEdit（面板就地改配置）：用的时候再建
        self._wtask = None  # 后台那一次写盘（save_async）：马上存之前先等它写完，免得它晚一步拿旧的盖回来
        self._remask()
        self._full_at = 0.0  # 面板上次要「显示完整号码」的时间（打开那一下记一条日志）
        self._ck_fresh_at = 0.0  # 面板「重新检查」上一次真重查的时间（RECHECK_EVERY 秒里只真查一次）
        self._boot_t = time.time()
        self._booting = False  # 开机那一趟还在等各个平台连上（_boot_wait；这期间心跳里不另外现问）
        self._boot_task = None
        self._boot_base = None  # 开机那段的起点（上次心跳 / 被打断的里最早的，再往前 60 秒）：迟到的平台照它记一份欠账
        self._boot_froms = {}  # 平台 -> 更早的起点（这个平台最后一次收到 NapCat 东西的时间早于上次心跳：NapCat 先断、AstrBot 跟着又重启）
        self._boot_split = set()  # 这次开机已经分到「重启那段」的平台
        self._self_ids = {}  # 平台 -> 它的 QQ 号
        self._nick = {}  # 平台 -> 它的 QQ 昵称
        self._napcat_seen = {}  # 平台 -> 最后一次收到 NapCat 的任何东西（消息 / 通知 / 心跳）
        self._seen_prev = {}  # 平台 -> 上次运行最后一次收到 NapCat 的时间（热重载起来时：NapCat 之后才重新连上，从它算断了多久）
        self._napcat_ok = {}  # 平台 -> 派发前现问 get_login_info 问通了的时间（假 NapCat 不发心跳：没动静时靠它）
        self._ws_known = set()  # 这次运行里见过反向 WS 连接表里有号的平台（复查 11-27：之后表空了 = NapCat 断了，马上认得出）
        self._hb_iv = {}  # 平台 -> NapCat 心跳间隔（秒）
        self._rec_tasks = {}  # 平台 -> 正在补欠账的那一趟（_recover；同一个平台同时只有一趟）
        self._rec_again = {}  # 平台 -> 补的时候又来了新的一笔（这一趟补完再看一遍）
        self._rec_skip = {}  # 平台 -> 这一趟里补不了（QQ 没连上）的那几笔 id（这一趟不再拿）
        self._hist_style = {}  # 平台 -> 翻聊天记录用哪种参数风格（ActionFailed 换过一次就记下，这次运行接着用）
        self._inflight = set()  # 热重载起来时：上次正在等模型回的那几条（INFLIGHT_SEC 秒以内不当成要重补的）
        self._subs = {}  # id(CQHttp) -> (CQHttp, 处理函数)
        self._lock = asyncio.Lock()  # 只包住「收集要补的」（catchup-15 ⑤）：派发在锁外按会话排队
        self._runs = 0  # 正在跑的补回（收集 + 派发 + 等结局）几次（面板 / 体检看；拦不拦手动补只看锁）
        self.fl = flight.Flights()  # 在途的补回（交出去了、还没结局的）：事件 id -> Flight（core/flight.py）
        self._release_task = None  # 心跳里排的那一次「延后的放行了没有」
        self._clock = time.time  # 派发流水线等结局 / 等「正在回」用的时钟和 sleep（单测换成假时钟，不真等）
        self._nap = asyncio.sleep
        self._wake = flight.nap_until_end  # 等结局时睡到有结局马上醒（单测设成 None：走 _nap，假时钟照样拨）
        self._tasks = set()
        self._loops = []
        self._sess_tasks = {}  # 会话 -> 这个会话好了以后排着的那一次补回（跑完的心跳里清掉）
        self._napcat_at = 0.0  # 最近一次 NapCat 连上的时间（下一轮补之前等够 WAIT_SEC，让 QQ 把离线消息同步下来）
        # 事件 id 一律用 eid_of(event)（uuid 记在事件上；以前的 id(event) 会被新事件复用）。两张表心跳里按 EID_TTL 清
        self._failed_eids = TTLMap(cap=500)  # 这一轮记成了没回上的（之后发出去的不算回上：活人感会把报错换成一句系统提示发出去）
        self._empties = TTLMap(cap=200)  # 模型什么都没回的那几轮 -> 事件（到时候看有没有别人替它发出去 —— 活人感的空回复救援用 event.send，不走「发完」）
        self._outcomes = TTLMap(cap=500)  # on_agent_done 判的这一轮怎么结束（errs.OK 的：发送前不再拿报错文字去认 —— 人格的报错文案恰好跟正常回话一样也不误判）
        self._busy = fk.BusyTracker(ttl=BUSY_TTL)  # 自己记的「这个会话正在回」（core/caps.py session_busy 的一路；B4 发起补回之前用）
        self._stream_noted = {}  # umo -> 哪天说过「这个会话是流式」（日志每个会话每天只说一次）
        self._deco_noted = {}  # umo -> 哪天说过「这一轮会转语音 / 合并转发：补回不 @、不引用」（复查 11-27；每个会话每天只说一次）
        # 复查（11-27）：最近收到的真人找它的那几条（事件 id -> {ev, umo, t, info}）：补回那一轮出错时看看有没有谁的话被 AstrBot 并进了
        # 这一轮（_follow_up_captured）—— 有就记成「没回上」，不让他的话跟着被 hush 掉。心跳里按 EID_TTL 清
        self._heard_ev = TTLMap(cap=300)
        self.caps = {}  # 开机探的能力（core/caps.py boot_caps / caps_rows）：给体检（B8）、面板（B9）
        self._web_ok = False
        self._closed = False
        self._cmd_cache = (0.0, (), ())  # (什么时候查的, AstrBot 认的指令名, 其中 reset / new 的完整名字和别名)
        # B6（catchup-10）：撤回了哪些（fishkit 的 RecallBook：按「平台:机器人号|群」分开记，留「最长补多久」那么久，存进 state.json 的 recalled）
        self.recalls = fk.RecallBook(keep=self._recall_keep(), data=(self.store.data or {}).get("recalled"))
        self._resets = {}  # 对话 -> 他最后一次发 reset / new 的时间（这之前的不补；只在内存里，心跳里清）
        self._xs_tried = {}  # 会话 -> 上次因为别的会话回上了、跨会话补它的全局故障的时间（B6：每个会话 30 分钟最多一次）
        self._queued = {}  # 排着队、还没交出去的补回：token -> 对话（B6：他先开口了就从这里拿出来并进他那一轮）
        # B7：贴表情 / 私聊通知管理员每天几次（state.json 的 quota：一次都没用过的存档不多出这个键）
        self.quota = standalone.DailyQuota((self.store.data or {}).get("quota"))
        self._mutes = {}  # (平台, 群) -> (查的时间, 禁言状态)：没装群管说了算时自己查的（缓存 BAN_TTL 秒）
        self._react_dead = set()  # (平台, 私聊 / 群) 贴表情的接口报过错的：这次运行里不再试
        self._reacted = TTLMap(cap=2000)  # 这次运行里贴过表情的消息（「平台|群 / 私聊|对方|消息 id」）：同一条不贴两遍、不白占每天的名额
        self._noadmin_day = ""  # 哪天说过「开着通知管理员、可是 admins_id 里没有数字 QQ」（每天只说一次）
        # B8（catchup-09）：体检 + 协议端自检 + 演习（规则、拼字在 core/checkup.py）
        self._probes = {}  # 平台 -> 最近一次协议端自检的结果（只在内存里：每次 QQ 连上以后重跑）
        self._st_tasks = {}  # 平台 -> 正在跑的那一次自检
        self._st_at = {}  # 平台 -> 上一次自检开始的时间（SELFTEST_EVERY 秒里只跑一次）
        self._meta_at = {}  # 平台 -> 这次运行最后一次收到 NapCat 元事件（连上 / 心跳）的时间（体检「断线识别」）
        self._st_nap = asyncio.sleep  # 自检等元事件用的 sleep（真时间；单测换成假的）
        self._ck_cache = None  # (什么时候查的, 体检结果)：缓存 checkup.CACHE_SEC 秒
        self._ck_logged = set()  # 这次运行开机那几次体检已经写进日志的问题行（同一行不写两遍）
        self._ck_said = False  # 开机体检的汇总那一行写过没有
        self._ck_gate = checkup.Throttle(checkup.CMD_EVERY)  # 「/补回 体检」同一个群 30 秒只回一次
        self._plats_ready = False  # 平台都加载出来了（on_platform_loaded / on_astrbot_loaded 来过，或者热重载起来时平台已经在了）
        self._plat_up_at = 0.0  # 第一次看到平台加载出来的时间（这之后 BOOT_GRACE 秒里 QQ 还没连上不算问题）
        self._astr_ready = False  # on_astrbot_loaded 来过（之后再装上的别家插件写一行让路日志）
        self._yields_now = []  # 让路表里检测到的（on_plugin_loaded / on_plugin_unloaded 重算）
        self._register_web()

    async def initialize(self):
        fk.install_log_scrubber(PLUGIN_NAME)  # 兜底：本插件日志里 5 位以上的数字换成 [号]（各处另外逐个打码，这一层防漏网）
        self._log_store()
        self._probe_caps()
        prev = self.tr.prev_hb
        restored = bool(self._store_info.get("restored"))
        # 存档坏了、用的是备份：备份里的「收到过 / 补过」不全（最多差一天），这次不跑开机补回（宁少勿重；要补就 /补回 现在）
        boot = self._on() and should_boot(prev, self.tr.prev_clean, self._boot_t) and not restored
        if restored and self.tr.owed:
            # 备份里的欠账不一定还对（可能早补过了，备份里的「补过」又不全）：不接着补（宁少勿重）
            self.tr.owed = []
            self.tr.dirty = True
        if boot:
            self._open_boot(prev)  # 开补之前先记一笔「重启那段」的欠账（下面马上落盘）
        else:
            self.tr.drop_prev_open()  # 不跑开机补回：上次运行收到了、还没走到模型那一步的几条算有结果了（宁少勿重）
            self._seen_prev = dict(self.tr.qq_seen)  # NapCat 之后才重新连上：从上次最后一次收到它的东西算断了多久
            self._inflight = set(self.tr.pending_inflight)  # 热重载：上次正在等模型回的那几条多半还在流水线里
        self.tr.hb = time.time()
        self._save(force=True)
        self._start_loops()
        try:
            self._subscribe()  # 热重载插件时平台已经在了
        except Exception as e:
            self._log("warning", f"挂 NapCat 元事件出错：{e!r}")
        if boot:
            self._booting = True
            self._boot_task = self._spawn(self._boot_wait())
        gap = max(0, self._boot_t - prev)
        self._log("info", view.log_boot(VERSION, self._on(), prev, self.tr.prev_clean, boot, gap, self._hhmm(prev) if prev else "",
                                        restored=restored), n=0)
        if not boot and self._on() and not restored and self.tr.owed:
            # 热重载 / 秒重启（不跑开机补回）：上次还欠着的接着补，但不新开开机那段（B5：catchup-C2 ②）
            self._log("info", view.log_resume(view.owed_lines(self.tr.owed, None, self.mask, time.time(), self._tz())), n=0)
            self._spawn(self._resume())
        if self._plat_ids():  # 热重载：平台已经在了（冷启动时插件比平台先加载，等 on_platform_loaded）
            self._plats_ready, self._plat_up_at = True, time.time()
        self._yields_now = self._yield_rows()
        await self._boot_checkup()  # B8：开机体检，只把问题行 + 一行汇总写进日志

    async def terminate(self):
        self._closed = True
        self._unsubscribe()
        tasks = [t for t in list(self._tasks) + self._loops if not t.done()]
        for t in tasks:
            t.cancel()
        if tasks:
            # 先让正在补的那几次收尾（B5：没派的放回 pending / failed / 延后，欠账放回去）再存 —— 不然它们晚一步才改，改的存不下来
            try:
                await asyncio.wait(tasks, timeout=TERM_WAIT)
            except Exception:  # noqa: BLE001
                pass
        self._sync_seen()
        self.tr.hb = time.time()
        await self._flush(clean=True)  # 带 clean=True：下次起来认得出是正常关的（热重载 / 秒重启不跑开机补回）
        try:
            fk.remove_log_scrubber(PLUGIN_NAME)  # 热重载会新建实例：不摘会越装越多（新实例的 initialize 会再装上）
        except Exception:
            pass

    # ───────── 配置 / 存档 / 日志 ─────────
    def _on(self):
        return self._conf()["enabled"]

    # ───────── 面板操控（统一做法十一）：就地改配置、「这一阵」先不补 ─────────
    def _confedit(self):
        """面板就地改本插件配置（fk.ConfEdit：只认 CONF_PANEL 里的键，按 schema 校验（数字的范围 = 配置页滑块的范围），
        save_config() 两版都不重载插件，记下面板改过的：被开着的配置弹窗盖回去时面板顶上挂一条）"""
        if self._conf_ed is None:
            self._conf_ed = fk.ConfEdit(self.config, checkup.SCHEMA, CONF_PANEL, store=self.store, context=self.context,
                                        on_change=self._conf_log)
        return self._conf_ed

    def _conf_log(self, r):
        """面板改了配置：记一行审计日志（改了哪项、原来是什么；不带号码），体检缓存作废（下次读就是新的）"""
        self._ck_cache = None
        self._log("info", f"面板里改了配置「{r.get('label')}」：{r.get('old_text')} → {r.get('new_text')}（save_config，不用重载插件）")

    @staticmethod
    def _to(t):
        """「到 16:00」「到明天 08:00」（跟 fishkit 的写法一样：钟点前面空一格）"""
        t = str(t or "")
        return "到" + (" " if t[:1].isascii() else "") + t

    def _hold_now(self, now=None):
        """「这一阵」先不补开着没有 → fishkit Holds 那一行（until_text、left…）/ None（到点的读的时候顺手清掉、记一行日志）"""
        try:
            return self.holds.active(HOLD_KIND, HOLD_GK, now=now)
        except Exception:  # noqa: BLE001  读不了当没设（只会更松，不会误拦）
            return None

    def _hold_why(self, now=None):
        """拦下时记进「没补」的原因：「面板设了先不补（到 16:00）」；没设 → ''"""
        try:
            return self.holds.why(HOLD_KIND, HOLD_GK, now=now)
        except Exception:  # noqa: BLE001
            return ""

    def _hold_info(self, now=None):
        """给体检 / 面板的：{"on", "why", "until_text", "left"}（left 写成「1 小时 5 分」）"""
        h = self._hold_now(now)
        if not h:
            return {"on": False, "why": "", "until_text": "", "left": ""}
        return {"on": True, "why": self._hold_why(now), "until_text": str(h.get("until_text") or ""),
                "left": fk.left_text(h.get("left") or 0)}

    def _hold_log(self, event, h):
        """「这一阵」设 / 撤 / 到点恢复：记一行日志（只有「所有对话」和到几点，没有号码），体检缓存作废"""
        till = self._to(h.get("until_text"))
        if event == "add":
            text = f"这一阵：面板设了先不补，{till}自己恢复（这段时间里本来要补的都不补；面板「这一阵」里能撤销）"
        elif event == "undo":
            text = f"这一阵：面板撤销了「先不补」（原来{till}）→ 之后该补的照常补"
        else:
            text = f"这一阵：面板设的「先不补」到点了（原来{till}）→ 之后该补的照常补"
        self._ck_cache = None
        self._log("info", text)

    def _hold_skip(self, u, skipped=None):
        """派发流水线里（_prep / _launch）：「这一阵」先不补开着 → (SKIP, 原因)，按条数记进「没补」；没设 → None。
        这段的不补了：这几条记成「收到过」（当时处理过 —— 跟被别的插件故意拦下一样，不算补过），之后哪一路（下一次掉线翻到同一段、
        手动补）都不再捡；「没回上」的记录由 _go 拿掉（SKIP 那一路），延后的不放回去"""
        why = self._hold_why()
        if not why:
            return None
        if skipped is not None:
            skipped[why] = skipped.get(why, 0) + (len((u or {}).get("lines") or []) or 1)
        now = time.time()
        for k in flight.unit_keys(u or {}):
            if k:
                self.tr.heard(k, now, opened=False)
        return flight.SKIP, why

    def _conf(self):
        """配置 → 干净的 dict（规则在 core/conf.py 的 parse_conf：写坏的用默认值、越界的夹住）"""
        return parse_conf(self.config)

    def _recall_keep(self):
        """撤回记录留多久（秒）：「最长补多久」那么久（撤回总在那条消息之后，比它还早的本来就不补了），至少 10 分钟"""
        try:
            return max(600.0, float(self._conf()["max_age_min"]) * 60)
        except Exception:  # noqa: BLE001
            return 7200.0

    def _log(self, level, text, n=300):
        """本插件的日志：带 [掉线补回] 前缀；fk.clip 先打掉 5 位以上的数字再截（先截再打会把号码截成 4 位碎片漏出去）。
        群号 / QQ / 名字 / UMO 在拼这一句之前已经打过码（core/view.py）；n=0 不截"""
        try:
            getattr(logger, level)(fk.clip(f"{TAG} {text}", n))
        except Exception:
            pass

    def _remask(self):
        """老的掉线记录里拼好的「群 7001 小橙」「私聊 阿木」、note 里的号码：拆出原值、重打一遍码（幂等），改了就标脏、尽快存回去"""
        try:
            outs, changed = [], False
            for o in self.tr.outages:
                o2, ch = migrate_outage(o, self.mask)
                outs.append(o2)
                changed = changed or ch
            if changed:
                self.tr.outages = outs
                self.tr.dirty = True
        except Exception as e:
            self._log("warning", f"整理老的掉线记录时出了错，照常用：{e!r}")

    def _names(self, pid, wake=True):
        """它认哪些名字：配置里填的；QQ 昵称默认不算（「机器人又挂了」只是提到它），配置开了才算；
        B6（catchup-14）：不是符号的唤醒前缀（至少 2 个字，「小鱼」）也在这张清单里。
        复查（11-27）：认人的时候分开 —— 配置里的名字、昵称按任意位置认（wake=False 拿这张表），唤醒词只在一句话开头才算
        （core/pick.py wake_called：AstrBot 也只认开头）；「我家小鱼又不吃东西了」不算找它"""
        c = self._conf()
        return bot_names(c["names"], self._nick.get(pid, ""), c["nick_counts"], wake=self._wake_words() if wake else ())

    def _wake_all(self):
        """AstrBot 配置里的 wake_prefix（原样，空的不要）"""
        try:
            ps = list(self.context.get_config().get("wake_prefix") or [])
        except Exception:
            ps = []
        return [str(p) for p in ps if str(p or "").strip()]

    def _cmd_prefixes(self):
        """指令前缀（这些开头的一律当指令：不补、不拼）：wake_prefix 里的符号（「/」「#」这种），再加上「/」。
        B6（catchup-14）：「小鱼」这种唤醒词挪到 _wake_words（以前也放这里：「小鱼 在吗」整条当指令丢掉了）"""
        syms, _ = split_wake(self._wake_all())
        return tuple(dict.fromkeys(list(syms) + ["/"]))

    def _wake_words(self):
        """wake_prefix 里不是符号的（「小鱼」「bot」）：剥掉以后剩下的以 AstrBot 的指令名开头才算指令（core/pick.py cmd_head）"""
        _, words = split_wake(self._wake_all())
        return words

    def _cmd_table(self):
        """AstrBot 的指令表（star_handlers_registry，内部结构：拿不到就只认前缀、reset / new 只认字面的）→ (指令名们, reset / new 的名字们)。
        指令名含别名、指令组；reset / new 按原来的指令名认（_original_command_name：WebUI 里改过名、加过别名的也认得），
        只认不在指令组里的那种（别的插件「xx reset」这种子指令不算重置对话）。缓存 60 秒"""
        now = time.time()
        if now - self._cmd_cache[0] < 60:
            return self._cmd_cache[1], self._cmd_cache[2]
        names, resets, got = set(), set(), False
        try:
            from astrbot.core.star.star_handler import star_handlers_registry

            for h in star_handlers_registry:
                for f in getattr(h, "event_filters", None) or []:
                    fn = getattr(f, "get_complete_command_names", None)
                    if not callable(fn):
                        continue
                    got = True
                    full = [str(n).strip() for n in (fn() or []) if str(n or "").strip()]
                    names.update(full)
                    orig = str(getattr(f, "_original_command_name", "") or getattr(f, "command_name", "") or "")
                    parents = [p for p in (getattr(f, "parent_command_names", None) or []) if p]
                    if orig in RESET_CMDS and not parents:
                        resets.update(full)
        except Exception:
            pass  # 拿不到就只认前缀
        if not got or not resets:
            resets = set(RESET_CMDS)  # 指令表拿不到 / 里面没有：只认字面的 reset / new
        self._cmd_cache = (now, tuple(sorted(names)), tuple(sorted(resets)))
        return self._cmd_cache[1], self._cmd_cache[2]

    def _cmd_names(self):
        """AstrBot 现在认的指令名（含别名、指令组）：补的那条 @ 着它 / 是私聊，一开头是这些就会被当成指令执行（不带「/」也会）"""
        return self._cmd_table()[0]

    def _reset_names(self):
        """reset / new（重置对话、新对话）的完整名字和别名（B6：catchup-10）"""
        return self._cmd_table()[1]

    def _is_reset(self, text, scene, how=""):
        """在线收到的这一条是不是 reset / new（会真的被 AstrBot 当成重置执行的那种）：私聊都算；群里要以前缀 / 唤醒词开头，
        或者 @ 了它、引用了它（how 是 _event_info 认的「@ 了你」「引用了你的话」）"""
        resets = set(self._reset_names())
        ok, via, name = cmd_head(text, self._cmd_prefixes(), tuple(self._cmd_names()) + tuple(resets), self._wake_words())
        if not (ok and name in resets):
            return False
        return scene == "private" or via in ("prefix", "wake") or how in ("@ 了你", "引用了你的话")

    def _prune_rules(self, now, conf):
        """心跳里清 B6 的几张小表：撤回记录（留「最长补多久」那么久）、reset 的时间、跨会话补过的时间"""
        try:
            self.recalls.keep = self._recall_keep()
            n0 = len(self.recalls.dump())
            self.recalls.prune(now)
            if len(self.recalls.dump()) != n0:
                self.tr.dirty = True
        except Exception:  # noqa: BLE001
            pass
        keep = conf["max_age_min"] * 60 + 3600
        self._resets = {k: t for k, t in self._resets.items() if now - t < keep}
        self._xs_tried = {k: t for k, t in self._xs_tried.items() if now - t < GLOBAL_EVERY}

    def _tz(self, umo=None):
        """时区跟 AstrBot 的 timezone 走（fk.Clock）：给了 umo 时 4.30 读这个会话生效的配置、4.29.4 读默认配置；
        认不出（写错、没装 tzdata 的冷门名字）= 北京时间（不退回服务器的时区）"""
        try:
            return (fk.Clock(self.context, umo=umo) if umo else self.clock).tz or BEIJING
        except Exception:
            return BEIJING

    def _hhmm(self, ts):
        from .core.notes import hhmm

        return hhmm(ts, time.time(), self._tz())

    def _log_store(self):
        """开机读存档的情况记一条（正常的不说）：v0.1.0 的格式升级了 / 坏了用备份 / 坏了从空开始 / 读不了（只读）。
        体检那一批用 self.store.health() / self._store_info"""
        i = self._store_info or {}
        if i.get("from") == 1:
            self._log("info", "存档是 v0.1.0 的格式：升级成新格式（只加了 schema 和 open，老的键一个没动）"
                      + ("，升级前在 backups 里备份了一份" if i.get("backup") else "；升级前的备份没成，照样升级"))
        if i.get("restored"):
            self._log("warning", "存档坏了：已用 backups 里最近的一份备份恢复，坏的那份改名成 .broken 留着"
                      "（备份里的「收到过 / 补过」不全，这次不跑开机补回；要补就 /补回 现在）")
        elif i.get("health"):
            self._log("warning", str(i["health"]))

    # ───────── 能力检测 / 会话开关（B3）─────────
    def _probe_caps(self):
        """开机探一次（core/caps.py）：fk.host_caps + 本插件的几行，存进 self.caps（体检、面板用）。只把有问题的写进日志"""
        try:
            host = fk.host_caps(self.context)
        except Exception:  # noqa: BLE001
            host = {}
        try:
            ps = (self.context.get_config() or {}).get("provider_settings") or {}
        except Exception:  # noqa: BLE001
            ps = {}
        try:
            self.caps = caps.boot_caps(self.context, host, temp_part=TextPart is not None, web=self._web_ok,
                                       streaming=fk.streaming_on(ps))
        except Exception as e:  # noqa: BLE001
            self.caps = dict(host)
            self._log("warning", f"能力检测出错（照常跑）：{e!r}")
            return
        if self.caps.get("streaming"):
            self._log("info", "AstrBot 开着「流式输出」：补回那一轮按非流式发（这样才 @ 得上人、「这期间已经回过就不发」才拦得住）；"
                              "真人那一轮在模型回完那一步记「回过他了」（发完那一步可能不来）")
        if not self.caps.get("temp_part"):
            self._log("warning", "拿不到 AstrBot 的本轮临时段（TextPart）：补回那一轮不加事实段（照样补，模型只看到合成的那条）")
        if not self.caps.get("busy_probe"):
            self._log("warning", "查不到「这个会话是不是正在回」（4.30 的 active_turn、4.29.4 的 _ACTIVE_AGENT_RUNNERS 都拿不到）："
                                 "AstrBot 的内部结构可能改了")

    def caps_rows(self):
        """能力行（core/caps.py caps_rows）：开机探的 + NapCat 元事件现在挂没挂上；
        B7（caps.b7_rows）：被禁言先不补、不补别家机器人、私聊通知管理员、没补的贴表情 —— 拿不到时会怎样"""
        rows = caps.caps_rows(self.caps, hooked=bool(self._subs))
        try:
            rows += caps.b7_rows(self._conf(), admins=len(self._admin_ids()), react_dead=bool(self._react_dead),
                                 groupadmin=fk.peer(self.context, "groupadmin") is not None,
                                 aiguard=fk.peer(self.context, "aiguard") is not None)
        except Exception:  # noqa: BLE001
            pass
        return rows

    async def _hook_ok(self, event):
        """钩子开头问：这个会话里本插件开着没有（fk.hook_allows：4.30 直接放行；4.29.4 查 sp 的 session_plugin_config，缓存 10 秒）。
        读不到当开着"""
        try:
            return bool(await fk.hook_allows(self.context, event, PLUGIN_NAME))
        except Exception:  # noqa: BLE001
            return True

    async def _session_gate(self, umo):
        """补回之前问：这个会话里本插件还能不能说话、模型开没开 → (能不能, 没补的原因)（core/caps.py session_gate；读不到当能）"""
        try:
            return await caps.session_gate(self.context, umo, PLUGIN_NAME)
        except Exception:  # noqa: BLE001
            return True, ""

    def _busy_now(self, umo, now=None):
        """这个会话是不是正在回（core/caps.py session_busy）：AstrBot 的两条内部探测 + 自己的信号（asking、BusyTracker）→
        {"state": busy / idle / unknown, "host", "how", "own"}。unknown = 当正在回。这一批只备好，B4 发起补回之前用"""
        try:
            return caps.session_busy(self.context, umo, asking=self.tr.asking, tracker=self._busy, now=now)
        except Exception:  # noqa: BLE001
            return {"state": caps.UNKNOWN, "host": caps.UNKNOWN, "how": "出错", "own": ""}

    def _sync(self, clean=False, force=False):
        """Tracker 的改动并进存档：store.data.update（不整个替换 —— 账本那一节、认不出的键都留着）。
        force / clean：没标脏也并（开机那一次要把新的心跳和 clean=False 写下去：起来以后被直接杀掉，下次才认得出没正常关）"""
        if not (self.tr.dirty or clean or force):
            return
        try:
            d = self.tr.dump(clean=clean)
            rc = self.recalls.dump()
            if rc or "recalled" in self.store.data:
                d["recalled"] = rc  # B6：撤回过的（一直没人撤回过的存档不多出这个键：顶层键跟以前一样）
            qd = self.quota.dump()
            if qd or "quota" in self.store.data:
                d["quota"] = qd  # B7：贴表情 / 私聊通知管理员每天几次（两样都默认关：没开过的存档不多出这个键）
            self.store.data.update(d)
            self.store.mark()
            self.tr.dirty = False
        except Exception as e:
            self._log("warning", f"整理存档出错：{e!r}")

    def _save(self, force=False, clean=False):
        """在事件循环里直接写（开机那一次、_flush）：有变化才写、最多 3 秒一次；force 马上写"""
        self._sync(clean=clean, force=force)
        try:
            self.store.save(force=force)
        except Exception as e:
            self._log("warning", f"存档失败：{e!r}")

    async def _save_async(self):
        """存档循环里调：有变化就存（最多 3 秒一次）。写盘放进线程（fsync、每日备份在 Windows 上可能卡几十毫秒）；
        上一次还没写完就这次先不写（下一圈再说）"""
        t = self._wtask
        if t is not None and not t.done():
            return
        self._sync()
        if not self.store.dirty:
            return
        t = self._wtask = asyncio.ensure_future(self.store.save_async())
        t.add_done_callback(lambda f: f.cancelled() or f.exception())  # 出了错也别留「Task exception was never retrieved」
        await asyncio.shield(t)  # 存档循环被取消（关掉）时，这次写盘照样写完：_flush 会等它

    def _save_now(self):
        """马上存一次（B5：欠账开补之前写下）。后台那次写盘还没写完就不抢（它晚一步 os.replace 会拿旧的盖掉新的）：
        并进存档、交给存档循环 3 秒内写"""
        t = self._wtask
        if t is not None and not t.done():
            self._sync()
            return
        self._save(force=True)

    async def _flush(self, clean=False):
        """马上存一次（补完一次、关掉的时候）：后台那次写盘还没写完就先等它（最多 5 秒）——
        不然它晚一步 os.replace，会拿旧的一份盖掉刚写的（比如盖掉关机时的 clean=True，下次热重载就误跑开机补回）"""
        t = self._wtask
        if t is not None and not t.done():
            try:
                await asyncio.wait_for(asyncio.shield(t), 5)
            except Exception:
                pass
        self._save(force=True, clean=clean)

    def _spawn(self, coro):
        try:
            t = asyncio.get_running_loop().create_task(coro)
        except RuntimeError:
            coro.close()
            return None
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    def _start_loops(self):
        if self._loops or self._closed:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._loops = [loop.create_task(self._hb_loop()), loop.create_task(self._save_loop())]

    async def _save_loop(self):
        """AstrBot 被直接关掉时不会调 terminate()：有变化就尽快存（每 3 秒看一次）"""
        while not self._closed:
            await asyncio.sleep(3)
            try:
                await self._save_async()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def _hb_loop(self):
        """心跳：记「还活着」（下次开机拿它算掉线了多久，存档循环 3 秒内写下去）；顺手看看等模型回的那几轮有没有结果、清内存里的表"""
        n = 0
        while not self._closed:
            try:
                await asyncio.sleep(HB_SEC)
                now = time.time()
                self.tr.hb = now
                self.tr.dirty = True
                conf = self._conf()
                if not conf["model_fail"]:
                    self.tr.drop_failed()  # 「模型出错没回上的也补」关了：不记、不补，记着的也不要了
                self.tr.settle_open(now, OPEN_SETTLE)  # 收到了、两分钟还没进模型也没回出去：多半是被别的插件故意拦了 → 算有结果了
                self._failed_eids.prune(now, EID_TTL)
                self._empties.prune(now, EID_TTL)
                self._outcomes.prune(now, EID_TTL)
                self._heard_ev.prune(now, EID_TTL)
                self._busy.prune(now)
                if len(self._stream_noted) > 500:
                    self._stream_noted = {}
                if len(self._deco_noted) > 500:
                    self._deco_noted = {}
                self._sess_tasks = {k: t for k, t in self._sess_tasks.items() if t is not None and not t.done()}
                self._prune_rules(now, conf)
                self._settle(now)
                # 在途的补回：没人在等的也按超时 / 被并走定结局；有结局的留 10 分钟（晚到的钩子还找得到）；漏撤的占位过期清掉
                self.fl.tick_all(self._clock(), self._look)
                self.fl.prune(self._clock())
                self.tr.prune_holds(now)
                if self.holds.sweep(now):  # 「这一阵」到点的清掉（每条记一行「到点了」），存档循环 3 秒内写下去
                    self._ck_cache = None
                if self.tr.deferred:
                    self._kick_release()  # 延后的：只在队列不空时重问一次放没放行（catchup-03）
                self._sync_seen()  # 每个平台最后一次收到 NapCat 的东西并进存档（B5：开机那段从 min(上次心跳, 它) 开始）
                if self._inflight and now - self._boot_t > INFLIGHT_SEC:
                    self._inflight = set()
                n += 1
                if n % 20 == 0:
                    max_age = conf["max_age_min"] * 60
                    self._prune_owed(now, max_age)
                    self.tr.prune(now, keep_sec=max(4 * 3600, max_age + 3600), max_age=max_age)
                self._subscribe()  # 平台重载过的话重新挂上
                self._check_owed(now)  # 欠账：连上了就补（B5；心跳里现问 get_login_info 问得通也算连上了）
            except asyncio.CancelledError:
                raise
            except Exception as e:
                self._log("warning", f"心跳出错：{e!r}")

    # ───────── 别的鱼力max 插件（duck typing）─────────
    def _peer(self, name):
        try:
            md = self.context.get_registered_star(name)
        except Exception:
            return None
        if md is None or not getattr(md, "activated", True):
            return None
        return getattr(md, "star_cls", None)

    def _is_ai(self, uid):
        """认 AI 认出来的别人家的 AI：它发的不补"""
        fn = getattr(self._peer(AIGUARD), "is_bot", None)
        if callable(fn):
            try:
                return bool(fn(str(uid)))
            except Exception:
                return False
        return False

    def _family_gate(self, u, umo):
        """补之前问一圈兄弟插件（fk.family_may_speak：群管说了算的静音 / 禁言、说到做到的「暂时不在」、各家的 fishkit_status）
        → (能不能, 延后的原因)。补回本来就是回找它的（addressed=True：群管让它「安静着」照补）；admin = 原消息发送人是群主 / 群管理员
        （只认 QQ 给的群身份）。没装、没这个方法 → 当它同意；群管说了算调了出错 → 从轻，先不补（fishkit 的规矩）。
        原因写「群管说了算：群管让它静音着」这种（e2e H 段在汇总日志里搜它），过一遍打码"""
        role = str(u.get("role") or "")
        try:
            ok, why, who = fk.family_may_speak(self.context, umo=umo, user_id=str(u.get("uid") or ""), addressed=True,
                                               exclude=("catchup",), admin=role in ("owner", "admin"))
        except Exception:  # noqa: BLE001
            return True, ""
        if ok:
            return True, ""
        return False, f"{yields.peer_label(who)}：{self.mask.text(why, 40) or '现在不行'}"

    def _react_gate(self, u, umo):
        """贴表情之前问兄弟插件（复查 11-27，catchup-C6 原提案：群管说了算让它安静 / 被禁言的群不贴）：贴表情不是在回他的 @，
        是对没补的老消息额外做一个群里看得见的动作 → addressed=False、admin=False（群管「安静」档、「静音」档都不贴，活人感免打扰时段也不贴）。
        出错 / 没装照 fishkit 的规矩（群管说了算出错从轻：先不贴）"""
        try:
            ok, _why, _who = fk.family_may_speak(self.context, umo=umo, user_id=str(u.get("uid") or ""), addressed=False,
                                                 exclude=("catchup",), admin=False)
        except Exception:  # noqa: BLE001
            return False
        return bool(ok)

    def _alive_quiet(self, u):
        """活人感免打扰时段里、又开着「免打扰时被 @ 也不回」：群里的补回会在叫模型之前被它拦下（私聊它不管）→ True = 先延后。
        family_may_speak 在 addressed=True 时不问活人感，这里自己问（quiet_now 的 on 和 at_too 都为真；它的总开关关着不算）。
        不加本插件自己的免打扰时段（复核：免打扰归活人感管，两处配置会打架）"""
        if u.get("scene") != "group":
            return False
        q = fk.peer_call(self.context, "alive", "quiet_now", default=None, on_error=None)
        if not isinstance(q, dict) or not (q.get("on") and q.get("at_too")):
            return False
        return fk.peer_call(self.context, "alive", "alive_on", default=True, on_error=True) is not False

    def _alive_says(self, t0, t1, umo):
        """活人感的兜底在这段时间里、这个会话记了「回不上」吗 → "fail" / "ok" / None（没装、没记、对不上；规则在 core/track.py）"""
        fn = getattr(self._peer(ALIVE), "snapshot", None)
        if not callable(fn):
            return None
        try:
            recent = ((fn() or {}).get("guard") or {}).get("recent") or []
            return alive_says(recent, t0, t1, umo)
        except Exception:
            return None

    # ───────── B7：单独装时的补位（不补的号、自己查禁言）+ 贴表情 + 私聊通知管理员（core/standalone.py）─────────
    def _skips(self, conf=None):
        """配置「不补这些 QQ 号」（core/conf.py 只留纯数字的）→ set"""
        try:
            return set((conf or self._conf()).get("skip_ids") or [])
        except Exception:  # noqa: BLE001
            return set()

    async def _mute_why(self, u, plat=None):
        """群里补之前：它在这个群被禁言着吗（catchup-C5）→ 延后的原因（「被禁言（到 14:30）」/「被禁言（全员禁言）」）/ ''。
        装了群管说了算 → 以它为准（_family_gate 问过了），这里不查；私聊不查。没装：自己问 NapCat（缓存 BAN_TTL 秒），
        查不到 / 出错当没禁言"""
        if str(u.get("scene") or "") != "group" or fk.peer(self.context, "groupadmin") is not None:
            return ""
        pid, gid = str(u.get("pid") or ""), str(u.get("peer") or "")
        sid = str(u.get("self_id") or self._self_ids.get(pid) or "")
        if not gid.isdigit() or not sid.isdigit():
            return ""
        now = time.time()
        hit = self._mutes.get((pid, gid))
        if hit is not None and now - hit[0] < standalone.BAN_TTL:
            st = hit[1]
        else:
            st = await self._probe_mute(plat if plat is not None else self._plat_of(pid), gid, sid)
            self._mutes[(pid, gid)] = (now, st)
            if len(self._mutes) > standalone.BAN_CACHE_MAX:
                for k in sorted(self._mutes, key=lambda x: self._mutes[x][0])[: len(self._mutes) - standalone.BAN_CACHE_MAX]:
                    self._mutes.pop(k, None)
        return standalone.mute_why(st, self._hhmm, now=now)

    async def _probe_mute(self, plat, gid, sid):
        """问 NapCat：get_group_member_info（查它自己：禁言到期时间、它是不是群主 / 管理员）+ get_group_info（全员禁言）→
        core/standalone.py mute_state；哪样问不到就当那样没有（查不到当没禁言）"""
        bot = self._bot(plat) if plat is not None else None
        if bot is None:
            return {}
        member = group = None
        try:
            member = await self._call(bot, "get_group_member_info", timeout=5, self_id=sid, group_id=int(gid), user_id=int(sid))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            member = None
        if standalone.member_role(member) not in ("owner", "admin"):  # 群主 / 管理员不受全员禁言管：不用再问
            try:
                group = await self._call(bot, "get_group_info", timeout=5, self_id=sid, group_id=int(gid))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                group = None
        return standalone.mute_state(member, group)

    @staticmethod
    def _react_target(u, why):
        """一个没补的对话（一次最多补几个对话：多的没补）→ 贴表情的目标：他最后一条冲它说的（addr；没标的当是）"""
        lines = [ln for ln in u.get("lines") or [] if isinstance(ln, dict) and ln.get("addr", True)]
        if not lines:
            return None
        ln = lines[-1]
        mid = str(ln.get("mid") or "")
        if not mid:
            ks = [k for k in ln.get("keys") or [] if k]
            mid = ks[-1].rpartition(":")[2] if ks else ""
        return {"pid": str(u.get("pid") or ""), "scene": str(u.get("scene") or ""), "peer": str(u.get("peer") or ""),
                "uid": str(u.get("uid") or ""), "name": str(u.get("name") or ""), "role": str(u.get("role") or ""),
                "self_id": str(u.get("self_id") or ""), "mid": mid, "t": float(ln.get("t") or 0), "why": why}

    async def _react(self, targets, conf):
        """没补的贴个表情（catchup-C6，react_skipped 开着才做）：每个对话在他最后一条找它的消息上贴一个（set_msg_emoji_like）。
        不 @、不发消息、不调模型；别家 AI、不补的号、被群管说了算让它安静 / 静音 / 禁言的群（_react_gate：不按「回他的 @」问）、
        活人感免打扰、自己查到被禁言的群不贴；
        接口报错就这次不贴、这次运行里这个平台的这一种（私聊 / 群）也不再试；每天最多 REACT_DAILY 个（先占名额，贴不上退回）→ 贴了几个"""
        if not conf.get("react_skipped") or not targets or self._closed:
            return 0
        skips, day, n, done = self._skips(conf), self.clock.day(), 0, set()
        for x in targets:
            pid, scene, peer, uid, mid = (str(x.get(k) or "") for k in ("pid", "scene", "peer", "uid", "mid"))
            k = (pid, scene, peer, uid)
            rk = f"{pid}|{scene}|{peer}|{mid}"
            if k in done or rk in self._reacted or (pid, scene) in self._react_dead or not mid.isdigit() or uid in skips or self._is_ai(uid):
                continue
            done.add(k)
            u = dict(x, self_id=str(x.get("self_id") or self._self_ids.get(pid) or ""))
            if not self._react_gate(u, caps.umo_for(pid, scene, peer)) or self._alive_quiet(u):
                continue
            plat = self._plat_of(pid)
            bot = self._bot(plat) if plat is not None else None
            if bot is None or await self._mute_why(u, plat):
                continue
            tok = self.quota.reserve("react", day, standalone.REACT_DAILY)
            self.tr.dirty = True
            if tok is None:
                self._log("info", f"今天贴的表情到上限了（{standalone.REACT_DAILY} 个）：剩下没补的不贴了")
                break
            try:
                await self._call(bot, "set_msg_emoji_like", timeout=5, self_id=u["self_id"] or None, message_id=int(mid),
                                 emoji_id=standalone.REACT_EMOJI, set=True)
            except asyncio.CancelledError:
                self.quota.refund(tok)
                raise
            except Exception as e:  # noqa: BLE001
                self.quota.refund(tok)
                self._react_dead.add((pid, scene))
                self._log("info", f"贴表情的接口报错了（{self.mask.text(repr(e), 80)}）：这次不贴了，这次运行里也不再试"
                                  "（多半不是 NapCat，别的协议端没有 set_msg_emoji_like）")
                continue
            self._reacted.put(rk, True)
            n += 1
        if n:
            self._log("info", f"没补的 {n} 个对话贴了表情（太久以前 / 一次补不完的；不 @、不发消息）")
        return n

    def _admin_ids(self):
        """AstrBot 的 admins_id 里的数字 QQ（默认的「astrbot」不算；core/standalone.py admin_ids）"""
        try:
            cfg = self.context.get_config() or {}
        except Exception:  # noqa: BLE001
            cfg = {}
        try:
            return standalone.admin_ids(cfg.get("admins_id"))
        except Exception:  # noqa: BLE001
            return []

    def _notify_admin(self, rec, kind, pid, back=None, conf=None):
        """掉线后私聊告诉管理员（catchup-21，notify_admin 开着才做）：重启 / 断线那次掉线满 10 分钟、或者有没补的 →
        私聊 admins_id 里每个数字 QQ 一条固定格式的摘要（core/view.py notify_text：打码、不带原话）。用那次掉线的平台、走
        context.send_message；30 分钟最多 1 条、每天最多 10 条（先占名额，一个都没发出去就退回）→ 发的那一趟（task）/ None"""
        conf = conf or self._conf()
        if not conf.get("notify_admin") or not isinstance(rec, dict) or rec.get("owed") or not pid or pid in ("-", ANY_PID):
            return None
        f = _num(rec.get("from"))
        t = _num(back) or _num(rec.get("to"))
        span = max(0.0, t - f) if f and t else 0.0
        if not standalone.notify_due(kind, span, rec.get("skipped"), rec.get("deferred"), rec.get("notes")):
            return None
        admins = self._admin_ids()
        day = self.clock.day()
        if not admins:
            if self._noadmin_day != day:
                self._noadmin_day = day
                self._log("info", "开着「掉线后私聊告诉管理员」，可是 AstrBot 的「管理员 ID」里没有数字 QQ（默认是 astrbot）：不发"
                                  f"（{checkup.ADMIN_WAY}）")
            return None
        tok = self.quota.reserve("notify", day, standalone.NOTIFY_DAILY, every=standalone.NOTIFY_EVERY)
        self.tr.dirty = True
        if tok is None:
            self._log("debug", "这次掉线不私聊管理员了：30 分钟里说过了 / 今天说够了")
            return None
        text = view.notify_text(rec, self.mask, time.time(), self._tz(), span=span, back=t,
                                off_where=checkup.where_of("plugin:notify_admin", self._astr_version()))
        return self._spawn(self._send_notify(str(pid), admins, text, tok))

    @staticmethod
    def _chain(text):
        """主动发的一条字（context.send_message 要 MessageChain；拿不到就用 MessageEventResult —— 它就是 MessageChain 的子类）"""
        try:
            from astrbot.api.event import MessageChain

            return MessageChain().message(text)
        except Exception:  # noqa: BLE001
            return MessageEventResult().message(text)

    async def _send_notify(self, pid, admins, text, tok):
        """私聊每个管理员一条（每条最多等 NOTIFY_WAIT 秒）；发不出去的记一条打码的日志；一个都没发出去 → 名额退回"""
        sent = 0
        try:
            for qq in admins:
                try:
                    ok = await asyncio.wait_for(self.context.send_message(f"{pid}:FriendMessage:{qq}", self._chain(text)),
                                                standalone.NOTIFY_WAIT)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001
                    self._log("warning", f"私聊通知管理员 {self.mask.uid(qq)} 没发出去：{self.mask.text(repr(e), 80)}"
                                         "（得是它的 QQ 好友）")
                    continue
                if ok is False:
                    self._log("warning", f"私聊通知管理员 {self.mask.uid(qq)} 没发出去：找不到平台 {self.mask.text(pid, 24)}")
                    continue
                sent += 1
        finally:
            if not sent:
                self.quota.refund(tok)
            self.tr.dirty = True
        if sent:
            self._log("info", f"掉线的情况私聊告诉了 {sent} 个管理员（打码的摘要，不带原话）")
        return sent

    # ───────── 平台 / NapCat ─────────
    def _qq_down_note(self, pid):
        """（12-02 真群测试）好几个 QQ 平台、只有一个没连上时写清是哪个（以前只写「QQ 没连上」，看着像整个都没连上）"""
        try:
            n = sum(1 for p in self._platforms() if self._bot(p) is not None)
        except Exception:  # noqa: BLE001
            n = 1
        name = "".join("…" if c.isdigit() else c for c in str(pid)[:20])  # 平台名里有号码的打掉（隐私）
        return f"QQ 没连上（平台「{name}」；别的平台照常）" if n > 1 else "QQ 没连上"

    def _platforms(self):
        out = []
        try:
            insts = list(getattr(getattr(self.context, "platform_manager", None), "platform_insts", None) or [])
        except Exception:
            insts = []
        for p in insts:
            try:
                if p.meta().name == "aiocqhttp":
                    out.append(p)
            except Exception:
                continue
        return out

    @staticmethod
    def _bot(plat):
        bot = getattr(plat, "bot", None)
        if bot is None:
            try:
                bot = plat.get_client()
            except Exception:
                bot = None
        return bot

    async def _call(self, bot, action, timeout=15, self_id=None, **params):
        """调 OneBot 接口（B5：fk.call_onebot —— 带超时；一个适配器连着好几个号时才带 self_id，单号用户跟以前一样）"""
        return await fk.call_onebot(bot, action, self_id=self_id, timeout=timeout, **params)

    def _plat_ids(self):
        """[(平台 id, 平台)]：现在加载着的 aiocqhttp 平台"""
        out = []
        for p in self._platforms():
            try:
                out.append((str(p.meta().id), p))
            except Exception:  # noqa: BLE001
                continue
        return out

    def _subscribe(self):
        """挂到 aiocqhttp 上收元事件（连上了 / 心跳）—— AstrBot 的适配器自己不转这些"""
        plats = self._platforms()
        live = {id(self._bot(p)) for p in plats}
        for k in [k for k in self._subs if k not in live]:  # 平台重载过：旧的那个不用了
            bot, h = self._subs.pop(k)
            try:
                bot.unsubscribe("meta_event", h)
            except Exception:
                pass
        for plat in plats:
            bot = self._bot(plat)
            if bot is None or id(bot) in self._subs or not hasattr(bot, "subscribe"):
                continue
            try:
                pid = plat.meta().id
            except Exception:
                continue

            async def handler(ev, _pid=pid):
                await self._on_meta(_pid, ev)

            try:
                bot.subscribe("meta_event", handler)
                self._subs[id(bot)] = (bot, handler)
            except Exception as e:
                self._log("warning", f"挂不上 NapCat 的连上 / 心跳事件（只能靠重启时的心跳认掉线）：{e!r}")

    def _unsubscribe(self):
        for bot, h in list(self._subs.values()):
            try:
                bot.unsubscribe("meta_event", h)
            except Exception:
                pass
        self._subs.clear()

    async def _on_meta(self, pid, ev):
        """NapCat 的元事件（连上了 / 心跳）。B5：这个平台还欠着「重启那段」（QQ 晚连上 / 一直没连上 / 补到一半被打断）→ 有动静就补它
        （_napcat_seen 为 0、开机这几分钟里连上的都算）；不欠 → 跟以前一样：断开又连上 / 心跳断了一截 → 记一笔「NapCat 那段」。
        热重载起来时 _napcat_seen 是空的：从上次运行最后一次收到它的时间（_seen_prev）算断了多久。
        B8（catchup-09②）：记下「收到过元事件」（体检的断线识别）；连上了（lifecycle.connect）/ 这次运行第一个元事件 → 跑一次协议端自检"""
        try:
            if self._closed:
                return
            self._meta_at[pid] = time.time()
            if self._ws_up(self._plat_of(pid)):
                self._ws_known.add(pid)  # 收到元事件时连接表里有号：这张表准（之后空了 = 断了）
            if not self._on():
                return
            now = time.time()
            last = self._napcat_seen.get(pid, 0.0) or self._seen_prev.get(pid, 0.0)
            mt = ev.get("meta_event_type")
            if mt == "heartbeat":
                try:
                    iv = float(ev.get("interval") or 0) / 1000
                    if iv > 0:
                        self._hb_iv[pid] = iv
                except (TypeError, ValueError):
                    pass
                gap = now - last
                if self._boot_owed(pid):
                    self._kick_recover(pid)
                elif last and gap > max(90.0, 3 * self._hb_iv.get(pid, 30.0)):
                    self._napcat_back(pid, last, now, f"心跳断了 {gap_text(gap)}")
            elif mt == "lifecycle" and ev.get("sub_type") == "connect":
                if self._boot_owed(pid):
                    self._kick_recover(pid)
                elif last:
                    self._napcat_back(pid, last, now, "重新连上")
            self._napcat_seen[pid] = now
            self._seen_prev.pop(pid, None)
            if mt == "lifecycle" and ev.get("sub_type") == "connect":
                self._kick_selftest(pid, force=True)  # 每次连上跑一次（SELFTEST_EVERY 秒里只跑一次）
            elif pid not in self._probes:
                self._kick_selftest(pid)  # 热重载起来、NapCat 没重连：第一个心跳来了就跑
        except Exception as e:
            self._log("warning", f"处理 NapCat 元事件出错：{e!r}")

    def _napcat_back(self, pid, t_from, now, why):
        """NapCat 断开又连上 / 心跳断了一截（catchup-15 ①）→ 记一笔欠账「NapCat 那段」[上次收到它的东西 - 30 秒, 现在]（马上落盘）
        → 排一趟补欠账（_recover：先等 WAIT_SEC）。正在补的时候又闪断：并进还没开补的那一笔（没有就另记一笔），这一趟补完接着补"""
        running = self._rec_running(pid)
        e = self.tr.owe(pid, "napcat", t_from - 30, now, "还没补完")
        self._napcat_at = now
        self._save_now()
        if running:
            self._log("info", f"NapCat 又{why}：并进排着的那一次补回（从 {self._hhmm(_num(e.get('from'), t_from - 30) + 30)} 看起）")
            self._rec_again[pid] = True
            return
        self._log("info", f"NapCat {why}（上次收到它的东西是 {self._hhmm(t_from)}）→ {WAIT_SEC} 秒后看看那段时间有没有漏掉的")
        self._kick_recover(pid)

    async def _napcat_pause(self):
        """下一轮之前：离最近一次连上不到 WAIT_SEC 秒就等够（让 QQ 把离线消息同步下来）"""
        wait = self._napcat_at + WAIT_SEC - time.time()
        if wait > 0:
            await self._nap(min(wait, WAIT_SEC))

    # ───────── 欠账（B5：catchup-C2 / 18）：开机各等各的、连上一个补一个、没补完的接着补 ─────────
    def _open_boot(self, prev):
        """开机要补（上次没正常关 / 中间空得够久）：上次 open 着的并进被打断的（pending：派发以后才删）；开补之前先记一笔「重启那段」。
        这时还不知道有哪几个平台（插件比平台先加载）：pid="*"，看到平台时（_split_any）分给每个平台一份。
        起点：上次心跳、被打断的里最早的那条取早的，再往前 60 秒；某个平台最后一次收到 NapCat 的东西更早（NapCat 先断、AstrBot 跟着又重启）
        → 那个平台从它开始（froms）。都仍受「最长补多久」管着（翻记录、挑的时候按它截）"""
        self.tr.open_to_pending()
        base = min([float(prev)] + [_num(r.get("t"), prev) for r in self.tr.pending]) - 60
        froms = {pid: t - 60 for pid, t in self.tr.qq_seen.items() if 0 < t - 60 < base}
        a = self.tr.owe(ANY_PID, "restart", base, 0.0, WAIT_WHY, froms=froms)  # 上次开机那一笔还没分出去（刚起来就又没了）：并进去
        self._boot_base = _num(a.get("from"), base)
        self._boot_froms = {str(k): _num(v, base) for k, v in (a.get("froms") or {}).items()} if isinstance(a.get("froms"), dict) else {}

    def _split_any(self, plats):
        """开机那一笔（pid="*"）→ 分给现在看得到的每个 aiocqhttp 平台一份（各从各的起点），然后划掉它。
        这个平台上次就欠着「重启那段」（没补完又重启了）：并进那一笔（起点取早的）"""
        a = self.tr.owed_any()
        if a is None or not plats:
            return
        base = _num(a.get("from"))
        froms = a.get("froms") if isinstance(a.get("froms"), dict) else {}
        for pid, _ in plats:
            self._boot_split.add(pid)
            self.tr.owe(pid, "restart", min(base, _num(froms.get(pid), base)), _num(a.get("to")), str(a.get("why") or WAIT_WHY))
        self.tr.settle_owed([a.get("id")])

    def _ensure_boot_owed(self, pid):
        """开机这一趟里迟到的平台（分「*」那一笔时它还没加载）：照开机那一刻算的起点给它记一份「重启那段」"""
        if pid in self._boot_split or self._boot_base is None:
            return
        self._boot_split.add(pid)
        self.tr.owe(pid, "restart", min(self._boot_base, self._boot_froms.get(pid, self._boot_base)), 0.0, WAIT_WHY)

    def _boot_owed(self, pid):
        """这个平台还欠着「重启那段」、而且没在补 → True（"*" 那一笔还没分的话先分）"""
        if self.tr.owed_any() is not None:
            self._split_any(self._plat_ids())
        return any(not e.get("scene") for e in self.tr.owed_of(pid, kinds=("restart",), idle=True))

    def _rec_running(self, pid):
        t = self._rec_tasks.get(pid)
        return t is not None and not t.done()

    async def _login_ok(self, pid, plat):
        """现问一次 get_login_info（5 秒）：问得通 → 记下它的 QQ 号、昵称 → True"""
        bot = self._bot(plat)
        if bot is None:
            return False
        try:
            d = await self._call(bot, "get_login_info", timeout=5, self_id=self._self_ids.get(pid))
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            return False
        uid = str(d.get("user_id") or "") if isinstance(d, dict) else ""
        if not uid:
            return False
        self._self_ids[pid] = uid
        self._nick[pid] = str(d.get("nickname") or "")
        self._napcat_ok[pid] = self._clock()
        if self._ws_up(plat):
            self._ws_known.add(pid)
        return True

    async def _boot_wait(self):
        """开机（B5：catchup-C2 ① + catchup-18 按复核缩过的部分）：每个 aiocqhttp 平台各等各的 —— 问得通 get_login_info 的那个先补
        （_kick_recover），别的接着等（每 2 秒问一次）。等满 BOOT_WAIT 还没连上的不放弃：欠账留着（「QQ 一直没连上」），
        之后第一次连上（lifecycle.connect / NapCat 的心跳 / 心跳里现问问得通）再补，仍按「最长补多久」算。
        不做「一个适配器挂多个号」的改键（复核砍掉）：同一个适配器只当一个平台等"""
        end = self._clock() + BOOT_WAIT
        done, plats = set(), []
        try:
            while not self._closed and self._on():
                plats = self._plat_ids()
                self._split_any(plats)
                for pid, plat in plats:
                    if pid in done:
                        continue
                    self._ensure_boot_owed(pid)
                    if await self._login_ok(pid, plat):
                        done.add(pid)
                        self._kick_recover(pid)
                if plats and all(pid in done for pid, _ in plats):
                    break
                if self._clock() >= end:
                    break
                await self._nap(2)
            late = [pid for pid, _ in plats if pid not in done]
            if not self._closed and self._on() and (late or not plats):
                for pid in late:
                    for e in self.tr.owed_of(pid, kinds=("restart",), idle=True):
                        if not e.get("scene"):
                            e["why"] = NEVER_WHY
                a = self.tr.owed_any()
                if a is not None:
                    a["why"] = NEVER_WHY
                self.tr.dirty = True
                self._log("warning", view.log_never(BOOT_WAIT // 60, late, self.mask))
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"开机等 QQ 连上那一步出了错（欠账留着，心跳里接着看）：{e!r}")
        finally:
            self._booting = False

    async def _resume(self):
        """热重载 / 秒重启起来（不跑开机补回，B5）：上次还欠着的接着补 —— 不新开开机那段，只补欠账里记着的。
        平台还没加载（秒重启时平台比插件晚）就等一会儿；QQ 还没连上：心跳里接着看（_check_owed），连上了（lifecycle.connect）马上补"""
        try:
            for _ in range(30):
                if self._closed or self._plat_ids():
                    break
                await self._nap(2)
            self._check_owed(time.time())
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"接着补欠账那一步出了错（下次心跳再看）：{e!r}")

    def _check_owed(self, now=None):
        """心跳里（B5）：有欠账、没在补的平台 → 连上了就补（_recover 先现问：NapCat 最近有动静就不问，没动静问一次 get_login_info）。
        开机还在等 QQ 的那几分钟不看（_boot_wait 自己每 2 秒问）"""
        if self._closed or not self._on() or not self.tr.owed or self._booting:
            return
        now = time.time() if now is None else now
        plats = self._plat_ids()
        self._split_any(plats)
        for pid, plat in plats:
            if self._rec_running(pid) or not self.tr.owed_of(pid, ready=True, now=now):
                continue
            self._kick_recover(pid, probe=plat)

    def _kick_recover(self, pid, probe=None):
        """排一趟「补这个平台的欠账」（同一个平台同时只有一趟：正在补就记一下，这一趟补完再看一遍）。
        probe：先现问一次连没连上（心跳里看的那种），没连上就不补"""
        if self._closed or not self._on():
            return None
        t = self._rec_tasks.get(pid)
        if t is not None and not t.done():
            self._rec_again[pid] = True
            return t
        if not self.tr.owed_of(pid, ready=True, now=time.time()):
            return None
        t = self._spawn(self._recover(pid, probe))
        if t is not None:
            self._rec_tasks[pid] = t
        return t

    async def _recover(self, pid, probe=None):
        """补这个平台的欠账（B2 的 go() 循环：core/track.py drain）：先等 WAIT_SEC（让 QQ 把离线消息同步下来），再一轮一轮拿欠账补 ——
        重启那段 → NapCat 那段 → 只欠一个对话的（拿不到记录）；补的时候 NapCat 又闪断了（catchup-15 ①），新记的那笔下一轮接着补"""
        rounds = 0
        try:
            if probe is not None and not await self._conn_ok(pid, probe):
                return
            await self._nap(WAIT_SEC)
            while not self._closed:
                self._rec_again.pop(pid, None)
                self._rec_skip[pid] = set()
                rounds = await drain(lambda: self._owed_take(pid), self._owed_run, closed=lambda: self._closed or not self._on(),
                                     pause=self._napcat_pause, max_rounds=DRAIN_ROUNDS)
                if not self._rec_again.pop(pid, None):
                    break
            if not self._closed and rounds >= DRAIN_ROUNDS and self.tr.owed_of(pid, kinds=("napcat",), ready=True):
                self._log("info", f"NapCat 来回闪断了 {rounds} 轮还没停：剩下的那段等它下次连上再补")
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"补欠账的时候出了错（下次心跳再看）：{e!r}")
        finally:
            self._rec_skip.pop(pid, None)
            # 拿了还没来得及补的（总开关中途关了 / 被关掉打断）：放回去接着欠（正在补的那一组 _owed_run 自己已经收过尾）
            left = [e.get("id") for e in self.tr.owed if str(e.get("pid") or "") == str(pid) and e.get("id") in self.tr.owed_busy]
            if left:
                self.tr.release_owed(left)

    def _owed_take(self, pid):
        """drain 的 take：这个平台现在能补的欠账（没在补、到了再试的时间、这一趟没试过）→ 拿走（标成正在补）→
        {(平台, 种类, 是不是只欠一个对话): [那几笔]}；顺序：重启那段 → NapCat 那段 → 别的 → 只欠一个对话的"""
        if self._closed or not self._on():
            return {}
        es = self.tr.take_owed(pid, now=time.time(), skip=self._rec_skip.get(pid) or ())
        rank = {"restart": 0, "napcat": 1}
        groups = {}
        for e in sorted(es, key=lambda x: (bool(x.get("scene")), rank.get(x.get("kind"), 2), _num(x.get("from")))):
            groups.setdefault((pid, str(e.get("kind") or "manual"), bool(e.get("scene"))), []).append(e)
        return groups

    async def _owed_run(self, gk, entries):
        """drain 的 run：补一组欠账（同一个平台、同一种）。一整段的（重启 / NapCat）→ 照原样翻那一段（到现在为止）；
        只欠一个对话的 → 只翻那几个对话（原来那一次的时间窗）。补完了划掉、没补完放回去（_settle_owed）"""
        pid, kind, conv = gk
        now = time.time()
        t_from = min(_num(e.get("from"), now) for e in entries)
        convs = [(str(e.get("scene")), str(e.get("peer"))) for e in entries] if conv else None
        t_to = (max(_num(e.get("to")) for e in entries) if conv else 0.0) or now + 2
        pend = self._pending_hints(pid, t_from, t_to, convs)
        track = {}
        back = self._back_of(kind, entries)
        try:
            await self._run(kind, t_from, t_to, pending=pend, only_pid=pid, convs=convs, track=track, back=back)
        except asyncio.CancelledError:
            self._settle_owed(pid, entries, track, pend, cancelled=True)
            raise
        except Exception as e:  # noqa: BLE001  这一组出错不连累后面几组
            self._settle_owed(pid, entries, track, pend, error=e)
            self._log("warning", f"补欠账那一次出了错（这一笔放回去，过 5 分钟再试）：{e!r}")
        else:
            self._settle_owed(pid, entries, track, pend)

    def _back_of(self, kind, entries):
        """这几笔欠账里「它恢复的那一刻」（B6：catchup-05）→ 秒 / None（不是重启 / 断线那段：老样子）：
        记着 back 的（只欠一个对话的那种）用它；断线那段 = 连上的时间（记欠账时的 to）；重启那段 = 这次开机（插件起来之前它说不了话，
        QQ 连上之前也说不了）。几笔并在一起补的取最晚的（保守：恢复以后它说的话多算几句「回过他了」，宁少勿重）。
        热重载接着补上次的「重启那段」：用这次起来的时间（上次连上以后它回的照旧算回过，保守）"""
        if kind not in ("restart", "napcat"):
            return None
        vals = []
        for e in entries or ():
            b = _num(e.get("back"))
            if b > 0:
                vals.append(b)
            elif e.get("scene"):
                continue  # 只欠一个对话、又没记 back（B6 以前记的）：这一笔不给（老样子）
            elif kind == "napcat" and _num(e.get("to")) > 0:
                vals.append(_num(e.get("to")))
            elif kind == "restart":
                vals.append(float(self._boot_t))
        return max(vals) if vals else None

    def _settle_owed(self, pid, entries, track, pend=(), cancelled=False, error=None):
        """一组欠账补完 / 没补完以后（_owed_run）：
          收集完了（派发那一步被关掉也算：没派的 _go 已经放进延后）→ 一整段的：这个平台连上了就划掉，没连上放回去（「QQ 一直没连上」）；
            只欠一个对话的：这次翻到了就划掉，又没拿到算试了一次（OWED_TRIES 次不成就不再试）；翻完了的对话里那几条被打断的（pending）删掉
          还在收集就被关掉 / 出错 → 原样放回去（出错的算试了一次）。
        复查（11-27）：QQ 没连上（问不到 get_login_info，一个对话都没翻）→ 只欠一个对话的也一律原样放回去（「QQ 一直没连上」，不算试过）；
          只欠一个对话的只有这次真翻到了（good）才划掉 —— 以前落到最后的 else 被当成补完划掉了，那段再也不补"""
        now = time.time()
        ids = [e.get("id") for e in entries]
        st = (track.get("plats") or {}).get(pid)
        finished = bool(track.get("done") or (cancelled and track.get("queued")))
        if not finished or st is None:
            gone = self.tr.release_owed(ids, fail=error is not None, now=now)
            self._rec_skip.setdefault(pid, set()).update(ids)
        else:
            strike, back, bad = [], [], []
            good = st.get("good") or set()
            for e in entries:
                c = (str(e.get("scene") or ""), str(e.get("peer") or ""))
                if not st.get("ok"):
                    back.append(e.get("id"))  # QQ 没连上 / 整段先停了：原样放回去（不算试过）
                elif not e.get("scene"):
                    strike.append(e.get("id"))
                elif c in (st.get("bad") or {}):
                    bad.append(e.get("id"))
                elif c in good:
                    strike.append(e.get("id"))  # 这次翻到了
                else:
                    back.append(e.get("id"))  # 前面连着拿不到、这次没翻它（skip）/ 没轮到它：放回去，不算试过
            self.tr.settle_owed(strike)
            if back:
                # QQ 没连上：连上了马上补（心跳里现问）；连着几个都拿不到记录（卡住了）：隔 OWED_RETRY 秒再试，不算试过
                self.tr.release_owed(back, why=str(st.get("why") or NEVER_WHY) if not st.get("ok") else "", now=now,
                                     delay=OWED_RETRY if st.get("skip") else 0.0)
                self._rec_skip.setdefault(pid, set()).update(back)
            gone = self.tr.release_owed(bad, fail=True, now=now)
            if st.get("ok"):
                self.tr.forget_pending(self._pending_done(pend, st))
        for e in gone:
            self._log("info", view.log_owed_gone(e, f"试了 {int(_num(e.get('n')))} 次都没成", self.mask, now, self._tz()))

    @staticmethod
    def _pending_done(pend, st):
        """这一趟翻完了的对话里那几条被打断的（不知道是哪个对话的那种：这个平台一个对话都没出错才算）→ 它们的消息 id"""
        good, bad = st.get("good") or set(), st.get("bad") or {}
        keys = []
        for r in pend or ():
            c = (str(r.get("scene") or ""), str(r.get("peer") or ""))
            if (c[0] and c in good) or (not c[0] and not bad):
                keys += [k for k in (r.get("keys") or [r.get("key")]) if k]
        return keys

    def _pending_hints(self, pid, t_from, t_to, convs=None):
        """上次被打断的（pending）里这个平台、这段时间里的（convs 给了：只要这几个对话的）→ 当线索（对话照样翻、这几条照补）。
        热重载起来的头几分钟，上次正在等模型回的那几条不拿（多半还在流水线里：self._inflight）"""
        cs = {(str(s), str(p)) for s, p in convs} if convs is not None else None
        out = []
        for r in self.tr.pending:
            if str(r.get("pid") or "") != str(pid):
                continue
            if not (t_from - 1 <= _num(r.get("t"), t_from) <= t_to + 1):
                continue
            if cs is not None and (str(r.get("scene") or ""), str(r.get("peer") or "")) not in cs:
                continue
            if any(k in self._inflight for k in (r.get("keys") or [r.get("key")]) if k):
                continue
            out.append(r)
        return out

    def _sync_seen(self):
        """每个平台最后一次收到 NapCat 的东西并进存档（qq_seen，B5：NapCat 先断、AstrBot 跟着又重启时，开机那段从它开始）"""
        try:
            for pid, t in list(self._napcat_seen.items()):
                if float(t) > self.tr.qq_seen.get(pid, 0.0):
                    self.tr.qq_seen[pid] = float(t)
        except Exception:  # noqa: BLE001
            pass

    def _prune_owed(self, now, max_age):
        """过期的欠账清掉（跟「最长补多久」一起过期），每一笔写一行日志"""
        for e in self.tr.prune_owed(now, max_age):
            self._log("info", view.log_owed_gone(e, "超过「最长补多久」了", self.mask, now, self._tz()))

    # ───────── 补一次 ─────────
    def _running(self):
        """锁被占着（正在收集要补的：翻聊天记录、去重、占位）：「/补回 现在」、面板的「手动补一次」这时都回「正在补，等这一次补完」，
        不排队等（catchup-15 ⑤）。派发、等结局在锁外：这时再补一次是安全的（占着的、在途的别的路不捡，同一会话照样一个一个来），
        不拦 —— 不然刚补完一条、汇总那一行还没写，手动补就被拦了"""
        return self._lock.locked()

    async def _run(self, kind, t_from, t_to, pending=(), only_pid=None, include_failed=False, failed_umo=None, paused=False,
                   given=None, given_skipped=None, convs=None, track=None, back=None, also=None, before=None):
        """看 [t_from, t_to] 这段时间里有没有冲它说的、它没回的 → 每个对话合成一条交给模型（同一会话一个一个来、先补一个探路）
        → 等各自的结局 → 记下来 → (补了几个对话, 说明（打码的，日志里那一行）, 这次的掉线记录 / None)。
        锁只包住「收集要补的」（翻聊天记录、拿模型出错的、去重、占位）；派发在锁外（catchup-15 ⑤）。
        paused：连同探路失败、先停下的那几条一起拿（任何一个会话回上了一句）；given：直接给的对话（延后的放行了，不翻聊天记录），
        given_skipped：放行之前就不补了的（让路期间过期…）。
        convs（B5）：只翻这几个对话（欠着的那几个：拿不到记录）；track（B5）：给了就填上走到哪一步了 —— plats：各平台收集的情况，
        queued：收集完、排好了，done：派发、等结局都完了（补欠账那一路 _owed_run 按它决定划不划掉）。
        back（B6：catchup-05）：它恢复的那一刻（重启 / 断线那段才给）—— 翻记录时这以后它说的话不算「回过他了」。
        also / before（B6：catchup-07）：另外这几个会话里全局故障、出错早于 before 的「没回上」也一起拿。
        B7：太久以前 / 一次补不完而没补的，开了「没补的贴个表情」就在派发完以后贴（_react）；重启 / 断线那段补完，开了「掉线后私聊告诉管理员」
        就排一条私聊（_notify_admin，后台发，不耽误这一趟返回）"""
        if not self._on():
            return 0, "「开启 鱼力max · 掉线补回」关着：不补", None
        self._runs += 1
        try:
            reacts = []  # B7：要贴表情的（_collect 里太久以前的、_queue 里一次补不完的）
            async with self._lock:
                conf, now = self._conf(), time.time()
                skipped, notes = dict(given_skipped or {}), []
                if given is None:
                    units, notes, plats = await self._collect(t_from, t_to, now, conf, skipped, pending=pending, only_pid=only_pid,
                                                              kind=kind, convs=convs, window=track is not None and convs is None,
                                                              back=back, reacts=reacts)
                    if track is not None:
                        track["plats"] = plats
                else:
                    units = list(given)
                if include_failed and conf["model_fail"]:
                    units += self._failed_units(now, conf, skipped, umo=failed_umo, paused=paused, also=also, before=before)
                units = self._queue(units, conf, skipped, reacts=reacts)
                if track is not None:
                    track["queued"] = True
            done, later = await self._go(kind, units, t_from, t_to, conf, skipped)
            if track is not None:
                track["done"] = True
            n_react = 0
            if reacts and not self._hold_why():  # 「这一阵」先不补开着：没补的也不贴表情（群里看得见的动作一样先不做）
                try:
                    n_react = await self._react(reacts, conf)
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001  贴表情出错不连累这一次的记录
                    self._log("warning", f"贴表情那一步出了错（不贴了）：{self.mask.text(repr(e), 120)}")
            rec = self._outage_rec(kind, t_from, t_to, done, later, skipped, notes)
            if n_react:
                rec["reacted"] = n_react
            if convs is not None:
                rec["owed"] = True  # 接着补欠着的那几个对话（日志那一行开头写明，不跟原来那一次混）
            self.tr.log_outage(rec)
            await self._flush()
            line = view.run_line(rec, self.mask)
            self._log("info", line, n=0)
            try:
                self._notify_admin(rec, kind, only_pid, back, conf)
            except Exception as e:  # noqa: BLE001
                self._log("warning", f"排私聊通知管理员那一步出了错（不发了）：{self.mask.text(repr(e), 120)}")
            return len(rec["units"]), line, rec
        finally:
            self._runs -= 1

    async def _collect(self, t_from, t_to, now, conf, skipped, pending=(), only_pid=None, kind="", convs=None, window=False, back=None,
                       reacts=None):
        """（在锁里）翻聊天记录 → ([对话], [备注], {平台: {"ok": 收集完了没有, "why": 没收集完的原因, "good": 翻完了的对话,
        "bad": {对话: 原因}, "skip": 这次没翻的对话}})。
        别的补回占着的、延后着的消息不捡（core/pick.py holding）。convs 给了（B5）：只翻这几个对话（欠着的那几个），不问最近会话。
        某个对话重试完还拿不到（core/history.py）：用已经拿到的照补，这个对话记一笔欠账、下次再试（convs 给了的不另记：那几笔自己记试了几次）。
        连着 HIST_BREAK 个对话都拿不到（NapCat 连着但卡住了：每页都要等超时）：这个平台剩下的这次先不翻 ——
        补欠账的那一整段（window）放回去接着欠；手动补那种：剩下的每个对话记一笔欠账；只翻欠着的那几个：没翻的放回去（不算试过）。
        热重载起来的头几分钟，上次正在等模型回的那几条不当成要重补的（self._inflight：多半还在流水线里）。
        B6：back（它恢复的那一刻）给 pick 的 covered_until；撤回了的、他后来 reset 的不补；翻到他发过 reset，他更早的没回上 / 延后也划掉。
        B7：不补的号（skip_ids）、「之后群里的几句」（group_after_lines，别人原话里的长数字用 fk.scrub_digits 换）交给 pick；
        reacts 给了、又开着「没补的贴个表情」：太久以前、一条都没补上的那几位最后一条找它的消息放进去"""
        max_age = conf["max_age_min"] * 60
        units, notes, plats = [], [], {}
        pend_keys = {k for r in pending for k in (r.get("keys") or [r.get("key")]) if k}
        redo_all = (self.tr.redo_keys(include_failed=conf["model_fail"]) - self._inflight) | pend_keys
        held_all = self.tr.held_keys()
        prefixes, wake = self._cmd_prefixes(), self._wake_words()
        cmds, resets = self._cmd_names(), self._reset_names()
        skips = self._skips(conf)
        want_react = reacts is not None and bool(conf.get("react_skipped"))
        for plat in self._platforms():
            pid = plat.meta().id
            if only_pid and pid != only_pid:
                continue
            bot = self._bot(plat)
            if bot is None:
                continue
            st = plats[pid] = {"ok": False, "why": NEVER_WHY, "good": set(), "bad": {}, "skip": set()}
            self_id = await self._self_id(pid, bot)
            if not self_id:
                notes.append(note_rec("", "", self._qq_down_note(pid), self.mask))
                continue
            st["ok"] = True
            todo = ([(str(s), str(p)) for s, p in convs] if convs is not None
                    else await self._convs(bot, pid, t_from, now, conf, pending))
            names = self._names(pid, wake=False)  # 唤醒词另给（wake=wake）：只在开头才算叫它（复查 11-27）
            pre = pid + ":"
            done = {k[len(pre):] for k in self.tr.done if k.startswith(pre)}
            seen = {k[len(pre):] for k in self.tr.seen if k.startswith(pre)}
            redo = {k[len(pre):] for k in redo_all if k.startswith(pre)}
            holding = {k[len(pre):] for k in held_all if k.startswith(pre)}
            streak, made = 0, []  # 连着几个对话拿不到记录；这一趟记下的对话级欠账
            for scene, peer in todo:
                if streak >= HIST_BREAK:
                    st["skip"].add((scene, peer))
                    continue
                if scene not in ("private", "group") or not conf[scene]:
                    st["good"].add((scene, peer))  # 这一种关着：不补，也不欠
                    continue
                # 先按对话粗查一次 AstrBot 的会话开关（catchup-11）：关了本插件 / 关了 AI / 被拉黑 / 不在白名单的，聊天记录都不用翻
                # （还没翻记录、不知道有几条：记成这个对话的备注；交出去之前 _prep 再按条数记进「没补」）
                ok, why = await self._session_gate(caps.umo_for(pid, scene, peer))
                if not ok:
                    notes.append(note_rec(scene, peer, why, self.mask))
                    st["good"].add((scene, peer))
                    continue
                got_h = await self._history(bot, scene, peer, max(t_from, now - max_age - 600), pid=pid)
                msgs = got_h.msgs
                if got_h.ok:
                    streak = 0
                    st["good"].add((scene, peer))
                else:
                    streak += 1
                    st["bad"][(scene, peer)] = HISTORY_WHY
                    notes.append(note_rec(scene, peer, "拿不到聊天记录", self.mask))
                    self._log("warning", view.log_history_owed(scene, peer, got_h, self.mask))
                    if convs is None:
                        had = {x.get("id") for x in self.tr.owed}
                        e = self.tr.owe(pid, kind or "manual", t_from, t_to, HISTORY_WHY, scene=scene, peer=peer, back=back or 0.0)
                        if e.get("id") not in had:
                            made.append(e.get("id"))  # 新记的（并进以前那一笔的不算）
                    if not msgs:
                        continue
                scope = recall_scope_for(pid, self_id, scene, peer)
                reset_at = {}
                ro = [] if want_react else None
                got, sk = pick(
                    msgs, scene, self_id, t_from, t_to, now, max_age, conf["max_lines"], names=names,
                    done=done, seen=seen, redo=redo, is_ai=self._is_ai, cmd_prefixes=prefixes, cmd_names=cmds,
                    holding=holding, covered_until=back, recalled=lambda mid, _s=scope: self.recalls.recalled(mid, scope=_s),
                    reset_names=resets, wake=wake, reset_at=reset_at,
                    skip_ids=skips, after_n=conf.get("group_after_lines", 0), scrub=fk.scrub_digits, react_out=ro,
                )
                for x in ro or ():
                    reacts.append(dict(x, pid=pid, scene=scene, peer=str(peer), self_id=self_id))
                for k, v in sk.items():
                    skipped[k] = skipped.get(k, 0) + v
                for uid, t_r in reset_at.items():
                    # 他发过 reset / new：他这个对话更早的「没回上」、延后的也不补了（被打断的这一趟翻完了自己会删）
                    n_r = self._note_reset(unit_key(pid, scene, peer, uid), t_r, pending=False, log=False)
                    if n_r:
                        skipped[RESET_WHY] = skipped.get(RESET_WHY, 0) + n_r
                for u in got:
                    u.update(pid=pid, scene=scene, peer=str(peer), self_id=self_id, key=unit_key(pid, scene, peer, u["uid"]),
                             _src="history")
                    for ln in u["lines"]:
                        ln["keys"] = [pre + ln["mid"]]
                    units.append(u)
            if st["skip"]:
                notes.append(note_rec("", "", f"{BREAK_WHY}：这次还有 {len(st['skip'])} 个对话没翻（下次再试）", self.mask))
                self._log("warning", f"平台 {self.mask.text(pid, 24)} 连着 {HIST_BREAK} 个对话都拿不到聊天记录（NapCat 可能卡住了）："
                                     f"剩下的 {len(st['skip'])} 个这次先不翻，记成欠账下次再试")
                if window:
                    st["ok"], st["why"] = False, BREAK_WHY  # 这一整段放回去接着欠（过 OWED_RETRY 秒从头翻）
                    self.tr.settle_owed(made)  # 这一趟刚记的那几个对话不用另记了：从头翻那一整段时会再翻到
                elif convs is None:
                    for s, p in st["skip"]:
                        e = self.tr.owe(pid, kind or "manual", t_from, t_to, BREAK_WHY, scene=s, peer=p, back=back or 0.0)
                        e["next"] = time.time() + OWED_RETRY  # 别马上又去敲卡住的 NapCat
        return units, notes, plats

    def _failed_units(self, now, conf, skipped, umo=None, paused=False, also=None, before=None):
        """模型出错没回上的（自己记的）→ 对话；umo = 只拿这个会话的（它好了），None = 都拿（手动补）；
        paused：探路失败、先停下的那几条不管哪个会话的也一起拿（任何一个会话回上了一句）。
        B5：派发以后才删（take_failed(keep=True)：补到一半被关掉，没派的还在 failed 里）—— 交出去 / 放进延后 / 不补了的时候 _forget_failed；
        别人家的 AI、只剩指令、合成时被挤掉的那几条（跟以前拿走就扔一样）这里就删。
        B6：also / before —— 另外这几个会话里全局故障、出错早于 before 的也拿（catchup-07）；撤回了的、他后来重置了对话的那几行不补
        （按行去掉，记进「没补」；一整条都不剩的删掉）"""
        recs = []
        skips = self._skips(conf)
        for r in self.tr.take_failed(now, conf["max_age_min"] * 60, umo=umo, paused=paused, keep=True, also=also, before=before):
            if str(r.get("uid") or "") in skips:  # B7：配置里不补的号（跟认 AI 分开记）
                skipped[SKIP_WHY] = skipped.get(SKIP_WHY, 0) + 1
                self.tr.forget_failed(r.get("keys") or [r.get("key")])
                continue
            if self._is_ai(r.get("uid")):
                skipped["别人家的 AI"] = skipped.get("别人家的 AI", 0) + 1
                self.tr.forget_failed(r.get("keys") or [r.get("key")])
                continue
            gone = {}
            r2 = self._strip_failed(r, gone)
            for k, v in gone.items():
                skipped[k] = skipped.get(k, 0) + v
            if r2 is None:
                self.tr.forget_failed(r.get("keys") or [r.get("key")])
                continue
            recs.append(r2)
        units = merge_failed(recs, conf["max_lines"], self._cmd_prefixes(), self._cmd_names(), self._wake_words())
        kept = {k for u in units for k in flight.unit_keys(u)}
        for r in recs:
            ks = [k for k in (r.get("keys") or [r.get("key")]) if k]
            if ks and not (set(ks) & kept):
                self.tr.forget_failed(ks)
        for u in units:
            u["_src"] = "failed"
        return units

    def _held_by_other(self, tok):
        """→ 判一行是不是被别的补回占着（不是 tok 这一批的）"""
        tok = str(tok or "")

        def bad(ln):
            for k in ln.get("keys") or ():
                h = self.tr.holder(k) if k else ""
                if h and h != tok:
                    return True
            return False

        return bad

    def _queue(self, units, conf, skipped, reacts=None):
        """（在锁里）这一批补哪些：两条路捡到同一条只补一次、补够两次的那几行去掉（catchup-15 ⑥）、别的补回占着的悄悄去掉、
        一次最多几个对话 → 占上位（拆锁以后靠它防两次补回同时派同一条）→ 这一批的对话（按最后一条的时间排）。
        B7：reacts 给了、开着「没补的贴个表情」：一次补不完、被挤掉的那几个（翻记录来的；「没回上」那一路的还留在 failed 里、下次照补，不贴）
        放进去"""
        toks = {u.get("_tok") for u in units if u.get("_tok")}
        n0 = sum(len(u["lines"]) for u in units)
        units = dedupe_units(units)  # 聊天记录和「模型出错没回上」两条路捡到同一条：只补一次
        n1 = sum(len(u["lines"]) for u in units)
        if n1 < n0:
            skipped["两条路都捡到了（只补一次）"] = n0 - n1
        kept = []
        for u in units:  # 补够两次的那几行去掉，同一个对话里别的照补（catchup-15 ⑥：以前一行补够了整个对话都不补）
            u2, n_tried = drop_tried(u, self.tr.tries, MAX_TRIES)
            if n_tried:
                skipped[TRIED] = skipped.get(TRIED, 0) + n_tried
            if u2 is not None:
                u2, _ = flight.drop_lines(u2, self._held_by_other(u2.get("_tok")))
            if u2 is not None:
                kept.append(u2)
        units = sorted(kept, key=lambda u: (u["last"]))
        if len(units) > conf["max_convs"]:
            skipped[standalone.MAXCONV_WHY] = len(units) - conf["max_convs"]
            dropped = units[: len(units) - conf["max_convs"]]
            units = units[-conf["max_convs"]:]  # 留最近的
            if reacts is not None and conf.get("react_skipped"):
                for u in dropped:
                    t = self._react_target(u, standalone.MAXCONV_WHY) if u.get("_src") == "history" else None
                    if t:
                        reacts.append(t)
        now = time.time()
        for u in units:
            u["_tok"] = u.get("_tok") or uuid.uuid4().hex
            self.tr.hold(flight.unit_keys(u), u["_tok"], now)
            for ln in u["lines"]:  # 排队时补过几次：派之前再看一眼，多了 = 这一会儿被别的路补过了
                ln["_tries"] = max([self.tr.tries(k) for k in ln.get("keys") or [] if k] or [0])
        for t in toks - {u["_tok"] for u in units}:
            self.tr.unhold(by=t)  # 带着占位进来（延后的放行了）、这一批又不派的：撤掉
        return units

    async def _go(self, kind, units, t_from, t_to, conf, skipped):
        """（锁外）一批对话按会话排队派出去、等结局（core/flight.py run_batch）→
        (交出去的 [(对话, 结局, 原因)], 这一次没补上、放回延后 / 先停下的 [(对话, 结局, 原因)])"""
        for u in units:
            u.setdefault("cause", kind)
            u.setdefault("t_from", t_from)
            u.setdefault("t_to", t_to)
            if u.get("_tok"):
                self._queued[u["_tok"]] = u  # 排着队（B6：他先开口了，_fold 从这里把他的拿出来并进他那一轮）
        launched = set()

        async def prep(u):
            try:
                r = await self._prep(u, skipped)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001  一个对话出错不连累后面几个（跟以前的 _send_units 一样）
                self._log("warning", view.log_send_fail(u, e, self.mask))
                self._queued.pop(u.get("_tok"), None)
                return self._build_failed(u, skipped=skipped)  # 复查（11-27）：这次没建成 ≠ 不该补：放回延后（最多 BUILD_MAX 次），不扔
            if r[0] == flight.GO and r[1] is not None and u.get("_tok") in self._queued:
                self._queued[u["_tok"]] = r[1].u  # 再查过一遍的那份（并进他那一轮时挪进延后的是它）
            elif r[0] != flight.GO:
                self._queued.pop(u.get("_tok"), None)
            return r

        async def launch(u, p):
            try:
                r = await self._launch(u, p)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self._log("warning", view.log_send_fail(u, e, self.mask))
                return flight.SKIP, ""
            finally:
                self._queued.pop(u.get("_tok"), None)  # 交出去了 / 延后了 / 不补了：不再算排着队
            if r[0] == flight.GO:
                launched.add(u.get("_tok"))
            return r

        try:
            res = await flight.run_batch(
                units, prep=prep, launch=launch, flights=self.fl, sleep=self._nap, clock=self._clock,
                gap_sec=conf["gap_sec"], look=self._look, closed=lambda: self._closed, wake=self._wake,
            )
        except asyncio.CancelledError:
            now = time.time()
            for u in units:  # 关掉了：没交出去的放回去（存进 state.json，下次起来接着补）
                self._queued.pop(u.get("_tok"), None)
                if u.get("_tok") not in launched and u.get("_src") != "failed":
                    self._defer_unit(u, flight.CLOSED_WHY, now)  # 翻记录来的、延后放出来的 → 延后
                # 「没回上」那一路来的（B5）：还在 failed 里（派发以后才删），原样留着，等这个会话回上了一句再补
                self.tr.unhold(by=u.get("_tok"))
            raise
        except Exception:
            for u in units:  # 排队本身出了错（不该有）：撤掉占位再往外抛（不留下永远占着的）
                self._queued.pop(u.get("_tok"), None)
                self.tr.unhold(by=u.get("_tok"))
            raise
        done, later, paused = [], [], []
        now = time.time()
        for u, end, why, flt in res:
            self._queued.pop(u.get("_tok"), None)
            if flt is not None:
                (later if end == flight.STEERED and flt.meta.get("deferred") else done).append((u, end, why))
            elif end in (flight.DEFERRED, flight.SKIPPED) and why == flight.FOLD_WHY:
                later.append((u, flight.DEFERRED, why))  # 他先开口了：已经挪进延后、并进了他那一轮（B6），这里不再放一遍
            elif end == flight.DEFERRED:
                self._defer_unit(u, why, now)
                later.append((u, end, why))
            elif end == flight.PAUSED:
                paused.append(u)
            else:  # 不补了（会话开关不让 / 派之前再查一次全去掉了 / 建了几次都没建成）：「没回上」里同样的那几条也不留（跟以前拿走就扔一样）
                self._forget_failed(u)
            self.tr.unhold(by=u.get("_tok"))
        if paused:
            n = sum(len(u.get("lines") or []) for u in paused)
            for u in paused:
                self._forget_failed(u)  # 原来那几条（B5：还在 failed 里）换成下面这一份
            if conf["model_fail"]:  # 记成「没回上」（带着原来的行和键）：任何一个会话回上了一句就一起放出来
                skipped[PAUSE_WHY] = skipped.get(PAUSE_WHY, 0) + n
                for u in paused:
                    self.tr.add_failed(flight.failed_rec(u, PAUSE_WHY, now, umo=self._umo_of(u), kind=u.get("cause"), paused=True,
                                                         t_from=u.get("t_from"), t_to=u.get("t_to")),
                                       now, down=False)
                    later.append((u, flight.PAUSED, PAUSE_WHY))
                self._log("info", view.log_pause(len(paused), n))
            else:
                # 复查（11-27）：「模型出错没回上的也补」关着 —— 以前这几条就扔了（欠账那笔已经当补完划掉，掉线那段再也不补），
                # 日志却写着「回上了一句再接着补」（开关关着时 _session_back 一开头就 return）。现在放进延后（存档里），
                # 过 PAUSE_HOLD 秒再试一次（不等哪个会话回上；还按原消息的时间算「最长补多久」）
                for u in paused:
                    self._defer_unit(u, flight.PAUSE_RETRY_WHY, now, hold=flight.PAUSE_HOLD)
                    later.append((u, flight.DEFERRED, flight.PAUSE_RETRY_WHY))
                self._log("info", view.log_pause_retry(len(paused), n, flight.PAUSE_HOLD // 60))
        return done, later

    def _build_failed(self, u, why=flight.BUILD_WHY, skipped=None):
        """复查（11-27）：派之前这次没建成（平台正在重载、合成的那条建不出来 / 出异常、群里的 @ 没建上）→ (DEFER, 原因)：放回延后，
        心跳里放行时再建；同一个对话 BUILD_MAX 次都没建成 → (SKIP, 原因)：不补了，按条数记进「没补」
        （以前一律 SKIP：模型出错那一路的、延后放出来的就永久丢了）"""
        n = int(u.get("_builds") or 0) + 1
        u["_builds"] = n
        if n >= flight.BUILD_MAX:
            if skipped is not None:
                skipped[flight.BUILD_GIVEUP] = skipped.get(flight.BUILD_GIVEUP, 0) + len(u.get("lines") or [])
            self._log("info", view.log_rec(u, f"：{flight.BUILD_GIVEUP}（{n} 次）", self.mask))
            return flight.SKIP, flight.BUILD_GIVEUP
        return flight.DEFER, why

    def _outage_rec(self, kind, t_from, t_to, done, later, skipped, notes):
        """这一次的掉线记录：交出去的每个对话带着结局（发出 / 被清空 / 出错 / 被并走…）；没补上的另放 later；
        延后的按原因记条数（日志那一行接「；延后：<原因> N 条」）"""
        items = list({(x["scene"], x["peer"], x["what"]): x for x in notes}.values())
        dsum = {}
        for u, end, why in later:
            if end in (flight.DEFERRED, flight.STEERED):
                k = self.mask.text(why or "延后", 60)
                dsum[k] = dsum.get(k, 0) + len(u.get("lines") or [])
        return {
            "kind": kind, "from": t_from + (60 if kind == "restart" else 30 if kind == "napcat" else 0), "to": t_to,
            # 对话存结构化的原值（按群 / 按人过滤要用）+ 算好的打码 where；备注同样（「群#k3fa 拿不到聊天记录」）
            "at": time.time(),
            "units": [dict(unit_rec(u, self.mask), end=flight.END_TEXT.get(end, end or "")) for u, end, why in done],
            "later": [dict(unit_rec(u, self.mask), end=flight.END_TEXT.get(end, end or ""), why=self.mask.text(why, 60))
                      for u, end, why in later],
            "skipped": skipped, "deferred": dsum, "notes": items, "note": "；".join(dict.fromkeys(x["text"] for x in items)),
        }

    def _umo_of(self, u):
        return str(u.get("_umo") or u.get("_umo0") or caps.umo_for(u.get("pid"), u.get("scene"), u.get("peer")))

    def _defer_unit(self, u, why, now=None, umo0=None, umo=None, tok=None, hold=0.0):
        """一个对话放进延后队列（不算补过；存进 state.json；心跳每 30 秒重问一次，放行了照补，按原消息的时间算过期）。
        「没回上」里同样的那几条拿掉（B5：现在在延后里了，不然放行补完以后那一路又补一遍）；tok：这一条在途时占位用的那个。
        复查（11-27）：带上这个对话已经几次没建成（_builds）；hold：这么多秒以内先不放行（探路失败、「模型出错也补」关着）"""
        now = time.time() if now is None else now
        u0 = str(umo0 or u.get("_umo0") or caps.umo_for(u.get("pid"), u.get("scene"), u.get("peer")))
        self.tr.defer(flight.defer_rec(
            u, self.mask.text(why, 60) or "延后", now, umo=u0, run_umo=str(umo or u.get("_umo") or u0), kind=u.get("cause") or "",
            t_from=u.get("t_from") or 0, t_to=u.get("t_to") or 0, tries=int(u.get("_steers") or 0),
            builds=int(u.get("_builds") or 0), hold=hold,
        ))
        self._forget_failed(u, tok)

    def _forget_failed(self, u, tok=None):
        """这个对话交出去了 / 放进延后了 / 不补了（B5：派发以后才删）：「没回上」里带着它这几条的记录拿掉；
        别的补回占着的那几条不动（那一路自己会收尾）→ 拿掉了几条"""
        mine = {"", str(u.get("_tok") or ""), str(tok or "")}
        keys = [k for k in flight.unit_keys(u) if self.tr.holder(k) in mine]
        return self.tr.forget_failed(keys) if keys else 0

    def _plat_of(self, pid):
        try:
            return next((p for p in self._platforms() if p.meta().id == pid), None)
        except Exception:  # noqa: BLE001
            return None

    def _recheck(self, u, counts=None):
        """派之前再查一次（catchup-15 ⑤）：补够两次的、别的补回占着的、排队这一会儿被别的路补过的（补过的次数比排队时多了）那几行去掉。
        B6：挪进了延后的（他先开口了，并进了他那一轮：_fold）、正并进那一轮的、撤回了的、他后来重置了对话的也去掉
        （counts 给了：撤回 / 重置按原因记条数）"""
        u, _ = drop_tried(u, self.tr.tries, MAX_TRIES)
        if u is None:
            return None
        other = self._held_by_other(u.get("_tok"))
        dk = self.tr.deferred_keys()
        ukey = str(u.get("key") or "")

        def bad(ln):
            if other(ln):
                return True
            ks = [k for k in ln.get("keys") or () if k]
            n0 = int(ln.get("_tries") or 0)
            if any(self.tr.tries(k) > n0 for k in ks):
                return True
            if any(k in dk or self.tr.is_folding(k) for k in ks):
                return True
            why = self._gone_why(u, ukey, ln.get("t") or 0, ks)
            if why and counts is not None:
                counts[why] = counts.get(why, 0) + 1
            return bool(why)

        u, _ = flight.drop_lines(u, bad)
        return u

    def _folded_away(self, u):
        """这个对话的几行被挪进了延后 / 正并进他那一轮（他先开口了：_fold）"""
        dk = self.tr.deferred_keys()
        return any(k in dk or self.tr.is_folding(k) for k in flight.unit_keys(u))

    async def _make_event(self, plat, u):
        """一个对话 → 合成一条他发来的消息（OneBot 格式）→ convert_message + create_event → 事件 / None。
        B7（core/payload.py build）：群里 [@ 它] + 各行文字 + 掉线时发的图（2 小时以内、有 url 的，最多 media_max 张）+ 冲它说的那一行原本带的
        引用（AstrBot 的适配器会自己 get_msg 拉回原文）；带了几张图记在 u["_n_imgs"]（事实段写「其中 N 张图是掉线时发的」）"""
        last = u["lines"][-1]
        self_id = str(u.get("self_id") or self._self_ids.get(u.get("pid")) or "")
        uid, group = str(u["uid"]), u["scene"] == "group"
        try:
            media_max = self._conf()["media_max"]
        except Exception:  # noqa: BLE001
            media_max = 0
        built = compose.build(u, self_id, group=group, now=time.time(), media_max=media_max)
        text, segs = built["text"], built["segs"]
        u["_n_imgs"] = built["n_imgs"]
        mid = last.get("mid") or ""
        payload = {
            "post_type": "message",
            "message_type": "group" if group else "private",
            "sub_type": "normal" if group else "friend",
            "message_id": int(mid) if str(mid).isdigit() else mid,
            "user_id": int(uid) if uid.isdigit() else uid,
            "self_id": int(self_id) if self_id.isdigit() else self_id,
            "time": int(time.time()),
            "message": segs,
            "raw_message": text,
            "font": 0,
            "sender": {"user_id": int(uid) if uid.isdigit() else uid, "nickname": u["name"], "card": u["name"] if group else "", "role": u.get("role") or "member"},
        }
        if group:
            payload["group_id"] = int(u["peer"]) if str(u["peer"]).isdigit() else u["peer"]
        from aiocqhttp import Event

        abm = await plat.convert_message(Event.from_payload(payload))
        if abm is None:
            return None
        if group:
            u["_at_lost"] = self._at_lost(abm, self_id)  # 复查（11-27）：_prep 看它
        return plat.create_event(abm)

    @staticmethod
    def _at_lost(abm, self_id):
        """群里那条转好以后 @ 它的那一段还在不在（复查 11-27）：convert_message 里查 get_group_member_info 失败时 AstrBot 把 @ 段丢掉
        （两版 aiocqhttp_platform_adapter.py「获取 @ 用户信息失败…此消息段将被忽略」），交出去就唤不醒它。
        → True = 丢了；读不到消息段（abm 没有 message 列表）→ False（拿不准就不拦）"""
        segs = getattr(abm, "message", None)
        if not isinstance(segs, list):
            return False
        sid = str(self_id or "")
        return not any(isinstance(c, Comp.At) and str(getattr(c, "qq", "") or "") == sid for c in segs) or not sid

    async def _prep(self, u, skipped=None):
        """派一个之前（core/flight.py run_batch 的 prep）：再查一次 → 合成那条消息、建好事件（拿到真实的会话）→ AstrBot 的会话开关
        （关了本插件 / 关了 AI / 被拉黑 / 不在白名单 → 不补，按条数记进「没补」）→ (GO, 准备好的) / (SKIP, 原因) / (DEFER(_ALL), 原因)。
        复查（11-27）：
          - 这次没建成（平台不在 / 正在重载、convert / create 返回 None）→ 放回延后（_build_failed：最多 BUILD_MAX 次），不跟「不该补」混在一起
          - 群里那条建好以后 @ 它的那一段没了（convert_message 查 get_group_member_info 失败时 AstrBot 把 @ 段丢掉：交出去唤不醒它，
            45 秒后算「没进模型」就永久不补了）→ 现问一次 QQ 连着没有：断了 → 这一条和剩下的都延后（CONN_WHY）；连着 → 这一条延后（AT_WHY）
          - 开了会话隔离：没隔离的群 UMO 和隔离以后的「QQ号_群号」两个会话开关都问（两版的会话开关都挂在隔离以后那个名下），哪个说不行都不补"""
        held = self._hold_skip(u, skipped)  # 「这一阵」先不补（十一.4）：最先判（不建事件、不问兄弟插件），这段的不补了
        if held:
            return held
        plat = self._plat_of(u.get("pid"))
        if plat is None:
            return self._build_failed(u, skipped=skipped)  # 平台正在重载：下次再试
        u0 = u
        u = self._recheck(u, skipped)
        if u is None:
            return flight.SKIP, (flight.FOLD_WHY if self._folded_away(u0) else "")
        event = await self._make_event(plat, u)
        if event is None:
            return self._build_failed(u0, skipped=skipped)
        if u.pop("_at_lost", False):
            if not await self._conn_live(u.get("pid"), plat):
                return flight.DEFER_ALL, flight.CONN_WHY
            return self._build_failed(u0, flight.AT_WHY, skipped=skipped)
        umo0 = event.unified_msg_origin
        # 「这个会话是不是正在回」、同一会话的串行按流水线里真正的会话查（开了会话隔离：发送人_群号）
        umo = caps.run_umo(self.context, umo0, scene=u.get("scene"), uid=u.get("uid"), gid=u.get("peer"))
        # 跟着 AstrBot 的会话开关让路（catchup-11）：交出去之前用这个事件自己的 UMO 再问一次（模型出错没回上的那几条没走翻记录那一步）
        ok, why = await self._session_gate(umo0)
        if ok and umo != umo0:
            ok, why = await self._session_gate(umo)  # 复查（11-27）：按人关掉的（会话隔离）也认
        if not ok:
            if skipped is not None:
                skipped[why] = skipped.get(why, 0) + len(u["lines"])
            return flight.SKIP, why
        u["_umo0"], u["_umo"] = umo0, umo
        return flight.GO, SimpleNamespace(u=u, event=event, umo=umo, umo0=umo0, plat=plat, skipped=skipped)

    @staticmethod
    def _ws_up(plat):
        """反向 WebSocket 的连接表（aiocqhttp 的 _wsr_api_clients；两版 AstrBot 的 aiocqhttp 都只用反向 WS，它自己也读这张表）→
        True = 有连着的号 / False = 一个都没连着 / None = 读不到（照旧按动静判）"""
        bot = FatfishCatchup._bot(plat) if plat is not None else None
        d = getattr(bot, "_wsr_api_clients", None) if bot is not None else None
        if not hasattr(d, "keys"):
            return None
        try:
            return len(d) > 0
        except Exception:  # noqa: BLE001
            return None

    def _ws_down(self, pid, plat):
        """复查（11-27）：这个平台的连接表这次运行里见过有号连着（_ws_known：确认它真按这张表记连接），现在空了 → True = NapCat 断了
        （一批补回中途断了马上认得出，不用等 90 秒没动静）。没见过有号（拿不准这张表准不准）→ False：照旧按动静 + 现问判"""
        up = self._ws_up(plat)
        if up:
            self._ws_known.add(pid)
        return up is False and pid in self._ws_known

    async def _conn_live(self, pid, plat):
        """现在就问一次 QQ 连着没有（不看最近有没有动静）：连接表空了 = 断了；不然现问 get_login_info（5 秒）"""
        if plat is None or self._ws_down(pid, plat):
            return False
        return await self._login_ok(pid, plat)

    async def _conn_ok(self, pid, plat, cache=None):
        """QQ 还连着没有：反向 WS 的连接表空了 = 断了（复查 11-27，_ws_down：一批补回中途 NapCat 断了，马上认得出）；
        NapCat 超过 max(90 秒, 3 × 心跳间隔) 没动静（假 NapCat 不发心跳）→ 现问一次 get_login_info（5 秒）；问不通 = 断了。
        「动静」只算真从 NapCat 来的（_napcat_seen：on_message 里不算本插件自己合成的补回、4.30 的定时 / 后台任务唤醒）。
        cache：同一轮里问过的平台不再问"""
        if cache is not None and pid in cache:
            return cache[pid]
        ok = not self._ws_down(pid, plat)
        if ok:
            last = max(self._napcat_seen.get(pid, 0.0), self._napcat_ok.get(pid, 0.0))
            ok = not flight.conn_quiet(last, self._hb_iv.get(pid), self._clock())
            if not ok:
                ok = plat is not None and await self._login_ok(pid, plat)  # 问通了记下时间（_napcat_ok）、它的号和昵称
        if cache is not None:
            cache[pid] = ok
        return ok

    async def _launch(self, u, p):
        """（core/flight.py run_batch 的 launch）按顺序判：「这一阵」先不补（十一.4：只会更严，不补了）→ 兄弟插件说不行 / 活人感免打扰 +
        被 @ 也不回 → 延后；QQ 又断了 → 剩下的全部延后；这个会话正在回 → 每 2 秒看一次、最多等 2 分钟，还在回 / 查不到（两条内部探测都拿不到）
        → 延后。都过了才交出去（交出去之前再看一眼「这一阵」：等的这一会儿面板里刚设上的也拦得住）"""
        held = self._hold_skip(u, getattr(p, "skipped", None))
        if held:
            return held
        ok, why = self._family_gate(u, p.umo0)
        if not ok:
            return flight.DEFER, why
        if self._alive_quiet(u):
            return flight.DEFER, flight.QUIET_WHY
        if not await self._conn_ok(u.get("pid"), p.plat):
            return flight.DEFER_ALL, flight.CONN_WHY
        mw = await self._mute_why(u, p.plat)  # B7（catchup-C5）：没装群管说了算时自己查禁言；禁言中先延后（解了再补）
        if mw:
            return flight.DEFER, mw
        if not await self._has_provider(p.umo):  # 复查（11-27）：4.29.4 没有对话模型时报错直接发出去（钩子拦不住）：先延后
            return flight.DEFER, flight.NOPROV_WHY
        st = await flight.wait_idle(lambda: self._busy_now(p.umo, now=self._clock())["state"], sleep=self._nap, clock=self._clock)
        if st == flight.BUSY:
            return flight.DEFER, flight.BUSY_WHY
        if st != flight.IDLE:
            return flight.DEFER, flight.UNKNOWN_WHY
        # B6：等的这一会儿他可能先开口了（这几行并进了他那一轮、挪进了延后）、撤回了、被别的路补了：交出去之前再查一遍（跟交出去之间不再 await）
        u2 = self._recheck(u, getattr(p, "skipped", None))
        if u2 is None:
            return flight.SKIP, (flight.FOLD_WHY if self._folded_away(u) else "")
        if u2 is not u and len(u2.get("lines") or []) != len(u.get("lines") or []):
            # 合成的那条（事件）是按原来那几行拼的：剩下的放回延后，放行时重新拼
            u.update(lines=u2["lines"], first=u2["first"], last=u2["last"])
            return flight.DEFER, flight.RECHECK_WHY
        held = self._hold_skip(u, getattr(p, "skipped", None))  # 等「正在回」那一会儿面板里刚设了先不补
        if held:
            return held
        return flight.GO, self._commit(u, p)

    async def _has_provider(self, umo):
        """补回那一轮交出去之前（复查 11-27，只管 4.29.4 —— 没有 context.agent 的那版）：这个会话拿不拿得到对话模型。
        4.29.4 请求还没发出去就失败（没配模型、指定的提供商不存在、get_using_provider 抛错）时 AstrBot 用 event.send 直接把报错发出去
        （internal.py _send_llm_error_message），发送前钩子拦不住：C1①「补回那一轮出错不外露」在这一路做不到，只能不交出去。
        先 await get_using_provider_async(umo)，没有再退回同步的 get_using_provider；拿到 None / 抛错 → False（先延后）；
        两个方法都没有（读不了）→ True（照旧交出去）。4.30 同样的失败走 present_turn → 发送前钩子拦得住 → 一律 True"""
        if getattr(self.context, "agent", None) is not None:
            return True
        fn = getattr(self.context, "get_using_provider_async", None)
        sync = getattr(self.context, "get_using_provider", None)
        if not callable(fn) and not callable(sync):
            return True
        try:
            prov = await fn(umo) if callable(fn) else sync(umo)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001  提供商不存在 / 类型不对（ValueError）
            return False
        return prov is not None

    def _commit(self, u, p):
        """交出去：合成的那条带上补回标记（这一轮的事实、哪几条）→ 这一轮关流式 → 占位 → commit_event。
        不 mark_done：进了模型（on_llm_request 看到补回标记）才算补过（catchup-01 ②）"""
        event, now = p.event, time.time()
        keys = flight.unit_keys(u)
        last = u["lines"][-1]
        mid = last.get("mid") or ""
        uid = str(u["uid"])
        ask_mid, ask_t = compose.ask_of(u["lines"])
        extra = {
            "cause": u.get("cause") or "manual", "scene": u["scene"], "peer": str(u["peer"]), "uid": uid, "name": u["name"],
            "role": u.get("role") or "", "how": u.get("how") or "", "lines": [[ln["t"], ln["text"]] for ln in u["lines"]],
            "from": u.get("t_from") or 0, "to": u.get("t_to") or 0,
            "unit": u.get("key") or unit_key(u["pid"], u["scene"], u["peer"], uid), "keys": keys, "mid": str(mid), "at": now,
            "line_keys": [list(ln.get("keys") or []) for ln in u["lines"]],
            # B6（catchup-05）：他恢复以后又说的几句（事实段多一行「他恢复后又说了：…」；没有就不写这个键）
            **({"after": [list(x) for x in u.get("after") or []]} if u.get("after") else {}),
            # B7：引用原话引哪一句（他第一句冲它说的）、那之后又来了几条（catchup-20）；平台（查撤回用）
            "pid": str(u.get("pid") or ""), "ask_mid": ask_mid, "ask_t": ask_t, "n_after": int(u.get("n_after") or 0),
        }
        if u.get("group_after"):
            extra["group_after"] = [list(x) for x in u["group_after"]]  # B7（catchup-12）：之后群里的几句（别人说的）
        if int(u.get("_n_imgs") or 0) > 0:
            extra["n_imgs"] = int(u["_n_imgs"])  # B7（catchup-13）：合成的那条带了几张掉线时发的图
        event.set_extra(EXTRA, extra)
        # 这一轮不走流式（只改这一轮；别人先设过的不抢）：AstrBot 4.29.4 在 agent 阶段一开始就读，commit 之前设上两版都认
        fk.force_non_streaming(event)
        eid = self._eid(event)
        tok = u.get("_tok") or eid
        self.tr.hold(keys, tok, now)  # 只占位：在途的别的路不再捡
        flt = self.fl.add(flight.Flight(eid, p.umo, u, self._clock(), token=tok, event=event, on_end=self._flight_done, umo0=p.umo0))
        p.plat.commit_event(event)
        self._forget_failed(u, tok)  # 派发了（B5）：「没回上」里同样的那几条这时才删（又没回上的话，钩子会照这一轮重新记）
        self._log("info", view.log_dispatch(u, self._hhmm(u["first"]), self.mask))
        return flt

    async def _dispatch(self, kind, u, t_from, t_to, skipped=None):
        """一个对话 → 合成一条他发来的消息，交给 AstrBot 正常走一遍（这一轮带着补回的事实）→ 交出去的那一条（core/flight.py Flight）/ None。
        一批补回走 _go（同一会话一个一个来、先补一个探路、等结局）；这里只派一个、不等结局：
        AstrBot 的会话开关不让 → 不补，按条数记进 skipped（「没补」）；兄弟插件 / 活人感 / 断线 / 正在回 → 放进延后队列；
        这一轮关掉流式（catchup-19）。只占位、不记补过：进了模型才算（catchup-01 ②）"""
        u = dict(u)
        u.setdefault("cause", kind)
        u.setdefault("t_from", t_from)
        u.setdefault("t_to", t_to)
        k, p = await self._prep(u, skipped)
        if k in (flight.DEFER, flight.DEFER_ALL):
            self._defer_unit(u, p)  # 复查（11-27）：这次没建成 / 建的时候看出 QQ 断了：放回延后（不扔）
            return None
        if k != flight.GO:
            return None
        k, val = await self._launch(p.u, p)
        if k == flight.GO:
            return val
        if k in (flight.DEFER, flight.DEFER_ALL):
            self._defer_unit(p.u, val)
        return None

    # ───────── 在途的补回：结局 ─────────
    def _look(self, flt):
        """等结局的循环（core/flight.py wait_end）从持有的事件上读：被 AstrBot 并进了别的回合没有（fk.was_steered：_follow_up_captured，
        两版都有的内部键；改了名就只剩超时那一路）、请求还没发出去就失败了没有（fk.pre_request_error：_llm_error_message / _llm_error_code）"""
        ev = getattr(flt, "event", None)
        if ev is None:
            return False, ""
        try:
            steered = bool(fk.was_steered(ev))
        except Exception:  # noqa: BLE001
            steered = False
        try:
            code, msg = fk.pre_request_error(ev)
        except Exception:  # noqa: BLE001
            code, msg = "", ""
        return steered, (errs.model_why(msg or code) if (code or msg) else "")

    def _flight_end(self, eid, end, why=""):
        """钩子里定一条补回的结局（不是补回那一轮 / 已经有结局了 → 什么都不做）"""
        flt = self.fl.get(eid)
        if flt is not None:
            flt.finish(end, self._clock(), why)
        return flt

    def _flight_done(self, flt):
        """一条补回有结局了（Flight.finish 的回调）：没进模型就有结局的那几种补上账，撤掉占位。
          没进模型（45 秒）→ 记成补过（宁少勿重：当成被别的插件拦在了模型之前）
          被并进别的回合 → 放回延后（最多 STEER_MAX 次；再被并走就算处理过）
          出错（请求还没发出去就失败了，或者等结局时才看到）→ 记进「没回上」（钩子已经记过的不再记）"""
        try:
            u, end, now = flt.unit or {}, flt.end, time.time()
            keys = flight.unit_keys(u)
            if end == flight.NO_MODEL and not flt.counted:
                flt.counted = True
                self.tr.mark_done(keys, now)
                self._log("info", view.log_rec(u, f"：{flight.NO_MODEL_WHY} → 算处理过", self.mask))
            elif end == flight.STEERED:
                n = int(u.get("_steers") or 0) + 1
                if n < flight.STEER_MAX:
                    u["_steers"] = n
                    self._defer_unit(u, flight.STEER_WHY, now, umo0=flt.meta.get("umo0"), umo=flt.umo, tok=flt.token)
                    flt.meta["deferred"] = True
                    self._log("info", view.log_rec(u, f"：补的这条被并进了别的回合（第 {n} 次）→ 放回延后，这个会话空了再补", self.mask))
                elif not flt.counted:
                    flt.counted = True
                    self.tr.mark_done(keys, now)
                    flt.why = f"并进别的回合 {n} 次，不再补"
                    self._log("info", view.log_rec(u, f"：补的这条又被并进了别的回合（{n} 次了）→ 算处理过，不再补", self.mask))
            elif end == flight.ERROR:
                cls = errs.classify(flt.why)  # B6：报错分类（请求前就失败的那几种从事件上读的原文）
                if self.tr.asking_rec(flt.eid) is not None:  # 进了模型、钩子还没记（等结局时才从事件上看到报错）
                    self._note_failed(flt.eid)
                    if self._conf()["model_fail"]:
                        r = self.tr.fail(flt.eid, flt.why or "模型出错", now, cls=cls)
                        if r:
                            self._log("info", view.log_rec(r, f" 这一轮模型出错没回上（{flt.why or '模型出错'}）→ 这个会话回上了一句再补",
                                                           self.mask))
                    else:
                        self.tr.drop(flt.eid)
                elif self._conf()["model_fail"] and not self._in_failed(keys):
                    # 没有 asking 那一条（请求还没发出去就失败了；或者进了模型但没认出是找它的）：照着这个对话记一条「没回上」
                    fr = flight.failed_rec(u, flt.why or "模型出错", now, umo=flt.umo, kind=u.get("cause"), t_from=u.get("t_from"),
                                           t_to=u.get("t_to"))
                    fr["cls"] = cls
                    self.tr.add_failed(fr, now, down=True)
                    self._log("info", view.log_rec(u, f" 这一轮模型出错没回上（{flt.why or '请求还没发出去就失败了'}）→ 这个会话回上了一句再补",
                                                   self.mask))
            elif end == flight.LOST:
                self._log("info", view.log_rec(u, f"：{flight.LOST_WHY}（不再等）", self.mask))
            self.tr.unhold(by=flt.token)
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"一条补回收尾出错：{e!r}")

    def _in_failed(self, keys):
        ks = set(k for k in keys if k)
        return any(ks & set(r.get("keys") or [r.get("key")]) for r in self.tr.failed)

    # ───────── 延后的：放行了没有（心跳每 30 秒，只在队列不空时）─────────
    def _kick_release(self):
        t = self._release_task
        if (t is not None and not t.done()) or self._closed or not self.tr.deferred:
            return
        self._release_task = self._spawn(self._release_deferred())

    async def _still_blocked(self, d, u, conn):
        """延后的这一条现在放没放行（便宜地再问一遍，不等）→ 还不行的原因 / ''。放行了的交给 _run 走完整的派发（那边每道闸再判一次）"""
        ok, why = self._family_gate(u, d.get("umo") or self._umo_of(u))
        if not ok:
            return why
        if self._alive_quiet(u):
            return flight.QUIET_WHY
        plat = self._plat_of(u.get("pid"))
        if plat is None or not await self._conn_ok(u.get("pid"), plat, conn):
            return flight.CONN_WHY
        mw = await self._mute_why(u, plat)  # B7：自己查的禁言（缓存 5 分钟）还没解
        if mw:
            return mw
        if not await self._has_provider(d.get("run_umo") or d.get("umo") or self._umo_of(u)):
            return flight.NOPROV_WHY  # 复查（11-27）：4.29.4 这个会话还没有对话模型
        st = self._busy_now(d.get("run_umo") or d.get("umo") or self._umo_of(u), now=self._clock())["state"]
        if st == flight.BUSY:
            return flight.BUSY_WHY
        if st != flight.IDLE:
            return flight.UNKNOWN_WHY
        return ""

    async def _release_deferred(self):
        """延后队列重问一遍（catchup-03）：先按原消息的时间重查「最长补多久」（过期的记「让路期间过期」）、补够次数的、它后来回过了的；
        剩下的放行了（兄弟插件、活人感、连接、正在回都说行）就照原样补（给模型的还是原来那一次的事实），一次最多「一次最多补几个对话」个；
        还不行的放回去（原因更新）"""
        taken = self.tr.take_deferred()
        back, ready, gone = [], [], {}
        i = 0
        try:
            if not taken or self._closed or not self._on():
                back = list(taken)
                return
            now, conf = time.time(), self._conf()
            max_age = conf["max_age_min"] * 60
            conn = {}
            for i, d in enumerate(taken):
                if self.tr._folding(d, now):
                    back.append(d)  # B6：正并进他先开口的那一轮（还没结果）：先不动，回上了那几行就划掉
                    continue
                if _num(d.get("next")) > now:
                    back.append(d)  # 复查（11-27）：说好隔一会儿再试的（探路失败、「模型出错也补」关着）：还没到时间
                    continue
                u = flight.unit_from_rec(d)
                if u is not None:
                    u, n_old = flight.drop_lines(u, lambda ln: now - float(ln.get("t") or 0) > max_age)
                    if n_old:
                        gone[flight.EXPIRED_WHY] = gone.get(flight.EXPIRED_WHY, 0) + n_old
                if u is not None:
                    u = self._drop_gone(u, gone)  # B6：让路期间他撤回了 / 重置了对话的不补
                if u is not None:
                    u, n_tried = drop_tried(u, self.tr.tries, MAX_TRIES)
                    if n_tried:
                        gone[TRIED] = gone.get(TRIED, 0) + n_tried
                if u is not None:
                    ukey = u["key"]
                    u, n_rep = flight.drop_lines(u, lambda ln: self.tr.replied_after(ukey, float(ln.get("t") or 0)))
                    if n_rep:
                        gone["它后来回过了"] = gone.get("它后来回过了", 0) + n_rep
                if u is None:
                    continue
                u.update(cause=d.get("kind") or "manual", t_from=float(d.get("from") or 0), t_to=float(d.get("to") or 0),
                         _steers=int(d.get("tries") or 0), _umo0=d.get("umo") or "", _umo=d.get("run_umo") or d.get("umo") or "",
                         _builds=int(_num(d.get("builds"))))
                why = "" if len(ready) < conf["max_convs"] else str(d.get("why") or "延后")
                if not why:
                    why = await self._still_blocked(d, u, conn)
                if why:
                    back.append(flight.defer_rec(u, why, now, umo=u["_umo0"], run_umo=u["_umo"], kind=u["cause"], t_from=u["t_from"],
                                                 t_to=u["t_to"], tries=u["_steers"], at=d.get("at"), builds=u["_builds"]))
                    continue
                u["_tok"], u["_why"] = uuid.uuid4().hex, str(d.get("why") or "延后")
                self.tr.hold(flight.unit_keys(u), u["_tok"], now)  # 放行了：先占着（排进 _run 之前别的路别捡）
                ready.append(u)
            i = len(taken)
        except asyncio.CancelledError:
            back += taken[i:]
            for u in ready:
                self.tr.unhold(by=u.get("_tok"))
            back += [flight.defer_rec(u, flight.CLOSED_WHY, time.time(), umo=u.get("_umo0"), run_umo=u.get("_umo"), kind=u.get("cause"),
                                      t_from=u.get("t_from"), t_to=u.get("t_to"), tries=u.get("_steers"), builds=u.get("_builds"))
                     for u in ready]
            ready = []
            raise
        except Exception as e:  # noqa: BLE001  出错不丢：没看完的原样放回去
            back += taken[i:]
            self._log("warning", f"看延后的放没放行出错（下一次心跳再看）：{e!r}")
        finally:
            for d in back:
                self.tr.defer(d)
        if ready or gone:
            t0 = min([float(u["first"]) for u in ready] or [time.time()])
            try:
                await self._run("deferred", t0, time.time(), given=ready, given_skipped=gone)
            except asyncio.CancelledError:
                # 关掉了（B5）：还在等锁、还没派的放回延后（以前只有派发那一步里的会放回去，等锁时被关掉就丢了）
                self._put_back(ready, flight.CLOSED_WHY)
                raise
            except Exception as e:  # noqa: BLE001  放行那一次出错：放行了的放回延后（不丢），下一次心跳再看
                self._put_back(ready)
                self._log("warning", f"放行延后的那一次出错（放回延后，下一次心跳再看）：{e!r}")

    def _put_back(self, ready, why=None):
        """放行了、还没交出去的那几个对话放回延后（why 不给：照原来的原因）；已经交出去了的不放回（不补两遍）"""
        now = time.time()
        for u in ready:
            tok = u.get("_tok")
            if not any(f.token == tok for f in list(self.fl.d.values())):
                self.tr.unhold(by=tok)
                self.tr.defer(flight.defer_rec(u, str(why or u.get("_why") or "延后"), now, umo=u.get("_umo0"), run_umo=u.get("_umo"),
                                               kind=u.get("cause"), t_from=u.get("t_from"), t_to=u.get("t_to"),
                                               tries=u.get("_steers"), builds=u.get("_builds")))

    async def _self_id(self, pid, bot):
        if self._self_ids.get(pid):
            if pid not in self._nick:
                self._nick[pid] = ""
            return self._self_ids[pid]
        try:
            d = await self._call(bot, "get_login_info", timeout=5)
            self._self_ids[pid] = str((d or {}).get("user_id") or "")
            self._nick[pid] = str((d or {}).get("nickname") or "")
        except Exception:
            return ""
        return self._self_ids[pid]

    async def _convs(self, bot, pid, t_from, now, conf, pending=()):
        """这段时间里有新消息的对话 → [(scene, 对方)]（B5：catchup-08 ④），按这个顺序留、最多 CONVS_MAX 个：
          上次被打断的那几个对话 → NapCat 的最近会话（RECENT_COUNT 个里 msgTime 在这段时间的，新的在前）→
          自己记的「哪些对话有人说过话」（t_from 前 1 小时以来有动静的，新的在前）。
        取并集：NapCat 回齐了（不到 RECENT_COUNT 个、或者最老的一个已经早于这段）就只再并进 OWN_EXTRA 个兜底；
        问不到 / 可能被截断了（正好 RECENT_COUNT 个、最老的还在这段里）就照上限全并进来"""
        first, recent, own = [], [], []
        for r in pending:  # 上次关掉时正在等模型回的那几个对话也看一眼
            if r.get("pid") == pid and r.get("scene") in ("private", "group"):
                first.append((r["scene"], str(r.get("peer") or "")))
        complete = False
        try:
            data = await self._call(bot, "get_recent_contact", self_id=self._self_ids.get(pid), count=RECENT_COUNT)
            if not isinstance(data, list):
                raise ValueError(f"最近会话不是列表：{type(data).__name__}")
            rows, oldest = [], None
            for c in data:
                try:
                    ct, peer = int(c.get("chatType") or 0), str(c.get("peerUin") or "")
                except (TypeError, ValueError, AttributeError):
                    continue
                mt = history.secs(c.get("msgTime"))
                oldest = mt if oldest is None else min(oldest, mt)
                if peer.isdigit() and ct in (1, 2) and mt >= t_from - 5:
                    rows.append((mt, "private" if ct == 1 else "group", peer))
            recent = [(s, p) for _, s, p in sorted(rows, key=lambda x: -x[0])]
            complete = len(data) < RECENT_COUNT or (oldest is not None and oldest < t_from - 5)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._log("info", f"问不到 NapCat 的最近会话（{e!r}）→ 改看自己记的对话", n=200)
        lim = max(t_from, now - conf["max_age_min"] * 60) - 3600
        for ck, t in sorted(self.tr.convs.items(), key=lambda kv: -kv[1]):
            p, _, rest = ck.partition("|")
            scene, _, peer = rest.partition("|")
            # 复查（11-27）：对方得是号码（跟 NapCat 最近会话那一路一样）——老存档里可能记过 4.30 定时任务唤醒的「private|astrbot」
            if p == pid and scene in ("private", "group") and t >= lim and peer.isdigit():
                own.append((scene, peer))
        if complete:
            have = set(first) | set(recent)
            own = [x for x in own if x not in have][:OWN_EXTRA]
        return list(dict.fromkeys(x for x in first + recent + own if x[1]))[:CONVS_MAX]

    async def _history(self, bot, scene, peer, since, pid=""):
        """翻聊天记录（core/history.py fetch，B5）：从最新的往回翻到 since 以前、每页失败重试 2 次（等 1 秒、2 秒）、最多 6 页；
        只在 ActionFailed 时换一种参数风格（message_id + reverse_order）再试一次，问通了这个平台以后接着用它。
        → history 的结果（ok=False：重试完还拿不到，msgs 是已经拿到的）。停下的原因写日志（打码；正常停下的只记 debug）"""
        sid = self._self_ids.get(pid) if pid else None
        style0 = self._hist_style.get(pid) or history.NAPCAT

        async def call(action, **params):
            return await self._call(bot, action, self_id=sid, **params)

        try:
            got = await history.fetch(call, scene, peer, since, sleep=self._nap, style=style0)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  不该有：当成一页都没拿到
            got = SimpleNamespace(msgs=[], ok=False, stop=history.FAILED, style=style0, switched=False, pages=0, calls=0, retries=0,
                                  error=e, oldest=0.0)
        if got.ok and got.style != style0 and pid:
            self._hist_style[pid] = got.style
            self._log("info", view.log_style(pid, history.STYLE_NAME.get(got.style, got.style), self.mask))
        if got.ok:
            self._log("debug" if got.stop in history.NORMAL else "info", view.log_history_stop(scene, peer, got, self.mask))
        return got

    # ───────── 模型挂了 → 好了以后补 ─────────
    def _settle(self, now):
        """找它的那几轮过了 ASK_TIMEOUT 秒还没结果：模型什么都没回（也没别人替它发出去）/ 活人感记了这个会话回不上 → 算没回上；
        别的 → 不知道（多半被别的插件拦了）不算"""
        for k in [k for k in self._empties if k not in self.tr.asking]:
            self._empties.pop(k, None)
        for eid, r in list(self.tr.asking.items()):
            t_req = float(r.get("t_req") or r.get("t") or now)
            if now - t_req < ASK_TIMEOUT:
                continue
            ev = self._empties.pop(eid, None)
            if not self._conf()["model_fail"]:
                self.tr.drop(eid)
                continue
            if r.get("empty") and getattr(ev, "_has_send_oper", False):
                self.tr.drop(eid)  # 模型空回，但有人替它发出去了（活人感补调了一次）：不算没回上
                continue
            if r.get("empty") and r.get("replay"):
                self.tr.drop(eid)  # 补回那一轮空回：两版都当有意不回（不记失败；on_agent_done 没来时这里兜一下）
                self._flight_end(eid, flight.EMPTY, "模型什么都没说")
                continue
            said = self._alive_says(t_req - 2, t_req + ASK_TIMEOUT, r.get("umo"))
            if said == "fail" or (r.get("empty") and said is None):
                why = "活人感的兜底记了回不上" if said == "fail" else "模型什么都没回"
                self._note_failed(eid)
                if self.tr.fail(eid, why, now):
                    # 出错的那一路跟别处一样写「这一轮模型出错没回上」（日志里搜这一句就能找全）；什么都没回的照旧
                    tail = f" 这一轮模型出错没回上（{why}）→" if said == "fail" else f" 这一轮没回上：{why} →"
                    self._log("info", view.log_rec(r, f"{tail} 这个会话回上了一句再补", self.mask))
                self._flight_end(eid, flight.ERROR, why)
            else:
                self.tr.drop(eid)

    def _global_others(self, umo, now, conf):
        """B6（catchup-07）：这个会话回上了一句 → 别的会话里全局故障（超时、限流、欠费…）没回上的、出错早于这一句的那几个会话
        （每个会话 GLOBAL_EVERY 秒最多跨会话补一次）；model_fail_global 关着 → 空的（老样子：只等各自的会话）"""
        if not conf.get("model_fail_global", True):
            return set()
        umos = self.tr.global_umos(now, conf["max_age_min"] * 60, exclude=umo)
        return {u for u in umos if now - float(self._xs_tried.get(u) or 0.0) >= GLOBAL_EVERY}

    def _session_back(self, umo, md=None):
        """这个会话回上了一句（它好了）：这个会话之前出错没回上的，等一会儿（让这一轮先发完）去补。
        探路失败、先停下的那几条（B4：C1②）不管是哪个会话的，任何一个会话回上了一句就一起放出来。
        B6（catchup-07）：别的会话里全局故障（core/errs.py classify = global）没回上的、出错早于这一句的也一起排进去（每个会话 30 分钟最多一次；
        走 B4 的流水线：正在回、让路、会话开关、先探一个都照旧）；这个会话自己的问题（内容审核、上下文太长…）照旧只等它自己的会话"""
        conf = self._conf()
        if not conf["model_fail"]:
            return
        now = time.time()
        mine = self.tr.failed_in(umo)
        held = self.tr.paused_failed() if not mine else []
        others = self._global_others(umo, now, conf)
        if not mine and not held and not others:
            return
        key = umo if mine else (PAUSED_TASK if held else GLOBAL_TASK)
        t = self._sess_tasks.get(key)
        if t is not None and not t.done():
            return
        orecs = [r for r in self.tr.failed if str(r.get("umo") or "") in others and r.get("cls") == "global"
                 and float(r.get("failed_at") or r.get("t") or now) < now]
        recs = mine or held or orecs
        since = float((md or {}).get("since") or min(float(r.get("t") or now) for r in recs))
        for o in others:
            self._xs_tried[o] = now

        async def go():
            await asyncio.sleep(BACK_WAIT)
            await self._run("model", since, time.time(), include_failed=True, only_pid="-", failed_umo=umo, paused=True,
                            also=others, before=now)

        if mine:
            self._log("info", view.log_back(umo, self._hhmm(since), len(mine), self.mask))
        elif held:
            self._log("info", view.log_back_paused(umo, len(held), self.mask))
        if others:
            self._log("info", view.log_back_global(umo, len(others), len(orecs), self.mask))
        t = self._spawn(go())
        if t is not None:
            self._sess_tasks[key] = t  # 跑完的心跳里清掉

    # ───────── 读消息 ─────────
    @staticmethod
    def _raw(event):
        raw = getattr(getattr(event, "message_obj", None), "raw_message", None)
        return raw if hasattr(raw, "get") else None

    @staticmethod
    def _from_napcat(origin, raw):
        """这条事件真是 NapCat 推来的（复查 11-27）：来源是真人 / 它自己 / 通知 / 请求，而且 raw_message 是 OneBot 的原始 dict。
        本插件合成的补回、4.30 的 AgentWakeupEvent（raw_message 是提示词字符串）、别的插件伪造的（raw_message=None）都不算"""
        if origin not in ("person", "self", "notice", "request") or raw is None:
            return False
        try:
            return raw.get("post_type") in ("message", "message_sent", "notice", "request")
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _is_person(event):
        """真人发起的这一轮（fk.event_origin 是 person，或者本插件自己的补回 replay）。认不出 → 不算（只少记，不错记）"""
        try:
            return fk.event_origin(event) in fk.PERSON_ORIGINS
        except Exception:  # noqa: BLE001
            return False

    def _event_info(self, event):
        """找它的这一条 → 记录（不是找它的 → None）：私聊都算；群里 @ 它 / 引用它 / 叫它名字 / 唤醒词。
        复查（11-27）：只认真人发的（fk.event_origin：person，外加本插件自己的补回 replay）—— 4.30 的定时任务 / 后台任务 / 子代理 /
        别的插件唤醒（AgentWakeupEvent，cron 那种发件人是 astrbot、没有群）、别的插件伪造的主动消息都不是「真人找它」；
        唤醒词只在开头才算（core/pick.py wake_called，跟 AstrBot 一样），话里别处提到不算"""
        try:
            if fk.event_origin(event) not in fk.PERSON_ORIGINS:
                return None
        except Exception:  # noqa: BLE001
            return None
        pid = event.get_platform_id()
        self_id = str(event.get_self_id() or "")
        uid = str(event.get_sender_id() or "")
        gid = str(event.get_group_id() or "")
        private = event.is_private_chat() or not gid
        parts, at_me, quoted = [], False, False
        for c in event.get_messages() or []:
            try:
                if isinstance(c, Comp.Plain):
                    parts.append(c.text or "")
                elif isinstance(c, Comp.At):
                    q = str(getattr(c, "qq", "") or "")
                    if q and q == self_id:
                        at_me = True
                    elif q and q != "all":
                        parts.append(f"@{getattr(c, 'name', '') or q} ")
                elif isinstance(c, Comp.Reply):
                    quoted = quoted or str(getattr(c, "sender_id", "") or "") == self_id
                elif isinstance(c, Comp.Image):
                    parts.append("[图片]")
                elif isinstance(c, Comp.Record):
                    parts.append("[语音]")
            except Exception:
                continue
        text = "".join(parts).strip()
        how = ""
        if not private:
            if at_me:
                how = "@ 了你"
            elif quoted:
                how = "引用了你的话"
            elif names_called(text, self._names(pid, wake=False)) or wake_called(text, self._wake_words()):
                how = "叫了你的名字"  # 唤醒词开头的也写成「叫了你的名字」（跟翻记录那边一个口径）
            else:
                try:
                    orig = str(getattr(event.message_obj, "message_str", "") or "").strip()
                    prefixes = self.context.get_config(umo=event.unified_msg_origin).get("wake_prefix") or []
                    if any(p and orig.startswith(p) for p in prefixes):
                        how = "叫了你"
                except Exception:
                    pass
            if not how:
                return None
        mid = str(getattr(event.message_obj, "message_id", "") or "")
        try:
            t = float(getattr(event.message_obj, "timestamp", 0) or time.time())
        except (TypeError, ValueError):
            t = time.time()
        raw = self._raw(event) or {}
        role = str(((raw.get("sender") or {}) if hasattr(raw, "get") else {}).get("role") or "")
        scene = "private" if private else "group"
        peer = uid if private else gid
        return {
            "key": f"{pid}:{mid}", "keys": [f"{pid}:{mid}"], "mid": mid, "pid": pid, "scene": scene, "peer": peer,
            "uid": uid, "name": event.get_sender_name() or uid, "role": role, "text": text or "[只 @ 了你]", "t": t,
            "t_req": time.time(), "unit": unit_key(pid, scene, peer, uid), "how": how, "self_id": self_id,
            "umo": event.unified_msg_origin,
        }

    def _note_failed(self, eid):
        """这一轮记成了没回上：之后这一轮发出去的不算回过他（心跳里按 EID_TTL 清，最多 500 条）"""
        self._failed_eids.put(eid, True)

    @staticmethod
    def _eid(event):
        """这一轮的 id（core/fk.py eid_of：uuid 记在事件上的 fatfish_catchup_eid，没有就当场设；以前的 id(event) 会被新事件复用）"""
        return eid_of(event)

    @staticmethod
    def _key_of(event):
        """这一条自己的消息 id「平台:消息 id」（拿不到 → ''）"""
        try:
            mid = str(getattr(event.message_obj, "message_id", "") or "")
            return f"{event.get_platform_id()}:{mid}" if mid else ""
        except Exception:
            return ""

    # ───────── 撤回 / 重置（B6：catchup-10）─────────
    def _key_recalled(self, key, scene, peer, self_id=""):
        """「平台:消息 id」这一条撤回了没有（按「平台:机器人号|群」对：多号部署时别的号那边同一个消息 id 不算）"""
        pid, _, mid = str(key or "").partition(":")
        if not mid:
            return False
        sid = str(self_id or self._self_ids.get(pid) or "")
        try:
            return self.recalls.recalled(mid, scope=recall_scope_for(pid, sid, scene, peer))
        except Exception:  # noqa: BLE001
            return False

    def _gone_why(self, src, ukey, t, keys):
        """一行还补不补（B6）：他撤回了 / 他后来发了 reset（这一行在那之前）→ 原因；照补 → ''。
        src：带 scene / peer / self_id 的对话或记录；ukey：对话的名字（unit_key）"""
        src = src or {}
        if any(self._key_recalled(k, src.get("scene"), src.get("peer"), src.get("self_id")) for k in keys or () if k):
            return RECALL_WHY
        try:
            if ukey and float(t) < float(self._resets.get(ukey) or 0.0):
                return RESET_WHY
        except (TypeError, ValueError):
            pass
        return ""

    def _strip_failed(self, r, counts=None):
        """一条「没回上」的记录 → 去掉撤回了的、他后来重置了对话的那几行（counts：按原因记条数）→ 剩下的那一条（一行没去掉就是原样那一条）/ None"""
        ukey = str(r.get("unit") or "")

        def bad(t, ks):
            why = self._gone_why(r, ukey, t, ks)
            if why and counts is not None:
                counts[why] = counts.get(why, 0) + 1
            return bool(why)

        r2, _ = strip_rec(r, bad)
        return r2

    def _drop_gone(self, u, counts=None):
        """一个对话 → 去掉撤回了的、他后来重置了对话的那几行（counts 给了：按原因记条数）→ 剩下的对话 / None"""
        ukey = str(u.get("key") or "")

        def bad(ln):
            why = self._gone_why(u, ukey, ln.get("t") or 0, ln.get("keys") or ())
            if why and counts is not None:
                counts[why] = counts.get(why, 0) + 1
            return bool(why)

        u2, _ = flight.drop_lines(u, bad)
        return u2

    def _on_recall(self, pid, rc, now):
        """撤回通知（fk.recall_of）：记进 RecallBook（这条不补了），没回上的 / 延后的 / 被打断的 / 收到了还没进模型的 / 并进那一轮的里
        对应的那一条划掉（只动同一个对话的：多号部署时别的号那边同一个消息 id 不动）。撤回的是它自己的话 → 不管"""
        if rc.get("of_bot"):
            return
        mid = str(rc.get("message_id") or "")
        if not mid:
            return
        self.recalls.note(mid, now, scope=rc.get("scope") or "")
        self.tr.dirty = True
        scene = "group" if rc.get("kind") == "group" else "private"
        peer = str(rc.get("group_id") or "") if scene == "group" else str(rc.get("user_id") or "")
        sid = str(rc.get("self_id") or "")

        def same(r):
            if r.get("scene") and str(r.get("scene")) != scene:
                return False
            if r.get("peer") and peer and str(r.get("peer")) != peer:
                return False
            rs = str(r.get("self_id") or "")
            return not (rs and sid and rs != sid)

        n = self.tr.forget_lines([f"{pid}:{mid}"], where=same)
        if n:
            self._log("info", view.log_recall(scene, peer, rc.get("user_id"), n, self.mask))

    def _note_reset(self, unit, t, who=None, pending=True, log=True):
        """他发了 reset / new（这个对话重来了）：记下时间（这之前的派之前再查一遍时去掉）、没回上的 / 延后的（pending：再加被打断的）里
        他这个对话这之前的划掉 → 划掉了几行"""
        if not unit:
            return 0
        self._resets[unit] = max(float(self._resets.get(unit) or 0.0), float(t or 0.0))
        n = self.tr.forget_unit(unit, before=float(t or 0.0), pending=pending)
        if n and log and who:
            self._log("info", view.log_reset(who, n, self.mask))
        return n

    # ───────── 钩子 ─────────
    @filter.event_message_type(filter.EventMessageType.ALL, priority=sys.maxsize - 3)
    async def on_message(self, event: AstrMessageEvent):
        """每条消息：记下有人找过它（掉线、出错没回上的之后好补），也认撤回、/reset 和 QQ 还连没连着。"""
        # 记「收到过」（+ 还没进模型的记进 open）、这个对话有人说话了、NapCat 还活着。
        # B6：最前面先认撤回通知（fk.recall_of：记进 RecallBook，对应的那一条不补了；总开关关着也记，以后开了也不补撤回的）；
        # 在线时看到他发 reset / new：清掉他这个对话的没回上 / 延后。
        # 复查（11-27）：按 fk.event_origin 分来源 ——
        #   本插件自己合成的补回（EXTRA）最先 return：以前它先刷新了「最后一次收到 NapCat 的东西」，一批补回里每条都被上一条自己的补回刷新，
        #     批次中途 NapCat 断了也认不出（catchup-01 ③ 失效），断线那段的起点、落盘的 qq_seen 也被往后挪；
        #   「NapCat 还活着」（_napcat_seen、协议端自检、它的号）只认真从 NapCat 来的（raw_message 是 OneBot 的 dict：person / self / notice / request）：
        #     4.30 的定时任务 / 后台任务唤醒（AgentWakeupEvent，raw_message 是提示词字符串）、别的插件伪造的消息都不算；
        #   收到过 / 哪些对话有人说话 / reset 只认真人（person）：唤醒事件的「astrbot」不进 convs（不然每次补回都去翻 user_id=astrbot 的记录）
        try:
            pid, now = event.get_platform_id(), time.time()
            rc = fk.recall_of(event)
            if rc is not None:
                self._on_recall(pid, rc, now)
            if not self._on():
                return
            self._start_loops()
            if event.get_extra(EXTRA):
                return  # 自己合成的那条（补回）：不是 NapCat 来的动静，也不是有人说话
            origin = fk.event_origin(event)
            raw = self._raw(event)
            if self._from_napcat(origin, raw):
                self._napcat_seen[pid] = now
                if pid not in self._probes and pid not in self._st_tasks:
                    self._kick_selftest(pid)  # B8：这次运行还没跑过协议端自检（热重载、NapCat 没发元事件）：收到消息 = QQ 连着，跑一次
                sid = str(event.get_self_id() or "")
                if sid and sid.isdigit():
                    self._self_ids.setdefault(pid, sid)
            if rc is not None or fk.notice_of(event) is not None or (raw is not None and raw.get("post_type") != "message"):
                return  # 通知（撤回 / 戳一戳 / 禁言…）不是有人说话
            if origin != "person":
                return  # 定时任务 / 后台任务 / 子代理 / 别的插件唤醒、别的插件伪造的、它自己发的：不是真人找它
            eid = self._eid(event)  # 这一轮的 id 在第一个钩子里就记上（之后各个钩子取到的都是它）
            info = self._event_info(event)
            if info and info["mid"]:
                # 只记找它的（私聊、群里 @ / 引用 / 叫名字）：群里别人之间聊天本来就不补，记了只是占地方。
                # 还要等它走到模型那一步的另记进 open（这期间崩了，开机照补：catchup-06）；
                # 指令、已经被别的插件拦下默认链路的收到就算有结果了（不然重启以后会多一条要重补的）
                opened = wants_open(info["text"], self._cmd_prefixes(), self._cmd_names(),
                                    command=fk.is_command(event), blocked=fk.default_llm_blocked(event), wake=self._wake_words())
                self.tr.heard(info["key"], now, opened=opened)
                if opened:  # 补回那一轮出错时看看它有没有被并进那一轮（_captured）
                    self._heard_ev.put(eid, {"ev": event, "umo": str(event.unified_msg_origin or ""), "t": now, "info": info})
                if self._is_reset(info["text"], info["scene"], info.get("how") or ""):
                    self._note_reset(info["unit"], info["t"], info)  # 他重来了：他这个对话之前没回上 / 延后的不补了（B6）
            gid = str(event.get_group_id() or "")
            if gid and not event.is_private_chat():
                self.tr.conv(f"{pid}|group|{gid}", now)
            else:
                self.tr.conv(f"{pid}|private|{event.get_sender_id()}", now)
        except Exception as e:
            self._log("warning", f"记消息出错（这条照常）：{e!r}")

    @filter.on_llm_request(priority=30)
    async def on_llm_req(self, event: AstrMessageEvent, req: ProviderRequest):
        """补回那一轮：告诉模型这几条是它掉线时漏回的；他本人又来找它时，把他之前没回上的几条一起带上。"""
        try:
            if not self._on() or not await self._hook_ok(event):
                return
            now = time.time()
            info = event.get_extra(EXTRA)
            if info:
                if self._replay_moot(event, info):
                    return  # 复查（11-27）：他都撤回了 / 这期间已经回过他了：在这里就停（不叫模型，两版都不存这一轮的对话记录）
                tz = self._tz(event.unified_msg_origin)  # 跟 AstrBot 给模型的「现在」同一个时区（4.30 按会话）
                caps.add_temp(req, model_note(info, now, tz), TextPart)  # 临时段；TextPart 拿不到 → 这一轮不注入
                # 进了模型才算补过（catchup-01 ②：交出去的时候只占位）。一条补回只算一次：同一轮再来、超时算过处理过以后才进来的不再算
                flt = self.fl.get(self._eid(event))
                if flt is None or flt.entered(self._clock()):
                    self.tr.mark_done(list(info.get("keys") or []), now)
            elif not self._is_person(event):
                return  # 复查（11-27）：4.30 的定时任务 / 后台任务 / 子代理 / 别的插件唤醒、伪造的主动消息：不记「正在等模型回」、不并进他之前没回上的
            rec = self._event_info(event)
            if info and rec:
                # 补回的这一轮：记下这一轮带的几条（又没回上的话，下次补的还是这几条，不只最后一句）；
                # replay / from / to：原来是哪种、掉线那段（复查 11-27：再放出来补时事实段照原来的写）
                rec.update(keys=list(info.get("keys") or []), t=float(info["lines"][0][0]), text=info["lines"][-1][1],
                           unit=info.get("unit") or rec["unit"], lines=[list(x) for x in info["lines"]],
                           line_keys=list(info.get("line_keys") or []), replay=str(info.get("cause") or "replay"))
                if _num(info.get("from")) > 0 and _num(info.get("to")) > 0:
                    rec.update({"from": _num(info.get("from")), "to": _num(info.get("to"))})
            elif rec:
                self._fold(rec, req, now)
            if rec:
                self.tr.ask(self._eid(event), rec)  # 进了模型：记「正在等模型回」，它不再算 open
        except Exception as e:
            self._log("warning", f"回话请求那一步出错（这一轮照常）：{e!r}")

    def _fold(self, rec, req, now):
        """他本人又来找它了：他之前模型出错没回上的那几条并进这一轮一起交给模型（临时段；不另补一次）。
        先占着：这一轮回上了算补过；没回上 / 被拦了放回去。
        B6（catchup-05 ③）：补回还没轮到他、他先开口了 —— 排着队还没交出去的他的对话（B4 的一批里）、延后着的他的，也并进这一轮
        （事实段照来源写：掉线时发的 / 出错没回上的）。排着队的先挪进延后（原因「他先开口了」：那一批轮到它时看到挪走了就不派），
        占着；回上了才算补过（fold_done 连延后里那几行一起划掉），没回上 / 被拦了照旧留在延后里等放行"""
        conf = self._conf()
        if TextPart is None:
            return
        if self._hold_why():
            return  # 「这一阵」先不补（十一.4）：他之前没回上的也不并进这一轮（他这一轮照常走 AstrBot）
        if str(rec.get("uid") or "") in self._skips(conf):
            return  # B7：配置里不补的号：他之前的也不并进来（他这一轮照常走 AstrBot）
        max_age = conf["max_age_min"] * 60
        prefixes, cmds, wake = self._cmd_prefixes(), self._cmd_names(), self._wake_words()
        ukey = str(rec.get("unit") or "")
        items = []  # (时间, 原话, [消息 id], 哪种, 从哪来)
        recs = []
        if conf["model_fail"]:
            recs = [r for r in self.tr.fold_for(ukey, now, max_age) if rec["key"] not in (r.get("keys") or [r.get("key")])]
            for i, r in enumerate(recs):
                for t, x, ks in rec_lines(r):
                    if not is_cmd(x, prefixes, cmds, wake) and not self._gone_why(r, ukey, t, ks):
                        items.append((float(t), x, list(ks), "model", ("failed", i)))
        queued, waiting = self._fold_waiting(ukey, now)

        def usable(src, t, x, ks):
            if not ks or rec["key"] in ks or is_cmd(x, prefixes, cmds, wake) or now - float(t) > max_age:
                return False
            if any(self.tr.tries(k) >= MAX_TRIES or self.tr.is_folding(k, now) for k in ks):
                return False
            return not self._gone_why(src, ukey, t, ks)

        for i, u in enumerate(queued):
            for ln in u.get("lines") or []:
                ks = [k for k in ln.get("keys") or () if k]
                if usable(u, ln.get("t") or 0, str(ln.get("text") or ""), ks):
                    items.append((float(ln.get("t") or 0), str(ln.get("text") or ""), ks, str(u.get("cause") or "manual"), ("queued", i)))
        for i, d in enumerate(waiting):
            for t, x, ks in rec_lines(d):
                if usable(d, t, x, ks):
                    items.append((float(t), x, list(ks), str(d.get("kind") or "manual"), ("deferred", i)))
        if not items:
            return
        items.sort(key=lambda it: it[0])
        items = items[-conf["max_lines"]:]
        used = {it[4] for it in items}
        keys = set()
        for it in items:
            keys.update(it[2])
        for i, r in enumerate(recs):  # 模型出错那一路照老样子：并进了哪条记录，那条记录的消息 id 都占着
            if ("failed", i) in used:
                keys.update(k for k in (r.get("keys") or [r.get("key")]) if k)
        kinds = {it[3] for it in items}
        cause = kinds.pop() if len(kinds) == 1 else "mixed"
        info = {"cause": cause, "fold": True, "scene": rec["scene"], "name": rec["name"], "how": rec["how"],
                "lines": [[t, x] for t, x, _, _, _ in items]}
        # 掉线那段（并进来的里有重启 / 断线时发的才写）
        spans = [(u.get("cause"), u.get("t_from"), u.get("t_to")) for i, u in enumerate(queued) if ("queued", i) in used]
        spans += [(d.get("kind"), d.get("from"), d.get("to")) for i, d in enumerate(waiting) if ("deferred", i) in used]
        win = [(float(f), float(t)) for c, f, t in spans if c in ("restart", "napcat") and f and t]
        if win and cause in ("restart", "napcat", "mixed"):
            info["from"], info["to"] = min(f for f, _ in win), max(t for _, t in win)
        if not caps.add_temp(req, model_note(info, now, self._tz(rec.get("umo"))), TextPart):
            return  # 没加上：不占着（他之前那几条照旧等补）
        for i, u in enumerate(queued):  # 排着队的那一份先挪进延后（不丢：这一轮没回上照样放行）；那一批轮到它时看到挪走了就不派
            if any(src == ("queued", i) for src in used):
                self._defer_unit(u, flight.FOLD_WHY, now)
        keys = sorted(keys)
        rec["folded"] = keys
        self.tr.fold_start(keys, now)
        self._log("info", view.log_fold(rec, len(items), self.mask, kind="" if cause == "model" else cause))

    def _fold_waiting(self, ukey, now):
        """他先开口了（B6）：他这个对话 → (排着队、还没交出去的那几份对话, 延后着的那几条记录)。
        模型出错那一路排着的（_src=failed）不算（它们等的是这个会话回上，fold_for 那一路管）；交出去了的（有在途的 Flight）不算"""
        ukey = str(ukey or "")
        if not ukey:
            return [], []
        tokens = {f.token for f in list(self.fl.d.values())}
        queued = [u for tok, u in list(self._queued.items())
                  if isinstance(u, dict) and str(u.get("key") or "") == ukey and u.get("_src") != "failed" and tok not in tokens]
        waiting = [d for d in self.tr.deferred
                   if isinstance(d, dict) and str(d.get("unit") or "") == ukey and not self.tr._folding(d, now)]
        return queued, waiting

    def _replay_moot(self, event, info):
        """补回那一轮进模型之前（on_llm_request，复查 11-27）：他都撤回了 / 交出去以后这期间已经回过他了 → 在这里就停：
        替天使之心收口 → stop_event（两版都不叫模型：4.29.4 internal.py 的 OnLLMRequestEvent 钩子返回 stopped 就 return；
        4.30 builder.py 返回 None，这一轮按 skipped 结束、不存对话记录）→ 定结局（RECALLED / REPLIED）。
        以前只在发送前（优先级 100）拦：4.30 上这一轮在 runtime 的后台任务里跑，对话记录多半在走到那一步之前就按「没 stop」存了，
        模型白调一次、他撤回的那条也留在模型的记忆里。发送前那一道留着兜底（交出去以后那几秒才撤回、才回过的）。
        记账跟以前一样：进了模型那一刻算补过一次（宁少勿重）→ True = 停了"""
        keys = [k for k in info.get("keys") or () if k]
        sid = str(event.get_self_id() or "")
        if keys and all(self._key_recalled(k, info.get("scene"), info.get("peer"), sid) for k in keys):
            end, why, tail = flight.RECALLED, RECALL_WHY, "：补的那几条他都撤回了 → 不叫模型、补的这句不发"
        elif self.tr.replied_after(info.get("unit") or "", float(info.get("at") or 0)):
            end, why, tail = flight.REPLIED, "这期间已经回过他了", "：补回的这期间它已经回过他了 → 不叫模型、补的这句不发"
        else:
            return False
        eid = self._eid(event)
        flt = self.fl.get(eid)
        if flt is None or flt.entered(self._clock()):
            self.tr.mark_done(keys, time.time())
        release_angel(self.context, event, "补回的那几条他都撤回了" if end == flight.RECALLED else "补回的这期间已经回过他了")
        event.stop_event()
        self.tr.drop(eid)
        self._busy.end(event.unified_msg_origin, eid)
        self._flight_end(eid, end, why)
        self._log("info", view.log_rec(info, tail, self.mask))
        return True

    # ───────── 这一轮怎么结束 → 怎么记账（动作由 core/errs.py 算）─────────
    def _apply(self, event, action, why="", via="", cls_text=None):
        """记账动作落到 Tracker 上。几路信号记同一轮靠事件 id 去重：fail / drop 把 asking 里这一轮弹掉，
        第二路再来是空操作（不重复记、不重复打日志）；ok 那一路 session_ok 弹掉的是这个会话的「挂着」。
        cls_text（B6）：给报错分类用的原文（4.30 的 run_error、role=err 的回复；不给就拿 why 认）。
        复查（11-27）：FAIL / EMPTY 只给真人那一轮（fk.event_origin：person / replay）记 —— 4.30 的定时任务 / 后台任务唤醒那一轮出错，
        以前会把唤醒提示词当成「他没回上的话」记进 failed（会话回上了以后合成成「他发的」再补一遍）；OK 照旧谁回上了都算这个会话好了"""
        eid, umo = self._eid(event), event.unified_msg_origin
        replay = bool(event.get_extra(EXTRA))
        if action in (errs.FAIL, errs.EMPTY) and not replay and not self._is_person(event):
            self._busy.end(umo, eid)
            return
        if action == errs.FAIL:
            self._fail(event, why, via, cls_text=cls_text)
        elif action == errs.DROP:
            self._empties.pop(eid, None)
            self.tr.drop(eid)  # 有结果了、不算没回上（有意不回）
            if replay:
                self._flight_end(eid, flight.EMPTY, "模型什么都没说")
        elif action == errs.OK:
            flt = self.fl.get(eid) if replay else None
            if flt is not None:
                flt.model_ok = True  # 补回那一轮模型回了有内容的一条：探路时算模型通（发没发出去是另一回事）
            md = self.tr.session_ok(umo)  # 按会话算：这个会话回上了一句 = 这个会话好了（别的会话不动）
            self._session_back(umo, md)
        elif action == errs.EMPTY:
            if getattr(event, "_has_send_oper", False):
                return
            r = self.tr.asking_rec(eid)
            if r is not None:
                r["empty"] = True  # 什么都没回（到时候再看一眼有没有别人替它发出去）
                self._empties.put(eid, event)
        elif action == errs.CANCEL:
            r = self.tr.asking_rec(eid)  # 被叫停：不算「什么都没回」（这一轮照旧等超时；关机打断的下次开机照补）
            if r is not None:
                r.pop("empty", None)
            self._empties.pop(eid, None)

    def _fail(self, event, why, via="", cls_text=None):
        """这一轮模型出错没回上 → 记下来（等这个会话好了再补）。不管哪一路先记上，日志里都是「这一轮模型出错没回上」（e2e 两版都搜它）；
        「模型出错没回上的也补」关着：不记、一个字都不打 → 记下的那条 / None。
        B6：记下报错分类（errs.classify：cls_text 给了用它，没给拿 why 认）—— global 的别的会话回上了也补"""
        eid = self._eid(event)
        self._note_failed(eid)  # 之后发出去的（报错原文 / 活人感换上的系统提示）不算回过他
        self._busy.end(event.unified_msg_origin, eid)
        if not self._conf()["model_fail"]:
            self.tr.drop(eid)  # 「模型出错没回上的也补」关了：不记
            self._flight_end(eid, flight.ERROR, why or "模型出错")  # 补回那一轮：结局照样定（探路看它）
            return None
        r = self.tr.fail(eid, why or "模型出错", cls=errs.classify(why if cls_text is None else cls_text))
        if r:
            tag = f"（{via}）→" if via else " →"
            self._log("info", view.log_rec(r, f" 这一轮模型出错没回上{tag} 这个会话回上了一句再补", self.mask))
        self._flight_end(eid, flight.ERROR, why or "模型出错")  # 补回那一轮：出错 → 回 failed（上面记过了）；探路的话这一批先停
        return r

    def _mark_replied(self, event, eid):
        """这个对话它回上了：asking 里这一轮弹掉（并进来的几条算补过）、记下它刚回过这个对话、这一条不再算 open"""
        info = self._event_info(event)
        unit = (event.get_extra(EXTRA) or {}).get("unit") or (info or {}).get("unit")
        if not unit:
            pid, uid, gid = event.get_platform_id(), str(event.get_sender_id() or ""), str(event.get_group_id() or "")
            unit = unit_key(pid, "group" if gid else "private", gid or uid, uid)
        # 回出去了：这一条有结果了（没进模型、别的插件直接回的那种也算，不再算 open）
        self.tr.ok(eid, unit, keys=[(info or {}).get("key") or self._key_of(event)])

    def _streamed_ok(self, event):
        """流式那一轮（边生成边发）：发完那一步（after_message_sent）可能不来 → 在 agent 跑完这一步记「回过他了」（catchup-19）。
        日志每个会话每天只说一次（UMO 打码）"""
        eid, umo = self._eid(event), event.unified_msg_origin
        if self._failed_eids.get(eid) is not None or not self._is_person(event):
            return  # 复查（11-27）：唤醒 / 伪造的那一轮不算「回过他了」
        self._mark_replied(event, eid)
        day = self.clock.day()
        if self._stream_noted.get(umo) != day:
            self._stream_noted[umo] = day
            self._log("info", f"{self.mask.umo(umo)} 这一轮是流式输出（边生成边发，发完那一步可能不来）：在模型回完那一步记「回过他了」")

    @_hook("on_agent_begin")(priority=sys.maxsize - 5)
    async def on_agent_begin(self, event: AstrMessageEvent, run_context=None):
        """记下这个会话正在回（补回要等它回完再补）。"""
        # agent 开跑：记「这个会话正在回」（自己的信号，core/caps.py session_busy 用；on_agent_done 清掉，最多算 BUSY_TTL 秒）
        try:
            if self._on():
                self._busy.begin(event.unified_msg_origin, self._eid(event))
        except Exception as e:
            self._log("warning", f"agent 开跑那一步出错：{e!r}")

    @filter.on_llm_response(priority=sys.maxsize - 5)
    async def on_llm_resp(self, event: AstrMessageEvent, resp: LLMResponse):
        """模型回完：记下这一轮回上了没有（补回那一轮另记一笔次数和 token）。"""
        # 4.29.4：这一轮结束时在 on_agent_done 里顺带来一次（接口报错时不来；runner 抛异常时 role=err）；
        # 4.30：每次不带工具调用的回复都来、报错时不来。完成了但什么都没说的那种交给 on_agent_done 定（errs.resp_action）
        try:
            if not self._on() or not await self._hook_ok(event):
                return
            if event.get_extra(EXTRA):
                # 补回那一轮记一笔账（次数 + token，给花费页；不是额外调用，不设上限）。4.30 一轮里这个钩子可能来好几次：一轮只记一次
                record_replay(self.ledger, event, resp, ok=str(getattr(resp, "role", "") or "") != "err")
            action, why = errs.resp_action(resp)
            self._apply(event, action, why, via="模型报错", cls_text=errs.raw_error_text(None, resp))
        except Exception as e:
            self._log("warning", f"模型回完那一步出错：{e!r}")

    @_hook("on_agent_done")(priority=sys.maxsize - 5)
    async def on_agent_done(self, event: AstrMessageEvent, run_context=None, resp: LLMResponse = None):
        """这一轮跑完：认出模型出错没回上的，等这个会话又能回话了再补。"""
        # agent 跑完（catchup-02）：fk.agent_outcome 判这一轮怎么结束 → errs.turn_action 定怎么记账。
        # 4.30（有 run_end_reason）：error → 没回上；完成了但什么都没说 → 有意不回（不记失败）；有内容 → 这个会话好了。
        # 4.29.4：只在正常完成、被叫停、runner 抛异常（role=err）时来；接口报错时不来（那一路靠发送前认文字）。
        # 两版：补回那一轮空回 = 有意不回；流式那一轮在这里记「回过他了」（发完那一步可能不来）
        try:
            if not self._on():
                return
            eid = self._eid(event)
            self._busy.end(event.unified_msg_origin, eid)
            if not await self._hook_ok(event):
                return
            replay = bool(event.get_extra(EXTRA))
            out = fk.agent_outcome(run_context, resp, event)
            if replay and resp is not None:
                record_replay(self.ledger, event, resp, ok=out.get("reason") != "error")  # 4.30 报错不走 on_llm_response：这里补记（一轮只记一次）
            action = errs.turn_action(out, replay=replay, content=errs.has_content(resp), has_resp=resp is not None)
            self._outcomes.put(eid, action)
            self._apply(event, action, errs.agent_why(out, resp) if action == errs.FAIL else "", via="模型报错",
                        cls_text=errs.raw_error_text(run_context, resp) if action == errs.FAIL else None)
            if action == errs.OK and not replay and fk.turn_streaming(self.context, event):
                self._streamed_ok(event)
        except Exception as e:
            self._log("warning", f"agent 跑完那一步出错：{e!r}")

    @filter.on_decorating_result(priority=sys.maxsize)
    async def on_decorate_first(self, event: AstrMessageEvent):
        """模型报错的那一轮：记下没回上（之后补）；补回那一轮又出错时不把报错发进群。"""
        # 框架把报错发出来了：这一轮没回上（排在活人感的「发出去前检查」前面 —— 它拦下之前先看到）。
        # 4.29.4 接口报错只有这一路看得到（on_llm_response / on_agent_done 都不来，结果是 GENERAL_RESULT：不限 is_llm_result）；
        # 只看 asking 里的那一轮。先 fk.error_reply_reason（_llm_error_code、人格自定义报错文案、ERROR_HEADS 含「LLM response error:」），
        # 再看本插件补充的开头（errs.EXTRA_HEAD）。on_agent_done 已经判成「回上了」的这一轮不再拿文字认（4.30 不靠报错文字）。
        # 补回的那一轮出错（C1①）：先记下来（tr.fail → 回 failed），再替天使之心收口（core/angel.py），然后清空结果 + stop_event：
        # 不发报错、不 @（普通那一轮的报错照旧发出去）
        try:
            if not self._on() or not await self._hook_ok(event):
                return
            eid = self._eid(event)
            info = event.get_extra(EXTRA)
            asking = self.tr.asking_rec(eid) is not None
            why = ""
            if (asking or info) and self._outcomes.get(eid) != errs.OK:
                why = errs.reply_error(event)
            if why:
                text = errs.result_text(event)
                if asking:
                    self._fail(event, errs.why_of(why, text), via="框架报错", cls_text=errs.decorate_cls_text(event, why, text))
                elif info:
                    self._note_failed(eid)
                    self._flight_end(eid, flight.ERROR, errs.why_of(why, text))  # 没进模型就失败了（请求前就出错）：回调记进「没回上」
            if info and (why or self._failed_eids.get(eid) is not None or getattr(self.fl.get(eid), "end", "") == flight.ERROR):
                self._hush_replay(event, info)
        except Exception as e:
            self._log("warning", f"发送前那一步出错：{e!r}")

    def _hush_replay(self, event, info):
        """补回那一轮模型又出错（C1①）：替天使之心收口（core/angel.py 的 release_angel：test_angel 对的是它的摘要文字，不换成 fk 的）
        → 清空结果 + stop_event：不发报错、不 @。记录已经回了 failed：这个会话回上了一句再补。
        复查（11-27）：这一轮跑的时候，同一个会话里别人（或他本人）找它的话可能被 AstrBot 并进了这一轮（_captured：4.30 同一个会话、
        权限一样的都并；4.29.4 同一个人在工具循环里追加）—— 那几条自己不进模型，只等这一轮的结果，以前跟着被 hush 掉、谁都不知道：
          「模型出错没回上的也补」开着 → 照找它的那一条的样子记成「没回上」（这个会话回上了一句再补），照旧 hush；
          关着 → 不 hush：报错照常发出去，只是不 @、不引用（BARE：on_decorate_mid / late 不动它）—— 跟没装本插件一样，他至少看得到"""
        eid = self._eid(event)
        caught = self._captured(event, info)
        if caught and not self._conf()["model_fail"]:
            event.set_extra(BARE, True)
            if fk.once(event, "catchup_bare"):
                for _k, x in caught:
                    self._log("info", view.log_captured(x.get("info") or {}, self.mask, kept=False))
            return
        if caught:
            why = str(getattr(self.fl.get(eid), "why", "") or "模型出错")
            now = time.time()
            for k, x in caught:
                self._keep_captured(k, x, why, now)
        release_angel(self.context, event, "补回那一轮模型又出错")
        event.set_result(MessageEventResult())
        event.stop_event()
        if fk.once(event, "catchup_hush"):
            self._log("info", view.log_hush(info, self.mask))

    def _captured(self, event, info):
        """补回的这一轮交出去以后，同一个会话里收到的、被 AstrBot 并进了正在跑的那一轮（fk.was_steered：_follow_up_captured）、
        自己没进模型的那几条真人找它的消息 → [(事件 id, {ev, umo, t, info})]（复查 11-27）"""
        umo = str(event.unified_msg_origin or "")
        t0 = _num(info.get("at")) - 1.0
        own = self._eid(event)
        out = []
        for k in list(self._heard_ev):
            x = self._heard_ev.get(k)
            if k == own or not isinstance(x, dict) or str(x.get("umo") or "") != umo or _num(x.get("t")) < t0:
                continue
            try:
                steered = bool(fk.was_steered(x.get("ev")))
            except Exception:  # noqa: BLE001
                steered = False
            if steered and self.tr.asking_rec(k) is None:
                out.append((k, x))
        return out

    def _keep_captured(self, k, x, why, now):
        """并进了出错的补回那一轮的一条 → 照找它的那一条（_event_info 的格式）记成「没回上」（这个会话回上了一句再补）"""
        r0 = x.get("info") or {}
        keys = [kk for kk in (r0.get("keys") or [r0.get("key")]) if kk]
        if not keys:
            return
        r = dict(r0, why=f"并进了补回那一轮，{why}", failed_at=now, t_req=now, cls=errs.classify(why))
        self.tr.add_failed(r, now, down=True)
        self.tr.settle(*keys)  # 有结果了（不再算「收到了、还没进模型」）
        self._heard_ev.pop(k, None)
        self._note_failed(k)
        self._log("info", view.log_captured(r0, self.mask, kept=True))

    async def _tts_may(self, umo):
        """补回那一轮发出去之前（复查 11-27）：AstrBot 会不会把这句转成语音 —— 两版都是所有发送前钩子跑完以后才转（result_decorate），
        转完 @ 和引用会剩下来单独发成一条空消息。照 AstrBot 的条件：这个会话的配置开着语音回复（4.30 带会话覆盖）、拿得到 TTS 提供商、
        4.29.4 这个会话没在会话管理里单独关掉 TTS。拿不准（读不到提供商）→ 当会转（不 @，宁少）"""
        try:
            cfg = self.context.get_config(umo=umo) or {}
        except Exception:  # noqa: BLE001
            cfg = {}
        ts = cfg.get("provider_tts_settings") if hasattr(cfg, "get") else None
        if not (hasattr(ts, "get") and ts.get("enable")):
            return False
        fn = getattr(self.context, "get_using_tts_provider_async", None)
        if callable(fn):
            try:
                if not await fn(umo):
                    return False
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                pass
        if getattr(self.context, "agent", None) is None:  # 4.29.4：SessionServiceManager.is_tts_enabled_for_session
            try:
                from astrbot.api import sp

                ss = await sp.get_async(scope="umo", scope_id=umo, key="session_service_config", default={})
                if isinstance(ss, dict) and ss.get("tts_enabled") is False:
                    return False
            except Exception:  # noqa: BLE001
                pass
        return True

    async def _undecorable(self, event, chain, ps):
        """补回那一轮加 @ / 引用之前（复查 11-27）：照 AstrBot 后面要做的模拟一遍 —— 会转语音（_tts_may）、aiocqhttp 上字数超过
        「转发消息的字数阈值」（会被包成合并转发：转发里的 @ 不提醒人）→ 不加（原因 / ''）。日志每个会话每天说一次"""
        umo = str(event.unified_msg_origin or "")
        why = ""
        if await self._tts_may(umo):
            why = "开着语音回复（TTS）"
        elif fk.platform_name(event) == "aiocqhttp":
            try:
                thr = int(ps.get("forward_threshold") or 1500)
            except (TypeError, ValueError):
                thr = 1500
            n = sum(len(getattr(c, "text", "") or "") for c in chain if isinstance(c, Comp.Plain))
            if n > thr:
                why = f"这句超过 {fk.fmt_count(thr)} 字（AstrBot 会打包成合并转发）"
        if why:
            day = self.clock.day()
            if self._deco_noted.get(umo) != day:
                self._deco_noted[umo] = day
                self._log("info", f"{self.mask.umo(umo)} {why}：补回那一轮不 @、不引用（不然 @ 和引用会单独发成一条空消息 / 在转发里不提醒人）")
        return why

    @filter.on_decorating_result(priority=100)
    async def on_decorate_mid(self, event: AstrMessageEvent):
        """补回的那句发出去之前：他都撤回了、或者这期间已经回过他了，就不发。"""
        # 补回的这一轮：这期间它已经回过他了就不发（C3：从 -1000 挪到这里 —— 输出增强（15）这类插件会先把前几段直接发出去，
        # 得在它们前面判；又在活人感、天使之心、群管说了算这些 sys.maxsize 附近的发送前钩子后面）。拦之前替天使之心收口
        try:
            info = event.get_extra(EXTRA)
            if not info or not self._on() or not await self._hook_ok(event):
                return
            if event.get_extra(BARE):
                return  # 出错的那一轮、报错照常发（并进了别人的话）：不动它
            res = event.get_result()
            if res is None or not res.chain:
                return
            keys = [k for k in info.get("keys") or () if k]
            sid = str(event.get_self_id() or "")
            if keys and all(self._key_recalled(k, info.get("scene"), info.get("peer"), sid) for k in keys):
                # B6（catchup-10）：在途的这一条补回带的几条他都撤回了 → 补的这句不发（拦之前替天使之心收口）
                release_angel(self.context, event, "补回的那几条他都撤回了")
                event.set_result(MessageEventResult())
                event.stop_event()
                eid = self._eid(event)
                self.tr.drop(eid)
                self._flight_end(eid, flight.RECALLED, RECALL_WHY)
                self._log("info", view.log_rec(info, "：补的那几条他都撤回了 → 补的这句不发", self.mask))
                return
            if self.tr.replied_after(info.get("unit") or "", float(info.get("at") or 0)):
                release_angel(self.context, event, "补回的这期间已经回过他了")
                event.set_result(MessageEventResult())
                event.stop_event()
                eid = self._eid(event)
                self.tr.drop(eid)  # 拦下了：这一轮有结果了（不算没回上，重启了也不当成被打断的）
                self._flight_end(eid, flight.REPLIED, "这期间已经回过他了")
                self._log("info", view.log_rec(info, "：补回的这期间它已经回过他了 → 补的这句不发", self.mask))
        except Exception as e:
            self._log("warning", f"补回的这一轮发送前那一步出错（照常发）：{e!r}")

    @filter.on_decorating_result(priority=-1000)
    async def on_decorate_late(self, event: AstrMessageEvent):
        """补回的那句发出去之前：群里 @ 他，原话早被刷上去了就引用他那一句。"""
        # 补回的这一轮（最后一个发送前钩子）：链里没有真内容（被别的插件清空了、只剩空白字）→ 不加 @、算处理过（C3）；
        # 有 → 算发出去了（after_message_sent 不一定来：分段、跟工具发过的去重时），记下它回过这个对话；群里 @ 他。
        # B7（catchup-20，core/payload.py quote_target）：要引用原话的（quote_original：他那句之后已经有 5 条以上别人的消息、2 小时以内、没撤回；
        # 或者 AstrBot 开着「回复时引用」：引冲它说的那一句）→ 在 @ 前面加引用。只给纯文字 / 图文加（跟 AstrBot 一样：链里已经有引用、
        # 卡片这些就不动）；AstrBot 开着「回复时 @」时本来交给它 @，要引用的那几句本插件连 @ 一起加（加了引用它就不再加 @）。
        # 复查（11-27）：AstrBot 在所有发送前钩子跑完以后才转语音 / 包合并转发、再判能不能加 @：这里先照它模拟一遍（_undecorable），
        # 会转语音、会被包成合并转发的不加 @ / 引用（不然语音后面跟一条只有「@某人」的空消息）；出错的那一轮（BARE / 记成了没回上）不算发出去
        try:
            info = event.get_extra(EXTRA)
            if not info or not self._on() or not await self._hook_ok(event):
                return
            eid = self._eid(event)
            if event.get_extra(BARE) or self._failed_eids.get(eid) is not None:
                return  # 出错的那一轮（报错照常发出去的那种）：不 @、不算回过他
            res = event.get_result()
            if res is None or not flight.chain_has_content(res.chain):
                self.tr.drop(eid)  # 有结果了、不算没回上（宁少勿重：不再补）
                self._flight_end(eid, flight.CLEARED, "被别的插件清空了")
                if fk.once(event, "catchup_cleared"):
                    self._log("info", view.log_cleared(info, self.mask))
                return
            self._flight_end(eid, flight.SENT)
            self._mark_replied(event, eid)  # 它回上了这个对话（asking 里这一轮也弹掉：不然这个会话两分钟里都像「正在回」）
            if info.get("scene") != "group":
                return
            uid = str(info.get("uid") or "")
            if any(isinstance(c, Comp.At) and str(getattr(c, "qq", "")) == uid for c in res.chain):
                return
            ps = self.context.get_config(umo=event.unified_msg_origin).get("platform_settings") or {}
            if not all(isinstance(c, (Comp.Plain, Comp.Image)) for c in res.chain):
                return  # 跟 AstrBot 一样：只给纯文字 / 图文加 @ / 引用（链里已经有引用、卡片这些：不动）
            if await self._undecorable(event, res.chain, ps):
                return  # 会转语音 / 会被包成合并转发：AstrBot 自己到那一步也不加了
            astr_quote = bool(ps.get("reply_with_quote"))
            q = self._quote_for(event, info, res.chain, astr_quote)
            if ps.get("reply_with_mention") and not q and not astr_quote:
                return  # AstrBot 自己会 @ 他
            res.chain.insert(0, Comp.At(qq=uid, name=str(info.get("name") or "")))
            if len(res.chain) > 1 and isinstance(res.chain[1], Comp.Plain):
                res.chain[1].text = " " + (res.chain[1].text or "").lstrip()
            if q:
                res.chain.insert(0, Comp.Reply(id=q))  # 引用他的原话（加了 @ / 引用以后 AstrBot 不再加）
        except Exception as e:
            self._log("warning", f"补回的这一轮加 @ 出错（照常发）：{e!r}")

    def _quote_for(self, event, info, chain, astr_quote):
        """补回的那句引用哪一条（core/payload.py quote_target）→ 消息 id / ''。撤回了没有按「平台:机器人号|群」查（B6 的 RecallBook）"""
        try:
            conf = self._conf()
            pid = str(info.get("pid") or event.get_platform_id() or "")
            sid = str(event.get_self_id() or "")

            def recalled(mid):
                return self._key_recalled(f"{pid}:{mid}", info.get("scene"), info.get("peer"), sid)

            return compose.quote_target(info, time.time(), want=bool(conf.get("quote_original", True)), astr_quote=astr_quote,
                                        recalled=recalled, chain=chain)
        except Exception:  # noqa: BLE001  拿不准：不引（只 @）
            return ""

    @filter.after_message_sent(priority=-1000)
    async def after_sent(self, event: AstrMessageEvent):
        """发出去以后：记下它回过这个人了（发出去的是报错不算）。"""
        # 发出去了：这个对话它回上了。发出去的是报错（人格自定义的报错文案、「LLM response error」…）不算回过他：
        # 以前只认 ERR_HEAD，认不出的会记成回过了，顺带把这个对话更早没回上的一起作废
        try:
            if not self._on() or not await self._hook_ok(event):
                return
            eid = self._eid(event)
            if self._failed_eids.get(eid) is not None:
                return  # 这一轮没回上（发出去的是报错 / 活人感换上的系统提示），不算回过他（分段发的每一段都不算）
            if not self._is_person(event):
                return  # 复查（11-27）：定时任务 / 后台任务结果 / 别的插件伪造的主动消息发出去了：不是在回谁，不记「回过他了」
            res = event.get_result()
            if not res or not res.chain:
                return
            if self._outcomes.get(eid) != errs.OK and errs.reply_error(event):
                return
            self._mark_replied(event, eid)
            if event.get_extra(EXTRA):
                self._flight_end(eid, flight.SENT)  # 补回那一轮发出去了（发送前最后那一步已经定过的话这里是空操作）
        except Exception as e:
            self._log("warning", f"发完那一步出错：{e!r}")

    @filter.on_platform_loaded()
    async def on_platform_loaded(self):
        """QQ 平台加载好以后：开始认 NapCat 断开又连上，再做一次体检（只把要处理的写进日志）。"""
        # 平台刚建好：挂上 NapCat 的元事件（插件比平台先加载，initialize 那会儿还没有平台）。
        # B8：再跑一次开机体检（平台那几项这时才查得了；QQ 还没连上的 BOOT_GRACE 秒里不算问题），只把新的问题行写进日志
        try:
            self._subscribe()
        except Exception as e:
            self._log("warning", f"挂 NapCat 元事件出错：{e!r}")
        if not self._plats_ready:
            self._plats_ready, self._plat_up_at = True, time.time()
        await self._boot_checkup()

    @filter.on_astrbot_loaded()
    async def on_loaded(self):
        """AstrBot 全部加载完：认一遍装了哪些同类插件，在日志里说一次一起装会怎样。"""
        try:
            self._subscribe()
        except Exception as e:
            self._log("warning", f"挂 NapCat 元事件出错：{e!r}")
        if not self._plats_ready:
            self._plats_ready, self._plat_up_at = True, time.time()
        self._astr_ready = True
        self._yields_now = self._yield_rows()
        self._note_yields()

    # ───────── B8：让路表跟着装 / 卸别的插件重算（统一做法一.6）─────────
    def _yield_rows(self, exclude=()):
        """让路表（core/yields.py）里现在检测到的那几行：只认装了并启用的（context.get_all_stars() 里 activated 的）"""
        try:
            stars = self.context.get_all_stars() or []
        except Exception:  # noqa: BLE001
            stars = []
        try:
            return yields.match(yields.installed_names(stars, exclude=(PLUGIN_NAME,) + tuple(exclude or ())))
        except Exception:  # noqa: BLE001
            return []

    def _yields_changed(self, metadata=None, unloaded=False):
        """装了 / 卸了一个插件：重算让路表、体检缓存作废；开机以后才装上的别家插件写一行它会怎么影响补回（跟开机那次一样，只说不改）"""
        try:
            if self._closed:
                return
            name = str(getattr(metadata, "name", "") or "")
            if name == PLUGIN_NAME:
                return
            old = {r.get("id") for r in self._yields_now}
            self._yields_now = self._yield_rows(exclude=(name,) if unloaded and name else ())
            self._ck_cache = None
            if self._astr_ready and not unloaded:
                for row in self._yields_now:
                    if row.get("id") not in old and row.get("kind") == "plugin":
                        self._log("info", view.log_yield(row), n=0)
        except Exception as e:  # noqa: BLE001
            self._log("debug", f"重算让路表出错：{e!r}")

    @_hook("on_plugin_loaded")()
    async def on_plugin_load(self, metadata=None):
        """别的插件装上时：下次体检重新认一遍同类插件。"""
        self._yields_changed(metadata)

    @_hook("on_plugin_unloaded")()
    async def on_plugin_unload(self, metadata=None):
        """别的插件卸掉时：下次体检重新认一遍同类插件。"""
        self._yields_changed(metadata, unloaded=True)

    def _note_yields(self):
        """所有插件都加载完了：装了让路表（core/yields.py）里的别家插件，开机说一次它会怎么影响补回、去哪儿改（只说，不替用户改）"""
        try:
            for row in yields.rows("plugin"):
                if fk.find_installed(self.context, row.get("keys") or ()):
                    self._log("info", view.log_yield(row), n=0)
        except Exception as e:  # noqa: BLE001
            self._log("debug", f"看装了哪些要让路的插件出错：{e!r}")

    # ───────── 指令 ─────────
    @filter.command("补回")
    async def cmd(self, event: AstrMessageEvent, op: str = "", arg: str = ""):
        """看最近一次掉线补了谁；「/补回 体检」看哪里没配好，AstrBot 管理员还能「/补回 现在」手动补、「/补回 演习」空跑一遍。"""
        # /补回：最近一次掉线多久、补了哪些对话（群里只列本群的；私聊里 AstrBot 管理员看全部、普通人只看自己的；一律打码），
        # 第一行是体检汇总；AstrBot 管理员 /补回 现在：手动补一次。
        # B8（catchup-09）：/补回 体检（群主、群管理员在本群，AstrBot 管理员哪里都行；只读）；/补回 演习 [分钟]（AstrBot 管理员；只读空跑）
        op = str(op or "").strip()
        try:
            if op in ("现在", "马上", "立刻"):
                if not can_run_now(event, self.context):
                    # 排查表 catchup 10：给去路（填「管理员 ID」，或者用面板的「手动补一次」按钮）
                    yield event.plain_result(f"只有 AstrBot 管理员能手动补。要用：{checkup.ADMIN_WAY}；"
                                             f"或者用 {checkup.PANEL_AT}里的「手动补一次」按钮。")
                    return
                held = self._hold_block_text()
                if held:
                    yield event.plain_result(held)  # 「这一阵」先不补开着：手动补也先不补（说清去哪撤销）
                    return
                if self._running():
                    yield event.plain_result(RUNNING_TEXT)  # 不排队等（catchup-15 ⑤：以前在锁上一等就是几分钟），跟面板一样
                    return
                n, line, rec = await self._manual()
                # 补是全局的；回执照「谁在哪儿看」过滤：群里只列本群的对话（几个对话照写全部的）
                yield event.plain_result(view.run_line(rec, self.mask, reply_scope(event, self.context)) if rec else line)
                return
            if op in ("体检", "自检"):
                text = await self._cmd_checkup(event)
                if text:  # 同一个群 30 秒里回过了：这次不回
                    yield event.plain_result(text)
                return
            if op == "演习":
                yield event.plain_result(await self._drill(event, arg))
                return
            if op:
                yield event.plain_result("用法：/补回（看最近一次掉线补了什么）；群主 / 群管理员 / AstrBot 管理员：/补回 体检；"
                                         "AstrBot 管理员：/补回 现在、/补回 演习 [分钟]")
                return
            aud = reply_scope(event, self.context)
            tz = self._tz(event.unified_msg_origin)
            head = await self._ck_head(event)
            yield event.plain_result(view.reply_text(self.tr, self._conf(), time.time(), tz, VERSION, self._on(), aud, self.mask,
                                                     head=head))
        except Exception as e:
            self._log("warning", f"指令出错：{e!r}")
            yield event.plain_result(f"出错了，看日志（{checkup.LOG_WAY}）。")

    def _hold_block_text(self):
        """「这一阵」先不补开着时，手动补（/补回 现在、面板的「手动补一次」）回的那句；没设 → ''"""
        why = self._hold_why()
        if not why:
            return ""
        return f"{why}：到点前不补，手动补也先不补。要补就先撤销（{checkup.PANEL_AT}最上面的「这一阵」）。"

    # ───────── B8：体检（catchup-09；规则、拼字在 core/checkup.py）─────────
    def _astr_profiles(self):
        """AstrBot 的每一份配置文件 → [(名字, 配置)]（默认那份在前；照活人感 _astr_profiles）；拿不到就只看默认配置"""
        out = []
        try:
            acm = getattr(self.context, "astrbot_config_mgr", None)
            confs = dict(getattr(acm, "confs", None) or {})
            names = {}
            try:
                for info in acm.get_conf_list():
                    names[str(info.get("id"))] = str(info.get("name") or "")
            except Exception:  # noqa: BLE001  拿不到名字就用 id
                pass
            for cid, conf in sorted(confs.items(), key=lambda kv: kv[0] != "default"):
                out.append(("默认" if cid == "default" else (names.get(cid) or str(cid)[:8]), conf))
        except Exception:  # noqa: BLE001
            out = []
        if not out:
            try:
                out = [("默认", self.context.get_config())]
            except Exception:  # noqa: BLE001
                out = []
        return out

    def _qq_configured(self):
        """默认配置里开着的 aiocqhttp 平台 → [打码的平台 id]（还没加载出来时，体检拿它分「没配」和「没起来」）"""
        out = []
        try:
            for p in (self.context.get_config() or {}).get("platform") or []:
                if hasattr(p, "get") and str(p.get("type") or "") == "aiocqhttp" and p.get("enable", True) is not False:
                    out.append(self.mask.text(p.get("id") or "", 24))
        except Exception:  # noqa: BLE001
            pass
        return out

    def _own_convs(self, pid):
        """自己记的对话（tr.convs：在线时有人说过话的）里这个平台的 → [(scene, 对方)]，新的在前"""
        out = []
        for ck, _t in sorted(self.tr.convs.items(), key=lambda kv: -kv[1]):
            p, _, rest = ck.partition("|")
            scene, _, peer = rest.partition("|")
            if p == pid and scene in ("private", "group") and peer.isdigit():
                out.append((scene, peer))
        return out

    async def _ck_sessions(self):
        """会话开关：最近说过话的 SESSIONS_MAX 个会话里，AstrBot 按会话关了本插件 / AI / 整个会话的（4.30 读会话覆盖，4.29.4 读 sp）
        → {"checked", "off": [{"where", "scope", "why"}]}（打码；私聊的只给条数，不给是谁）"""
        off, checked = [], 0
        for ck, _t in sorted(self.tr.convs.items(), key=lambda kv: -kv[1])[: checkup.SESSIONS_MAX]:
            p, _, rest = ck.partition("|")
            scene, _, peer = rest.partition("|")
            if scene not in ("private", "group") or not peer.isdigit():
                continue
            checked += 1
            ok, why = await self._session_gate(caps.umo_for(p, scene, peer))
            if ok:
                continue
            if scene == "group":
                off.append({"where": self.mask.gid(peer), "scope": f"group:{self.mask.gid(peer)}", "why": self.mask.text(why, 40)})
            else:
                off.append({"where": "私聊", "scope": "private", "why": self.mask.text(why, 40)})
        # 复查（11-27）：开着会话隔离时，按人关掉的挂在「QQ号_群号」名下，这里只按群查 → 体检注明「列不全」（补回之前 _prep 照样按人查）
        iso = False
        for _name, cfg in self._astr_profiles():
            try:
                iso = iso or bool(((cfg.get("platform_settings") if hasattr(cfg, "get") else None) or {}).get("unique_session"))
            except Exception:  # noqa: BLE001
                continue
        return {"checked": checked, "off": off, "isolated": iso}

    async def _ck_input(self, live=False):
        """体检的输入（core/checkup.py 的规则只看这一份；全是打过码的字和数）。live：现问一次 get_login_info（指令、面板「重新检查」）"""
        now = time.time()
        conf = self._conf()
        try:
            raw = {k: self.config.get(k) for k in list(self.config.keys())} if hasattr(self.config, "keys") else {}
        except Exception:  # noqa: BLE001
            raw = {}
        loaded = []
        for pid, plat in self._plat_ids():
            bot = self._bot(plat)
            last = max(self._napcat_seen.get(pid, 0.0), self._napcat_ok.get(pid, 0.0))
            conn = None
            if last and not flight.conn_quiet(last, self._hb_iv.get(pid), self._clock()):
                conn = True
            elif live:
                conn = await self._login_ok(pid, plat)
            loaded.append({"pid": self.mask.text(pid, 24), "conn": conn, "hooked": bot is not None and id(bot) in self._subs,
                           "seen_ago": (now - last) if 0 < last <= now else None})
        ready = bool(loaded) or self._plats_ready
        booting = self._booting or not ready or (self._plat_up_at and now - self._plat_up_at < checkup.BOOT_GRACE)
        try:
            st, how = caps.host_busy(self.context, caps.PROBE_UMO)
            busy = how if st != caps.UNKNOWN else ""
        except Exception:  # noqa: BLE001
            busy = ""
        dq = [d for d in self.tr.deferred if isinstance(d, dict)]
        try:
            replays = self.ledger.used(LEDGER_FEATURE)
        except Exception:  # noqa: BLE001
            replays = 0
        try:
            last_save = float(getattr(self.store, "_last", 0.0) or 0.0)
        except (TypeError, ValueError):
            last_save = 0.0
        try:
            sessions = await self._ck_sessions()
        except Exception:  # noqa: BLE001
            sessions = {"checked": 0, "off": []}
        provider = None  # 复查（11-27）：4.29.4 默认会话拿不拿得到对话模型（拿不到：补回先延后，不然报错直接发出去）；4.30 / 读不了 → None
        # e2e（11-27）：平台还没加载出来（冷启动时插件 initialize 那一次）先不查 —— 4.29.4 先加载插件、再初始化提供商、最后平台
        # （core_lifecycle.py:267 / :271 / :296），这时问一定拿不到，开机日志里会多一条假的「拿不到对话模型」警告
        if ready and getattr(self.context, "agent", None) is None and (callable(getattr(self.context, "get_using_provider_async", None))
                                                                       or callable(getattr(self.context, "get_using_provider", None))):
            try:
                provider = await self._has_provider(None)
            except Exception:  # noqa: BLE001
                provider = None
        return {
            "version": VERSION, "astrbot": str(self.caps.get("astrbot") or fk.astrbot_version() or ""),
            "conf": conf, "raw_conf": raw, "profiles": self._astr_profiles(), "caps": dict(self.caps), "busy_probe": busy,
            "hooked": bool(self._subs), "web": bool(self._web_ok),
            "qq": {"configured": self._qq_configured(), "loaded": loaded, "ready": ready, "booting": bool(booting)},
            "probes": [dict(r, pid=self.mask.text(pid, 24)) for pid, r in self._probes.items()],
            "probe_running": any(t is not None and not t.done() for t in self._st_tasks.values()),
            "store": {"health": self.store.health(), "readonly": bool(self.store.readonly), "loaded_from": str(self.store.loaded_from or ""),
                      "last_ago": (now - last_save) if last_save else None, "dirty": bool(self.store.dirty or self.tr.dirty)},
            "clock": {"name": self.clock.name(), "label": self.clock.label(), "doctor": self.clock.doctor()},
            "counts": {"deferred": sum(len(d.get("lines") or []) or 1 for d in dq), "deferred_why": defer_counts(dq),
                       "owed": len(self.tr.owed), "owed_never": sum(1 for e in self.tr.owed if str(e.get("why") or "") == NEVER_WHY),
                       "failed": len(self.tr.failed), "replays": replays},
            "sessions": sessions,
            "family": {"aiguard": fk.peer(self.context, "aiguard") is not None, "groupadmin": fk.peer(self.context, "groupadmin") is not None},
            "yields": self._yield_rows(),
            "admins": len(self._admin_ids()), "react_dead": bool(self._react_dead), "wake_words": len(self._wake_words()),
            "provider": provider, "now": now, "hold": self._hold_info(now),
        }

    async def checkup_report(self, live=False, max_age=checkup.CACHE_SEC, force=False):
        """体检结果（三.2 的结构）：max_age 秒以内查过的直接用；只读（不调模型、不改设置；live 时只现问本机协议端的 get_login_info）"""
        now = time.time()
        c = self._ck_cache
        if c is not None and not force and now - c[0] < max_age:
            return c[1]
        rep = checkup.report(await self._ck_input(live=live), now=now)
        self._ck_cache = (now, rep)
        return rep

    async def _boot_checkup(self):
        """开机那两次（initialize、on_platform_loaded 之后）：跑一次体检，只把错误和警告写进日志（一条一行）+ 一行汇总；
        同一行这次运行里不写两遍（几个平台各来一次 on_platform_loaded 也不刷屏）"""
        try:
            rep = await self.checkup_report(force=True)
            lines = checkup.log_lines(rep)
            new = [(lv, t) for lv, t in lines[:-1] if t not in self._ck_logged]
            for lv, t in new:
                self._ck_logged.add(t)
                self._log(lv, t, n=0)
            if new or not self._ck_said:
                self._ck_said = True
                self._log(lines[-1][0], lines[-1][1], n=0)
        except Exception as e:  # noqa: BLE001  体检出错不连累开机
            self._log("debug", f"开机体检没跑完：{e!r}")

    def _ck_who(self, event):
        """「/补回 体检」谁能看（fk.authority：只认 QQ 给的群身份和 AstrBot 管理员，群名片写「群主」没用）→ (能不能, scope)：
        AstrBot 管理员私聊看全部（None）；群里（不管是谁）只看全局项和本群的；私聊里不是 AstrBot 管理员的不行"""
        try:
            ok, key, _label, _rank = fk.authority(event, self.context)
        except Exception:  # noqa: BLE001
            return False, "global"
        gid = fk.group_id_of(event)
        if not ok:
            return False, "global"
        if gid:
            return True, f"group:{self.mask.gid(gid)}"
        return key == "astrbot", None

    def _ck_scope(self, event):
        """/补回 第一行的体检汇总按谁在看算：群里 = 全局项 + 本群的；私聊里的 AstrBot 管理员 = 全部；别人 = 只算全局项"""
        gid = fk.group_id_of(event)
        if gid:
            return f"group:{self.mask.gid(gid)}"
        return None if can_run_now(event, self.context) else "global"

    async def _ck_head(self, event):
        """/补回 最前面的几行：「体检：正常」/「体检：有 1 件事要处理、2 条建议（发 /补回 体检 看）」→ 现在的临时设置（十一.6：
        「临时 1 条：所有对话先不补（到 16:00）」，没有就不写）→ 协议端自检那一行（跑过的话）"""
        lines, probes = [], []
        try:
            rep = await self.checkup_report()
            # 复查（11-27）：看不了体检的人（私聊里的普通人、群里的普通群友）不叫他去发 /补回 体检（发了会被拒），写谁能看、面板也有
            lines = [checkup.status_line(rep, self._ck_scope(event), can_view=self._ck_who(event)[0])]
            probes = [f"协议端自检：{p}" for p in rep.get("probes") or []]
        except Exception as e:  # noqa: BLE001
            self._log("debug", f"体检没跑完（/补回 先不写那一行）：{e!r}")
        try:
            ht = self.holds.text()
        except Exception:  # noqa: BLE001
            ht = ""
        if ht:
            lines.append(ht)
        return "\n".join(lines + probes)

    async def _cmd_checkup(self, event):
        """/补回 体检：只读（不调模型、不改设置）；同一个群（私聊：同一个人）30 秒只回一次 → 回复 / ''（这次不回）"""
        now = time.time()
        ok, scope = self._ck_who(event)
        gid, uid = fk.group_id_of(event), fk.sender_id_of(event)
        if not ok:
            # 没权限的那一句也限一下（同一个人在同一个地方 30 秒一次），别让人刷屏；不挡群主随后发的那一次。
            # 复查（11-27）：私聊里被拒的多半是刚装上、admins_id 还是默认的 astrbot 的主人：后面接一句去路
            text = checkup.DENY_TEXT if gid else f"{checkup.DENY_TEXT}。{checkup.DENY_WAY}"
            return text if self._ck_gate.allow(f"deny|{gid}|{uid}", now) else ""
        if not self._ck_gate.allow(f"g:{gid}" if gid else f"p:{uid}", now):
            return ""
        for pid, _plat in self._plat_ids():  # 这次运行还没跑过协议端自检的平台（挂着元事件的）：现在跑一次，不等它
            if pid not in self._probes:
                self._kick_selftest(pid)
        rep = await self.checkup_report(live=True, max_age=CK_CMD_AGE)
        return checkup.chat_text(rep, scope)

    # ───────── B8：协议端自检（catchup-09②）─────────
    def _kick_selftest(self, pid, force=False):
        """排一次协议端自检：只在挂着这个平台元事件的时候跑（「QQ 连上了」靠元事件认；挂不上的平台没有这一刻，体检写「没跑」）；
        同一个平台同时只跑一次、SELFTEST_EVERY 秒里只跑一次；不是 force（连上了）的话，这次运行跑出过结果就不再跑"""
        if self._closed:
            return None
        t = self._st_tasks.get(pid)
        if t is not None and not t.done():
            return t
        if not force and pid in self._probes:
            return None
        last = self._st_at.get(pid, 0.0)
        if last and time.time() - last < SELFTEST_EVERY:
            return None
        if not self._on():
            return None
        plat = self._plat_of(pid)
        bot = self._bot(plat) if plat is not None else None
        if bot is None or id(bot) not in self._subs:
            return None
        self._st_at[pid] = time.time()
        t = self._spawn(self._selftest(pid, plat))
        if t is not None:
            self._st_tasks[pid] = t
        return t

    async def _probe_history(self, bot, pid, scene, peer):
        """翻一条聊天记录试试（core/history.py fetch：1 页、1 条、不重试；ActionFailed 时照样换一种参数风格试一次）"""
        sid = self._self_ids.get(pid)

        async def call(action, **params):
            return await self._call(bot, action, timeout=5, self_id=sid, **params)

        style0 = self._hist_style.get(pid) or history.NAPCAT
        try:
            got = await history.fetch(call, scene, peer, float("inf"), sleep=self._st_nap, style=style0, pages=1, waits=(), count=1)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            return SimpleNamespace(ok=False, error=e, style=style0)
        if got.ok and got.style != style0:
            self._hist_style[pid] = got.style  # 这个平台认的是另一种参数：补回的时候直接用它
        return got

    async def _selftest(self, pid, plat):
        """QQ 连上以后跑一次（只读、不调模型）：get_version_info → get_recent_contact(count=1) → 最近一个群 get_group_msg_history(count=1)、
        最近一个好友 get_friend_msg_history(count=1)（最近会话里没有的那种用自己记的对话）→ 60 秒内有没有元事件 →
        存进 self._probes（体检、面板、/补回 用），写一行日志「协议端自检：最近会话 ✓ · 群记录 ✓ · …」。get_login_info 问不通 = 没连上：不记结果"""
        try:
            if not await self._login_ok(pid, plat):
                self._st_at.pop(pid, None)  # 没连上：下次连上 / 收到消息再试
                return None
            bot = self._bot(plat)
            sid = self._self_ids.get(pid)
            res = {"pid": pid, "at": time.time(), "recent": None, "group": None, "friend": None, "meta": None, "app": "",
                   "app_version": "", "why": {}}
            try:
                vi = await self._call(bot, "get_version_info", timeout=5, self_id=sid)
                res["app"], res["app_version"] = checkup.app_of(vi)
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                res["why"]["app"] = self.mask.text(type(e).__name__, 30)
            recent = []
            try:
                rc = await self._call(bot, "get_recent_contact", timeout=5, self_id=sid, count=1)
                if isinstance(rc, list):
                    res["recent"], recent = True, rc
                else:
                    res["recent"], res["why"]["recent"] = False, "回的不是列表"
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                res["recent"], res["why"]["recent"] = False, self.mask.text(type(e).__name__, 30)
            own = self._own_convs(pid)
            gid, uid = checkup.pick_probe_targets(recent, own)
            if recent and not (gid and uid):
                # count=1 只给最近那一个（群和好友只有一种）、自己记的对话里也没有另一种（刚装上）：再要一页最近会话找另一种
                try:
                    more = await self._call(bot, "get_recent_contact", timeout=5, self_id=sid, count=SELFTEST_RECENT)
                    if isinstance(more, list):
                        gid, uid = checkup.pick_probe_targets(list(recent) + more, own)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001  第一次问得通就算「最近会话 ✓」；这次只是找人试，问不到就少试一种
                    pass
            for scene, peer, key in (("group", gid, "group"), ("private", uid, "friend")):
                if not peer:
                    res["why"][key] = "还没有可以试的" + ("群" if scene == "group" else "私聊")
                    continue
                got = await self._probe_history(bot, pid, scene, peer)
                res[key] = bool(getattr(got, "ok", False))
                if not res[key]:
                    err = getattr(got, "error", None)
                    res["why"][key] = self.mask.text(type(err).__name__ if err is not None else "拿不到", 30)
            if self._meta_at.get(pid):
                res["meta"] = True
            else:
                waited = 0.0
                while not self._closed and waited < SELFTEST_META_WAIT:
                    await self._st_nap(2)
                    waited += 2
                    if self._meta_at.get(pid):
                        res["meta"] = True
                        break
            self._probes[pid] = res
            self._ck_cache = None
            self._log("warning" if checkup.probe_bad(res) else "info", checkup.probe_log(res, self.mask.text(pid, 24)), n=0)
            return res
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001  自检出错不连累别的
            self._log("debug", f"协议端自检没跑完：{e!r}")
            return None
        finally:
            self._st_tasks.pop(pid, None)

    # ───────── B8：演习（catchup-09①：/补回 演习 [分钟]）─────────
    async def _drill(self, event, arg="", panel=False):
        """只读空跑一遍「如果最近 N 分钟掉线了会补谁」：照常走 _convs / _history / pick，seen 传空（当这段时间什么都没收到）、done 照用；
        不派发、不调模型、不给别人发消息。只给 AstrBot 管理员（要翻别人的聊天记录）；回复按 reply_policy 打码（群里只列本群的）；
        算进当天名额（DRILL_DAILY 次，落盘）、两次之间至少隔 DRILL_EVERY 秒；没跑成（没平台、QQ 没连上、出错）名额退回。
        panel：面板「演习」按钮（能登录面板 = AstrBot 管理员；看全部，照样打码）"""
        if not panel and not can_run_now(event, self.context):
            return f"{checkup.DRILL_DENY}{checkup.DRILL_WAY}。"  # 复查（11-27）：被拒时给一条去路
        if not self._on():
            # 排查表 catchup 14：「开启」收在高级项里 —— 写清先打开「显示高级项」（fishkit 的位置表出的那一句）
            return f"「开启 鱼力max · 掉线补回」关着：真掉线了也不补，演习不了（先打开它：{checkup.where_of('plugin:enabled')}）。"
        if self._running():
            return RUNNING_TEXT
        if not self._plat_ids():
            return "没有 QQ（aiocqhttp）平台：演习不了。"
        conf = self._conf()
        minutes, note = checkup.drill_minutes(arg, conf["max_age_min"])
        day = self.clock.day()
        ok, why = self.quota.can("drill", day, DRILL_DAILY, every=DRILL_EVERY)
        if not ok:
            return f"演习不了：{why}（每天最多 {DRILL_DAILY} 次，两次之间至少隔 1 分钟）。"
        tok = self.quota.reserve("drill", day, DRILL_DAILY, every=DRILL_EVERY)
        self.tr.dirty = True
        now = time.time()
        try:
            res = await self._drill_collect(now - minutes * 60, now, now, conf)
        except asyncio.CancelledError:
            self.quota.refund(tok)
            self.tr.dirty = True
            raise
        except Exception as e:  # noqa: BLE001
            self.quota.refund(tok)
            self.tr.dirty = True
            self._log("warning", f"演习没跑完：{self.mask.text(repr(e), 120)}")
            return f"演习没跑完（看日志：{checkup.LOG_WAY}）；这次不算次数。"
        if not res["ran"]:
            self.quota.refund(tok)  # QQ 没连上，一页都没翻：不算次数
            self.tr.dirty = True
        aud = None if panel else reply_scope(event, self.context)
        units = res["units"]
        vis = [u for u in units if view.visible(u, aud)]
        hide = ""
        if not view.sees_all(aud) and len(vis) < len(units):
            hide = "本群以外的不列" if aud.get("where") == "group" else "只列你自己的"
        notes = [x.get("text") for x in res["notes"] if view.note_visible(x, aud)]
        hw = self._hold_why()
        if hw:  # 「这一阵」先不补开着：演习照样列（规则没变），备注一句这段时间真掉线了也不补
            notes.insert(0, f"{hw}：到点前真掉线了也不补")
        tz = self._tz() if panel else self._tz(event.unified_msg_origin)
        span = f"{hhmm(now - minutes * 60, now, tz)}–{hhmm(now, now, tz)}"
        failed = len([r for r in self.tr.failed if view.visible(r, aud)])
        text = checkup.drill_text(
            minutes, span, len(units), [(where_of(u, self.mask), len(u.get("lines") or [])) for u in vis],
            {self.mask.text(k, 0): v for k, v in res["skipped"].items()},
            {self.mask.text(k, 60): v for k, v in res["deferred"].items()}, notes,
            hide=hide, left=DRILL_DAILY - self.quota.used("drill", day), note=note, failed=failed,
        )
        if not res["ran"]:
            text += "\n（QQ 没连上，聊天记录一页都没翻：这次不算次数）"
        self._log("info", f"演习（最近 {minutes} 分钟）：会补 {len(units)} 个对话；只读，没补、没发消息", n=0)
        return text

    async def _drill_collect(self, t_from, t_to, now, conf):
        """演习那一遍（只读）：跟 _collect 一样翻（会话开关关着的不翻、连着拿不到记录的先停），seen 传空、done 照用；
        不记欠账、不划掉没回上 / 延后的、不贴表情。再照 _queue 去重、去掉补够两次的、一次最多几个对话；兄弟插件 / 活人感
        现在不让说的标成「会先延后」→ {"units", "skipped", "notes", "deferred", "ran"（翻成了没有：有平台的 QQ 连着）}"""
        max_age = conf["max_age_min"] * 60
        units, skipped, notes, ran = [], {}, [], False
        held_all = self.tr.held_keys()
        prefixes, wake = self._cmd_prefixes(), self._wake_words()
        cmds, resets = self._cmd_names(), self._reset_names()
        skips = self._skips(conf)
        for plat in self._platforms():
            pid = plat.meta().id
            bot = self._bot(plat)
            if bot is None:
                continue
            self_id = await self._self_id(pid, bot)
            if not self_id:
                notes.append(note_rec("", "", self._qq_down_note(pid), self.mask))
                continue
            ran = True
            todo = await self._convs(bot, pid, t_from, now, conf)
            names = self._names(pid, wake=False)
            pre = pid + ":"
            done = {k[len(pre):] for k in self.tr.done if k.startswith(pre)}
            holding = {k[len(pre):] for k in held_all if k.startswith(pre)}
            streak, left = 0, 0
            for scene, peer in todo:
                if streak >= HIST_BREAK:
                    left += 1
                    continue
                if scene not in ("private", "group") or not conf[scene]:
                    continue
                ok, why = await self._session_gate(caps.umo_for(pid, scene, peer))
                if not ok:
                    notes.append(note_rec(scene, peer, why, self.mask))
                    continue
                got_h = await self._history(bot, scene, peer, max(t_from, now - max_age - 600), pid=pid)
                if got_h.ok:
                    streak = 0
                else:
                    streak += 1
                    notes.append(note_rec(scene, peer, "拿不到聊天记录", self.mask))
                if not got_h.msgs:
                    continue
                scope = recall_scope_for(pid, self_id, scene, peer)
                got, sk = pick(
                    got_h.msgs, scene, self_id, t_from, t_to, now, max_age, conf["max_lines"], names=names,
                    done=done, seen=(), redo=(), is_ai=self._is_ai, cmd_prefixes=prefixes, cmd_names=cmds, holding=holding,
                    recalled=lambda mid, _s=scope: self.recalls.recalled(mid, scope=_s), reset_names=resets, wake=wake, reset_at={},
                    skip_ids=skips,
                )
                for k, v in sk.items():
                    skipped[k] = skipped.get(k, 0) + v
                for u in got:
                    u.update(pid=pid, scene=scene, peer=str(peer), self_id=self_id, key=unit_key(pid, scene, peer, u["uid"]),
                             _src="history")
                    for ln in u["lines"]:
                        ln["keys"] = [pre + ln["mid"]]
                    units.append(u)
            if left:
                notes.append(note_rec("", "", f"{BREAK_WHY}：还有 {left} 个对话没翻", self.mask))
        units = dedupe_units(units)
        kept = []
        for u in units:
            u2, n_tried = drop_tried(u, self.tr.tries, MAX_TRIES)
            if n_tried:
                skipped[TRIED] = skipped.get(TRIED, 0) + n_tried
            if u2 is not None:
                kept.append(u2)
        units = sorted(kept, key=lambda u: u["last"])
        if len(units) > conf["max_convs"]:
            skipped[standalone.MAXCONV_WHY] = len(units) - conf["max_convs"]
            units = units[-conf["max_convs"]:]
        deferred = {}
        for u in units:
            ok, why = self._family_gate(u, caps.umo_for(u["pid"], u["scene"], u["peer"]))
            if not ok:
                deferred[why] = deferred.get(why, 0) + 1
            elif self._alive_quiet(u):
                deferred[flight.QUIET_WHY] = deferred.get(flight.QUIET_WHY, 0) + 1
        return {"units": units, "skipped": skipped, "notes": notes, "deferred": deferred, "ran": ran}

    async def _manual(self):
        """手动补一次：最近「最长补多久」以内的（装上以前的不算 —— 那时候没记「收到过」，分不清哪些是故意没回的）"""
        now = time.time()
        t_from = max(now - self._conf()["max_age_min"] * 60, self.tr.installed)
        return await self._run("manual", t_from, now, include_failed=True)

    # ───────── 面板（WebUI 左侧「扩展功能」→「掉线补回面板」；B9：catchup-16 + 统一做法四、十一，拼法都在 core/view.py）─────────
    def _register_web(self):
        """面板接口（四.2）：只在有 astrbot.api.web 的时候注册（老版本就不开面板：体检「没有面板接口」那一项写一声）。
        state（GET，便宜，页面 15 秒轮询）、action（POST，op 白名单）、doctor（GET，体检，缓存 60 秒）、spend（GET，花费页）。
        注册不上的那个不连累别的、不连累插件加载"""
        try:
            if importlib.util.find_spec("astrbot.api.web") is None:  # 4.29 以后才有：老版本就不开面板
                return
        except Exception:
            return
        try:
            self.context.register_web_api(f"/{PLUGIN_NAME}/state", self.web_state, ["GET"], "掉线补回：状态")
            self.context.register_web_api(f"/{PLUGIN_NAME}/action", self.web_action, ["POST"],
                                          "掉线补回：手动补一次 / 演习 / 重新体检 / 显示完整号码 / 改配置 / 这一阵")
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"面板接口没注册上（面板打不开；/补回、/补回 体检 照样能看）：{e!r}")
            return
        self._web_ok = True  # 能力行「面板接口」（core/caps.py）
        for path, fn, what in (("doctor", self.web_doctor, "体检"), ("spend", self.web_spend, "花费")):
            try:
                self.context.register_web_api(f"/{PLUGIN_NAME}/{path}", fn, ["GET"], f"掉线补回：{what}")
            except Exception as e:  # noqa: BLE001
                self._log("warning", f"面板「{what}」接口没注册上：{e!r}")

    def _astr_version(self):
        """AstrBot 的版本（顶栏；四.7：from astrbot.core.config.default import VERSION，两版都有，插件跑在 AstrBot 进程里读它没有副作用）；
        拿不到 → 开机探的 astrbot.__version__"""
        try:
            from astrbot.core.config.default import VERSION as ASTR_VERSION

            return str(ASTR_VERSION or "")
        except Exception:  # noqa: BLE001
            return str(self.caps.get("astrbot") or fk.astrbot_version() or "")

    def _probe_lines(self):
        """每个平台的协议端自检那一行（「最近会话 ✓ · 群记录 ✓ · …」；几个平台时带上打码的平台名）"""
        many = len(self._probes) > 1
        return [checkup.probe_line(r, self.mask.text(pid, 24) if many else "") for pid, r in self._probes.items()]

    def _drill_info(self):
        """面板「演习」：今天还能演习几次、分钟数的范围（core/view.py drill_info）"""
        return view.drill_info(self.quota.used("drill", self.clock.day()), DRILL_DAILY, self._conf()["max_age_min"])

    def snapshot(self, full=False, last=None):
        """面板 state（拼法在 core/view.py panel_state）：默认只有编号、名字首字、截短打码的原话，没有原号，时间都写成字；
        full=True（面板「显示完整号码」，带 full=1 来要）才在同一条里加原号和全名（raw_id / raw_name / raw_where / raw_note）。
        checkup（最近一次体检的五级个数，还没查过 = None）、selftest（协议端自检那几行）；顶栏（version / astrbot / on）、
        状态块第二行的数（brief：今天补了几次 —— 账本 replay 那一行、等着补的几个）、「最近补回的」、演习还剩几次、在途几个；
        last：手动补完的回执（打码）。只读内存里的东西（体检用缓存：刷新在 web_state 里）"""
        now = time.time()
        conf = self._conf()
        c = self._ck_cache
        rep = c[1] if c else None
        try:
            replays = (self.ledger.stats(now=now).get("by") or {}).get(LEDGER_FEATURE) or {}
        except Exception:  # noqa: BLE001
            replays = {}
        try:
            holds, over = self.holds.view(now), self._confedit().overridden(now)
        except Exception:  # noqa: BLE001  「这一阵」、面板改过的配置读不出：照样回状态（那两块空着）
            holds, over = None, []
        hi = self._hold_info(now)
        return view.panel_state(
            self.tr, conf, now, self._tz(), VERSION, self._on(), self.mask,
            astrbot=self._astr_version(), napcat=dict(self._napcat_seen), hooked=bool(self._subs), full=full, running=self._running(),
            checkup=dict(rep.get("summary") or {}) if rep else None, probes=self._probe_lines(), replays=replays,
            inflight=len(self.fl.live()), drill=self._drill_info(), last=last,
            holds=holds, hold={"on": hi["on"], "why": hi["why"], "until_text": hi["until_text"]}, conf_overridden=over,
        )

    @staticmethod
    def _web_flag(key):
        """面板请求带的开关参数（full / open / refresh / fresh）：1 / true → True；拿不到（不是面板接口在调）→ False"""
        try:
            from astrbot.api.web import request

            return view.truthy(request.query.get(key))
        except Exception:  # noqa: BLE001
            return False

    def _full_note(self, now, opened=False):
        """面板开了「显示完整号码」：打开那一下记一条日志（不带号码；开着的那 5 分钟里轮询不再记，关了再开（open=1）再记）"""
        if view.full_opened(self._full_at, now, opened):
            self._log("info", "面板打开了完整号码显示")
        self._full_at = now

    def _doctor_data(self, rep):
        """doctor 接口 / 面板「重新检查」的数据：三.2 的结构（十.1：五级、headline、peers、faq），时间戳写成字（core/view.py doctor_view）；
        十一.2：每一项有 ref 的补上「去改」（fk.check_attach：白名单里的项面板就地画控件、别的给复制直达地址 + 点法）。
        go 里有现在的值：每次现算，不进体检缓存。数字项现在的值超出能改的范围（体检那条「填得不对」）时，输入框先放最近的那个边界值
        （配置页滑块的范围都在 1 万以内：JSON 里照样没有 5 位以上的数字）"""
        out = view.doctor_view(rep, time.time(), self._tz())
        try:
            out = fk.check_attach(out, schema=checkup.SCHEMA, plugin=PLUGIN_NAME, name=checkup.NAME, astrbot=self._astr_version(),
                                  conf=self._confedit())
        except Exception as e:  # noqa: BLE001  「去改」拼不出来：体检照样给（只是没有那几个按钮）
            self._log("debug", f"体检的「去改」没拼成：{e!r}")
            return out
        for x in out.get("items") or []:
            g = x.get("go") if isinstance(x, dict) else None
            if not isinstance(g, dict) or g.get("kind") != "conf" or g.get("type") not in ("int", "float"):
                continue
            try:
                v = float(g.get("value"))
            except (TypeError, ValueError):
                v = float("nan")  # 写坏了（「abc」）：输入框先放下边界
            lo, hi = g.get("min"), g.get("max")
            if v != v or v in (float("inf"), float("-inf")):
                v = float(lo if lo is not None else 0)
            if lo is not None and v < lo:
                v = float(lo)
            if hi is not None and v > hi:
                v = float(hi)
            g["value"] = int(v) if g.get("type") == "int" or v == int(v) else v
        return out

    async def _ck_recheck(self):
        """面板「重新检查」（名字别跟派发流水线的 _recheck 撞）：现问一次本机协议端（get_login_info），重跑全部规则（只读：不调模型、不改设置）；
        RECHECK_EVERY 秒里只真重查一次（连点几下给上一次的结果）"""
        now = time.time()
        if self._ck_cache is not None and now - self._ck_fresh_at < view.RECHECK_EVERY:
            return self._ck_cache[1]
        self._ck_fresh_at = now
        return await self.checkup_report(live=True, force=True)

    async def web_state(self):
        """面板总览（GET，便宜，15 秒轮询）：full=1 → 同一条里带原号（开了「显示完整号码」；open=1 = 页面刚把开关打开，记一条不带号码的日志）。
        体检结果过了 60 秒就顺手重算一次（不现问协议端），顶上的体检条跟着变"""
        try:
            full = self._web_flag("full")
            if full:
                self._full_note(time.time(), self._web_flag("open"))
            try:
                await self.checkup_report()
            except Exception as e:  # noqa: BLE001  体检没跑完不连累状态：体检条照上一次的
                self._log("debug", f"面板顺手重算体检没跑完：{e!r}")
            return {"status": "ok", "data": self.snapshot(full=full)}
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"面板读状态出错：{self.mask.text(repr(e), 120)}")
            return {"status": "error", "message": f"读不到状态（看日志：{checkup.LOG_WAY}）"}

    async def web_doctor(self):
        """面板状态块的一句话和「体检明细」（四.2 的 doctor 接口；十.2）：三.2 的结构 + headline（一句话状态，跟 /补回 第一行同一套写法）+
        peers（认得 / 装了的同类插件）；要处理 / 建议的项带 faq（README「常见问题」里对应那一条）。缓存 60 秒，带 refresh=1（或 fresh=1）
        跟「重新检查」一样重查。只读：不调模型、不改设置（重查时只现问本机协议端的 get_login_info）"""
        refresh = self._web_flag("refresh") or self._web_flag("fresh")
        try:
            rep = await (self._ck_recheck() if refresh else self.checkup_report())
            return {"status": "ok", "data": self._doctor_data(rep)}
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"面板体检没跑完：{self.mask.text(repr(e), 120)}")
            return {"status": "error", "message": f"体检没跑完（看日志：{checkup.LOG_WAY}）"}

    async def web_spend(self):
        """面板「花了多少（细账）」（十.2；core/view.py spend_view）：默认不额外调模型；补回那一轮（对话模型）今天几次、多少 token、
        近 7 天几次（账本 replay 那一行）；演习、贴表情、私聊通知管理员今天几次（不调模型）写在表下面。只读"""
        try:
            now = time.time()
            today = self.ledger.day(now)
            days = {d: self.ledger.stats(day=d) for d in view.last_days(today, view.SPEND_DAYS)}
            conf, day = self._conf(), self.clock.day()
            quota = {
                "drill": (self.quota.used("drill", day), DRILL_DAILY),
                "react": (self.quota.used("react", day), standalone.REACT_DAILY, conf["react_skipped"]),
                "notify": (self.quota.used("notify", day), standalone.NOTIFY_DAILY, conf["notify_admin"]),
            }
            return {"status": "ok", "data": view.spend_view(days, today, feature=LEDGER_FEATURE, quota=quota)}
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"面板读花费出错：{self.mask.text(repr(e), 120)}")
            return {"status": "error", "message": f"读不到花费（看日志：{checkup.LOG_WAY}）"}

    async def web_action(self):
        """面板的写操作（四.6；参数检查在 core/view.py parse_action）：op 白名单 ——
          run      手动补一次（同 /补回 现在；e2e 用的就是它）：正在收集要补的 → 回「正在补，等这一次补完」；最多等 WEB_WAIT 秒，
                   还没补完先回「还在补」，接着在后台补完；回新的 state + last（这次补了谁，打码）
          drill    演习（只读空跑：不补、不发消息、不调模型；名额、间隔跟 /补回 演习 一起算）→ {text, drill, msg}
          recheck  重新体检（RECHECK_EVERY 秒里只真查一次）→ doctor 的数据
          reveal   显示完整号码：{refs: [...]} → {ids: {ref: 原号}}，只认这次运行发出去过的 ref（fk.panel_reveal）；记一条不带号码的日志
          set_conf 面板就地改配置（十一.3）：{key, value}，只认 CONF_PANEL 里的键（fk.ConfEdit 按 schema 校验、save_config，不重载插件）
                   → 新的 state + msg（改了什么、原来是什么）+ undo（{op: set_conf, key, value: 原来的}）
          conf_ack 「知道了」：面板改过、又被开着的配置弹窗盖回去的那一项不再提示
          hold     「这一阵」（十一.4）：{kind: noreplay, hours | until: "morning"} 接下来 N 小时先不补（所有对话；时长夹到 0.5～72 小时）
                   → 马上写盘（设完常常马上要重启）→ 新的 state + msg + undo（{op: unhold, id}）
          unhold   {id}：撤销（撤销只管之后的：已经不补了的那几条不回头补）→ 马上写盘
        没有不可逆的操作（单独补 / 放弃某一条、预览：复核砍掉了，预览由演习代替）"""
        try:
            try:
                from astrbot.api.web import request

                body = await request.json({})
            except Exception:  # noqa: BLE001  不是 JSON：当没带参数
                body = {}
            a = view.parse_action({} if body is None else body)
            if a.get("error"):
                return {"status": "error", "message": a["error"]}
            op, now = a["op"], time.time()
            if op == "reveal":  # 九个面板统一的「显示完整号码」接口
                got = fk.panel_reveal(self.mask, {"refs": a["refs"]})
                if not got.get("ok"):
                    return {"status": "error", "message": "参数不对（refs 要是编号的列表）"}
                self._full_note(now, True)
                return {"status": "ok", "data": {"ids": got.get("ids") or {}}}
            if a.get("full"):
                self._full_note(now)  # 开着「显示完整号码」点的按钮：回的 state 带原号（开着的那 5 分钟里不另记日志）
            if op == "recheck":
                return {"status": "ok", "data": self._doctor_data(await self._ck_recheck())}
            if op == "drill":  # B8：面板「演习（不发消息、不花钱）」按钮：跟 /补回 演习 一样（名额、间隔一起算）
                text = await self._drill(None, a.get("minutes") or "", panel=True)
                # msg：面板外壳弹的那一句（第一二行：演习了多久、会补几个对话）；全文在 text 里，页面放进「手动补一次 / 演习」那一块
                return {"status": "ok", "data": {"text": text, "drill": self._drill_info(), "msg": "；".join(text.splitlines()[:2])}}
            if op in ("set_conf", "conf_ack"):
                return self._web_conf(a)
            if op in ("hold", "unhold"):
                return await self._web_hold(a, now)
            if self._running():
                return {"status": "error", "message": RUNNING_TEXT}
            if not self._on():
                return {"status": "error", "message": f"「开启 鱼力max · 掉线补回」关着：不补（要补先打开它：{checkup.where_of('plugin:enabled')}）"}
            held = self._hold_block_text()
            if held:
                return {"status": "error", "message": held}  # 「这一阵」先不补开着：手动补也先不补（说清去哪撤销）
            # B4 以后一次补回要等各自的结局（同一会话一个一个来）：面板最多等 WEB_WAIT 秒，还没补完就先回「还在补」，接着在后台补完
            t = self._spawn(self._manual())
            if t is None:
                return {"status": "error", "message": "现在补不了（插件正在关）"}
            try:
                n, line, rec = await asyncio.wait_for(asyncio.shield(t), WEB_WAIT)
            except asyncio.TimeoutError:
                line = "还在补（同一个会话一个一个来、等各自回完）：补完了看「最近补回的」或者发 /补回"
            return {"status": "ok", "data": self.snapshot(full=a["full"], last=line)}
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self._log("warning", f"面板操作出错：{self.mask.text(repr(e), 120)}")
            return {"status": "error", "message": f"没做成（看日志：{checkup.LOG_WAY}）"}

    def _web_conf(self, a):
        """面板就地改配置（十一.3）：set_conf {key, value} / conf_ack {key}。fk.ConfEdit 只认 CONF_PANEL 里的键、按 schema 校验
        （开关要真的开 / 关，数字要在配置页滑块的范围里），改完 save_config()（两版都不重载插件：内存里的状态、在途的补回都不动）"""
        ce = self._confedit()
        if a["op"] == "conf_ack":
            ce.ack(a.get("key"))
            self._save_now()
            data = self.snapshot(full=a["full"])
            data["msg"] = "好，这一项不再提示。"
            return {"status": "ok", "data": data}
        r = ce.set(a.get("key"), a.get("value"))
        if not r.get("ok"):
            return {"status": "error", "message": r.get("msg") or "没改成"}
        self._save_now()  # 「面板改过的」那份记录（被配置弹窗盖回去时要比）一起写下去
        data = self.snapshot(full=a["full"])
        data["msg"] = r["msg"]
        if r.get("undo"):
            data["undo"] = r["undo"]
        return {"status": "ok", "data": data}

    async def _web_hold(self, a, now):
        """「这一阵」（十一.4）：hold {kind: noreplay, hours | until: "morning"} / unhold {id}。只有全局一种（所有对话），只会更严；
        设 / 撤以后马上写盘（_flush：后台那次写盘还没写完就先等它）—— 设完常常马上就要重启，不能等 3 秒一次的存档循环"""
        if a["op"] == "unhold":
            r = self.holds.undo(a.get("id"), now=now)
            await self._flush()
            data = self.snapshot(full=a["full"])
            data["msg"] = str(r.get("msg") or "撤销了。") + ("之后该补的照常补（这段时间里已经不补了的那几条不回头补）。" if r.get("hold") else "")
            return {"status": "ok", "data": data}
        if a.get("kind") != HOLD_KIND:
            return {"status": "error", "message": "不认识的操作"}
        if not self._on():
            return {"status": "error", "message": f"「开启 鱼力max · 掉线补回」关着：本来就不补（{checkup.where_of('plugin:enabled')}）"}
        r = self.holds.add(HOLD_KIND, HOLD_GK, hours=a.get("hours"), until=a.get("until"), show=HOLD_SHOW, now=now)
        if not r.get("ok"):
            return {"status": "error", "message": r.get("msg") or "没设上"}
        await self._flush()
        data = self.snapshot(full=a["full"])
        tail = "这段时间里本来要补的都不补（记成「没补」，过后也不再补）；手动补也先不补。"
        if self.store.readonly:
            tail += "存档现在只读：重启会丢这一条。"
        data["msg"] = r["msg"] + tail
        data["undo"] = r["undo"]
        return {"status": "ok", "data": data}

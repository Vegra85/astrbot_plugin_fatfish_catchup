# -*- coding: utf-8 -*-
"""fishkit 的双路导入 + 本插件在它外面包的一层（fishkit.py 一个字不改：九份逐字节一样）。

  插件里：core 是插件包的子包 → from .. import fishkit（跟 main.py 的 `from . import fishkit as fk` 是同一个模块）
  单测里：core 被当成顶层包导入，相对导入会抛 ImportError → import fishkit（单测把插件根目录放在 sys.path 上）

core/notes.py、core/view.py 不 import 这里：打码用的 Masker 由 main.py 当参数传进去（它们照样是纯函数，test_catchup 不会顺带导入 fishkit）。

另外三样（B2：存档、事件 id、账本）：
  open_state(path, clock)       state.json → fishkit 的 JsonStore（原子写 + fsync + 每日 .bak + 坏档改名 .broken + schema 迁移）
  eid_of(event)                 这一轮的 id（uuid，记在事件上）：代替 id(event)
  record_replay(ledger, ev, r)  补回那一轮记一笔账（一轮只记一次）
"""

import uuid
from pathlib import Path

try:
    from .. import fishkit as fk
except ImportError:  # 单测：core 是顶层包
    import fishkit as fk  # type: ignore[no-redef]

from .track import SCHEMA, schema_of

EID_KEY = "fatfish_catchup_eid"  # 事件上记的这一轮的 id。跟补回重放的标记 "fatfish_catchup"（main.EXTRA）是两个键：fishkit.event_origin 只认那一个
STATE_MIN_INTERVAL = 3.0  # 存档最快几秒写一次：≤ 3（被直接关掉、不调 terminate 时，e2e 查存档里的心跳在一分钟以内）
LEDGER_FEATURE = "replay"  # 账本里补回那一轮记在这个名字下（不是额外调用：本来就该回的那一句，只是让花费页看得到补回花了多少）


def reply_scope(event, context=None) -> dict:
    """指令回复该给这个人看多少（一.2：群里只给本群的；跨群的明细只在私聊回给 AstrBot 管理员）。
    在 fk.reply_policy 外面补一样：私聊里的普通人只看他自己的（only_user = 他的号）。fishkit 1.1.1 没有这一项（写进了 fishkit_requests）。
    → {"where": "group"/"private", "only_group": 群号 / "", "all_groups": 私聊里的 AstrBot 管理员才是 True, "only_user": 号 / "", "mask": True}"""
    try:
        p = dict(fk.reply_policy(event, context) or {})
    except Exception:  # noqa: BLE001  拿不到 → 什么都不给看（宁少勿漏）
        p = {"where": "private", "only_group": "", "all_groups": False, "mask": True}
    p.setdefault("where", "private")
    p.setdefault("only_group", "")
    p["all_groups"] = bool(p.get("all_groups"))
    p["mask"] = True
    uid = fk.sender_id_of(event)
    p["only_user"] = uid if (p["where"] == "private" and not p["all_groups"]) else ""
    return p


def recall_scope_for(pid, self_id, scene, peer) -> str:
    """撤回记录的范围（跟 fk.recall_scope(事件) 算出来的一样：「平台id:机器人号|g:群号」/「…|p」），给没有事件的地方用
    （翻聊天记录、没回上的 / 延后的记录：B6 catchup-10）。fishkit 1.1.1 的 recall_scope 一定要一个事件（写进了 fishkit_requests）"""
    gid = str(peer or "").strip() if scene == "group" else ""
    return f"{fk.account_key(platform=str(pid or ''), self_id=str(self_id or ''))}|" + (f"g:{gid}" if gid else "p")


def can_run_now(event, context=None) -> bool:
    """「/补回 现在」（手动补一次）谁能用：只认 AstrBot 管理员（一.8：群名片写「群主」「管理员」不算，群主 / 群管理员也不行 ——
    手动补是全局的，会替别的群、别人的私聊补）"""
    try:
        return bool(fk.is_astrbot_admin(event, context))
    except Exception:  # noqa: BLE001
        return False


# ───────── 存档（统一做法一.5：B2）─────────
def open_state(path, clock=None, min_interval=STATE_MIN_INTERVAL):
    """state.json → (JsonStore, 读档情况)。路径、顶层键跟 v0.1.0 一样（e2e 直接读写里面的 hb / done / outages / failed）。
    - 写：临时文件 + fsync + os.replace；每天第一次写之前把旧的复制成 backups/state.bak-年月日.json（留 3 份，日期跟 clock 走）
    - 读坏了（不是 JSON）：改名成 state.broken.<秒>-<随机>.json 留着，用最新的那份好备份；备份也没有 → 从空的开始
    - 读不了（被杀毒 / 同步盘独占）：只读，这次运行不写盘（不拿空数据把好存档盖掉）
    - v0.1.0 的存档（没有 schema）：先备份一份（state.bak-年月日-v1.json）再迁移 —— 只加 schema（没有 open = 都算有结果了），
      老的键一个不动（降回 v0.1.0 也照样读得懂）
    - v0.1.0 写盘用的 state.tmp（写到一半崩溃留下的）清掉一次；fishkit 自己的 .tmp 残留 JsonStore 开机清
    → info {"from": 读到的格式（0 空的 / 1 v0.1.0 / 2）, "backup": 迁移前备份的文件名（'' = 没迁移 / 没备份成）,
            "loaded_from": ok / missing / backup:<名> / broken / unreadable, "health": 给体检的一句（'' = 正常）,
            "restored": 用了备份, "readonly": 只读}"""
    p = Path(path)
    legacy = p.with_suffix(".tmp")
    try:
        if legacy.is_file():
            legacy.unlink()
    except OSError:
        pass
    store = fk.JsonStore(p, min_interval=min(float(min_interval), STATE_MIN_INTERVAL), clock=clock)
    if not isinstance(store.data, dict):  # 存档整个不是 {}（手改坏了）：JsonStore 已经当成坏的、给了空的；再兜一层
        store.data = {}
    v = schema_of(store.data)
    bak = ""
    if 0 < v < SCHEMA:
        bak = store.backup_now(f"v{v}")
        store.data["schema"] = SCHEMA
        store.mark()
    lf = str(store.loaded_from or "")
    return store, {"from": v, "backup": bak, "loaded_from": lf, "health": store.health(),
                   "restored": lf.startswith("backup:"), "readonly": bool(store.readonly)}


def eid_of(event) -> str:
    """这一轮的 id（catchup-15 ②）：第一次取的时候生成一个（uuid4）记在事件上，之后同一个事件取到的都一样；不同事件不一样。
    以前用 id(event)：事件对象被回收以后地址会被新事件复用，残留的「这一轮没回上」会算到一句正常的回复头上。
    事件上记不上（假事件、extra 坏了）→ 退回 id(event)"""
    v = fk.get_extra(event, EID_KEY, None)
    if isinstance(v, str) and v:
        return v
    v = uuid.uuid4().hex
    if fk.set_extra(event, EID_KEY, v) and fk.get_extra(event, EID_KEY, None) == v:
        return v
    return f"id{id(event)}"


def record_replay(ledger, event, resp, ok=True) -> bool:
    """补回那一轮（带补回标记的事件）记一笔账：功能「replay」，次数 + token（resp 里有 usage 就用，没有按字数估）。
    本插件不额外调模型，所以不 reserve、没有每日上限：这一笔只给花费页看（reserved=False 顺带记一次调用）。
    4.30 一轮里 on_llm_response 可能来好几次（每次不带工具调用的回复都来）：fk.once 去重，一轮只记一次 → 记了没有"""
    if ledger is None or not fk.once(event, "catchup_replay_ledger"):
        return False
    try:
        ledger.record(LEDGER_FEATURE, resp=resp, reserved=False, ok=bool(ok))
        return True
    except Exception:  # noqa: BLE001  记账出错不能连累这一轮
        return False

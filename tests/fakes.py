#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""e2e 共用的假环境（这个文件本身不是测试：CI 只跑 tests/e2e*.py 和 tests/test_*.py，名字两样都不是）。
给 tests/e2e_dispatch.py、tests/e2e_rules.py 用（tests/e2e_astrbot.py 是早写的，自带一份，不动它的写法）：
  FakeModel   假模型（OpenAI 兼容）：可调延迟（整体 / 按词）、整个挂掉（down：每个请求都 402）、FAILNOW（第一次 402，补回那一轮不报错）/
              FAILALL（每次 402）、流式（stream=true 回 SSE）、/img/cat.png 给一张真的小图；每个请求记下 收到 / 回完的时间、文字、几张图、是不是流式
  FakeQQ      假 QQ 端（假 NapCat）：反向 WebSocket、聊天记录（HIST，AstrBot 重启以后接着用）、最近会话、群名、群身份、
              撤回通知（group_recall / friend_recall）、断开再连；它发出去的每条记在 SENT
  Bot         AstrBot 起停（临时目录、随机端口；stop = SIGTERM、kill = SIGKILL）、读日志、面板接口（jwt）、改存档的心跳
  Res         每条打印「[过] / [没过] / [没测]」，最后汇总、有没过就退出码 1 并保留临时目录
  leaks       隐私守护：在一堆字里找测试用过的号码、名字、群名
  stray_plugin_data / own_salt  只写自己的目录：跑完以后 data/plugin_data 下除了本插件的目录没别的；盐在本插件目录里
号码都是编的（5 位以内），名字、群名都是编的；对时间敏感的等待一律乘 E2E_SLOW（统一做法五.2：默认 1，CI 设 2）
"""

import asyncio
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

import aiohttp
import jwt
import websockets
from aiohttp import web

ARGV = list(sys.argv[1:])
PLUGIN_SRC = Path(ARGV[0] if ARGV and not ARGV[0].startswith("--") else Path(__file__).resolve().parent.parent).resolve()
PNAME = PLUGIN_SRC.name
KEEP = "--keep" in ARGV
ALONE = "--alone" in ARGV
try:
    SLOW = max(1.0, float(os.environ.get("E2E_SLOW") or 1))
except ValueError:
    SLOW = 1.0
BIN = Path(sys.executable).parent
ASTRBOT = str(BIN / "astrbot") if (BIN / "astrbot").exists() else (shutil.which("astrbot") or "astrbot")  # 先找 python 旁边的
SELF = 99999  # 它自己的 QQ 号（编的）
HEAD = "# 补回（系统记录，不是谁说的话）"  # 补回那一轮事实段的第一行（e2e 靠它认补回那一轮）
GROUP_HEAD = "之后群里的几句（别人说的）："  # 事实段里「之后群里别人说的几句」的小标题（core/notes.py）
SECRET = "e2e-secret-01234-abcdef-56789-abcdef-0123"  # 面板 jwt 的密钥（编的；没有 6 位以上的连续数字）


def arg_num(name, default):
    """--latency 8 这种参数（没给 / 写坏了 → default）"""
    try:
        i = ARGV.index(name)
        return float(ARGV[i + 1])
    except (ValueError, IndexError):
        return float(default)


def astrbot_version():
    """装的 AstrBot 版本（只读包信息，不 import astrbot.core：一 import 就会在当前目录建 data/，统一做法五.1）"""
    try:
        from importlib.metadata import version

        return str(version("AstrBot"))
    except Exception:  # noqa: BLE001
        return ""


def ver_tuple(v):
    nums = re.findall(r"\d+", str(v or ""))[:2]
    return tuple(int(x) for x in nums) if len(nums) == 2 else (0, 0)


AB_VERSION = astrbot_version()
V430 = ver_tuple(AB_VERSION) >= (4, 30)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


async def until(cond, timeout, step=0.3):
    """等到 cond() 为真（最多 timeout × E2E_SLOW 秒）→ 最后一次 cond() 的值"""
    end = time.time() + timeout * SLOW
    while True:
        v = cond()
        if v or time.time() >= end:
            return v
        await asyncio.sleep(step)


# ───────────── 结果 ─────────────
class Res:
    def __init__(self):
        self.items = []

    def check(self, cond, msg, why=""):
        ok = bool(cond)
        self.items.append((ok, msg))
        print(("  [过]   " if ok else "  [没过] ") + msg + ("" if ok or not why else f"\n           {str(why)[:1200]}"), flush=True)
        return ok

    def skip(self, msg, why=""):
        print(f"  [没测] {msg}" + (f"（{why}）" if why else ""), flush=True)

    def finish(self, root):
        ok = sum(1 for c, _ in self.items if c)
        bad = [m for c, m in self.items if not c]
        print("\n" + "=" * 60)
        print(f"  结果：{ok} 项过了" + (f"，{len(bad)} 项没过" if bad else "，全过") + f"（AstrBot {AB_VERSION or '?'}，E2E_SLOW={SLOW:g}）")
        for m in bad:
            print("    -", m)
        print("=" * 60)
        if KEEP or bad:
            print("AstrBot 目录留着：", root)
        else:
            shutil.rmtree(root, ignore_errors=True)
        sys.exit(1 if bad else 0)


# ───────────── 假模型 ─────────────
def tiny_png():
    """一张 2×2 的真 PNG（AstrBot 会下载、转 base64 交给模型）"""
    def chunk(kind, data):
        c = kind + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + b"\xff\x80\x00" * 2 for _ in range(2))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def flatten(content):
    """请求里最后一条的 content → (文字, 几张图)：字符串原样；列表把 text 段接起来、数 image_url 段"""
    if isinstance(content, str):
        return content, 0
    texts, imgs = [], 0
    for p in content or []:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text":
            texts.append(str(p.get("text") or ""))
        elif p.get("type") == "image_url":
            imgs += 1
    return "\n".join(texts), imgs


class FakeModel:
    def __init__(self):
        self.port = free_port()
        self.calls = []  # 每个请求：{"n", "t0", "t1", "text", "imgs", "stream", "status"}
        self.latency = 0.0  # 每个请求先等这么久（秒）
        self.slow = {}  # 词 → 秒：真人那一轮（不是补回）文字里有这个词的请求另外等这么久（取最大的）
        self.down = False  # True：每个请求都 402（假装欠费：AstrBot 不重试）
        self.png = tiny_png()
        self.runner = None

    async def start(self):
        app = web.Application()
        app.router.add_post("/v1/chat/completions", self.chat)
        app.router.add_get("/v1/models", self.models)
        app.router.add_get("/img/{name}", self.img)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", self.port).start()

    async def stop(self):
        if self.runner is not None:
            await self.runner.cleanup()

    def img_url(self, name="cat.png"):
        return f"http://127.0.0.1:{self.port}/img/{name}"

    async def img(self, request):
        return web.Response(body=self.png, content_type="image/png")

    async def models(self, request):
        return web.json_response({"object": "list", "data": [{"id": "fake-model", "object": "model"}]})

    def replays(self, since=0):
        """补回那一轮的请求（事实段第一行是 HEAD）"""
        return [c for c in self.calls[since:] if HEAD in c["text"]]

    def with_word(self, word, since=0):
        return [c for c in self.calls[since:] if word in c["text"]]

    async def chat(self, request):
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001
            body = {}
        msgs = body.get("messages") or []
        text, imgs = flatten(msgs[-1].get("content") if msgs else "")
        rec = {"n": len(self.calls) + 1, "t0": time.time(), "t1": 0.0, "text": text, "imgs": imgs, "stream": bool(body.get("stream")),
               "status": 200}
        self.calls.append(rec)
        # slow 只管真人那一轮（补回那一轮的事实段里也可能带着这几个词：「之后群里的几句」）
        delay = max([float(self.latency)] + [float(s) for w, s in self.slow.items() if w in text and HEAD not in text])
        try:
            if delay > 0:
                await asyncio.sleep(delay)
            if self.down or ("FAILNOW" in text and HEAD not in text) or "FAILALL" in text:
                rec["status"], rec["t1"] = 402, time.time()
                return web.json_response({"error": {"message": "Insufficient Balance", "type": "invalid_request_error"}}, status=402)
            content = f"收到第{rec['n']}句"
            model = body.get("model", "fake")
            if rec["stream"]:
                resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-cache"})
                await resp.prepare(request)
                base = {"id": f"x{rec['n']}", "object": "chat.completion.chunk", "created": int(time.time()), "model": model}
                pieces = [{"role": "assistant", "content": content[:2]}, {"content": content[2:]}]
                for d in pieces:
                    ch = dict(base, choices=[{"index": 0, "delta": d, "finish_reason": None}])
                    await resp.write(f"data: {json.dumps(ch, ensure_ascii=False)}\n\n".encode("utf-8"))
                    await asyncio.sleep(0.05)
                fin = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
                await resp.write(f"data: {json.dumps(fin)}\n\n".encode("utf-8"))
                use = dict(base, choices=[], usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
                await resp.write(f"data: {json.dumps(use)}\n\n".encode("utf-8"))
                await resp.write(b"data: [DONE]\n\n")
                rec["t1"] = time.time()
                return resp
            rec["t1"] = time.time()
            return web.json_response({
                "id": f"x{rec['n']}", "object": "chat.completion", "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            })
        except (ConnectionResetError, asyncio.CancelledError):  # AstrBot 被杀掉了：没人收了
            rec["status"], rec["t1"] = 0, time.time()
            raise


# ───────────── 假 QQ 端（NapCat）：聊天记录在外面，AstrBot 重启以后接着用 ─────────────
class FakeQQ:
    def __init__(self, names, roles=None, group_names=None, self_id=SELF):
        self.port = free_port()
        self.self_id = self_id
        self.names = dict(names)  # QQ → 名字（群名片 / 昵称）
        self.roles = dict(roles or {})  # QQ → owner / admin（别的都是 member）
        self.group_names = dict(group_names or {})  # 群 → 群名
        self.hist = {}  # ("private", QQ) / ("group", 群) → [OneBot 消息]
        self.sent = []  # 它发出去的：(scene, 对方, 文字, 消息段, 时间)
        self.calls = []  # 它问过的接口：(时间, action, 参数)
        self.mid = 1000
        self.ws = None
        self.new_sent = asyncio.Event()

    def new_mid(self):
        self.mid += 1
        return self.mid

    def segs_of(self, text, at_bot=False, quote=None, img=None):
        segs = []
        if quote:
            segs.append({"type": "reply", "data": {"id": str(quote)}})
        if at_bot:
            segs.append({"type": "at", "data": {"qq": str(self.self_id)}})
            segs.append({"type": "text", "data": {"text": " " + text}})
        elif text:
            segs.append({"type": "text", "data": {"text": text}})
        if img:
            segs.append({"type": "image", "data": {"file": "cat.png", "url": img, "summary": "[图片]"}})
        return segs

    def make_msg(self, scene, peer, uid, text, t=None, at_bot=False, quote=None, segs=None, img=None):
        """记进聊天记录（不推给 AstrBot：掉线的时候发的就这样记）→ 这条 OneBot 消息"""
        mid = self.new_mid()
        ev = {
            "post_type": "message", "message_type": scene, "sub_type": "normal" if scene == "group" else "friend",
            "message_id": mid, "message_seq": mid, "real_id": mid, "user_id": uid, "self_id": self.self_id,
            "time": int(t if t is not None else time.time()), "message": segs or self.segs_of(text, at_bot, quote, img),
            "raw_message": text, "font": 0,
            "sender": {"user_id": uid, "nickname": self.names.get(uid, str(uid)), "card": self.names.get(uid, "") if scene == "group" else "",
                       "role": self.roles.get(uid, "member")},
        }
        if scene == "group":
            ev["group_id"] = peer
            if peer in self.group_names:
                ev["group_name"] = self.group_names[peer]
        self.hist.setdefault((scene, peer), []).append(ev)
        return ev

    def sent_to(self, scene, peer, since=0.0):
        return [s for s in self.sent if s[4] >= since and s[0] == scene and s[1] == peer]

    async def connect(self, tries=120):
        self.ws = None
        for _ in range(tries):
            try:
                self.ws = await websockets.connect(f"ws://127.0.0.1:{self.port}/ws/",
                                                   additional_headers={"X-Self-ID": str(self.self_id), "X-Client-Role": "Universal"})
                break
            except Exception:  # noqa: BLE001
                await asyncio.sleep(0.5)
        if not self.ws:
            raise RuntimeError("连不上 AstrBot 的反向 WebSocket")
        asyncio.create_task(self._loop_safe(self.ws))
        await self.ws.send(json.dumps({"post_type": "meta_event", "meta_event_type": "lifecycle", "sub_type": "connect",
                                       "self_id": self.self_id, "time": int(time.time())}))

    async def close(self):
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:  # noqa: BLE001
                pass
        self.ws = None

    async def _loop_safe(self, ws):
        try:
            await self._loop(ws)
        except websockets.exceptions.ConnectionClosed:
            pass

    async def _loop(self, ws):
        async for raw in ws:
            try:
                d = json.loads(raw)
            except Exception:  # noqa: BLE001
                continue
            if "action" not in d:
                continue
            act, p, echo = d["action"], d.get("params") or {}, d.get("echo")
            self.calls.append((time.time(), act, dict(p)))
            data = {}
            if act in ("send_group_msg", "send_private_msg", "send_msg"):
                msg = p.get("message")
                segs = msg if isinstance(msg, list) else [{"type": "text", "data": {"text": str(msg)}}]
                text = "".join((s.get("data") or {}).get("text", "") for s in segs if isinstance(s, dict) and s.get("type") == "text")
                if p.get("group_id"):
                    scene, peer = "group", int(p["group_id"])
                else:
                    scene, peer = "private", int(p.get("user_id") or 0)
                ev = self.make_msg(scene, peer, self.self_id, text, segs=segs)
                self.sent.append((scene, peer, text, segs, time.time()))
                data = {"message_id": ev["message_id"]}
                self.new_sent.set()
            elif act == "get_group_member_info":
                uid = int(p.get("user_id") or 0)
                data = {"user_id": uid, "group_id": int(p.get("group_id") or 0), "nickname": self.names.get(uid, str(uid)),
                        "card": self.names.get(uid, ""), "role": self.roles.get(uid, "member"), "shut_up_timestamp": 0}
            elif act == "get_group_info":
                gid = int(p.get("group_id") or 0)
                data = {"group_id": gid, "group_name": self.group_names.get(gid, ""), "member_count": 20, "group_all_shut": 0}
            elif act == "get_stranger_info":
                uid = int(p.get("user_id") or 0)
                data = {"user_id": uid, "nickname": self.names.get(uid, str(uid))}
            elif act == "get_login_info":
                data = {"user_id": self.self_id, "nickname": self.names.get(self.self_id, "测试鱼")}
            elif act == "get_version_info":
                data = {"app_name": "NapCat.Onebot", "app_version": "4.8.0", "protocol_version": "v11"}
            elif act == "get_msg":
                mid = int(p.get("message_id") or 0)
                data = next((m for ms in self.hist.values() for m in ms if m["message_id"] == mid), {})
            elif act == "get_recent_contact":
                out = []
                for (scene, peer), ms in self.hist.items():
                    if ms:
                        last = max(ms, key=lambda m: m["time"])
                        out.append({"lastestMsg": last, "peerUin": str(peer), "msgTime": str(last["time"]),
                                    "chatType": 1 if scene == "private" else 2, "msgId": str(last["message_id"])})
                out.sort(key=lambda c: -int(c["msgTime"]))
                data = out[: int(p.get("count") or 10)]
            elif act in ("get_friend_msg_history", "get_group_msg_history"):
                key = ("private", int(p.get("user_id") or 0)) if act == "get_friend_msg_history" else ("group", int(p.get("group_id") or 0))
                ms = sorted(self.hist.get(key, []), key=lambda m: (m["time"], m["message_id"]))
                seq = int(p.get("message_seq") or 0)
                if seq:
                    ms = [m for m in ms if m["message_seq"] < seq]
                data = {"messages": ms[-int(p.get("count") or 20):]}
            try:
                await ws.send(json.dumps({"status": "ok", "retcode": 0, "data": data, "echo": echo}, ensure_ascii=False))
            except websockets.exceptions.ConnectionClosed:
                return

    def history_calls(self, scene, peer, since=0.0):
        act = "get_group_msg_history" if scene == "group" else "get_friend_msg_history"
        k = "group_id" if scene == "group" else "user_id"
        return [t for t, a, p in self.calls if t >= since and a == act and str(p.get(k)) == str(peer)]

    async def push(self, ev):
        await self.ws.send(json.dumps(ev, ensure_ascii=False))

    async def say(self, scene, peer, uid, text, at_bot=False, quote=None, img=None):
        ev = self.make_msg(scene, peer, uid, text, at_bot=at_bot, quote=quote, img=img)
        await self.push(ev)
        return ev

    async def recall(self, ev, operator=None):
        """撤回通知：群里 group_recall、私聊 friend_recall（跟 NapCat 推的一样）"""
        n = {"post_type": "notice", "time": int(time.time()), "self_id": self.self_id, "user_id": ev["user_id"],
             "message_id": ev["message_id"]}
        if ev.get("message_type") == "group":
            n.update(notice_type="group_recall", group_id=ev["group_id"], operator_id=operator or ev["user_id"])
        else:
            n.update(notice_type="friend_recall")
        await self.push(n)

    async def wait_sent(self, since, scene=None, peer=None, timeout=8.0, n=1):
        """等它发出去 n 条（最多 timeout × E2E_SLOW 秒）→ 这期间发给这个对象的"""
        end = time.time() + timeout * SLOW

        def got():
            return [s for s in self.sent if s[4] >= since and (scene is None or s[0] == scene) and (peer is None or s[1] == peer)]

        while time.time() < end:
            g = got()
            if len(g) >= n:
                return g
            self.new_sent.clear()
            try:
                await asyncio.wait_for(self.new_sent.wait(), max(0.05, end - time.time()))
            except asyncio.TimeoutError:
                pass
        return got()


def first_at(segs):
    """发出去的那条：(引用的消息 id / '', 第一个 @ 的 QQ / '')，按消息段的先后：引用在 @ 前面 → 引用的那个是第 0 段"""
    segs = [s for s in segs or [] if isinstance(s, dict)]
    rid = str((segs[0].get("data") or {}).get("id") or "") if segs and segs[0].get("type") == "reply" else ""
    rest = segs[1:] if rid else segs
    at = str((rest[0].get("data") or {}).get("qq") or "") if rest and rest[0].get("type") == "at" else ""
    return rid, at


# ───────────── AstrBot ─────────────
class Bot:
    def __init__(self, model, qq, plugin_conf=None, modalities=("text",), patch=None, prefix="astrbot-e2e-cu-"):
        self.root = Path(tempfile.mkdtemp(prefix=prefix))
        self.model, self.qq = model, qq
        self.dash = free_port()
        self.plugin_conf = dict(plugin_conf or {})
        self.modalities = list(modalities)
        self.patch = patch
        self.proc = None
        self.log = None
        self.state_file = self.root / "data" / "plugin_data" / PNAME / "state.json"

    def setup(self, admins=()):
        env = dict(os.environ, ASTRBOT_ROOT=str(self.root))
        subprocess.run([ASTRBOT, "init", "-y"], cwd=self.root, env=env, check=True, capture_output=True)
        shutil.copytree(PLUGIN_SRC, self.root / "data" / "plugins" / PNAME,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git", "tests", ".ruff_cache"))
        code = f"from astrbot.core.config.astrbot_config import AstrBotConfig;AstrBotConfig(config_path=r'{self.root / 'data' / 'cmd_config.json'}')"
        subprocess.run([sys.executable, "-c", code], cwd=self.root, env=env, check=True, capture_output=True)
        self.edit_config(lambda cfg: self._base_config(cfg, admins))
        cdir = self.root / "data" / "config"
        cdir.mkdir(parents=True, exist_ok=True)
        (cdir / f"{PNAME}_config.json").write_text(json.dumps(self.plugin_conf, ensure_ascii=False), encoding="utf-8")

    def _base_config(self, cfg, admins):
        cfg["platform"] = [{"id": "napcat", "type": "aiocqhttp", "enable": True, "ws_reverse_host": "127.0.0.1",
                            "ws_reverse_port": self.qq.port, "ws_reverse_token": ""}]
        cfg["provider"] = [{
            "id": "fake", "type": "openai_chat_completion", "provider_type": "chat_completion", "enable": True,
            "key": ["sk-fake"], "api_base": f"http://127.0.0.1:{self.model.port}/v1", "model": "fake-model", "timeout": 60,
            "modalities": self.modalities,
        }]
        cfg.setdefault("provider_settings", {})["default_provider_id"] = "fake"
        cfg["admins_id"] = [str(a) for a in admins]
        cfg["platform_settings"]["rate_limit"]["count"] = 1000
        cfg.setdefault("dashboard", {})["port"] = self.dash
        cfg["dashboard"]["host"] = "127.0.0.1"
        cfg["dashboard"]["jwt_secret"] = SECRET
        if self.patch:
            self.patch(cfg)

    def edit_config(self, fn):
        """改 AstrBot 的 cmd_config.json（AstrBot 停着的时候改）"""
        p = self.root / "data" / "cmd_config.json"
        cfg = json.loads(p.read_text(encoding="utf-8-sig"))
        fn(cfg)
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    def start(self):
        env = dict(os.environ, ASTRBOT_ROOT=str(self.root), DASHBOARD_PORT=str(self.dash), PYTHONUNBUFFERED="1")
        if self.log is None:
            self.log = open(self.root / "astrbot_stdout.log", "a", encoding="utf-8")
        self.proc = subprocess.Popen([ASTRBOT, "run"], cwd=self.root, env=env, stdout=self.log, stderr=subprocess.STDOUT)
        return self.proc

    def stop(self):
        """SIGTERM（AstrBot 这样被关掉不调插件的 terminate：靠的是插件平时勤存）"""
        p = self.proc
        if p is None:
            return
        p.terminate()
        try:
            p.wait(20)
        except Exception:  # noqa: BLE001
            p.kill()
            p.wait(10)
        self.proc = None

    def kill(self):
        """SIGKILL：什么都来不及存"""
        p = self.proc
        if p is None:
            return
        p.kill()
        try:
            p.wait(10)
        except Exception:  # noqa: BLE001
            pass
        self.proc = None

    def close(self):
        self.stop()
        if self.log is not None:
            self.log.close()
            self.log = None

    def log_text(self):
        try:
            return (self.root / "astrbot_stdout.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def plugin_lines(self, since=0):
        """本插件自己打的日志行（带「[掉线补回]」前缀的）"""
        return [ln for ln in self.log_text()[since:].splitlines() if "[掉线补回]" in ln]

    def state(self):
        try:
            return json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def set_hb(self, ago_sec):
        """改存档里的心跳（AstrBot 停着的时候改）：假装上次活着是 ago_sec 秒以前"""
        st = self.state()
        st["hb"] = time.time() - ago_sec
        self.state_file.write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")

    # 面板接口（跟 WebUI 一样带 jwt）
    def token(self):
        return jwt.encode({"username": "astrbot", "exp": int(time.time()) + 3600}, SECRET, algorithm="HS256")

    async def api(self, method, path, body=None, params=None, auth=True):
        """→ (HTTP 状态, JSON / 文字)。path 以 / 开头，接在 /api/v1 后面"""
        hdr = {"Authorization": f"Bearer {self.token()}"} if auth else {}
        url = f"http://127.0.0.1:{self.dash}/api/v1{path}"
        try:
            async with aiohttp.ClientSession() as s:
                async with s.request(method, url, headers=hdr, json=body, params=params, timeout=aiohttp.ClientTimeout(total=60 * SLOW)) as r:
                    raw = await r.text()
                    try:
                        return r.status, json.loads(raw)
                    except ValueError:
                        return r.status, raw
        except Exception as e:  # noqa: BLE001
            return 0, repr(e)

    async def panel(self, ep, method="GET", body=None, params=None, auth=True):
        """本插件的面板接口（/api/v1/plugins/extensions/<插件>/<ep>）"""
        return await self.api(method, f"/plugins/extensions/{PNAME}/{ep}", body=body, params=params, auth=auth)

    async def put_plugin_conf(self, conf):
        """面板里改本插件配置（AstrBot 会热重载插件；并进去存：只改给了的键）"""
        return await self.api("PUT", f"/plugins/{PNAME}/config", body={"config": conf})

    async def wait_log(self, word, since=0, timeout=30.0):
        """等日志里出现 word（从 since 那个位置往后找）→ 有没有等到"""
        return bool(await until(lambda: word in self.log_text()[since:], timeout))

    async def wait_loaded(self, since=0, timeout=60.0):
        """等这次起来的插件写出开机那一行（「[掉线补回] v…」）"""
        return await until(lambda: re.search(r"\[掉线补回\] v\d", self.log_text()[since:]), timeout)


def tracebacks(text):
    """日志里的每段 Traceback（到下一行带时间的日志为止）"""
    out = []
    for chunk in text.split("Traceback (most recent call last):")[1:]:
        body = []
        for ln in chunk.splitlines():
            if re.match(r"^\[\d\d:\d\d:\d\d", ln):
                break
            body.append(ln)
        out.append("\n".join(body))
    return out


def stray_plugin_data(root):
    """只写自己的目录（插件市场规则：插件只写 data/plugin_data/<插件名>/）：跑完以后 data/plugin_data 下不归「装了的插件」各自目录的
    → [名字]（目录带 /）。装了的插件 = data/plugins 下的目录（这几个 e2e 只装本插件）；老版本九个插件共用的 fatfish_common 一律算"""
    pd = Path(root) / "data" / "plugin_data"
    plugins = Path(root) / "data" / "plugins"
    installed = {p.name for p in plugins.iterdir() if p.is_dir()} if plugins.is_dir() else set()
    out = []
    for p in sorted(pd.iterdir()) if pd.is_dir() else []:
        if p.is_dir() and (p.name == PNAME or p.name in installed) and p.name != "fatfish_common":
            continue
        out.append(p.name + ("/" if p.is_dir() else ""))
    return out


def own_salt(root):
    """本插件打码用的盐（fishkit 的 Masker.from_dir：只存本插件自己的数据目录）在不在"""
    return (Path(root) / "data" / "plugin_data" / PNAME / "fishkit_mask_salt.txt").is_file()


def leaks(texts, numbers=(), names=()):
    """隐私守护：一堆 (出处, 字) 里有没有测试用过的号码（按整个数认：前后不是数字）、名字、群名 → [(出处, 撞上的)]"""
    hits = []
    for src, t in texts:
        t = str(t or "")
        for n in numbers:
            if re.search(rf"(?<!\d){re.escape(str(n))}(?!\d)", t):
                hits.append((src, str(n)))
        for nm in names:
            if nm and nm in t:
                hits.append((src, nm))
    return hits

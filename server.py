#!/usr/bin/env python3
"""Stack-chan Bridge - 通用音视频 + TTS + 动作桥接服务。

- 监听 0.0.0.0:8080
- 控制台网页 /，状态 /api/status，预设 /api/presets，发声 /api/speak，音频 /audio/<file>
- WebSocket: /ws/stackchan（Stack-chan 主动连入）, /ws/ui（控制台）
- /live/* 反向代理到本机 MediaMTX :8889，让视频 iframe 与控制台同源，便于静音/防回声
- 场景预设从 presets/*.json 动态加载（每次请求重新读取，新增/修改无需重启）

豆包 API Key 只从环境变量 VOLCENGINE_DOUBAO_TTS_API_KEY 或项目内 .env 读取，绝不打印或写日志。
"""
import asyncio
import base64
import ipaddress
import json
import logging
import os
import re
import shutil
import subprocess
import time
import uuid
from collections import deque
from pathlib import Path

import aiohttp
from aiohttp import web, WSMsgType

BASE = Path(__file__).resolve().parent
AUDIO_DIR = BASE / "audio_cache"
STATIC_DIR = BASE / "static"
PRESETS_DIR = BASE / "presets"
MEDIAMTX_HTTP = os.environ.get("MEDIAMTX_HTTP", "http://127.0.0.1:8889")
BUILTIN_VOICE = "multi_female_xiaohe_taiwan_v3_uranus_bigtts"
TTS_URL = "https://voice.cn-beijing.volces.com/api/v3/text-to-speech/{voice_id}/streaming"
SAFE_NAME = re.compile(r"^[A-Za-z0-9_\-]+\.(wav|mp3)$")
SAFE_VOICE = re.compile(r"^[A-Za-z0-9_\-]+$")
SAFE_STREAM = re.compile(r"^[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*$")
SAFE_PRESET = re.compile(r"^[A-Za-z0-9_\-]+$")
SAFE_LED = re.compile(r"^#[0-9A-Fa-f]{6}$")

# 通用核心表情/状态：任何 AI 或脚本都可以直接用这些名字作为 action
CORE_ACTIONS = {
    "idle":      {"label": "待机", "expression": "neutral",   "led": "#ffffff"},
    "neutral":   {"label": "平静", "expression": "neutral",   "led": "#ffffff"},
    "thinking":  {"label": "思考", "expression": "thinking",  "led": "#3b82f6"},
    "happy":     {"label": "开心", "expression": "happy",     "led": "#22c55e"},
    "confident": {"label": "自信", "expression": "confident", "led": "#ff3300"},
    "excited":   {"label": "兴奋", "expression": "excited",   "led": "#f59e0b"},
    "sad":       {"label": "难过", "expression": "sad",       "led": "#64748b"},
    "surprised": {"label": "惊讶", "expression": "surprised", "led": "#a855f7"},
}

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("stackchan-bridge")


def load_dotenv():
    p = BASE / ".env"
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


load_dotenv()
PORT = int(os.environ.get("STACKCHAN_PORT", "8080"))


def stream_path() -> str:
    p = os.environ.get("STREAM_PATH", "live/cam").strip().strip("/")
    return p if SAFE_STREAM.match(p) else "live/cam"


def default_preset_name() -> str:
    p = os.environ.get("PRESET", "default").strip()
    return p if SAFE_PRESET.match(p) else "default"


def default_voice() -> str:
    v = os.environ.get("VOICE_ID", "").strip()
    return v if v and SAFE_VOICE.match(v) else BUILTIN_VOICE


def tts_key() -> str:
    return os.environ.get("VOLCENGINE_DOUBAO_TTS_API_KEY", "").strip()


# ---------------- 预设 ----------------
def _normalize_preset(pid: str, raw: dict) -> dict:
    actions = {}
    for name, a in (raw.get("actions") or {}).items():
        if not isinstance(a, dict):
            continue
        key = str(name).strip().lower()
        core = CORE_ACTIONS.get(str(a.get("expression") or "").lower(), {})
        actions[key] = {
            "label": str(a.get("label") or name),
            "expression": str(a.get("expression") or core.get("expression") or "neutral"),
            "led": str(a.get("led") or core.get("led") or "#ffffff"),
        }
    phrases = []
    for q in raw.get("quick_phrases") or []:
        if isinstance(q, str):
            phrases.append({"text": q, "action": None})
        elif isinstance(q, dict) and q.get("text"):
            act = q.get("action")
            phrases.append({"text": str(q["text"]), "action": str(act).strip().lower() if act else None})
    return {
        "id": pid,
        "name": str(raw.get("name") or pid),
        "description": str(raw.get("description") or ""),
        "actions": actions,
        "quick_phrases": phrases,
    }


def load_presets() -> dict:
    """读取 presets/*.json，default 排第一，其余按文件名排序。文件损坏时跳过并记日志。"""
    found = {}
    if PRESETS_DIR.is_dir():
        for p in PRESETS_DIR.glob("*.json"):
            pid = p.stem
            if not SAFE_PRESET.match(pid):
                continue
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("preset must be a JSON object")
                found[pid] = _normalize_preset(pid, raw)
            except Exception as e:
                log.warning("skip invalid preset %s: %s", p.name, e)
    order = sorted(found, key=lambda k: (k != "default", k))
    return {k: found[k] for k in order}


def presets_summary(presets: dict):
    return [{"id": p["id"], "name": p["name"], "description": p["description"],
             "actions": list(p["actions"].keys())} for p in presets.values()]


def resolve_action(action: str, preset: str | None, presets: dict):
    """按 指定预设 -> 默认预设 -> 其他预设 -> 核心动作 的顺序解析 action。
    返回 (定义 dict 或 None, 来源)。"""
    order = []
    if preset and preset in presets:
        order.append(preset)
    dp = default_preset_name()
    if dp in presets and dp not in order:
        order.append(dp)
    for pid in presets:
        if pid not in order:
            order.append(pid)
    for pid in order:
        a = presets[pid]["actions"].get(action)
        if a:
            return a, pid
    if action in CORE_ACTIONS:
        return CORE_ACTIONS[action], "core"
    return None, None


# ---------------- 局域网 IP ----------------
def _iface_ip(iface: str):
    try:
        out = subprocess.run(["ipconfig", "getifaddr", iface], capture_output=True, text=True, timeout=3)
        ip = out.stdout.strip()
        return ip or None
    except Exception:
        return None


def _is_lan(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private and not a.is_loopback and not ip.startswith("198.18.")
    except ValueError:
        return False


def detect_lan_ips():
    """返回 (首选 IP, 全部局域网 IP 列表)。优先物理网卡 en0/en1，避开 VPN/虚拟网卡。"""
    found = []
    for iface in ("en0", "en1", "en9", "en5", "en6", "en7"):
        ip = _iface_ip(iface)
        if ip and _is_lan(ip) and ip not in [x[1] for x in found]:
            found.append((iface, ip))
    if not found:
        try:
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=3).stdout
            for m in re.finditer(r"inet (\d+\.\d+\.\d+\.\d+)", out):
                if _is_lan(m.group(1)):
                    found.append(("?", m.group(1)))
        except Exception:
            pass
    primary = found[0][1] if found else "127.0.0.1"
    return primary, [{"iface": i, "ip": ip} for i, ip in found]


class Hub:
    def __init__(self):
        self.stackchan = {}  # ws -> {"ip": str, "since": float}
        self.ui = set()
        self.history = deque(maxlen=30)

    def stackchan_list(self):
        return [{"ip": v["ip"], "since": v["since"]} for v in self.stackchan.values()]

    async def _send_all(self, targets, payload):
        dead = []
        data = json.dumps(payload, ensure_ascii=False)
        for ws in list(targets):
            try:
                await ws.send_str(data)
            except Exception:
                dead.append(ws)
        return dead

    async def to_stackchan(self, payload):
        for ws in await self._send_all(self.stackchan.keys(), payload):
            self.stackchan.pop(ws, None)

    async def to_ui(self, payload):
        for ws in await self._send_all(self.ui, payload):
            self.ui.discard(ws)

    async def push_status(self):
        await self.to_ui({"event": "status", **status_payload(self)})


hub = Hub()


def status_payload(h: Hub):
    ip, ips = detect_lan_ips()
    sp = stream_path()
    presets = load_presets()
    return {
        "ok": True,
        "service": "stackchan-bridge",
        "lan_ip": ip,
        "lan_ips": ips,
        "console_url": f"http://{ip}:{PORT}/",
        "stream_path": sp,
        "rtmp_url": f"rtmp://{ip}:1935/{sp}",
        "rtsp_url": f"rtsp://{ip}:8554/{sp}",
        "webrtc_url": f"http://{ip}:8889/{sp}/",
        "live_url": f"/live/{sp}/?muted=true&autoplay=true&controls=true",
        "stackchan_ws_url": f"ws://{ip}:{PORT}/ws/stackchan",
        "stackchan_count": len(h.stackchan),
        "stackchan_clients": h.stackchan_list(),
        "ui_clients": len(h.ui),
        "has_tts_key": bool(tts_key()),
        "default_voice_id": default_voice(),
        "core_actions": CORE_ACTIONS,
        "default_preset": default_preset_name(),
        "presets": presets_summary(presets),
    }


async def index(request):
    return web.FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-store"})


async def api_status(request):
    return web.json_response(status_payload(hub))


async def api_presets(request):
    presets = load_presets()
    return web.json_response({
        "ok": True,
        "default_preset": default_preset_name(),
        "core_actions": CORE_ACTIONS,
        "presets": list(presets.values()),
    })


async def api_history(request):
    return web.json_response({"history": list(hub.history)})


async def synthesize(session: aiohttp.ClientSession, text: str, voice_id: str) -> bytes:
    key = tts_key()
    if not key:
        raise web.HTTPServiceUnavailable(
            text=json.dumps({"ok": False, "error": "missing_tts_key",
                             "message": "未设置 VOLCENGINE_DOUBAO_TTS_API_KEY（环境变量或项目 .env）"}, ensure_ascii=False),
            content_type="application/json")
    headers = {"X-Api-Key": key, "X-Request-Id": str(uuid.uuid4()), "Content-Type": "application/json"}
    body = {"text": text, "model_id": "doubao-seed-tts-3.0", "language_code": "zh-CN-x-taiwan", "enable_subtitle": False}
    chunks = []
    timeout = aiohttp.ClientTimeout(total=60)
    async with session.post(TTS_URL.format(voice_id=voice_id), headers=headers, json=body, timeout=timeout) as resp:
        if resp.status != 200:
            detail = (await resp.text())[:500]
            log.error("TTS HTTP %s: %s", resp.status, detail)
            raise web.HTTPBadGateway(
                text=json.dumps({"ok": False, "error": "tts_http_error", "status": resp.status, "detail": detail},
                                ensure_ascii=False),
                content_type="application/json")
        buf = b""
        async for part in resp.content.iter_any():
            buf += part
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                _handle_tts_line(line, chunks)
        if buf.strip():
            _handle_tts_line(buf, chunks)
    if not chunks:
        raise web.HTTPBadGateway(
            text=json.dumps({"ok": False, "error": "tts_empty_audio"}, ensure_ascii=False),
            content_type="application/json")
    return b"".join(chunks)


def _handle_tts_line(line: bytes, chunks: list):
    line = line.strip()
    if not line:
        return
    if line.startswith(b"data:"):
        line = line[5:].strip()
    try:
        obj = json.loads(line)
    except Exception:
        return
    ev = obj.get("event")
    if ev == "audio" and obj.get("audio"):
        chunks.append(base64.b64decode(obj["audio"]))
    elif ev == "error" or obj.get("error"):
        msg = json.dumps(obj, ensure_ascii=False)[:500]
        log.error("TTS stream error: %s", msg)
        raise web.HTTPBadGateway(
            text=json.dumps({"ok": False, "error": "tts_stream_error", "detail": msg}, ensure_ascii=False),
            content_type="application/json")


def convert_to_wav(mp3: Path, wav: Path):
    ffmpeg = shutil.which("ffmpeg") or ("/opt/homebrew/bin/ffmpeg" if os.path.exists("/opt/homebrew/bin/ffmpeg") else None)
    if ffmpeg:
        r = subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-i", str(mp3), "-ac", "1", "-ar", "24000",
                            "-sample_fmt", "s16", "-fflags", "+bitexact", "-flags:a", "+bitexact", str(wav)],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and wav.exists() and wav.stat().st_size > 44:
            return "ffmpeg"
        log.warning("ffmpeg failed: %s", r.stderr.strip()[:300])
    afconvert = shutil.which("afconvert") or "/usr/bin/afconvert"
    if os.path.exists(afconvert):
        r = subprocess.run([afconvert, "-f", "WAVE", "-d", "LEI16@24000", "-c", "1", str(mp3), str(wav)],
                           capture_output=True, text=True, timeout=60)
        if r.returncode == 0 and wav.exists() and wav.stat().st_size > 44:
            return "afconvert"
        log.warning("afconvert failed: %s", r.stderr.strip()[:300])
    raise web.HTTPInternalServerError(
        text=json.dumps({"ok": False, "error": "wav_convert_failed"}, ensure_ascii=False),
        content_type="application/json")


async def api_speak(request):
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
    if not isinstance(data, dict):
        return web.json_response({"ok": False, "error": "invalid_json"}, status=400)
    action = str(data.get("action") or "idle").strip().lower()
    text = str(data.get("text") or "").strip()
    preset_req = str(data.get("preset") or "").strip() or None
    presets = load_presets()
    if preset_req and preset_req not in presets:
        return web.json_response({"ok": False, "error": "unknown_preset", "preset": preset_req,
                                  "presets": list(presets.keys())}, status=400)
    resolved, source = resolve_action(action, preset_req, presets)
    resolved = resolved or {}
    expression = str(data.get("expression") or resolved.get("expression") or "neutral").strip().lower()
    led = str(data.get("led") or resolved.get("led") or "#ffffff").strip()
    if not SAFE_LED.match(led):
        return web.json_response({"ok": False, "error": "invalid_led", "message": "led 需为 #RRGGBB"}, status=400)
    voice_id = str(data.get("voice_id") or default_voice()).strip()
    if not SAFE_VOICE.match(voice_id):
        return web.json_response({"ok": False, "error": "invalid_voice_id"}, status=400)
    if len(text) > 500:
        return web.json_response({"ok": False, "error": "text_too_long"}, status=400)

    clip_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    audio_url = mp3_url = None
    converter = None
    if text:
        session: aiohttp.ClientSession = request.app["http"]
        mp3_bytes = await synthesize(session, text, voice_id)
        AUDIO_DIR.mkdir(exist_ok=True)
        mp3 = AUDIO_DIR / f"{clip_id}.mp3"
        wav = AUDIO_DIR / f"{clip_id}.wav"
        mp3.write_bytes(mp3_bytes)
        converter = await asyncio.to_thread(convert_to_wav, mp3, wav)
        ip, _ = detect_lan_ips()
        audio_url = f"http://{ip}:{PORT}/audio/{clip_id}.wav"
        mp3_url = f"http://{ip}:{PORT}/audio/{clip_id}.mp3"

    cmd = {
        "event": "speak",
        "id": clip_id,
        "action": action,
        "expression": expression,
        "led": led,
        "text": text,
        "audio_url": audio_url,
        "mp3_url": mp3_url,
        "stackchan_count": len(hub.stackchan),
        "ts": time.time(),
    }
    hub.history.appendleft(cmd)
    await hub.to_stackchan(cmd)
    await hub.to_ui(cmd)
    log.info("speak id=%s action=%s source=%s text_len=%d stackchan=%d", clip_id, action, source, len(text),
             len(hub.stackchan))
    return web.json_response({"ok": True, **cmd, "converter": converter, "action_source": source,
                              "preset": preset_req})


async def audio(request):
    name = request.match_info["filename"]
    if not SAFE_NAME.match(name):
        raise web.HTTPNotFound()
    p = AUDIO_DIR / name
    if not p.is_file():
        raise web.HTTPNotFound()
    ctype = "audio/wav" if name.endswith(".wav") else "audio/mpeg"
    return web.FileResponse(p, headers={"Content-Type": ctype, "Cache-Control": "no-store",
                                        "Access-Control-Allow-Origin": "*"})


def _peer_ip(request):
    peer = request.transport.get_extra_info("peername") if request.transport else None
    return peer[0] if peer else "?"


async def ws_stackchan(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    ip = _peer_ip(request)
    hub.stackchan[ws] = {"ip": ip, "since": time.time()}
    log.info("stackchan connected from %s (total %d)", ip, len(hub.stackchan))
    await ws.send_str(json.dumps({"event": "hello", "role": "stackchan", "core_actions": CORE_ACTIONS,
                                  "default_preset": default_preset_name(),
                                  "presets": load_presets()}, ensure_ascii=False))
    await hub.to_ui({"event": "stackchan", "state": "connected", "ip": ip, "stackchan_count": len(hub.stackchan),
                     "stackchan_clients": hub.stackchan_list()})
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                obj = json.loads(msg.data)
            except Exception:
                continue
            ev = obj.get("event") or obj.get("type")
            if ev == "ping":
                await ws.send_str(json.dumps({"event": "pong", "ts": time.time()}))
            elif ev == "done":
                log.info("stackchan done id=%s from %s info=%s", obj.get("id"), ip, {k: v for k, v in obj.items() if k not in ("event", "id")})
                await hub.to_ui({"event": "done", "id": obj.get("id"), "from": ip})
            elif ev == "hello":
                log.info("stackchan hello from %s: %s", ip, obj)
                pass
            else:
                await hub.to_ui({"event": "stackchan_msg", "from": ip, "data": obj})
    finally:
        hub.stackchan.pop(ws, None)
        log.info("stackchan disconnected %s (total %d)", ip, len(hub.stackchan))
        await hub.to_ui({"event": "stackchan", "state": "disconnected", "ip": ip,
                         "stackchan_count": len(hub.stackchan), "stackchan_clients": hub.stackchan_list()})
    return ws


async def ws_ui(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    hub.ui.add(ws)
    await ws.send_str(json.dumps({"event": "status", **status_payload(hub)}, ensure_ascii=False))
    await ws.send_str(json.dumps({"event": "history", "history": list(hub.history)}, ensure_ascii=False))
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT:
                try:
                    obj = json.loads(msg.data)
                except Exception:
                    continue
                if obj.get("event") == "ping":
                    await ws.send_str(json.dumps({"event": "pong"}))
    finally:
        hub.ui.discard(ws)
    return ws


HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "content-length", "content-encoding", "host"}


async def mediamtx_proxy(request):
    """把 /live/<path> 转发到本机 MediaMTX WebRTC 端口，使播放页与控制台同源。"""
    tail = request.match_info.get("tail", "")
    url = f"{MEDIAMTX_HTTP}/{tail}"
    if request.query_string:
        url += "?" + request.query_string
    body = await request.read()
    headers = {k: v for k, v in request.headers.items() if k.lower() not in HOP and k.lower() != "accept-encoding"}
    session: aiohttp.ClientSession = request.app["http"]
    try:
        async with session.request(request.method, url, data=body if body else None, headers=headers,
                                   allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30)) as resp:
            out = {}
            for k, v in resp.headers.items():
                lk = k.lower()
                if lk in HOP:
                    continue
                if lk == "location":
                    # 把跳转/会话地址改写回 /live/ 前缀
                    v = re.sub(r"^https?://[^/]+", "", v)
                    if v.startswith("/") and not v.startswith("/live/"):
                        v = "/live" + v
                    elif not v.startswith("/") and not v.startswith("http"):
                        pass
                out[k] = v
            data = await resp.read()
            return web.Response(status=resp.status, body=data, headers=out)
    except aiohttp.ClientError as e:
        return web.Response(status=502, text=f"MediaMTX 不可用: {e}")


async def live_redirect(request):
    raise web.HTTPFound(f"/live/{stream_path()}/?muted=true&autoplay=true&controls=true")


async def on_startup(app):
    app["http"] = aiohttp.ClientSession(auto_decompress=True)
    AUDIO_DIR.mkdir(exist_ok=True)


async def on_cleanup(app):
    for ws in list(hub.stackchan) + list(hub.ui):
        await ws.close()
    await app["http"].close()


def make_app():
    load_dotenv()
    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    app.router.add_get("/", index)
    app.router.add_get("/api/status", api_status)
    app.router.add_get("/api/presets", api_presets)
    app.router.add_get("/api/history", api_history)
    app.router.add_post("/api/speak", api_speak)
    app.router.add_get("/audio/{filename}", audio)
    app.router.add_get("/ws/stackchan", ws_stackchan)
    app.router.add_get("/ws/ui", ws_ui)
    app.router.add_get("/live", live_redirect)
    app.router.add_route("*", "/live/{tail:.*}", mediamtx_proxy)
    app.router.add_static("/static/", STATIC_DIR)
    return app


if __name__ == "__main__":
    ip, ips = detect_lan_ips()
    log.info("console: http://%s:%d/  stream: rtmp://%s:1935/%s  preset=%s  (lan ips: %s)  tts_key=%s",
             ip, PORT, ip, stream_path(), default_preset_name(),
             ",".join(x["ip"] for x in ips), "set" if tts_key() else "unset")
    web.run_app(make_app(), host="0.0.0.0", port=PORT, print=None)

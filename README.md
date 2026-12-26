# Stack-chan Bridge

给多模态 AI（例如 ChatGPT 桌面版的 Skydive）接上**外置摄像头的眼睛和耳朵**，再给它一个 **Stack-chan 实体语音 / 形象身体**的通用桥接服务。

- 外置摄像头（DJI Action、手机、USB 摄像头 + ffmpeg 等）通过 **RTMP** 推到 Mac 上的 [MediaMTX](https://github.com/bluenviron/mediamtx)。
- 控制台网页以低延迟 WebRTC 播放这路画面和声音，多模态 AI 可以直接“看”和“听”。
- 在控制台点动作、填台词，或由 AI / 脚本调用 HTTP 接口，服务用**火山引擎豆包 Seed-TTS 3.0**（默认台湾女声「湾湾小何」）合成语音，再通过 WebSocket 把「说什么 + 表情 + 灯色 + 音频地址」推给 Stack-chan 表演。
- 场景（通用助手、德州扑克……）全部放在 `presets/*.json`，核心代码与具体场景无关。

## 架构

```
摄像头 / 手机 ──RTMP──▶ MediaMTX (:1935)
                           │ WebRTC (:8889)
                           ▼
                 控制台网页 /  ──同源代理 /live/*──▶ 多模态 AI 观看
                           │
        浏览器 / AI / 脚本 ──POST /api/speak──▶ server.py (:8080)
                                                  │ 豆包 TTS → audio_cache/<id>.mp3 + <id>.wav (24kHz 单声道 16-bit)
                                                  ▼
                                   WebSocket /ws/stackchan ──▶ Stack-chan（表情 / 灯效 / 播放语音）
```

```
stackchan-bridge/
├── server.py          # 通用核心：HTTP API、TTS、WebSocket、/live 代理、预设加载
├── static/index.html  # 控制台网页（含场景预设下拉框）
├── presets/           # 场景预设
│   ├── default.json   # 通用 AI 桌面伙伴
│   └── poker.json     # 德州扑克示例
├── mediamtx.yml       # MediaMTX 配置（RTMP 收流 + WebRTC 播放，all_others 允许任意路径）
├── firmware/          # CoreS3 极简接收端固件（PlatformIO，见 firmware/README.md）
├── start.sh / stop.sh
└── .env.example
```

## 快速开始

依赖：macOS（用 `afconvert` 转 WAV，没有时回退 `ffmpeg`）、Python 3、`brew install mediamtx`。

```bash
git clone https://github.com/hellosa/stackchan-bridge.git
cd stackchan-bridge
cp .env.example .env
# 编辑 .env，填入 VOLCENGINE_DOUBAO_TTS_API_KEY=...
./start.sh -d     # 后台启动 MediaMTX + server.py，日志在 logs/
./stop.sh         # 停止
```

前台运行用 `./start.sh`，Ctrl+C 一起停。首次启动会自动创建 `.venv` 并安装 `aiohttp`。

`/api/status` 里的 `has_tts_key` 为 true 表示已读到 Key。Key 只从环境变量或 `.env` 读取，`.env` 已被 `.gitignore` 忽略。

## 地址

把 `<MacIP>` 换成 Mac 的局域网 IP，可用 `curl -s localhost:8080/api/status` 查看 `lan_ip`。`<stream_path>` 默认为 `cam`。

| 用途 | 地址 |
|---|---|
| 控制台网页 | http://<MacIP>:8080/ |
| 摄像头 RTMP 推流 | rtmp://<MacIP>:1935/<stream_path> |
| 摄像头 RTSP 推流 | rtsp://<MacIP>:8554/<stream_path>（需在 `mediamtx.yml` 中设 `rtsp: true`） |
| 视频直接观看（WebRTC） | http://<MacIP>:8889/<stream_path>/?muted=false |
| 视频同源代理 | http://<MacIP>:8080/live/<stream_path>/?muted=false |
| Stack-chan WebSocket | ws://<MacIP>:8080/ws/stackchan |
| 状态接口 | http://<MacIP>:8080/api/status |

MediaMTX 的 `paths` 使用 `all_others`，所以任意 `STREAM_PATH` 都可以推流和播放。

注意：MediaMTX 播放页默认静音，要听现场声音请加 `?muted=false`。控制台里的视频通过 `/live/` 同源代理嵌入，已默认带声音，并支持手动静音和发声时自动防回声静音。

## 配置（.env 或环境变量）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `VOLCENGINE_DOUBAO_TTS_API_KEY` | 无 | 豆包语音 API Key，合成语音必需 |
| `STACKCHAN_PORT` | `8080` | 桥接服务端口 |
| `STREAM_PATH` | `cam` | MediaMTX 推流路径 |
| `PRESET` | `default` | 控制台初始场景预设；解析动作时的优先预设 |
| `VOICE_ID` | `multi_female_xiaohe_taiwan_v3_uranus_bigtts` | 默认 TTS 音色 |

## 场景预设 presets/*.json

```json
{
  "id": "default",
  "name": "通用助手",
  "description": "通用 AI 桌面伙伴",
  "actions": {
    "greet": { "label": "打招呼", "expression": "happy", "led": "#22c55e" }
  },
  "quick_phrases": [
    { "text": "你好呀，今天过得怎么样？", "action": "greet" }
  ]
}
```

- 文件名（不含 `.json`）就是预设 id，只能包含字母、数字、`_`、`-`。
- `actions`：动作名 → 显示文字 `label`、表情 `expression`、灯色 `led`（`#RRGGBB`）。
- `quick_phrases`：控制台的常用台词按钮，`action` 可省略。
- 新增或修改预设后**不用重启**，控制台每 10 秒自动重新读取，也可以点预设旁边的 ↻。
- 内置 `presets/default.json`（通用助手）和示例 `presets/poker.json`（德州扑克：思考 / 过牌 / 跟注 / 加注 / 全下 / 弃牌）。

核心动作（不依赖任何预设）`core_actions`：

| 动作 | 表情 | 灯色 |
|---|---|---|
| `idle` | neutral | #ffffff |
| `neutral` | neutral | #ffffff |
| `thinking` | thinking | #3b82f6 |
| `happy` | happy | #22c55e |
| `confident` | confident | #ff3300 |
| `excited` | excited | #f59e0b |
| `sad` | sad | #64748b |
| `surprised` | surprised | #a855f7 |

## 接口

### GET /api/status
返回服务状态、局域网 IP、`stream_path`、`rtmp_url`、`webrtc_url`、`live_url`、Stack-chan 连接数、`has_tts_key`、`default_preset`、`presets` 摘要和 `core_actions`。

### GET /api/presets
```json
{ "ok": true, "default_preset": "default", "core_actions": { "...": {} }, "presets": [ { "id": "default", "name": "通用助手", "actions": {}, "quick_phrases": [] } ] }
```

### POST /api/speak
```json
{ "text": "你好，我是 Stack-chan。", "action": "happy" }
```
```json
{ "preset": "poker", "action": "raise", "text": "加注！", "expression": "confident", "led": "#ff3300", "voice_id": "multi_female_xiaohe_taiwan_v3_uranus_bigtts" }
```
- `action`：默认 `idle`。解析顺序：请求里的 `preset` → `PRESET` 指定的默认预设 → 其他预设 → 核心动作。都找不到时表情为 `neutral`、灯色 `#ffffff`。
- `preset`：可选，指定在哪个预设里查找 `action`。
- `expression`、`led`：可选，显式指定时覆盖动作解析结果，AI 或脚本可以自由驱动任意表情和灯色。
- `text` 可为空：只做动作，不合成语音；最长 500 字。
- `voice_id` 可省略。
- 生成 `audio_cache/<id>.mp3`，并转成 24kHz 单声道 16-bit `audio_cache/<id>.wav`。

### GET /audio/<id>.wav 或 /audio/<id>.mp3
下载合成的音频。

## WebSocket 协议

### Stack-chan：/ws/stackchan
连接成功后服务端发送 `hello`，包含 `core_actions`、`default_preset` 和全部 `presets`。

每次发声 / 动作，Stack-chan 收到：
```json
{ "event": "speak", "id": "20261226-140000-abc123", "action": "happy", "expression": "happy", "led": "#22c55e", "text": "你好，我是 Stack-chan。", "audio_url": "http://<MacIP>:8080/audio/<id>.wav", "mp3_url": "http://<MacIP>:8080/audio/<id>.mp3" }
```
`audio_url` 在只做动作时为 `null`。

Stack-chan 回传：
- 播完：`{"event": "done", "id": "<id>"}` → 转发给控制台，解除防回声静音
- 心跳：`{"event": "ping"}` → 回复 `{"event": "pong"}`（服务端也有 WebSocket ping/pong）

### 控制台：/ws/ui
推送 `status`、`history`、`speak`、`done`、`stackchan` 上下线事件，用于实时刷新界面和防回声静音。

## 控制台说明
- 顶部：「场景预设」下拉框（选择会记在浏览器 localStorage，否则使用服务端 `default_preset`）和推流地址。
- 左侧：实时视频；「刷新视频」「手动静音」「发声时自动防回声静音」。
- 右侧：Stack-chan 在线状态、豆包 Key 状态、当前预设、本机试听开关（Stack-chan 离线时默认由网页播放语音）、当前预设的动作按钮和常用台词、台词输入框（回车发送）、最近发送记录。
## Stack-chan 固件

`firmware/` 是 CoreS3 极简接收端：连上 `/ws/stackchan`，收到 `speak` 后换表情、亮灯、动舵机并播放 `audio_url` 的 WAV，播完回 `done`。编译、配置和刷写见 [firmware/README.md](firmware/README.md)。

## Roadmap

- [x] **Phase 1：通用桥接原型（当前版本）**
  - 外置摄像头 RTMP/RTSP → MediaMTX → 局域网 WebRTC 预览页（支持喂给 Skydive 等多模态 AI）
  - Doubao Seed-TTS 3.0 整句合成 + WAV 转换 + Stack-chan WebSocket 播报与防回声自动静音
  - 场景预设化（`presets/*.json`），支持动态切换
- [ ] **Phase 2：真正全双工实时语音对话（随时打断）**
  - **硬件回声消除（AEC）**：音频收发收回 Stack-chan 本体（CoreS3 内置 ES7210 双麦 + AW88298 功放，运行 ESP-AFE 回声消除），解决异机收放音无法实时打断的声学瓶颈
  - **全双工实时音频流**：接入实时语音大模型（如豆包实时语音大模型 / OpenAI Realtime API），WebSocket/WebRTC 双向流式传输，支持自然插嘴打断
  - **视听解耦**：外置高清摄像头（DJI / Tapo 等）专注持续向多模态模型提供清晰画面帧，Stack-chan 专注实时全双工语音与拟人动作表达
  - **参考实现**：[`openai/openai-live-esp32`](https://github.com/openai/openai-live-esp32)（内置 [`examples/stackchan`](https://github.com/openai/openai-live-esp32/tree/main/examples/stackchan)，已跑通 ESP32-S3 + `libpeer` WebRTC/Opus 双向流及 StackChan 底座舵机/RGB 驱动，可直接复用其传输与硬件控制思路，同时注意补齐 ESP-AFE 回声消除并保留出厂 NVS 舵机零点校准）

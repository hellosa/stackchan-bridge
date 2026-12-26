# Stack-chan Bridge（通用音视频 + 语音动作桥接，内置德州预设）牌局 · Mac mini 桥接服务

牌桌画面/声音 → MediaMTX → 控制台网页（给 Skydive 看）→ 点动作/填台词 → 豆包「小何 3.0」合成语音 → 推给 Stack-chan 表演。

## 启动 / 停止

```bash
cd ~/Developers/stackchan-bridge
./start.sh -d     # 后台启动 MediaMTX + server.py，日志在 logs/
./stop.sh         # 停止
```

前台运行用 `./start.sh`，Ctrl+C 一起停。

## 地址（把 <MacIP> 换成 Mac mini 局域网 IP，可用 `curl -s localhost:8080/api/status` 查看 `lan_ip`）

| 用途 | 地址 |
|---|---|
| Skydive 控制台网页 | http://<MacIP>:8080/ |
| DJI Action（DJI Mimo RTMP 直播）推流 | rtmp://<MacIP>:1935/table |
| 牌桌视频直接观看（WebRTC） | http://<MacIP>:8889/table/?muted=false |
| Stack-chan WebSocket | ws://<MacIP>:8080/ws/stackchan |
| 状态接口 | http://<MacIP>:8080/api/status |

注意：MediaMTX 播放页默认静音，要听牌桌声音请加 `?muted=false`。控制台里的视频通过 `/live/` 同源代理嵌入，已默认带声音，并支持静音/防回声。

## 豆包 API Key

服务从环境变量 `VOLCENGINE_DOUBAO_TTS_API_KEY` 读取；没有时读取项目目录下的 `.env`：

```bash
cp .env.example .env
# 编辑 .env，填入 VOLCENGINE_DOUBAO_TTS_API_KEY=...
./stop.sh && ./start.sh -d
```

`/api/status` 里的 `has_tts_key` 为 true 表示已读到。

## 接口

### POST /api/speak
```json
{ "action": "raise", "text": "加注！", "expression": "confident", "led": "#ff3300", "voice_id": "multi_female_xiaohe_taiwan_v3_uranus_bigtts" }
```
- `action`：think / check / call / raise / allin / fold（决定默认表情和灯色）
- `text` 可为空：只做动作，不合成语音
- `expression`、`led`、`voice_id` 可省略
- 生成 `audio_cache/<id>.mp3`，并用 `afconvert` 转成 24kHz 单声道 16-bit `audio_cache/<id>.wav`

### Stack-chan 收到的 WebSocket 指令
```json
{ "event": "speak", "id": "20261226-140000-abc123", "action": "raise", "expression": "confident", "led": "#ff3300", "text": "加注！", "audio_url": "http://<MacIP>:8080/audio/<id>.wav", "mp3_url": "http://<MacIP>:8080/audio/<id>.mp3" }
```

### Stack-chan 回传
- 播完：`{"event": "done", "id": "<id>"}` → 转发给控制台，解除防回声静音
- 心跳：`{"event": "ping"}` → 回复 `{"event": "pong"}`（服务端也有 WebSocket ping/pong）

## 控制台说明
- 左侧：牌桌视频；「刷新视频」「手动静音」「发声时自动防回声静音」
- 右侧：Stack-chan 在线状态、豆包 Key 状态、本机试听开关（Stack-chan 离线时默认由网页播放语音）、6 个动作按钮、常用台词、台词输入框（回车发送）、最近发送记录

// Stack-chan Bridge — CoreS3 极简接收端固件
//
// 连接 stackchan-bridge 的 ws://<BRIDGE_HOST>:<BRIDGE_PORT>/ws/stackchan，
// 收到 {"event":"speak", ...} 后：切换表情、设置 12 颗 RGB 灯、做一个轻柔的舵机动作，
// 下载 audio_url 指向的 WAV 并播放，播完（或被打断）回 {"event":"done","id":...}。
//
// 协议见仓库根目录 README.md「WebSocket 协议 / Stack-chan」。

#include <Arduino.h>
#include <HTTPClient.h>
#include <M5StackChan.h>
#include <WebSocketsClient.h>
#include <WiFi.h>
#include <ArduinoJson.h>

#if __has_include("config.h")
#include "config.h"
#else
#include "config.example.h"
#endif

#ifndef SPEAKER_VOLUME
#define SPEAKER_VOLUME 200
#endif
#ifndef ENABLE_SERVOS
#define ENABLE_SERVOS true
#endif
#ifndef BRIDGE_WS_PATH
#define BRIDGE_WS_PATH "/ws/stackchan"
#endif

static const char* FW_NAME = "stackchan-bridge-receiver";
static const char* FW_VERSION = "0.1.0";

// 单段音频上限（PSRAM）。24kHz 16-bit 单声道约 48KB/s，2MB 约 43 秒。
static const size_t MAX_AUDIO_BYTES = 2 * 1024 * 1024;

// 舵机角度单位：10 = 1°。StackChan-BSP 限制：Yaw -1280~1280，Pitch 0~900（0 低头，900 抬头）。
static const int YAW_MIN = -1280, YAW_MAX = 1280;
static const int PITCH_MIN = 0, PITCH_MAX = 900;
static const int HOME_YAW = 0;
static const int HOME_PITCH = 350;  // 平视略偏下，自然的待机姿态
static const int SERVO_SPEED = 220; // 0~1000，越小越慢越轻柔

// ---------------------------------------------------------------------------
// 状态
// ---------------------------------------------------------------------------

enum class Expr { Neutral, Thinking, Happy, Confident, Excited, Sad, Surprised };

static WebSocketsClient ws;
static bool wsConnected = false;
static bool wsStarted = false;

static Expr currentExpr = Expr::Neutral;
static bool speaking = false;       // 正在播放音频
static bool stopRequested = false;  // 触摸或 stop 指令请求打断
static String currentId;
static uint32_t mouthTick = 0;
static bool mouthOpen = false;
static bool faceDirty = true;
static bool statusDirty = true;

static uint32_t lastWifiAttempt = 0;
static uint32_t lastStatusDraw = 0;
static bool handlingSpeak = false;
static String pendingSpeak;  // 播放中收到的新 speak，当前这段结束后再处理

// 舵机手势：动作开始后一小段时间回到待机姿态
static bool gestureActive = false;
static uint32_t gestureStart = 0;
static const uint32_t GESTURE_RETURN_MS = 1800;

// ---------------------------------------------------------------------------
// 表情
// ---------------------------------------------------------------------------

static Expr parseExpr(const char* name)
{
    if (!name) return Expr::Neutral;
    String s(name);
    s.toLowerCase();
    if (s == "thinking") return Expr::Thinking;
    if (s == "happy") return Expr::Happy;
    if (s == "confident") return Expr::Confident;
    if (s == "excited") return Expr::Excited;
    if (s == "sad") return Expr::Sad;
    if (s == "surprised") return Expr::Surprised;
    return Expr::Neutral;  // neutral / idle / 未知
}

// 在 320x240 屏幕上画一张简洁的 Stack-chan 脸
static void drawFace()
{
    auto& d = M5StackChan.Display();
    const int W = d.width();
    const uint16_t bg = TFT_BLACK;
    const uint16_t fg = TFT_WHITE;
    const uint16_t blush = d.color565(255, 120, 150);

    d.fillRect(0, 20, W, d.height() - 20, bg);

    const int eyeY = 100;
    const int lx = W / 2 - 62;
    const int rx = W / 2 + 62;
    const int mouthY = 168;

    switch (currentExpr) {
        case Expr::Happy:
            // 弯弯的笑眼
            for (int t = 0; t < 4; t++) {
                d.drawArc(lx, eyeY + 8 + t, 22, 18, 200, 340, fg);
                d.drawArc(rx, eyeY + 8 + t, 22, 18, 200, 340, fg);
            }
            d.fillCircle(lx - 34, eyeY + 34, 9, blush);
            d.fillCircle(rx + 34, eyeY + 34, 9, blush);
            break;
        case Expr::Confident:
            // 半眯眼
            d.fillRoundRect(lx - 22, eyeY - 6, 44, 14, 6, fg);
            d.fillRoundRect(rx - 22, eyeY - 6, 44, 14, 6, fg);
            break;
        case Expr::Excited:
            d.fillCircle(lx, eyeY, 26, fg);
            d.fillCircle(rx, eyeY, 26, fg);
            d.fillCircle(lx + 7, eyeY - 8, 8, bg);
            d.fillCircle(rx + 7, eyeY - 8, 8, bg);
            break;
        case Expr::Sad:
            d.fillCircle(lx, eyeY + 4, 18, fg);
            d.fillCircle(rx, eyeY + 4, 18, fg);
            // 下垂的眉
            d.fillTriangle(lx - 26, eyeY - 30, lx + 24, eyeY - 18, lx + 24, eyeY - 12, fg);
            d.fillTriangle(rx + 26, eyeY - 30, rx - 24, eyeY - 18, rx - 24, eyeY - 12, fg);
            break;
        case Expr::Surprised:
            d.drawCircle(lx, eyeY, 24, fg);
            d.drawCircle(lx, eyeY, 23, fg);
            d.drawCircle(rx, eyeY, 24, fg);
            d.drawCircle(rx, eyeY, 23, fg);
            d.fillCircle(lx, eyeY, 10, fg);
            d.fillCircle(rx, eyeY, 10, fg);
            break;
        case Expr::Thinking:
            // 眼睛往上看
            d.fillCircle(lx, eyeY, 18, fg);
            d.fillCircle(rx, eyeY, 18, fg);
            d.fillCircle(lx + 6, eyeY - 8, 7, bg);
            d.fillCircle(rx + 6, eyeY - 8, 7, bg);
            break;
        default:
            d.fillCircle(lx, eyeY, 18, fg);
            d.fillCircle(rx, eyeY, 18, fg);
            break;
    }

    // 嘴：说话时开合
    if (speaking && mouthOpen) {
        d.fillEllipse(W / 2, mouthY, 20, 16, fg);
        return;
    }
    switch (currentExpr) {
        case Expr::Happy:
        case Expr::Excited:
            for (int t = 0; t < 4; t++) d.drawArc(W / 2, mouthY - 10 + t, 30, 26, 20, 160, fg);
            break;
        case Expr::Sad:
            for (int t = 0; t < 4; t++) d.drawArc(W / 2, mouthY + 16 + t, 26, 22, 200, 340, fg);
            break;
        case Expr::Surprised:
            d.fillCircle(W / 2, mouthY, 13, fg);
            d.fillCircle(W / 2, mouthY, 8, bg);
            break;
        case Expr::Confident:  // 一侧上扬的嘴角
            d.fillRoundRect(W / 2 - 22, mouthY - 3, 40, 6, 3, fg);
            d.fillTriangle(W / 2 + 14, mouthY + 2, W / 2 + 30, mouthY - 12, W / 2 + 26, mouthY + 3, fg);
            break;
        case Expr::Thinking:
            d.fillRoundRect(W / 2 - 4, mouthY - 3, 26, 6, 3, fg);
            break;
        default:
            d.fillRoundRect(W / 2 - 20, mouthY - 3, 40, 6, 3, fg);
            break;
    }
}

static void drawStatus()
{
    auto& d = M5StackChan.Display();
    d.fillRect(0, 0, d.width(), 18, d.color565(24, 24, 32));
    d.setTextSize(1);
    d.setTextDatum(middle_left);
    d.setTextColor(WiFi.status() == WL_CONNECTED ? TFT_GREEN : TFT_ORANGE, d.color565(24, 24, 32));
    String left = WiFi.status() == WL_CONNECTED ? ("WiFi " + WiFi.localIP().toString()) : String("WiFi ...");
    d.drawString(left, 6, 9);
    d.setTextDatum(middle_right);
    d.setTextColor(wsConnected ? TFT_GREEN : TFT_ORANGE, d.color565(24, 24, 32));
    d.drawString(wsConnected ? "Bridge OK" : "Bridge ...", d.width() - 6, 9);
    d.setTextDatum(top_left);
}

// ---------------------------------------------------------------------------
// 灯效与舵机
// ---------------------------------------------------------------------------

static bool parseHexColor(const char* s, uint8_t& r, uint8_t& g, uint8_t& b)
{
    if (!s) return false;
    if (s[0] == '#') s++;
    if (strlen(s) != 6) return false;
    char* end = nullptr;
    long v = strtol(s, &end, 16);
    if (!end || *end != '\0') return false;
    r = (v >> 16) & 0xFF;
    g = (v >> 8) & 0xFF;
    b = v & 0xFF;
    return true;
}

static void setAllLeds(uint8_t r, uint8_t g, uint8_t b)
{
    for (int i = 0; i < 12; i++) M5StackChan.setRgbColor(i, r, g, b);
    M5StackChan.refreshRgb();
}

static int clampi(int v, int lo, int hi) { return v < lo ? lo : (v > hi ? hi : v); }

static void moveHead(int yaw, int pitch, int speed = SERVO_SPEED)
{
    if (!ENABLE_SERVOS) return;
    M5StackChan.Motion.move(clampi(yaw, YAW_MIN, YAW_MAX), clampi(pitch, PITCH_MIN, PITCH_MAX), speed);
}

// 按表情做一个小幅、安全的动作
static void gestureFor(Expr e)
{
    if (!ENABLE_SERVOS) return;
    switch (e) {
        case Expr::Happy:     moveHead(0, HOME_PITCH + 80); break;     // 轻轻抬头
        case Expr::Thinking:  moveHead(220, HOME_PITCH + 120); break;  // 歪头思考
        case Expr::Confident: moveHead(-120, HOME_PITCH + 150); break; // 微微扬头
        case Expr::Excited:   moveHead(0, HOME_PITCH + 180); break;
        case Expr::Sad:       moveHead(0, HOME_PITCH - 180); break;    // 低头
        case Expr::Surprised: moveHead(0, HOME_PITCH + 200); break;
        default:              moveHead(HOME_YAW, HOME_PITCH); break;
    }
    gestureActive = (e != Expr::Neutral);
    gestureStart = millis();
}

// ---------------------------------------------------------------------------
// WebSocket 发送
// ---------------------------------------------------------------------------

static void sendJson(JsonDocument& doc)
{
    if (!wsConnected) return;
    String out;
    serializeJson(doc, out);
    ws.sendTXT(out);
}

static void sendDone(const String& id, bool stopped, const String& err = "", size_t audioLen = 0)
{
    JsonDocument doc;
    doc["event"] = "done";
    doc["id"] = id;
    if (stopped) doc["stopped"] = true;
    if (err.length()) doc["error"] = err;
    if (audioLen > 0) doc["audio_len"] = (unsigned long)audioLen;
    sendJson(doc);
}

static void sendHello()
{
    JsonDocument doc;
    doc["event"] = "hello";
    doc["device"] = "M5StackChan";
    doc["firmware"] = FW_NAME;
    doc["version"] = FW_VERSION;
    doc["psram"] = (unsigned long)ESP.getPsramSize();
    doc["free_psram"] = (unsigned long)ESP.getFreePsram();
    doc["free_heap"] = (unsigned long)ESP.getFreeHeap();
    sendJson(doc);
}

// ---------------------------------------------------------------------------
// 音频
// ---------------------------------------------------------------------------

// 相对路径（如 /audio/xxx.wav）补全为 http://<BRIDGE_HOST>:<BRIDGE_PORT>/...
static String resolveUrl(const String& url)
{
    if (url.startsWith("http://") || url.startsWith("https://")) return url;
    String base = String("http://") + BRIDGE_HOST + ":" + String(BRIDGE_PORT);
    if (url.startsWith("/")) return base + url;
    return base + "/" + url;
}

// 下载 WAV 到 PSRAM（无 PSRAM 时回退到普通 heap）。成功返回缓冲区，失败写入 errOut。
static uint8_t* downloadWav(const String& url, size_t& outLen, String& errOut)
{
    outLen = 0;
    errOut = "";
    HTTPClient http;
    http.useHTTP10(true);
    http.setTimeout(8000);
    if (!http.begin(url)) {
        errOut = "bad_url";
        Serial.println("[audio] bad url");
        return nullptr;
    }
    int code = http.GET();
    if (code != HTTP_CODE_OK) {
        errOut = String("http_") + code;
        Serial.printf("[audio] HTTP %d\n", code);
        http.end();
        return nullptr;
    }
    int declared = http.getSize();
    if (declared > (int)MAX_AUDIO_BYTES) {
        errOut = String("too_large_") + declared;
        Serial.printf("[audio] too large: %d\n", declared);
        http.end();
        return nullptr;
    }
    size_t cap = declared > 0 ? (size_t)declared : (256 * 1024);
    uint8_t* buf = (uint8_t*)ps_malloc(cap);
    if (!buf) buf = (uint8_t*)malloc(cap);
    if (!buf) {
        errOut = String("oom_cap_") + (unsigned long)cap + "_psram_" + (unsigned long)ESP.getFreePsram() + "_heap_" + (unsigned long)ESP.getFreeHeap();
        Serial.println("[audio] " + errOut);
        http.end();
        return nullptr;
    }

    WiFiClient* stream = http.getStreamPtr();
    size_t len = 0;
    uint32_t lastData = millis();
    while ((http.connected() || stream->available() > 0) && (declared < 0 || len < (size_t)declared)) {
        int avail = stream->available();
        if (avail > 0) {
            size_t toRead = (size_t)avail;
            if (len + toRead > cap) toRead = cap - len;
            if (toRead == 0) break;
            int n = stream->readBytes(buf + len, toRead);
            if (n > 0) {
                len += (size_t)n;
                lastData = millis();
            }
        } else {
            if (!http.connected()) break;
            if (millis() - lastData > 8000) { errOut = "timeout"; break; }
            M5StackChan.update();
            ws.loop();
            delay(2);
        }
        if (stopRequested) break;
    }
    http.end();

    if (stopRequested) {
        errOut = "stopped";
        free(buf);
        return nullptr;
    }
    if (len < 44 || memcmp(buf, "RIFF", 4) != 0) {
        errOut = String("bad_wav_len_") + (unsigned long)len + "_decl_" + declared;
        Serial.printf("[audio] %s\n", errOut.c_str());
        free(buf);
        return nullptr;
    }
    outLen = len;
    return buf;
}

// ---------------------------------------------------------------------------
// 指令处理
// ---------------------------------------------------------------------------

static void finishSpeaking(uint8_t* audio, bool stopped, const String& err = "", size_t audioLen = 0)
{
    if (audio) free(audio);
    speaking = false;
    mouthOpen = false;
    sendDone(currentId, stopped, err, audioLen);
    currentExpr = Expr::Neutral;
    setAllLeds(0, 0, 0);
    moveHead(HOME_YAW, HOME_PITCH);
    gestureActive = false;
    faceDirty = true;
    currentId = "";
}

static void handleSpeak(JsonDocument& doc)
{
    handlingSpeak = true;
    if (speaking) M5.Speaker.stop();

    const char* id = doc["id"] | "";
    const char* action = doc["action"] | "";
    const char* expression = doc["expression"] | action;
    const char* led = doc["led"] | "#ffffff";
    currentId = id;
    stopRequested = false;

    currentExpr = parseExpr(expression && *expression ? expression : action);
    drawFace();
    faceDirty = false;

    uint8_t r, g, b;
    if (parseHexColor(led, r, g, b)) setAllLeds(r, g, b);
    gestureFor(currentExpr);

    // audio_url 为 null 表示只做动作
    String url;
    if (doc["audio_url"].is<const char*>()) url = doc["audio_url"].as<const char*>();
    else if (doc["audio_wav_url"].is<const char*>()) url = doc["audio_wav_url"].as<const char*>();

    uint8_t* audio = nullptr;
    size_t audioLen = 0;
    String err;
    if (url.length() && !stopRequested) {
        audio = downloadWav(resolveUrl(url), audioLen, err);
    }

    bool stopped = stopRequested;
    if (audio && !stopped) {
        speaking = true;
        mouthOpen = true;
        mouthTick = millis();
        drawFace();
        (void)M5.Touch.getDetail().wasClicked();
        bool ok = M5.Speaker.playWav(audio, audioLen);
        if (!ok) {
            err = "playWav_false";
        } else {
            uint32_t started = millis();
            while (!M5.Speaker.isPlaying() && millis() - started < 500) {
                M5StackChan.update();
                ws.loop();
                delay(2);
            }
            if (!M5.Speaker.isPlaying()) err = "not_playing";
            while (M5.Speaker.isPlaying()) {
                M5StackChan.update();
                ws.loop();
                if (stopRequested || M5.Touch.getDetail().wasClicked()) {
                    M5.Speaker.stop();
                    stopped = true;
                    break;
                }
                if (millis() - mouthTick > 140) {
                    mouthTick = millis();
                    mouthOpen = !mouthOpen;
                    drawFace();
                }
                delay(5);
            }
        }
    } else if (!stopped && !url.length()) {
        // 纯动作指令：保持表情、LED 与舵机姿态 1.5 秒再归位
        uint32_t t0 = millis();
        while (millis() - t0 < 1500) {
            M5StackChan.update();
            ws.loop();
            if (stopRequested) { stopped = true; break; }
            delay(10);
        }
    }
    finishSpeaking(audio, stopped, err, audioLen);
    handlingSpeak = false;

    if (pendingSpeak.length()) {
        String next = pendingSpeak;
        pendingSpeak = "";
        JsonDocument nd;
        if (!deserializeJson(nd, next)) handleSpeak(nd);
    }
}

static void onWsEvent(WStype_t type, uint8_t* payload, size_t length)
{
    switch (type) {
        case WStype_CONNECTED:
            wsConnected = true;
            statusDirty = true;
            Serial.println("[ws] connected");
            sendHello();
            break;
        case WStype_DISCONNECTED:
            if (wsConnected) Serial.println("[ws] disconnected");
            wsConnected = false;
            statusDirty = true;
            break;
        case WStype_TEXT: {
            JsonDocument doc;
            if (deserializeJson(doc, payload, length)) return;
            const char* ev = doc["event"] | (doc["type"] | (doc["cmd"] | ""));
            if (!strcmp(ev, "speak")) {
                if (handlingSpeak) {
                    // 正在播放：打断当前这段，播完收尾后再执行新指令
                    pendingSpeak = "";
                    pendingSpeak.concat((const char*)payload, (unsigned int)length);
                    stopRequested = true;
                    M5.Speaker.stop();
                } else {
                    handleSpeak(doc);
                }
            } else if (!strcmp(ev, "stop")) {
                stopRequested = true;
                M5.Speaker.stop();
            } else if (!strcmp(ev, "ping")) {
                JsonDocument pong;
                pong["event"] = "pong";
                sendJson(pong);
            } else if (!strcmp(ev, "pong") || !strcmp(ev, "hello")) {
                // 服务端连接后会发 hello；应用层 pong 无需处理
            }
            break;
        }
        default:
            break;
    }
}

// ---------------------------------------------------------------------------
// Wi-Fi
// ---------------------------------------------------------------------------

static void wifiTick()
{
    if (WiFi.status() == WL_CONNECTED) {
        if (!wsStarted) {
            Serial.printf("[wifi] connected, ip=%s\n", WiFi.localIP().toString().c_str());
            ws.begin(BRIDGE_HOST, BRIDGE_PORT, BRIDGE_WS_PATH);
            ws.onEvent(onWsEvent);
            ws.setReconnectInterval(3000);
            ws.enableHeartbeat(15000, 3000, 2);
            wsStarted = true;
            statusDirty = true;
        }
        return;
    }
    if (millis() - lastWifiAttempt > 10000 || lastWifiAttempt == 0) {
        lastWifiAttempt = millis();
        Serial.println("[wifi] connecting...");
        WiFi.disconnect();
        WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
        statusDirty = true;
    }
}

// ---------------------------------------------------------------------------

void setup()
{
    Serial.begin(115200);
    M5StackChan.begin();

    auto& d = M5StackChan.Display();
    d.fillScreen(TFT_BLACK);

    M5.Speaker.begin();
    M5.Speaker.setVolume(SPEAKER_VOLUME);

    if (ENABLE_SERVOS) {
        M5StackChan.setServoPowerEnabled(true);
        delay(100);
        moveHead(HOME_YAW, HOME_PITCH, 150);
    } else {
        M5StackChan.setServoPowerEnabled(false);
    }
    setAllLeds(0, 0, 0);

    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.setAutoReconnect(true);

    drawFace();
    drawStatus();
    faceDirty = statusDirty = false;
}

void loop()
{
    M5StackChan.update();
    wifiTick();
    if (wsStarted) ws.loop();

    // 待机时点屏幕 / 摸头：不做事，只清掉事件（播放中的打断在 handleSpeak 里处理）
    (void)M5StackChan.TouchSensor.wasPressed();

    // 手势结束后回到待机姿态
    if (gestureActive && !speaking && millis() - gestureStart > GESTURE_RETURN_MS) {
        gestureActive = false;
        moveHead(HOME_YAW, HOME_PITCH);
    }

    if (faceDirty) {
        drawFace();
        faceDirty = false;
    }
    if (statusDirty || millis() - lastStatusDraw > 2000) {
        lastStatusDraw = millis();
        statusDirty = false;
        drawStatus();
    }
    delay(2);
}

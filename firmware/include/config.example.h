// 复制本文件为 config.h，填入你自己的 Wi-Fi 和桥接服务地址。
// config.h 已被 .gitignore 忽略，不会提交到仓库。
// 如果没有 config.h，固件会直接使用本模板编译（此时连不上 Wi-Fi，仅用于验证编译）。
#pragma once

// Wi-Fi（2.4GHz）
#define WIFI_SSID "YOUR_WIFI_SSID"
#define WIFI_PASSWORD "YOUR_WIFI_PASSWORD"

// 运行 stackchan-bridge 的电脑局域网 IP 和端口
#define BRIDGE_HOST "192.168.1.100"
#define BRIDGE_PORT 8080
#define BRIDGE_WS_PATH "/ws/stackchan"

// 扬声器音量 0-255
#define SPEAKER_VOLUME 200

// 是否允许舵机动作（false 时只做表情和灯效）
#define ENABLE_SERVOS true

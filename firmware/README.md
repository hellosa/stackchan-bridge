# Stack-chan Bridge 固件（CoreS3 极简接收端）

让官方 Stack-chan（CoreS3）连上 [stackchan-bridge](../README.md)，接收 `speak` 指令并表演：

- 连接 `ws://<BRIDGE_HOST>:<BRIDGE_PORT>/ws/stackchan`，连上后发送 `{"event":"hello","device":"M5StackChan",...}`。
- 收到 `speak`：按 `expression` 换脸（`neutral` / `thinking` / `happy` / `confident` / `excited` / `sad` / `surprised`），按 `led`（`#RRGGBB`）点亮 12 颗 RGB 灯，做一个小幅舵机动作。
- `audio_url` 不为 `null` 时，下载 WAV（支持 `/audio/xxx.wav` 这样的相对路径）到 PSRAM 并播放，说话时嘴巴开合。
- 播完回 `{"event":"done","id":"<id>"}`，然后回到待机表情、关灯、头部回正。
- 播放中**点屏幕**、**摸头顶**，或收到 `{"event":"stop"}`，会立刻停止播放并回 `done`（带 `"stopped": true`）。
- 收到 `{"event":"ping"}` 回 `{"event":"pong"}`。

基于官方轻量驱动库 [m5stack/StackChan-BSP](https://github.com/m5stack/StackChan-BSP) `1.1.1`，不改动官方出厂固件。

舵机角度单位为 10 = 1°，库的安全范围是左右（Yaw）-1280~1280、上下（Pitch）0~900，固件内的动作都限制在这个范围内。

## 准备

- [PlatformIO](https://platformio.org/)：VS Code 的 PlatformIO 插件，或命令行 `pip install platformio`。
- USB-C 数据线连接 Stack-chan 和电脑。

## 配置

```bash
cd firmware
cp include/config.example.h include/config.h
```

编辑 `include/config.h`：

| 配置 | 说明 |
| --- | --- |
| `WIFI_SSID` / `WIFI_PASSWORD` | 2.4GHz Wi-Fi |
| `BRIDGE_HOST` | 运行 stackchan-bridge 的电脑局域网 IP |
| `BRIDGE_PORT` | 默认 `8080` |
| `BRIDGE_WS_PATH` | 默认 `/ws/stackchan` |
| `SPEAKER_VOLUME` | 0–255，默认 `200` |
| `ENABLE_SERVOS` | `false` 时不动舵机 |

`config.h` 已被 `.gitignore` 忽略。没有 `config.h` 时会用模板编译，方便检查能否编过。

## 编译与刷写

1. 进入下载模式：按住机身 Reset 键，直到内部绿色 LED 亮起，然后松开。
2. 编译：

   ```bash
   pio run
   ```

3. 刷写并看串口日志：

   ```bash
   pio run -t upload
   pio device monitor
   ```

刷好后屏幕顶部状态栏显示 Wi-Fi IP 和 `Bridge OK`，就说明已经连上桥接服务。在控制台发一句台词即可试听。

> `M5GFX` 要求 `>= 0.2.27`，以兼容 2026-08-07 之后批次的 ILI9342E 屏幕。

## 恢复官方固件

随时可以用 [M5Burner](https://docs.m5stack.com/en/download) 重新烧录官方 StackChan 固件：进入下载模式后，在 M5Burner 里选择 StackChan 官方固件烧录即可。

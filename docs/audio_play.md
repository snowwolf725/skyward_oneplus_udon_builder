# 在 Skyward Recovery 手动播放 `/sdcard` 上的 WAV 文件

适用场景：OnePlus Ace 2（udon）已刷入最终版 Skyward recovery 镜像
（`audio/skyward-udon-final.img`），需要在 recovery 内手动播放一个 WAV 文件。
设备 ID：`28805c76`，slot `_b`，仅通过 adb 操作。

> 本文所有路径与命令均在最终镜像上**实测通过**（从 `/sdcard/sound.wav` 播放，
> 4096B 写入 5.5ms、整段 0.42s，与 `/tmp` 表现一致）。

---

## 一、前提（最终镜像已自动满足，无需手工干预）

| 项目 | 状态 |
|---|---|
| performance HAL | `vendor-oplus-hardware-performance-V1-service` 随开机自动启动 |
| AGM | `vendor.qti.hardware.AGMIPC@1.0-service` 自动启动 |
| 音频 DSP daemon | `audioadsprpcd`、`pd-mapper` 自动启动 |
| `/sdcard` | 已挂载（`dm-17` f2fs，从 `/data` bind mount），adb shell 为 root 且有 `sdcard_rw` 组，可直接读写 |
| DSP 固件 | `/vendor/dsp` 已挂载，41 个 adsp 模块就绪 |
| sysfs 属主 | `/sys/kernel/aud_dev/state`、`/sys/kernel/snd_card/card_state` 均为 `media:audio 0660` |
| SELinux | Permissive |

**唯一要保证的**：播放器二进制必须在持久目录 `/data/local/tmp/palplay`。
不要放到 `/tmp` —— 那是 tmpfs，重启即失。音频放 `/sdcard/` 或 `/data/local/tmp/` 均可。

如果不确定服务是否在跑，可检查：

```
adb shell 'ps -A -o PID,USER,NAME | grep -iE "performance|AGMIPC|audioadsprpc|pd-mapper"'
```

正常应看到 4 个进程（实测 PID 约为 880 / 879 / 714 / 717）。

---

## 二、操作步骤

### 1. 放入 WAV 文件

```
adb push sound.wav /sdcard/sound.wav
```

### 2. 播放（可直接照抄）

```
adb shell
LP=/mnt/system/system/lib64:/odm/lib64:/vendor/lib64:/vendor/lib64/hw:/apex/com.android.vndk.v32/lib64:/system/lib64
env LD_LIBRARY_PATH=$LP PALDEV=3 PALRATE=48000 PALBITS=16 PALCH=2 \
    PALBYTES=$(( $(wc -c < /sdcard/sound.wav) - 44 )) \
    PALWAV=/sdcard/sound.wav /data/local/tmp/palplay
```

一行式（从 Windows 命令行直接执行，不必先进 `adb shell`）：

```
adb shell 'LP=/mnt/system/system/lib64:/odm/lib64:/vendor/lib64:/vendor/lib64/hw:/apex/com.android.vndk.v32/lib64:/system/lib64; env LD_LIBRARY_PATH=$LP PALDEV=3 PALRATE=48000 PALBITS=16 PALCH=2 PALBYTES=$(( $(wc -c < /sdcard/sound.wav) - 44 )) PALWAV=/sdcard/sound.wav /data/local/tmp/palplay'
```

### 3. 试听前几秒

把 `PALBYTES` 换成固定字节数即可，例如约 5 秒：

```
PALBYTES=480000
```

换算公式：`PALBYTES = 采样率 × 声道数 × 位深/8 × 秒数`
（48kHz / 2ch / 16bit → 192000 字节/秒）。

### 4. 停止

正常播完会自动退出。需要中断：

```
adb shell 'kill -9 $(pidof palplay)'
```

---

## 三、三个必须注意的点

### 1. WAV 格式硬约束

播放器硬编码 `fseek(f, 44, SEEK_SET)` 跳过前 44 字节头，且**采样率 / 位深 / 声道从环境变量读取，不解析 WAV 文件头**。因此：

- 文件必须是标准 44 字节头的 PCM WAV；
- 文件真实格式必须与参数一致，推荐 **48kHz / 16bit / 双声道**；
- 格式不符会导致变调或杂音，而不是报错。

转换方法（在 PC 上）：

```
ffmpeg -i in.wav -ar 48000 -ac 2 -c:a pcm_s16le out.wav
```

如果确实要播其他采样率/位深，改 `PALRATE` / `PALBITS` / `PALCH` 与之匹配即可，
但这些组合未逐一验证过。

### 2. 库路径顺序不能变

`/mnt/system/system/lib64` 必须排在 `LD_LIBRARY_PATH` 第一位，
否则 `libbinder.so` 缺少 `android::IBinder::withLock`，播放会失败。
完整顺序：

```
/mnt/system/system/lib64:/odm/lib64:/vendor/lib64:/vendor/lib64/hw:/apex/com.android.vndk.v32/lib64:/system/lib64
```

### 3. 重启后的处理

镜像已刷入并固化，服务全自动，无需再手工启动 HAL。重启后只需确认工具还在：

```
adb shell 'ls -l /data/local/tmp/palplay'
```

在的话直接执行第 2 步即可；若丢失则重新 push：

```
adb push palplay /data/local/tmp/palplay
adb shell 'chmod 755 /data/local/tmp/palplay'
```

---

## 四、如何判断播放正常

正常输出示例（每 4096 字节一块）：

```
pal_init = 0
open: type=1 dir=1 dev=3 rate=48000 bits=16 ch=2 pat=0
pal_stream_open = 0 (handle=0x...)
pcm_plug_open: dlopen successful for libagm_pcm_plugin.so
pal_stream_start = 0
  w#0 got=4096 ret=4096 5.5ms
  w#1 got=4096 ret=4096 1.8ms
  ...
wrote 25358454 bytes rc=4096
about to stop
done, skip deinit
```

判断依据：

- 每块 `ret=4096`、耗时 1~6ms → 正常出声；
- 若每块耗时约 **5000ms** → performance HAL 未启动，AGM 在等 `IPerformance/default`，
  这是修复前的老问题，检查 HAL 进程是否存在；
- 若 `pal_stream_open` 非 0 → 检查库路径和系统服务；
- 播放节奏接近实时：25MB 约 132 秒播完。

---

## 五、环境变量速查

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PALWAV` | `/tmp/ocean.wav` | WAV 文件路径 |
| `PALDEV` | `2` | 设备 ID，`3` = 扬声器 |
| `PALRATE` | `44100` | 采样率，推荐 `48000` |
| `PALBITS` | `16` | 位深 |
| `PALCH` | `2` | 声道数 |
| `PALBYTES` | 3 秒数据量 | 本次最多写入字节数；播整首设为 `文件大小 - 44` |
| `PALLIB` | `libar-pal.so` | PAL 库，一般无需改 |
| `PALPAT` | 无 | 设置则进入诊断模式，正常播放不要设 |

---

相关文档：
- `wav_playback_summary.md` —— 问题汇总、必要条件与完整流程
- `final_verify_run1.txt` —— 最终镜像刷入后的完整验证日志

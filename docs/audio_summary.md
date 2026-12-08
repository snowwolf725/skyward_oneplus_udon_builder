# OnePlus Ace 2（udon）在 Skyward Recovery 内播放 WAV：问题汇总与完整条件 / 流程

> 汇总范围：2026-12-07 ~ 2026-12-08 实测。设备 `28805c76`，CPH2487（OnePlus Ace 2 / 国行 PHK110，固件互通），
> SM8475 / `waipio` 音频平台，slot `_b`，Android 14，kernel 5.10.209。仅通过 adb / fastboot 操作。
> 最终镜像：`audio/skyward-udon-final.img`（sha256 `2cae9279…`，100 MiB，ramdisk 70.5 MiB）。

---

## 0. 结论速览

**目标**：在自研 Skyward recovery 里播放 `ocean.wav`（后转 48 kHz / S16_LE / 2ch 的 `ocean48.wav`）。

**最终状态**：已成功出声，且**重启后自动生效**，无需任何手工 hack。

**唯一根因**：recovery 少启动了 OnePlus 的 **`oplus.performance.hal.service-1-0`**。
AGM 每次 `pal_stream_write` 前都会同步 `waitForService("vendor.oplus.hardware.performance.IPerformance/default")`；
服务不存在时每次 **5 秒 binder 超时**，一个 4096 B 写入被拆成 4 个 1024 B period → `4 × 5.03 s = 20157 ms`，
随后 `session_obj_write: Cannot issue write in state:0`。启动该 HAL 后写入降到 **5.4 ms**。

**最重要的认知**：这台机器的播放**全链路走 DSP（AudioReach / AR）**，AOSP 的 tinyalsa 直写 FE 一律失败；
必须靠 PAL + AGM 建 graph。排查中有 6 个曾经以为的根因后来被正常系统逐条对照推翻（见 §6.2），
最后靠「把 PAL / AGM / GPR 三层日志全部抓出来逐行 diff」才收敛到用户态服务的缺失。

---

## 1. 设备与环境要点

| 项 | 值 |
|---|---|
| 声卡 | `waipio-mtp-snd-card`（`/proc/asound/cards`） |
| 音频架构 | Qualcomm AudioReach：PAL → AGM → GSL → GPR → ADSP(SPF/APM) → AFE/MI2S → WCD938x → TFA98xx → speaker |
| 虚拟声卡 | `card 100 / waipiovirtualsndcard`，PCM 100~125 由 `libagm_pcm_plugin.so` 提供；`/proc/asound` 里**看不到** card100 |
| 实际播放 FE | PAL 从 `card-defs.xml` 里挑 `session_mode==0` 的 playback FE，本机是 **pcm 124** |
| 扬声器 device id | **3**（2=听筒、3=外放、4/5=耳机、7=BT SCO、8=BT A2DP） |
| SELinux | recovery 为 **Permissive**（`enforce=0`），avc 全部 `permissive=1`，不是阻塞原因 |
| FTM 标记 | cmdline 带 `oplus_ftm_mode=ftmrecovery`、`/sys/systeminfo/ftmmode=2`，但 `machine_dlkm.ko` 内无 ftm 字串，**不是原因** |
| 文件系统 | `/vendor`、`/odm` 为 erofs 只读；`/tmp` 是 tmpfs（重启清空）；`/data` 需解密后才可写 |

---

## 2. 播放链路架构（为什么不能用传统 ALSA）

```
[palplay]  ──dlopen──▶  libar-pal.so (PAL)
                          │  读 /vendor/etc/card-defs.xml → 选 pcm124
                          │  读 mixer_paths.xml / ACDB / Oplus 配置
                          ▼  binder (HIDL IAGM)
                       AGMIPC@1.0-service  (AGM)
                          │  libar-gsl.so → GPR 包 (opcode 在 offset 20，token 在 offset 12)
                          ▼  /dev/adsprpc-smd (fastrpc)
                       audioadsprpcd ──▶ ADSP (SPF / APM)
                                          │  graph_open / prepare / start
                                          ▼
                       AFE / MI2S ─▶ WCD938x (SoundWire) ─▶ TFA98xx 功放 ─▶ speaker
```

- `tinyplay -D 0 -d 0|19|15` 在正常系统与 recovery **两端都** `WRITEI_FRAMES = -1 EINVAL`：
  这些是 ASoC FE，必须由 DSP 侧 routing 才能 `writei`，**ALSA 层不存在绕过 DSP 的路**。
- `agmplay` / `PalTest` / `cplay` 都是死路：`agmplay` 依赖 `backend_conf.xml` 与 `rate ch fmt` mixer 控件，
  本内核的 `q6apm-dai` 不导出该控件（313 个控件里每个 FE 只有 `Channel Map`）；`PalTest` 的 usecase 表为空。
- 走「vendor audio HAL + audioserver」也不通：HAL 是 HIDL `@7.0`，注册后一接入 audioserver 就 SIGSEGV
  （OPLUS 私有配置未初始化），且 OPLUS 改过的 AudioFlinger 会 `ALOG_ASSERT(!(index==0))`。
- 因此正解是**自写 PAL 客户端**（`audio/palplay.c`）直接调 `pal_stream_open/start/write`。

---

## 3. 播放音效文件必须满足的条件

### 3.1 内核模块（`devices/udon.toml` → `[modules].load`，共 19 个）

`load_modules` 遇到列表中任一不存在的模块会**直接 bail 并中断整个 bring-up**，
所以这份清单必须一字不差（曾经照抄 OnePlus 12 的模块名导致全部服务没起来）。

| 分组 | 模块 | 作用 / 缺失后果 |
|---|---|---|
| 前提（非音频但必须） | `pinctrl_lpi_dlkm` | LPASS LPI GPIO；缺了 `msm_cdc_pinctrl` 建不出 swr pin data，tx/rx macro 一直 `-EPROBE_DEFER`，**声卡永远注册不了** |
| 触摸 / NFC | `oplus_bsp_tp_syna_comnon`、`oplus_bsp_tp_tcm_S3910`、`synaptics_tcm2`、`oplus_nfc` | 本机真实名字；写 `goodix_ts` / `nxp-nci` 会 bail |
| GPR / ADSP 基础 | `q6_dlkm`、`audio_pkt_dlkm` | `q6_dlkm` 不在 `machine_dlkm` 依赖链里，但 GPR 靠它判断 "q6 state"；缺了 APM 起不来 |
| fastrpc | `frpc-adsprpc` | **注意是连字符**，不是 `modules.alias` 的下划线；它建 `/dev/adsprpc-smd` 并注册 lpass restart notifier，不在 `modules.load` 里，缺了就没有 fastrpc 设备 |
| Codec 宏 / 从机 | `lpass_cdc_tx_macro_dlkm`、`lpass_cdc_va_macro_dlkm`、`lpass_cdc_wsa2_macro_dlkm`、`lpass_cdc_wsa_macro_dlkm`、`wcd938x_slave_dlkm` | 本机是 wcd938x / wcd937x，**不是** 12 的 wcd939x |
| 功放 | `tfa98xx-v6_dlkm` | 注册 machine driver 扩展要的 external speaker backend DAI |
| 后端 dailink | `swr_haptics_dlkm`、`stub_dlkm`、`hdmi_dlkm`、`bt_fm_slim` | ASoC 按 DAI 名字绑 dailink，少一个就 `-EPROBE_DEFER` |
| 声卡总装 | `machine_dlkm` | 自带 `spf_core` / `gpr` / `adsp_loader` / `wcd` / `wsa` / `lpass` / `swr` / `oplus_audio_extend` 依赖链；probe 完才有 `/dev/snd/controlC0` 与 `pcm19p` 等节点 |

> `rfkill` 是 **built-in**（`/sys/module/rfkill` 存在但 lsmod 无），列进清单会 abort。

模块来源：`sources = ["vendor_boot", "vendor_dlkm", "vendor", "system_dlkm"]`。

### 3.2 分区挂载

| 分区 | 挂载点 | 为什么必须 |
|---|---|---|
| `modem` → `[firmware]` | `/vendor/firmware_mnt` | `pd-mapper` 要读 `/vendor/firmware_mnt/image/adspua.jsn` 才能给 DSP 发 servreg 通知 |
| `persist` | `/mnt/vendor/persist` | 安全世界 / WLAN 驱动读取 |
| **`dsp`** | **`/vendor/dsp`** | **关键**：原本 recovery 没挂（`dsp_b = /dev/block/sde41`），`/vendor/dsp/adsp` 是空的 → DSP bootup 动态模块加载失败 `spf status 1` → `gsl_init` 放弃 → AGM 直接退出。挂上后有 **41 个** DSP 音频模块 |
| installed system | `/mnt/system/system` | 提供 `libbinder_ndk.so` / 带 `IBinder::withLock` 的 `libbinder.so`、servicemanager、hwservicemanager、音频 HAL 库 |
| `/vendor`、`/odm` | erofs 只读 | ACDB (`/odm/etc/acdbdata/acdb_cal.acdb`)、`card-defs.xml`、HAL 二进制、`/vendor/lib/rfsa/adsp` |

配置：`[partitions] mounted = ["persist", "dsp"]`。

### 3.3 设备节点 / sysfs 属主（recovery 不执行 `init.qcom.rc` / ueventd 规则）

| 节点 | 需要的属主 / 权限 | 缺失后果 | 配置方式 |
|---|---|---|---|
| `/dev/adsprpc-smd` | `media:media 0664` | `audioadsprpcd`（media）打不开，`audio_pd` 起不来 | `[[owners]]` |
| `/dev/adsprpc-smd-secure` | `media:media 0644` | secure domain 请求失败 | `[[owners]]` |
| `/sys/kernel/snd_card/card_state` | `media:audio 0660` | AGM（system）`open(O_RDWR)` 得 EACCES → **每秒 nanosleep 重试、永不注册服务** | `[[owners]]`（对应 `init.qcom.rc:162`） |
| `/sys/kernel/aud_dev/state` | `media:audio 0660` | `libagm.so` 的 `update_sysfs_fd: invalid file handle`（真实缺陷，但**非根因**） | **必须 oneshot，不能放 `[[owners]]`**（对应 `init.qcom.rc:620`） |

> **重要陷阱**：`hand_over()` 对每个 `[[owners]]` 路径做 `wait_file(..., 5s)?`，失败即用 `?` 中断整个 bring-up。
> `aud_dev/state` 要等 ADSP 起来、`machine_dlkm` probe 完才出现，而 ADSP 是排在 owners **之后**的服务 →
> 放进去必然 5 秒超时，实测 dmesg `... /sys/kernel/aud_dev/state is not there after 5000 ms`，
> 结果只剩 logd，AGM / audioadsprpcd / pd-mapper 全没启动。
> 正确做法：放在「ADSP 之后、AGM 之前」的 root oneshot，带 10 秒轮询，末尾加 `:` 保证 oneshot 永远成功：
> `i=0; while [ ! -e /sys/kernel/aud_dev/state ] && [ $i -lt 50 ]; do sleep 0.2; i=$((i+1)); done; chown media:audio ...; chmod 660 ...; :`

### 3.4 环境变量与库路径

**`audioadsprpcd` 必须有 `ADSP_LIBRARY_PATH`**（`vendor.qti.audio-adsprpc-service.rc:36`）：

```
;/system/lib/rfsa/adsp;/system/vendor/lib/rfsa/adsp;/dsp;/vendor/dsp;/odm/lib/rfsa/adsp;/vendor/lib/rfsa/adsp
```

DSP 的 bootup 动态模块（如 `libtfadsp_sb4_0_tx.so` / `_rx.so`）是**由 host 端 audioadsprpcd 开档**取到的。
不带这个 env 时默认路径不含 `/odm/lib/rfsa/adsp` → 开不到 → `gsl_init dynamic module load failed 1` → AGM 退出。
（换一个新 daemon 自带 env 重跑**无效**：新 daemon 不服务 DSP，必须保留 init 起的那个。）

**库路径顺序（几乎是所有坑的共同解）**：

```
/mnt/system/system/lib64:/odm/lib64:/vendor/lib64:/vendor/lib64/hw:/apex/com.android.vndk.v32/lib64:/system/lib64
```

`/mnt/system/system/lib64` **必须排最前**：只有那边的 `libbinder.so` 有 `android::IBinder::withLock`；
用 recovery ramdisk 或 vndk 的旧 `libbinder.so` 会 `CANNOT LINK EXECUTABLE`（performance HAL、AGM、
wpa_supplicant、keymint 都踩过）。Skyward 的 `service.libraries` 数组直接按此顺序生成 `LD_LIBRARY_PATH`。

### 3.5 服务清单与启动顺序（`[[service]]` 在 toml 中自上而下依次启动；oneshot 同步跑完才继续）

| # | 服务 | 身份 / 关键设置 | 作用 |
|---|---|---|---|
| — | `logd` | ramdisk `tools/logd` + init.rc `on init` 提前 `start logd` | 让 recovery 有 logd（**但 PAL/AGM 的 ALOG 不会送 logd，见 §6.3**） |
| — | `servicemanager` / `hwservicemanager` | Skyward 用 installed system 的版本替换，保证**唯一实例** | AIDL 服务注册 / HIDL `IAGM` 注册 |
| 1 | `audioadsprpcd` | `media:media`，带 `ADSP_LIBRARY_PATH` | fastrpc 客户端，长驻，DSP 重启后自动重连 |
| 2 | `pd-mapper` | `system:system` | 保护域注册表；DSP 靠它的 QMI servreg 通知才知道 `audio_pd` up，否则 GPR 一直 "q6 state is down"、APM 不起 |
| 3 | oneshot `sleep 1` | root | 让 pd-mapper 的异步注册先落地 |
| 4 | oneshot `echo 1 > /sys/fs/selinux/enforce` | root | **只在 ADSP 固件加载期间 enforcing**：走 sysfs fallback 取 `adsp_dtb.mdt/b01/b02`，否则 ADSP 只靠 `adsp.mdt` 启动、`audio_pd` 不 up |
| 5 | oneshot `echo start > /sys/class/remoteproc/remoteproc1/state` | root | 起 ADSP；**MSS（modem）绝不能起**，会触发 watchdog 把机器重置到 EDL；本机无 `/sys/kernel/boot_adsp` |
| 6 | oneshot `sleep 1; echo 0 > enforce; 轮询 aud_dev/state; chown; chmod` | root | 回 Permissive；补 `aud_dev/state` 属主（见 §3.3） |
| 7 | **`vendor-oplus-hardware-performance-V1-service`** | `root`，`groups=[root,system,readproc]`，库路径 `/mnt/system/system/lib64` 最前，**不设 capabilities**（root 保留全部能力，等同手工验证成功条件；原厂 rc 的 `SYS_PTRACE` 只是 init 裁剪后的最小集） | **★ 根因修复**：注册 `IPerformance/default`，AGM 每次 write 不再等 5 秒 |
| 8 | `vendor.qti.hardware.AGMIPC@1.0-service` | `system`，`groups=[system,audio,media,oem_2901,wakelock]`，`capabilities=[BLOCK_SUSPEND,SYS_NICE]` | 音频图管理器；`SYS_NICE` 让 GPR 能建 RT 线程（缺了 `pthread_create` EPERM），`BLOCK_SUSPEND` 防睡 |
| 9 | oneshot `init.kernel.post_boot.sh` | root | CPU 调 WALT governor（与音频无关） |
| 10-12 | NFC ×3 | nfc / system | 与音频无关 |

> gid 实测：`audio=1005`（不是 1004，那是 input）、`media=1013`、`wakelock=3010`、`oem_2901=2901`；
> 此机**无 mediadrm**。

### 3.6 SELinux

`[device] permissive = true`，`getenforce = Permissive`。全过程 7 条 avc 全是 `permissive=1`，
所有进程 `u:r:recovery:s0`，节点标签正常；手工启动 performance HAL 也没被拦。**已排除**。

---

## 4. 开机 bring-up 流程（时序）

```
1. 加载 19 个内核模块（任一缺失 → 整体 bail，所有服务都不启动）
2. 挂载 modem(firmware) / persist / dsp / installed system
3. hand_over：chown 三个早期节点（adsprpc-smd / -secure / card_state）
4. 替换并启动 servicemanager + hwservicemanager（installed system 版，唯一实例）；logd 已由 init 在 10s 起好
5. 按 [[service]] 顺序启动：
     audioadsprpcd → pd-mapper → sleep 1 → enforce=1
     → start ADSP(remoteproc1) → enforce=0 + 轮询 chown aud_dev/state
     → performance HAL → AGM → post_boot → NFC×3
6. ADSP 起来后 machine_dlkm probe 完成 → /dev/snd/controlC0、pcm19p、aud_dev/state 出现
   dmesg: spf_core_add_child_devices: apm is up
7. AGM 完成 gsl_init（failed number: 0）、初始化 ATS / MCS，注册 IAGM/default
```

**因果上不能颠倒的三处**：
- `pd-mapper` 必须在 ADSP 之前（DSP 启动时就要问域列表）。
- `aud_dev/state` 的 chown 必须在 ADSP 之后（节点那时才存在），且不能用 `[[owners]]`。
- performance HAL 必须在 AGM 被使用前注册（放在 AGM 之前最稳）。

---

## 5. 播放调用流程（数据怎么走）

1. **准备**：`palplay` 带 `LD_LIBRARY_PATH` 加载 `libar-pal.so`；参数
   `PALDEV=3 PALRATE=48000 PALBITS=16 PALCH=2 PALWAV=ocean48.wav`。
2. `pal_init()` → 读 `/vendor/etc/card-defs.xml`，挑 `session_mode==0` 的 playback FE = **pcm124**（虚拟卡 100）；
   读 `mixer_paths.xml`、ACDB、16 项 Oplus 配置。
3. `pal_stream_open(attr*, 1, device(id=3), 0, NULL, cb, cookie, &handle)` → 经 `libagm_pcm_plugin.so` /
   `libagmclient` → binder 到 AGM。
4. AGM 建两张 graph（GSL → GPR → ADSP/SPF）：
   `GRAPH_OPEN(0x01001001) / SET_CFG / PREPARE / MODULE_CLOSE / **GRAPH_START(0x01001003)**` 全部 ACK；
   拓扑 `num_sgid=4`、`num_sg_conn=3`、链 `23→24→25→02`；speaker protection 下发 `MIID 0x425b`、
   `customPayloadSize=48`、TFA `dsp_imp 0x5ddf3/0x62189`，kernel 出现 `tfa_dev_start success` + `set umute state`。
5. `pal_stream_start()` 返回 0；`getBufInfo` 得到 `960 / 1024 × 4`（4 个 1024 B period）。
6. **`pal_stream_write()` 每次 4096 B**：
   - PAL → AGM（binder）→ GSL 把 buffer 送进 shared memory（`/dev/msm_audio_ion`）→ DSP 消费 →
     AFE/MI2S → WCD938x → TFA98xx → speaker。
   - **关键分支**：AGM 的 `OplusAudioUx::setAudioHalSchedToUx` 在每次 write 前同步
     `waitForService("vendor.oplus.hardware.performance.IPerformance/default")` 去设置线程调度优先级。
     - HAL **在** → 立即返回，4096 B 约 **2~5 ms**。
     - HAL **不在** → 每次 **5 s 超时**（`Service ... didn't start. Returning NULL`），
       4 个 period ≈ **20.16 s**，之后 `session_obj_write: Cannot issue write in state:0`。
7. `pal_stream_stop()` → `GRAPH_STOP` → 释放。

---

## 6. 问题与解决方式汇总

### 6.1 逐条问题表

| # | 现象 | 真实原因 | 解决方式 | 是否根因 |
|---|---|---|---|---|
| 1 | `tinyplay -D 0` `pcm_writei = -1 EINVAL` | 播放全走 DSP，FE 未 START、无 graph | 改走 PAL + AGM 建图；**放弃 ALSA 直写** | 架构限制 |
| 2 | `agmplay` `Invalid mixer control: ... rate ch fmt` | 本内核 `q6apm-dai` 不导出该控件，agmplay 属 AGM v1 时代 ABI | 放弃 agmplay，自写 PAL 客户端 | 工具不适用 |
| 3 | `vendor.audio-hal` 秒退 / audioserver 永久 `getService: Trying again` / HAL SIGSEGV | OPLUS 私有 AudioFlinger 断言、未初始化配置 | 放弃「HAL + audioserver」路线 | 路线不通 |
| 4 | AGM 启动即退出 `gsl_init: dynamic module load failed 1` | `/vendor/dsp` 未挂载 + `audioadsprpcd` 缺 `ADSP_LIBRARY_PATH`，开不到 `libtfadsp_sb4_0_*.so` | `[partitions] mounted += "dsp"`；给 daemon 加 env（保留 init 起的那个 daemon） | **必要条件** |
| 5 | AGM 每秒 EACCES 重试、永不注册 | `card_state` 为 `root:root 0660`，AGM(system) 打不开 | `[[owners]]` → `media:audio 0660` | **必要条件** |
| 6 | AGM `gpr_dl_lx_local_init: pthread_create fail (EPERM)` | caps=0，GPR 建 RT 线程被拒 | AGM 加 `capabilities=[BLOCK_SUSPEND, SYS_NICE]`（ambient caps 才跨 exec 保留） | **必要条件** |
| 7 | `pd-mapper` 缺失 → `audio_pd` 不 up、APM 不起 | DSP 启动时需要域列表（`/vendor/firmware_mnt/image/adspua.jsn`） | 启动 `pd-mapper` + 挂 `modem` 固件分区 | **必要条件** |
| 8 | ADSP 起来但 `audio_pd` 不 up | permissive 时内核直接 firmware load 成功，跳过 sysfs fallback | ADSP 加载期间短暂 `enforce=1`，之后回 0 | **必要条件** |
| 9 | AGM 日志 `update_sysfs_fd: invalid file handle`（系统 0 次 / recovery 4 次） | `libagm.so` 要写 `/sys/kernel/aud_dev/state`，属主是 `root:root` | ADSP 后 oneshot chown `media:audio 0660`（**不能进 `[[owners]]`**） | 真实缺陷，**非根因** |
| 10 | **4096 B 写入固定 20157 ms、整段 20.57 s** | **缺 `oplus.performance.hal.service-1-0`，每次 write 前 5 s binder 超时 × 4** | **把 HAL 固化进 Skyward**；库路径 `/mnt/system/system/lib64` 最前 | **★ 唯一根因** |
| 11 | 手工启动 HAL 报 `CANNOT LINK EXECUTABLE ... IBinder::withLock` | 用到了 recovery / vndk 的旧 `libbinder.so` | `LD_LIBRARY_PATH` 把 `/mnt/system/system/lib64` 放最前 | 启动 HAL 的关键坑 |
| 12 | 刷入 `aud_dev` 进 `[[owners]]` 后只剩 logd | `wait_file(5s)?` 失败中断 bring-up | 改成 ADSP 之后的 root oneshot | 配置陷阱 |

### 6.2 被推翻的错误结论（**最重要的一节，避免重走**）

| 曾以为 | 证伪方式 | 结论 |
|---|---|---|
| 「GSL 没下发 GRAPH_START」 | 把 GPR 包的 **token（offset 12）当成 opcode（offset 20）** 读了 | GRAPH_START `0x01001003` **有送、有 ACK**，两端 opcode 序列逐 token 一致 |
| 「ACDB 缺 GSL Key Table 是根因」 | 正常系统 `agm_start_sys.log` 同样报 `Error[19]: Unable to get GSL Key Table Chunk` | 是**噪音**，正常系统照样出声 |
| 「换 FTM 版 acdb 可修 gsl_init」 | FTM 的 TFA 模块名是 `libtfadsp_tx/rx`，stock 是 `libtfadsp_sb4_0_tx/rx` | 换 acdb 反而**制造** `No matching MIID for 0xc0000029`、SP payload 被跳过；真正解法是挂 `/vendor/dsp` + `ADSP_LIBRARY_PATH` |
| 「`card_state=2` 导致不播放」 | 正常系统写 2 后 palplay 仍 1~2 ms | 写它卡死是 `snd_card_sysfs_store → sysfs_notify`（machine_dlkm）永不返回，即历次「adb 被切断」真相；值本身不影响播放 |
| 「AFE 没上电 / 缺 DSP 模块」 | 正常系统播放时 DAPM `bias=Off`、lpass/mi2s 时钟全 0、`audioadsprpcd` 播放前后 rchar 不变 | AFE 由 DSP 直接控制，不反映在 kernel DAPM；播放时 DSP 不从 host 载模块 → **假线索** |
| 「AP 侧 `pcm19p` 从未 trigger，所以没声音」 | `state: PREPARED / trigger_time 0 / appl_ptr 0` 两端特征，用户实测**能听到声音** | 是**假线索**，不必再追（正常系统侧数值未对照，但不影响结论） |

另外：uid/gid、SELinux、FTM 模式、shmem 初始化、ADIE/ATS/GraphAlias 报错、kernel 版本、audio ko 清单、
播放中的图拓扑 —— 经逐条 diff 证明 **userspace 与 kernel 两端完全等价**。

### 6.3 工程 / 排查方法上的坑

- **抓取日志**：recovery 里 PAL 的 241 行 ALOG 全部丢失（liblog 客户端不送 `/dev/socket/logdw`），
  即使 logd 在跑也没用。写了 `audio/alogspy.c` → `libalogspy.so` hook `__android_log_print/vprint/buf_*` 写档，
  配合 `libspy3.so`（ar_log + GPR hex）才能做 PAL / AGM / GPR 三层逐行 diff。**诊断版才需要，最终镜像已移除**。
- **插桩只能进 ramdisk**：`/vendor` 是 erofs ro、`/data` 未挂载、`/tmp` 是 tmpfs（重启清空）→
  把 so 放进 `skyward/tools/lib64/`（打包到 `/system/lib64/`）；`/tmp` 是 `root:shell 0775`，
  AGM(system) 要加 `shell` 组才写得进日志。Skyward 不 respawn 子进程，kill 掉只能重刷。
- **编译**：`build.sh` 没有 `set -e`，`cargo ndk` 在非交互 shell 找不到 NDK 会「EXIT=0 但其实没重编」→
  必须显式 `export ANDROID_NDK_HOME=/home/snowwolf725/android-ndk-r29` 并检查 `Finished` / `wrote`。
- **Windows 侧**：adb push 路径会被 MSYS 转换 → 加 `MSYS_NO_PATHCONV=1`；所有 `.sh` 必须去 CRLF；
  访问 WSL 用 `//wsl.localhost/Ubuntu-24.04/...`。
- **`fastboot flash recovery` 前的 `Failed to fetch first 1048576 bytes of super partition`** 是无害探测，
  `Sending/Writing OKAY` 即成功。
- **bind mount 在 erofs 上可用，overlayfs 不行**（`mount -t overlay` → EINVAL），曾用来临时换 acdb / rfsa 目录做实验。

---

## 7. 验证数据（修前 / 修后）

| 指标 | 修前 | 最终镜像（重启后自动） |
|---|---|---|
| 4096 B 写入 | **20157.7 ms**（4 × 5.03 s） | **5.4 ms** |
| 短播放整段 | 20.57 s | **0.43 s** |
| 长播放 25 MB | 首块即卡住 | 271 块全部 `ret=4096`，每块 1~2 ms |
| AGM 服务等待日志 | 每 5 s 一次 `didn't start` | **0** |
| `update_sysfs_fd` 错误 | 4~8 次 | 0 |
| bring-up 错误 | 有（aud_dev 进 owners 时全服务未起） | 0 |

刷入后自动运行的进程：`logd(619)`、`servicemanager(735)`、`audioadsprpcd(737)`、`pd-mapper(740)`、
**performance HAL(904)**、**AGM(905)**、`hwservicemanager(1069)`；
`aud_dev/state` 与 `card_state` 皆 `media:audio 0660`；`/vendor/dsp/adsp` 41 个模块；SELinux Permissive；
AGM 为原生 exec，环境里只有 `LD_LIBRARY_PATH`，无 `LD_PRELOAD` / `SPY_LOG` / `ALOG_SPY`，ramdisk 无 spy so。

---

## 8. 复现 / 验证步骤

```bash
# 1) 编译（WSL Ubuntu-24.04）
export ANDROID_NDK_HOME=/home/snowwolf725/android-ndk-r29
export ANDROID_NDK_ROOT=$ANDROID_NDK_HOME
cd /home/snowwolf725/skyward_oneplus_udon_builder && bash build.sh

# 2) 刷入
adb reboot bootloader
fastboot flash recovery audio/skyward-udon-final.img
fastboot reboot recovery

# 3) 推送播放器与 48k WAV（/tmp 是 tmpfs，每次重启都要重推）
export MSYS_NO_PATHCONV=1
adb push audio/palplay       /tmp/palplay
adb push audio/ocean48.wav   /tmp/ocean48.wav
adb push audio/final_verify.sh /tmp/final_verify.sh
adb shell 'chmod 755 /tmp/palplay /tmp/final_verify.sh; sh /tmp/final_verify.sh'

# 4) 手动单次播放
adb shell 'LP=/mnt/system/system/lib64:/odm/lib64:/vendor/lib64:/vendor/lib64/hw:/apex/com.android.vndk.v32/lib64:/system/lib64; \
  env LD_LIBRARY_PATH=$LP PALDEV=3 PALRATE=48000 PALBITS=16 PALCH=2 \
  PALBYTES=25000000 PALWAV=/tmp/ocean48.wav /tmp/palplay'
```

验收口径：4096 B 写入为毫秒级、长播放每块 `ret=4096`、`dmesg | grep -c "didn't start"` = 0，并能听到声音。

---

## 9. 产物与脚本清单

| 文件 | 说明 |
|---|---|
| `audio/skyward-udon-final.img` | **最终干净镜像**（sha256 `2cae9279…`），已刷入 |
| `audio/skyward-udon-dspfix.img` | 只含 dsp / env / card_state / AGM 的早期修复版 |
| `audio/skyward-udon-auddevfix2.img` | 带插桩 + aud_dev oneshot 的诊断版 |
| `audio/skyward-udon-agmspy3.img` | 带 PAL/AGM 双插桩的诊断版 |
| `audio/palplay.c` / `palplay` | 自写 PAL 播放客户端（env: PALDEV/PALRATE/PALBITS/PALCH/PALBYTES/PALWAV） |
| `audio/ocean48.wav` | 48 kHz / S16_LE / 2ch 播放素材 |
| `audio/spy3.c` / `alogspy.c` | GPR/ar_log 插桩与 ALOG 落盘插桩（仅诊断用） |
| `audio/agmsu.c` | setuid + ambient caps 启动器（排除身份因素时用） |
| `audio/finalize_clean.py` | 幂等脚本：加入 HAL、还原 AGM、移除插桩 |
| `audio/final_verify.sh` / `final_verify_run1.txt` | 刷机后一键验证与实测输出 |
| `audio/fix_owners_auddev.py` / `fix_auddev_take2.py` / `fix_toml_agm*.py` | 各轮配置补丁（含踩坑记录） |
| `audio/b*.sh`、`sys_*.sh`、`cmp_*.txt`、`sys_play_logcat2.txt` | 历次实验脚本与正常系统基准日志 |
| `.workbuddy/memory/2026-12-07.md`、`2026-12-08.md` | 逐轮完整排查记录 |

---

## 10. 一句话总结

**这台机器的音频是 DSP 图驱动的，recovery 原本缺的不只是「模块与权限」，更是「服务集」**：
把 `dsp` 分区、`ADSP_LIBRARY_PATH`、`card_state` / `aud_dev/state` 属主、
`audioadsprpcd` + `pd-mapper` + ADSP + AGM 补齐后，链路已经与正常系统 1:1；
最后只要让 `oplus.performance.hal.service-1-0` 常驻，AGM 每次写入前不再等 5 秒，
播放即从 20.16 s 降到毫秒级并真正出声。

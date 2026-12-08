# Skyward Recovery 聲卡環境啟動說明

> 實測平台：OnePlus 12（waffle）、Snapdragon 8 Gen 3、Android GKI 2.0 / Linux 6.1.157-android14-11  
> 目標：讓 Skyward recovery 不再只有 `/dev/snd/timer`，而是完整註冊 `pineapple-mtp-snd-card`，建立 `controlC0` 與各 PCM 後端節點。  
> 原始碼位置：WSL `/home/snowwolf725/skyward_oneplus_waffle_builder/skyward`  
> 裝置設定：`patches/waffle.toml` 與 `skyward/devices/waffle.toml`（兩份應保持同步）

## 1. 結論摘要

在這台裝置上，recovery 要啟動聲卡，不能只「載入 `machine_dlkm`」或「打開 ADSP」。必須同時滿足五個條件：

1. **載入完整的 ASoC / SoundWire / LPASS 模組依賴鏈**，讓 machine driver 不再 `EPROBE_DEFER`。
2. **先啟動 `pd-mapper`**，讓 ADSP 知道要建立 `msm/adsp/audio_pd` 這個保護域（PD）。
3. **用 `/sys/kernel/boot_adsp/boot` 啟動 ADSP**，使 adsp-loader 選擇 `adsp_dtb.mdt` 音訊韌體，而不是只用 `adsp.mdt`。
4. **正確載入韌體與處理裝置權限**：掛載 firmware 分割區、允許 ueventd fallback、讓 `audioadsprpcd` 以 `media` 身分存取 adsprpc 節點。
5. **等待 audio PD 的 PDR 通知**，GPR 才會看到 Q6 up，APM 才能起來，最後 ASoC 聲卡註冊成功。

實測成功後：

- `/dev/snd` 共 **40 個節點**；
- `/proc/asound/cards` 出現 `pineapple-mtp-snd-card`；
- 啟動日誌依序出現 `audio_pd is up` → `Q6 is Up` → `apm is up` → `Sound card ... registered`；
- ADSP 為 `running`，MSS 保持 `offline`，避免看門狗重置。

> **範圍說明：**本文的「聲卡環境啟動」指核心、DSP 音訊框架與 ALSA 裝置節點建立完成，**不代表 recovery 已能直接播放音訊**。實際播放仍依賴 AGM/PAL、HIDL 與 Audio HAL，詳見第 10 節。

## 2. 整體啟動架構

```mermaid
flowchart TD
    A[Skyward init 開始] --> B[掛載 firmware 分割區]
    B --> C[載入核心模組]
    C --> C1[LPASS / CDC / SoundWire / Codec]
    C --> C2[machine_dlkm 建立 ASoC card]
    C --> C3[frpc-adsprpc 建立 adsprpc 裝置]
    C1 --> D[建立 /dev/snd 基礎節點]
    C2 --> E[sound device probe]
    E -->|缺少 DAI 或 GPIO provider| E1[devices_deferred]
    E -->|依賴完整| E2[等待 DSP 音訊框架]
    C3 --> F[啟動 audioadsprpcd media:media]
    F --> G[啟動 pd-mapper system:system]
    G --> H[短暫 enforcing，啟動 ADSP]
    H --> I[adsp-loader 載入 adsp_dtb 韌體]
    I --> J[ADSP root PD up]
    J --> K[pd-mapper 提供 domain list]
    K --> L[ADSP 建立 audio_pd]
    L --> M[QMI PDR indication]
    M --> N[GPR: Q6 is Up]
    N --> O[APM is up]
    O --> E2
    E2 --> P[pineapple-mtp-snd-card 註冊成功]
    P --> Q[controlC0 與 PCM 後端節點齊全]
```

核心原則是：**kernel driver 的 probe 與 DSP 音訊框架的啟動是兩條會互相等待的線**。任何一條卡住，聲卡都不會完整出現。

## 3. 為什麼需要核心模組

ASoC machine driver 不是一個獨立的聲卡驅動。它會按名稱（DAI name）綁定多個 codec、macro 與後端：

- LPASS TX/RX/VA/WSA macro；
- WCD939x SoundWire codec；
- TFA98xx 外部喇叭功放；
- HDMI / DisplayPort audio；
- Bluetooth-FM SlimBus；
- SoundWire haptics；
- stub codec。

只要其中一個 DAI 名稱找不到，`msm_asoc_machine_probe()` 就可能回傳 `-EPROBE_DEFER`，於是：

```text
soc:spf_core_platform:sound
```

會一直留在 `/sys/kernel/debug/devices_deferred`，不會出現 `Sound card ... registered`。

### 3.1 本平台最終模組清單

以下摘自實際驗證後的 `waffle.toml`：

```toml
[modules]
sources = ["vendor_boot", "vendor_dlkm", "vendor", "system_dlkm"]

load = [
  "pinctrl_lpi_dlkm",
  "oplus_bsp_tp_hbp_goodix_gt99x6",
  "goodix_ts",
  "nxp-nci",
  "q6_dlkm",
  "audio_pkt_dlkm",
  "lpass_cdc_tx_macro_dlkm",
  "lpass_cdc_va_macro_dlkm",
  "lpass_cdc_wsa2_macro_dlkm",
  "lpass_cdc_wsa_macro_dlkm",
  "wcd939x_slave_dlkm",
  "oplus_audio_tfa98xx_v6",
  "swr_haptics_dlkm",
  "stub_dlkm",
  "hdmi_dlkm",
  "rfkill",
  "bt_fm_slim",
  "machine_dlkm",
  "frpc-adsprpc"
]
```

其中觸控、NFC 模組是為了 recovery 其他功能；與聲卡直接相關的部分如下。

### 3.2 聲卡相關模組的作用

| 模組 | 主要作用 | 缺少時的典型症狀 |
|---|---|---|
| `q6_dlkm` | GPR / Q6 音訊框架核心 | GPR 看不到 Q6 up，APM 起不來 |
| `audio_pkt_dlkm` | 音訊封包處理 | APM / audio packet path 不起來 |
| `lpass_cdc_tx_macro_dlkm` | LPASS TX macro | TX codec DMA 後端缺失 |
| `lpass_cdc_va_macro_dlkm` | LPASS VA macro | VA macro probe 失敗或 defer |
| `lpass_cdc_wsa_macro_dlkm` | WSA macro | WSA DAC 後端缺失 |
| `lpass_cdc_wsa2_macro_dlkm` | 第二路 WSA macro | 第二 WSA 後端缺失 |
| `pinctrl_lpi_dlkm` | LPASS LPI GPIO / pinctrl provider | macro 無法取得 SoundWire pin state |
| `wcd939x_slave_dlkm` | WCD939x SoundWire codec | headset / codec slave 不綁定 |
| `oplus_audio_tfa98xx_v6` | TFA98xx 喇叭功放 DAI | 外部 speaker backend 缺失 |
| `swr_haptics_dlkm` | SoundWire haptics DAI | machine dailink 缺後端 |
| `stub_dlkm` | ASoC stub codec DAI | machine dailink 缺後端 |
| `hdmi_dlkm` | HDMI / DP audio codec DAI | machine dailink 缺後端 |
| `rfkill` | 提供 `rfkill_alloc` 等符號 | Bluetooth 驅動符號解析失敗，bring-up 中斷 |
| `bt_fm_slim` | BT/FM SlimBus 音訊 DAI | machine dailink 缺後端 |
| `machine_dlkm` | ASoC machine driver | 完全不會建立 `pineapple-mtp-snd-card` |
| `frpc-adsprpc` | FastRPC / CDSP-ADSP 通訊 | 沒有 adsprpc 裝置，audio PD client 無法連線 |

### 3.3 兩個特別關鍵的模組

#### `pinctrl_lpi_dlkm`

LPASS macro 需要透過 DT 的 `qcom,lpi-gpios` 找到 GPIO controller，進而建立 TX/RX SoundWire pin 資料。

缺少時會看到：

```text
msm_cdc_pinctrl_get_gpiodata: cannot find cdc gpio info
lpass_cdc_va_macro_probe: failed to get swr pin state
```

這是硬失敗，不會靠重試恢復。後續 TX/RX macro 會持續 defer，machine driver 也就無法完成 probe。

#### `rfkill`

`rfkill.ko` 位於 `system_dlkm`，但 vendor 的 `modules.dep` 沒有記錄 `btpower` 對它的跨分割區依賴，因此 Skyward 不會自動帶入。

缺少時可能看到：

```text
btpower: Unknown symbol rfkill_alloc (err -2)
finit_module ... No such file or directory
```

請注意：**第二行的 ENOENT 不一定是模組檔案不存在**，也可能是符號依賴解析失敗。更嚴重的是，Skyward 的模組 bring-up 會整體中止，導致後面的 `audioadsprpcd`、`pd-mapper`、ADSP 啟動服務全部不執行。

## 4. 為什麼需要 firmware 分割區

設定：

```toml
[firmware]
partition = "modem"
```

Skyward 會把 `modem` 分割區掛載到 `/vendor/firmware_mnt`。recovery 的廠商 init 原本不一定會做這件事，但音訊 PD 與部分無線驅動需要從這裡讀取廠商映像。

對音訊而言，最重要的是：

```text
/vendor/firmware_mnt/image/adspua.jsn
```

`pd-mapper` 會從 `*.jsn` 描述檔取得保護域清單；`audio_pd` 的相關描述就在其中。沒有掛載與描述檔，ADSP 即使已經啟動，也可能不知道要建立 audio user PD。

ADSP 本身的主要韌體檔包括：

- `adsp_dtb.mdt`、`adsp_dtb.b##`：本平台音訊路徑所需的 ADSP DTB firmware；
- `adsp.mdt`、`adsp.b##`：一般 ADSP 映像；
- 其他 segment / sign / ELF 副檔名檔案，由 adsp-loader 依描述檔載入。

## 5. 使用者態服務與啟動順序

### 5.1 三個必要角色

| 服務 / 程式 | 身分 | 角色 |
|---|---|---|
| `/vendor/bin/audioadsprpcd audiopd` | `media:media` | FastRPC client，連到 ADSP audio compute PD |
| `/vendor/bin/pd-mapper` | `system:system` | QMI servreg / PD mapper，提供 domain list |
| `/system/bin/sh` 一次性腳本 | `root` | 切 SELinux、啟動 ADSP、等待 PDR |

### 5.2 正確順序

```mermaid
sequenceDiagram
    participant I as Skyward init
    participant F as FastRPC driver
    participant A as audioadsprpcd
    participant P as pd-mapper
    participant D as ADSP
    participant G as GPR / APM
    participant S as ASoC

    I->>F: 載入 frpc-adsprpc
    F-->>I: /dev/adsprpc-smd 建立
    I->>A: 啟動 audiopd（media）
    I->>P: 啟動 pd-mapper（system）
    Note over P: 等待 QMI servreg 註冊
    I->>D: echo 1 > /sys/kernel/boot_adsp/boot
    D->>D: adsp-loader 載入 adsp_dtb firmware
    D-->>P: 查詢 domain list
    P-->>D: 回傳 audio_pd 等 domain
    D->>D: 建立 msm/adsp/audio_pd
    D-->>F: QMI PDR indication
    F-->>G: audio_pd is up
    G->>G: Q6 is Up
    G->>G: APM is up
    G-->>S: DSP 音訊框架就緒
    S->>S: machine probe 完成
    S-->>I: Sound card registered
```

### 5.3 實際 TOML 設定

```toml
[[service]]
path = "/vendor/bin/audioadsprpcd"
args = ["audiopd"]
libraries = ["/vendor/lib64", "/system/lib64"]
user = "media"
groups = ["media"]

[[service]]
path = "/vendor/bin/pd-mapper"
libraries = ["/vendor/lib64", "/system/lib64"]
user = "system"
groups = ["system"]

# 等待 pd-mapper 的 QMI servreg 非同步註冊完成
[[service]]
path = "/system/bin/sh"
args = ["-c", "sleep 1"]
oneshot = true
user = "root"
groups = ["root"]

# 見第 6 節：暫時 enforcing，讓 firmware fallback 與 ueventd 生效
[[service]]
path = "/system/bin/sh"
args = ["-c", "echo 1 > /sys/fs/selinux/enforce"]
oneshot = true
user = "root"
groups = ["root"]

[[service]]
path = "/system/bin/sh"
args = ["-c", "echo 1 > /sys/kernel/boot_adsp/boot"]
oneshot = true
user = "root"
groups = ["root"]

[[service]]
path = "/system/bin/sh"
args = ["-c", "sleep 1; echo 0 > /sys/fs/selinux/enforce"]
oneshot = true
user = "root"
groups = ["root"]
```

## 6. SELinux 與韌體載入的關係

本機 recovery 最終使用 `permissive = true`，但 ADSP 啟動前需要**短暫切回 enforcing**。

原因是 Qualcomm 的 `q6v5_pas` firmware 載入流程：

- 在某些 permissive 路徑下，direct firmware load 被認為已成功；
- 因此驅動不會走 sysfs fallback；
- 結果 `adsp_dtb.mdt` / `adsp_dtb.b##` 沒有被完整載入；
- ADSP 雖然能啟動，但音訊 PD / GPR / APM 仍不起來。

正常 Android 的 enforcing 啟動流程則會透過使用者態 fallback，把 firmware 檔案交給驅動，同時讓 ueventd 套用裝置權限規則。

因此本專案採用：

```text
enforcing 1 秒左右
  → 寫 boot_adsp/boot
  → 等待 ADSP 與韌體載入
  → 恢復 permissive，讓 recovery UI 正常運作
```

這不是長久關閉 SELinux，而是只在關鍵載入窗口對齊正常開機行為。

## 7. adsprpc 裝置權限

`audioadsprpcd` 必須以 `media:media` 執行，與廠商服務一致。但只改服務身分還不夠，因為 Skyward 的 ueventd 不會完整套用廠商規則，裝置可能仍是 `root:root`。

實際遇到：

```text
/dev/adsprpc-smd          0600 root:root
/dev/adsprpc-smd-secure   0600 root:root
```

`media` 程序無法開啟，audio PD 就起不來。最終設定：

```toml
[[owners]]
user = "media"
group = "media"
mode = 0o664
paths = ["/dev/adsprpc-smd"]

[[owners]]
user = "media"
group = "media"
mode = 0o644
paths = ["/dev/adsprpc-smd-secure"]
```

可用以下指令檢查：

```sh
ls -lZ /dev/adsprpc-smd /dev/adsprpc-smd-secure
ps -A | grep audioadsprpcd
```

## 8. PDR：audio_pd 為什麼必須存在

`frpc-adsprpc` 很早就會註冊 PDR lookup：

```text
adsprpc: fastrpc_setup_service_locator: pdr_add_lookup enabled for avs/audio
(audio_pdr_adsprpc, msm/adsp/audio_pd)
```

但這只表示核心「正在等」audio PD，不代表 ADSP 已經建立它。

正常系統中，`pd-mapper` 會在 ADSP 啟動前註冊 QMI servreg。ADSP 啟動後向它查詢 domain list，才建立：

```text
msm/adsp/audio_pd
msm/adsp/sensor_pd
msm/adsp/charger_pd
```

audio PD 建立後，透過 QMI 發出 PDR indication：

```text
PDR: Indication received from msm/adsp/audio_pd, state: 0x1fffffff
fastrpc_pdr_cb: msm/adsp/audio_pd (audio_pdr_adsprpc) is up for PDR on lpass
```

接下來才會出現：

```text
gpr_adsp_up: Q6 is Up
apm is up
Sound card pineapple-mtp-snd-card registered
```

**因此，`pd-mapper` 不是可選的偵錯工具，而是本平台 audio PD 生命週期的必要一環。**

## 9. 不要用 MSS 來補音訊

曾嘗試啟動 MSS：

```sh
echo start > /sys/class/remoteproc/remoteproc2/state
```

結果：

1. 狀態短暫變成 `running`；
2. 沒有產生 audio_pd PDR；
3. 沒有產生 `Q6 is Up` 或 `apm is up`；
4. 約一分鐘後看門狗重置，裝置進入 EDL。

原因有三：

- MSS 是 cellular modem，不是 ADSP audio PD 的 mapper；
- 本核心的 modem firmware watchdog 有問題；
- 啟動 MSS 對 recovery 聲卡沒有幫助，只會增加系統不穩定風險。

最終配置保持：

```text
remoteproc2 (MSS): offline
ADSP: running
```

同理，啟動 ADSP 也應使用 `/sys/kernel/boot_adsp/boot`，而不是直接寫 remoteproc 的 `state`，以確保 adsp-loader 選擇正確的 `adsp_dtb` 韌體。

## 10. 聲卡註冊成功，為什麼還不能直接播音

實測把 `tinyplay`、`tinymix`、`tinycap` 與 `libtinyalsa.so` 放進 recovery 後：

- `HW_REFINE`、`HW_PARAMS`、`SW_PARAMS`、`SYNC_PTR`、`PREPARE` 多數成功；
- 實際 `WRITEI_FRAMES` 回傳 `EINVAL`；
- 相同操作在正常 Android 上也重現；
- `tinycap` 的 `READI_FRAMES` 也失敗。

檢查 `/proc/asound/pcm` 後發現，38 個 PCM 全是 DPCM 後端，例如：

- `CODEC_DMA-LPAIF_*`
- `MI2S-LPAIF_*`
- `snd-soc-dummy-dai`
- `msm_dp_audio`
- `btfm_*`

沒有可直接播放的 `MultiMedia*` 前端 PCM。播放圖由 ADSP 側的 AGM / PAL 建立，`libagmclient.so` 還依賴 HIDL：

```text
vendor.qti.hardware.AGM@1.0::IAGM
```

recovery 缺少 `hwservicemanager`，因此 HIDL / AGM service 無法建立。這就是「40 個聲卡節點都在，但 tinyplay 仍不能播音」的原因。

TFA98xx 功放控制是可用的，例如：

- `TFA Profile speaker`
- `TFA Mute unmute`
- `TFA98XX Volume 180`
- `TFA98XX ANA Volume 12`
- `TFA Stop`

但這些只能證明 I²C / SoundWire 功放通路正常，不能代替 DSP 播放圖。若要真正播音，仍需啟動完整 Audio HAL、AGM/PAL 與 `hwservicemanager`，已超出目前精簡 recovery 的合理範圍。

## 11. 驗證清單

### 11.1 模組與延遲裝置

```sh
cat /proc/modules
cat /sys/kernel/debug/devices_deferred
ls /sys/kernel/debug/asoc/dais
ls /sys/kernel/debug/asoc/components
```

若 debugfs 尚未掛載：

```sh
mount -t debugfs none /sys/kernel/debug
```

重點：`devices_deferred` 不應再有：

```text
soc:spf_core_platform:sound
```

### 11.2 服務與權限

```sh
ps -A | grep -E 'pd-mapper|audioadsprpcd'
ls -lZ /dev/adsprpc-smd /dev/adsprpc-smd-secure
```

預期：

- `pd-mapper` 以 system 身分常駐；
- `audioadsprpcd` 以 media 身分常駐；
- adsprpc 節點可由 media 存取。

### 11.3 DSP 與聲卡日誌

```sh
dmesg | grep -E 'adsp_dtb|adsp.b|audio_pd|PDR|Q6 is Up|apm is up|Sound card'
```

成功順序應類似：

```text
adsp-loader 載入 adsp_dtb / adsp.b##
PDR: Indication received from msm/adsp/audio_pd
fastrpc_pdr_cb: ... audio_pd ... is up
gpr_adsp_up: Q6 is Up
spf-core-platform ... apm is up
msm_asoc_machine_probe: Sound card pineapple-mtp-snd-card registered
```

### 11.4 ALSA 節點

```sh
ls /dev/snd | wc -l
cat /proc/asound/cards
cat /proc/asound/pcm
```

本機成功狀態：

```text
/dev/snd：40 個節點
card 0：pineapple-mtp-snd-card
```

## 12. 常見故障與定位

| 症狀 | 優先檢查 |
|---|---|
| `/dev/snd` 只有 `timer` | 模組是否 bring-up 中斷；`rfkill` 是否載入 |
| `audioadsprpcd` / `pd-mapper` 都不在 | 是否有模組失敗讓整個 bring-up 中止 |
| ADSP running，但沒有 `audio_pd` PDR | `pd-mapper` 是否啟動、firmware 分割區是否掛載、`adspua.jsn` 是否存在 |
| `q6 state is down` / `apm is not up` | ADSP 是否用 `boot_adsp/boot` 啟動、`adsp_dtb` 是否載入 |
| `cannot find cdc gpio info` | 補 `pinctrl_lpi_dlkm` |
| `failed to get swr pin state` | LPI pinctrl provider 缺失，TX/RX macro 會永久 defer |
| `sound` 留在 `devices_deferred` | 用 `/sys/kernel/debug/asoc/dais` 與正常系統比對缺少的 DAI |
| `Unknown symbol rfkill_alloc` | 顯式載入 `system_dlkm` 的 `rfkill` |
| media 程序打不開 adsprpc | 檢查服務身分與 `[[owners]]` 權限 |
| 40 個節點齊全但 tinyplay 失敗 | 不是模組問題；檢查 AGM/PAL/HIDL 播放路徑 |

另外，`msm_cdc_pinctrl_get_gpiodata: platform device not found!` 在正常系統聲卡註冊後也會出現，**不是本問題的致命錯誤**。真正需要重視的是前面的 `cannot find cdc gpio info`。

## 13. 最終心智模型

可以把這台裝置的 recovery 音訊啟動記成四句話：

1. **模組負責把 ASoC 零件裝齊**：LPASS、SoundWire、codec、machine driver、FastRPC。
2. **pd-mapper 負責告訴 DSP 要開哪些保護域**：沒有它，就沒有 `audio_pd`。
3. **ADSP 與 PDR 負責把 DSP 音訊框架喚醒**：Q6 up、APM up。
4. **ASoC machine driver 最後完成綁定**：聲卡註冊，ALSA 節點出現。

任何一步缺失，後面都不會憑空發生。這也是為什麼單純 insmod 一個 `machine_dlkm`、單純啟動 ADSP，或單純把服務改成 root，都無法解決問題。

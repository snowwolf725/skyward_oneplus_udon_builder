# `flashtool.sh` 呼叫鏈（A/B 系統更新）

Skyward 在安裝 A/B 系統更新時，會啟動 recovery ramdisk 內的整包刷寫腳本。**依 `ota.rs:7` 的常數與裝置上實際存在的檔案核對，這台機器（OnePlus Ace 2、代號 `udon`）被啟動的是 `/system/bin/flashtool.sh`（腳本自稱 FlashTool V3.9，性質是 TWRP 風格的第三方整包刷寫腳本），不是 AOSP 的 `update_engine_sideload`。**

這個替換來自本 fork 的 `patch2` 提交（`b93ebf7`），它同時改了程式路徑常數與參數格式，所以原版 `update_engine_sideload` 雖然還在 ramdisk 裡，卻已經沒有任何程式碼會去啟動它。

## 呼叫圖

```mermaid
flowchart TD
    A["receive()<br/>adb sideload · run.rs:243"] --> I
    B["serve_local()<br/>本機檔案 / 系統請求 · run.rs:294"] --> I
    I["install()<br/>辨識 package · run.rs:432"] -- "Package::Update<br/>run.rs:437" --> U
    U["update_system()<br/>run.rs:565 · 檢查槽位 / 電量 / snapshot"] -- "run.rs:602" --> P
    P["apply()<br/>run.rs:692 · 啟動外部程式"] -- "ota::arguments()" --> C
    C["Command::new(ota::PROGRAM)<br/>ota.rs:7 常數 · run.rs:699"] -- "spawn()<br/>run.rs:714" --> E
    E["/system/bin/flashtool.sh<br/>skyward-pack 由 tools/ 打包"] --> T1
    E --> T2
    E --> T3
    T1["unzip → payload -o<br/>解出各分區 img"]
    T2["lpmake + lpdump<br/>重組 super.img"]
    T3["cat &gt; /dev/block/by-name/*_a<br/>bootctl set-active-boot-slot 0"]

    classDef skyward fill:#E6F1FB,stroke:#378ADD,color:#0C447C;
    classDef external fill:#FAEEDA,stroke:#BA7517,color:#633806;
    classDef tool fill:#EEF3E7,stroke:#6E8B3D,color:#33421A;
    class A,B,I,U,P,C skyward;
    class E external;
    class T1,T2,T3 tool;
```

藍色是 Skyward 自身程式碼，橙色是外部腳本，綠色是腳本再往下呼叫的 ramdisk 工具。

## 直接呼叫位置

**路徑常數** — `crates/skyward-install/src/ota.rs:7`（`patch2` 改過）

```rust
pub const PROGRAM: &str = "/system/bin/flashtool.sh";
```

**真正啟動處理序** — `crates/skyward-install/src/run.rs:692-714`，位於 `apply()` 內：

```rust
fn apply<S>(ctx: &Context, mount: &Mount<S>, update: &Update) -> Result<i32> {
    ...
    let mut command = std::process::Command::new(ota::PROGRAM);        // 699 行
    command
        .args(ota::arguments(fuse::PACKAGE, update, status_fd))       // 701 行
        .stdin(Stdio::null())
        .stdout(Stdio::null())                                        // 腳本 stdout 被丟棄
        .stderr(Stdio::piped());                                      // 只讀 stderr
    ...
    let mut child = command.spawn()                                    // 714 行
        .with_context(|| format!("start {}", ota::PROGRAM))?;
```

`pre_exec` 會把 `status_fd` 的 `FD_CLOEXEC` 清掉，讓管線跨 `exec` 保留；腳本正是靠這個 fd 回報進度。

**參數組裝** — `crates/skyward-install/src/ota.rs:11-18`，是**位置參數**，不是 `update_engine` 的長選項：

```text
$1 = /sideload/package.zip
$2 = --offset=<payload_offset>
$3 = --headers=<update.properties>
$4 = <status_fd>            ← 腳本開頭 export OUTFD=$4
```

腳本只用到 `$1`（套件路徑）與 `$4`（回報 fd），`$2`/`$3` 它完全不讀。參數之所以仍保留這兩個欄位，是因為 `ota::arguments()` 原本為 `update_engine_sideload` 而寫（`--payload=file://… --offset=… --headers=… --status_fd=…`），改成位置形式後只為了讓 `$4` 落在正確位置。

> `ota.rs` 檔尾的單元測試 `the_command_line_is_the_one_recovery_builds` 期望的仍是舊的 `--payload=` / `--status_fd=` 格式，與目前實作不符，跑 `cargo test` 會失敗。這是 `patch2` 留下的落差，不是文件寫錯。

## 呼叫鏈文字版

| 步骤 | 函式 | 位置 | 说明 |
|---|---|---|---|
| 1 | `receive()` | `run.rs:243` | 接收 `adb sideload` 送来的 package |
| 1 | `serve_local()` | `run.rs:294` | 接收本机档案 / 系统要求的 package |
| 2 | `install()` | `run.rs:432` | `package::identify()` 辨识类型 |
| 3 | `update_system()` | `run.rs:437`、`565` | 仅 `Package::Update` 分支进入；`skyward_vab::current_slot()` 要求 A/B，再检查电量、snapshot、是否需确认清除资料 |
| 4 | `apply()` | `run.rs:602`、`692` | 先卸載 `/metadata`，再启动脚本并追踪进度，结束后重新挂回 |
| 5 | `Command::new(...)` | `run.rs:699` | 使用绝对路径启动，不依赖 `PATH` |
| 6 | `.spawn()` | `run.rs:714` | 产生子进程，读取 status pipe 与 stderr（并存到 `/skyward/run/update_engine.log`） |

## `flashtool.sh` 自己做了什麼

依腳本實際內容（10280 bytes、`0755`、`#!/system/bin/sh`），順序如下：

1. `get_slot()` 從 `/proc/cmdline` 與 `/proc/bootconfig` 取 `androidboot.slot_suffix`，印在 banner 上（本機為 `_b`）。
2. 印出「This package is an official package tool for TWRP assisted browsing」與 FlashTool V3.9 banner。
3. `unzip -o "$package" payload.bin -d /sdcard/tmp/tmp`，只解出 `payload.bin`。
4. `checkImg`：印 10 條 `PartitionInfo new <分區> readonly`（super、boot、dtbo、engineering_cdt、init_boot、splash、vbmeta、vbmeta_system、vbmeta_vendor、vendor_boot），再印 `Will overwrite existing partitions.`；接著 `ui_print "Hashing partition 0 (super)"`。
5. `payload -o $tmpdir/payload payload.bin` 把各分區解成獨立 `.img`。
6. 再從 zip 取出 `META-INF/com/android/metadata`，讀 `version_name_show` 與 `product_name`，用一張硬編碼清單判斷版本地區（見下方「這台機器的實際情況」）。
7. 缺 `my_company.img` / `my_preload.img` 時，從 `/system/lib64/` 補底圖。
8. 刪掉 `modemst1`、`modemst2`、`ocdt`、`persist`、`recovery.img`（刻意不刷，保護基頻校準與本 recovery）。
9. `mksuper`：先把清單上的 17 個 `.img`（`my_bigball`、`my_carrier`、`my_company`、`my_engineering`、`my_heytap`、`my_manifest`、`my_preload`、`my_product`、`my_region`、`my_stock`、`odm`、`product`、`system`、`system_dlkm`、`system_ext`、`vendor`、`vendor_dlkm`）`mv` 到 `$tmpdir/super`，再用 `lpdump` 取三個尺寸、以 `lpmake` 依該目錄內容逐一分區組成 `super.img`。本機實測帶入的值是 `--metadata-size 65536`、`--device super:15032385536`、`--group qti_dynamic_partitions_a:15028191232`，另固定加 `--super-name super --virtual-ab -block-size=4096 --metadata-slots 3 --group cow:0 -F`（`-block-size` 是腳本原本的單一橫線寫法，未改動），且只建立 `_a` 分區。之後印 `Hashing partition 1 (boot)`。
10. `flashImg`：對 `$tmpdir/payload` 內**剩下的**每個 img 執行 `cat $file > /dev/block/by-name/${name}_a`（同一行連寫兩次，第二次是多餘的），**寫入目標寫死為 `_a`，不看 `$slot`**。注意動態分區在 `/dev/block/by-name` 底下沒有節點，所以被留在 payload 目錄的動態分區映像會寫失敗，而腳本沒有 `set -e`、也沒有 `|| abort`，失敗會靜默跳過。這一步之前印 `Hashing partition 2 (dtbo)`，之後印 `Hashing partition 3 (init_boot)`。
11. `cat $tmpdir/super.img > /dev/block/by-name/super`，整顆 super 覆寫；之後印 `Hashing partition 4 (engineering_cdt)`。
12. `bootctl set-active-boot-slot 0` 然後 `resetprop ro.boot.slot_suffix _a`：把下次開機固定到 A 槽。
13. 清掉 `/sdcard/tmp/tmp`，最後 `verifyPart` 用 `echo` 印 `Hashing partition 5..9`（走 stdout）。

腳本原生的 ARB 檢查（`check()` 呼叫 `arbscan` 比對 xbl/abl）目前是**註解掉的**，所以 `arbscan` 雖然被打包進去，執行時不會被呼叫；連帶 `choose()`（用 `getevent` 等音量鍵）也不會觸發。

## Skyward 從腳本收到什麼

`apply()` 的迴圈只解析兩種東西：status fd 上的行（`ota::status()`）與 stderr 上的行（`ota::log()`）。對照腳本實際輸出：

| 腳本輸出 | 走哪個 fd | Skyward 的處理 | 結果 |
|---|---|---|---|
| `ui_print <任意文字>` | status fd + stderr | `ota::status()` 只認 `Step N/N` 與 `Error applying update: N` | 絕大多數被忽略 |
| `progress 0.1 10` | status fd | 沒有 `ui_print ` 前綴，`status()` 直接回 `None` | 忽略；進度改由 FUSE 讀取量推算 |
| `PartitionInfo new X readonly` ×10 | stderr | `Log::Partition` | `partitions += 1`（累計 10） |
| `Will overwrite existing partitions.` | stderr | `Log::Overwriting` | 送出 `Event::Overwriting`，UI 標記「可能無法開機」 |
| `Hashing partition 0..4 (…)`（用 `ui_print`） | stderr | `Log::Hashing` | 進入 `Stage::Verifying` |
| `Hashing partition 5..9 (…)`（用 `echo`） | **stdout** | stdout 被設為 `Stdio::null()`，讀不到 | **遺失** |
| `Error applying update: N` | — | — | **從未出現**；失敗只有 `abort` 後的 exit code 1 |

三個由此產生的落差（不是 bug 清單，是現況描述）：

1. **第 3 步永遠不會出現。** `Stage::Finishing` 靠 `ui_print Step 2/2` 觸發，腳本沒有這一行。
2. **驗證進度最多停在 5/10。** `PartitionInfo` 有 10 條，`count = partitions.max(index + 1)` 因此是 10；但只有 index 0–4 走 stderr，畫面最多顯示「（5/10）」、進度條約 40%。
3. **「寫入」這一步幾乎不會出現。** `verifying` 一旦被設定就不會清空，而 `finishing` 永遠是 `false`，所以 `Hashing partition 0 (super)` 一出現，stage 就固定成 `Verifying`；而這一行在解包之前就印了。結果是整個安裝過程幾乎都顯示第 2 步，`mount.followed()` 算出來的位元組進度只在最初幾百毫秒看得到（若真的顯示下去，也會因為整包 `unzip` 在解壓階段就讀完 payload 而提早滿格）。

失敗處理也跟著變了：`update_system()` 對非 0 的結束碼回 `Done::Engine(code)`，而這裡的 `code` 是 shell 的 `1`，不是 `update_engine` 的 `ErrorCode`。所以 `ota::Trouble`（簽章、空間不足、驗證失敗等對照表）在這條路徑上永遠不會被用到，UI 只能顯示通用失敗。

## 兩個注意點

1. **被呼叫的程式是 Skyward 打包進去的，被繞過的才是原廠的。** `skyward-pack` 的 `add_tools()`（`patch2` 新增）會把 `tools/` 下的檔案原樣放進 `system/bin`、`tools/lib64` 放進 `system/lib64`（只收檔案，子目錄本身跳過）。目前 `tools/` 有 16 個檔案、`tools/lib64` 有 6 個，共 22 個全部進了 udon 鏡像；與 OTA 直接相關的是這 7 個：

   | 檔案 | 大小 | 來源 |
   |---|---|---|
   | `system/bin/flashtool.sh` | 10280 | `tools/` |
   | `system/bin/payload` | 4562920 | `tools/` |
   | `system/bin/lpmake` | 975784 | `tools/` |
   | `system/bin/lpdump` | 1726992 | `tools/` |
   | `system/bin/arbscan` | 1063184 | `tools/`（執行時未用） |
   | `system/lib64/my_company.img` | 335872 | `tools/lib64/` |
   | `system/lib64/my_preload.img` | 2150400 | `tools/lib64/` |

   相對地，`system/bin/update_engine_sideload`（2308768 bytes、`0755`）來自 `stock/recovery_stock.img` 原有 ramdisk，打包時原樣保留，但已無人呼叫。原版說明「`skyward-pack` 沒有 `rd.add` 它」對 `update_engine_sideload` 仍成立，對 `flashtool.sh` 則相反。

2. **`adb sideload` 本身不等於呼叫它。** `skyward-install/src/adb.rs` 是 Skyward 自己實作的 adb 協定，用來接收 package 並掛到 `/sideload/package.zip`（`fuse::PACKAGE`）。只有當 `package::identify()` 判定為 A/B 更新包時才會轉交 `flashtool.sh`；img、zip script、system 等類型走 Skyward 自己的流程。

## 這台機器的實際情況

| 項目 | 實測值 | 與腳本的關係 |
|---|---|---|
| A/B 槽位 | `ro.boot.slot_suffix = _b`，`bootctl get-active-boot-slot` = 1 | 腳本仍把映像寫進 `_a`，最後 `set-active-boot-slot 0`，所以裝完必定從 A 開機 |
| super | `/dev/block/sda6`，`Size: 15032385536`、`Metadata max size` 65536，目前 metadata slot count 為 2 | 腳本讀到的 `supersize`/`metadatasize` 與上列相符；但它固定用 `--metadata-slots 3` 重建，與現況 2 不同（是否相容未實測） |
| 分區組 | `qti_dynamic_partitions_a` / `_b`，各 `15028191232` bytes | 腳本 `groupsize` 取 `lpdump` 第二條 `Maximum size:`，正好落在 `_a`，數值相符 |
| 動態分區 | 每槽 17 個，全在 super 內（`/dev/block/by-name` 沒有任何 dlkm 節點）：`system`、`system_ext`、`vendor`、`product`、`my_product`、`odm`、`my_engineering`、`vendor_dlkm`、**`odm_dlkm`**、`my_stock`、`my_heytap`、`my_carrier`、`my_region`、`my_company`、`my_preload`、`my_bigball`、`my_manifest` | 腳本 `mksuper` 的清單同樣是 17 個，但**多了 `system_dlkm`、少了 `odm_dlkm`**（`system_dlkm` 在這台機器上不存在）。結果是 `odm_dlkm.img` 留在 payload 目錄，`flashImg` 寫 `by-name/odm_dlkm_a` 失敗（節點不存在）且不報錯，新組的 super 就缺 `odm_dlkm_a` |
| 裝置識別 | `ro.product.device = ossi`、`ro.product.model = ossi`、序號 `28805c76` | `package::check` 要求 `ota-type=AB` 且 `pre-device` 含 `ossi`（`pre-device` 另外允許硬編碼的 `OP5929L1`、`OP595DL1` 兩個 OnePlus 12 系列別名，對 udon 無作用），否則回 `Refusal::OtherDevice`；套件若帶 `serialno` 也會比對 |
| 版本地區判斷 | `product_name` 清單只有 `PJD110`/`CPH2573`/`CPH2581EEA`/`CPH2581`/`CPH2583`（OnePlus 12 系列） | `ossi` 不在表內，banner 會顯示 `Unknown Version`；不影響後續流程 |
| 必要工具 | `unzip`、`payload`、`lpmake`、`lpdump`、`bootctl`、`resetprop`、`getevent`、`grep` 全在 `/system/bin` | 缺任一項腳本會在對應步驟 `abort` |
| 工作目錄 | `/sdcard/tmp/tmp`，`/sdcard` 需可寫 | 解包全部經過這裡，空間不足會 `abort "File corrupted"` 或 `abort "$tmpdir/super.img not exist!"` |

最後提醒一句：這條路徑**不是無縫 A/B 更新**，而是「解包 → 重組 super → 直接覆寫分區」的整包還原。super 只有一顆，`cat super.img > /dev/block/by-name/super` 會同時蓋掉 `_a` 與 `_b` 的邏輯分區，等於把目前執行中的 `_b` 系統一併刪掉；接著腳本再把開機槽指向 `_a`。`/data` 不在腳本處理範圍內（不會清除），仍以原本的 metadata 金鑰加密，只是往後由新寫入的 `_a` 系統去解。

若要在這台機器上真的跑一次，`mksuper` 的清單得先把 `system_dlkm` 換成 `odm_dlkm`（見上表），否則新組的 super 會少一個 A 槽分區；`--metadata-slots 3` 與現況 2 的相容性也建議先確認。

---

本文依 `crates/skyward-install/src/{ota.rs,run.rs}`、`crates/skyward-pack/src/main.rs`、`devices/udon.toml` 與裝置上實跑的 `flashtool.sh` 內容整理，未修改任何程式碼。這台機器尚未實際跑過一次完整 OTA，因此「腳本會產生哪些輸出」是從腳本原始碼推得，不是實測日誌。

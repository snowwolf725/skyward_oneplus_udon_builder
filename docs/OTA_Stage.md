# `Stage` 如何控制安裝步驟

程式裡**沒有 `step = 1/2/3` 這種變數**。步驟編號是隱含在 `Stage` 的列舉變體（variant）裡，再由 UI 的文案表翻譯成「第 N 步，共 3 步」。

需要先說明一點：這套三步的設計是照 `update_engine` 的回報寫的（`ui_print Step 1/2`、`Step 2/2`），但**這台機器實際跑的是 `flashtool.sh`，它從不印 `Step N/N`**，所以實機上只看得到第 1、2 步，第 3 步永遠不會出現。詳見第 5 節。

## 流程圖

```mermaid
flowchart TD
    A["apply() 的迴圈<br/>run.rs:739-767 · 依外部程式輸出"] --> B
    A --> C
    A --> D
    B["Stage::Writing<br/>done = mount.followed()<br/>update_writing → 第 1 步"] --> E
    C["Stage::Verifying<br/>Hashing 日誌 → index<br/>update_verifying → 第 2 步"] --> E
    D["Stage::Finishing<br/>ui_print Step 2/2<br/>update_finishing → 第 3 步"] --> E
    E["Event::Progress(stage)<br/>app/install.rs:259 → Install::Updating.stage"] --> F
    F["update_stage() → 進度卡片<br/>pages.rs:1135 → 第 N 步，共 3 步"]

    classDef code fill:#E6F1FB,stroke:#378ADD,color:#0C447C;
    classDef view fill:#FAEEDA,stroke:#BA7517,color:#633806;
    class A,B,C,D,E code;
    class F view;
```

蓝色是安装器与 UI 状态代码，橙色是最终画面上的步骤文字。`D` 这条路徑在實機上不會被觸發。

## 1. `Stage` 的定义

位于 `crates/skyward-install/src/lib.rs:139-167`。对 A/B 系统更新来说，真正会用到的只有三个变体：

```rust
pub enum Stage {
    Writing { done: u64, total: u64 },                              // 第 1 步
    Verifying { index: usize, count: usize, partition: String },     // 第 2 步
    Finishing,                                                      // 第 3 步
    ...
}
```

其余变体（`Resizing`、`Flashing`、`Script`、`Signature`、`Reflashing`、`Allocating`、`Root`、`Storing`）是刷 img、执行脚本、安装第二系统用的，与这三步无关。其中 `Reflashing` 在「保留本 recovery」的更新收尾時會用到，`update_stage()` 也有對應文案。

## 2. Stage 由安装器产生

在 `crates/skyward-install/src/run.rs` 的 `apply()` 里，也就是启动外部刷写程式的那个函式（`739-767` 行）：

```rust
739  let mut stage = Stage::Writing { done: 0, total };
740  ctx.send(Event::Progress(stage.clone()));       // 先送第 1 步

743  loop {
        // 读取 status fd 与 stderr
745      Ok(Line::Status(Status::Step(step)))  → finishing = step == 2
746      Ok(Line::Status(Status::Error(code))) → error = Some(code)
747      Ok(Line::Log(Log::Partition(_)))      → partitions += 1
748      Ok(Line::Log(Log::Overwriting))       → Event::Overwriting（不改 stage）
749      Ok(Line::Log(Log::Hashing { .. }))    → verifying = Some((index, partition))

754      let now = if finishing {
755          Stage::Finishing
756      } else if let Some((index, partition)) = &verifying {
757          Stage::Verifying { index: *index, count: partitions.max(index + 1), … }
758      } else {
759          Stage::Writing { done: mount.followed(), total }
760      };

761      let moved_on = discriminant(&now) != discriminant(&stage);
762      if now != stage && (moved_on || told.elapsed() >= PROGRESS_EVERY) {
763          stage = now;
764          ctx.send(Event::Progress(stage.clone()));
765          told = Instant::now();
766      }
767  }
```

要点：

- `Writing` 的进度 `done` 来自 `mount.followed()`，也就是 FUSE 挂载 `/sideload/package.zip` 中 `payload_offset..payload_offset+payload_size` 这段已被读取的字节数。
- `Verifying` 由 `Hashing partition N (name)` 日志触发，`index` 是该 partition 的编号，`count` 取 `PartitionInfo` 日志条数与 `index+1` 的较大值。
- `Finishing` 由 `ui_print Step 2/2` 触发。
- `std::mem::discriminant` 用来判断「换步骤」：换变体时立刻发送，没换则每 `PROGRESS_EVERY`（100 ms）才送一次，避免刷屏。

## 3. UI 接收并保存

`crates/skyward-ui/src/app/install.rs:237`：

```rust
Event::Installing { version } => Install::Updating { version, stage: None, overwriting: false }
```

`install.rs:259-267`：

```rust
Event::Progress(stage) => match install {
    Install::Checking { stage: shown, .. }
    | Install::Updating { stage: shown, .. }
    | Install::Flashing { stage: shown, .. }
    | Install::Scripting { stage: shown, .. }
    | Install::Systeming { stage: shown, .. } => *shown = Some(stage),
    _ => {}
},
```

`Event::Overwriting` 另外會把 `overwriting` 設為 true，失敗時用來判斷「可能已寫壞 _a 的系統」。

## 4. 渲染时映射成「第几步」

`crates/skyward-ui/src/pages.rs:1135` 在画进度卡片时调用 `update_stage()`：

```rust
let (detail, done) = update_stage(l, stage.as_ref());
widgets::progress_card(..., &detail, done);
```

`pages.rs:888-906` 的 `update_stage()` 是变体到文案的对应表：

| Stage 变体 | 文案 key | 显示文字 |
|---|---|---|
| `Writing` | `update_writing` | 第 1 步，共 3 步：寫入新系統 {p}% |
| `Verifying` | `update_verifying` | 第 2 步，共 3 步：驗證 {partition}（{n}/{count}） |
| `Finishing` | `update_finishing` | 第 3 步，共 3 步：完成安裝 |
| `Reflashing` | `REFLASHING` | 重寫 Skyward（保留 recovery 時才有） |
| 其余 / `None` | `GETTING_READY` | 準備中（不確定進度） |

进度条也在这里决定：`Writing` 用 `done/total`，`Verifying` 用 `index/count`，`Finishing` 是 `None`（不确定进度）。

## 5. 实机行为：三步只出现两步

`update_engine` 自己只报 `Step 1/2` 和 `Step 2/2`，Skyward 把它拆成 3 步；但這台機器呼叫的是 `flashtool.sh`，狀況變成：

| 现象 | 原因 | 实际画面 |
|---|---|---|
| 第 1 步幾乎看不到 | `Hashing partition 0 (super)` 在解包前就送出，而 `verifying` 一經設定就不清空、`finishing` 又永遠是 `false`，stage 立刻定在 `Verifying` | 開頭閃一下「第 1 步 0%」，隨即跳到第 2 步 |
| 第 3 步不出現 | 腳本從不印 `ui_print Step N/N`，`finishing` 永遠是 `false` | 一直停在「第 2 步，共 3 步」，直到安裝結束直接跳結果 |
| 驗證進度最多到 5/10 | 腳本印 10 條 `PartitionInfo`（`count` = 10），但只有 `Hashing partition 0..4` 走 stderr，5–9 用 `echo` 走 stdout（被 `Stdio::null()` 丟棄） | 進度條 0% → 40%，文字「（1/10）」到「（5/10）」 |
| 位元組進度形同無效 | `mount.follow` 假設按 offset 讀 payload，實際是整包 `unzip`；且 stage 早被 `Verifying` 取代 | 幾乎看不到，若顯示也會提前滿格 |
| 失敗沒有細分原因 | 腳本 `abort` 只回 exit code 1，不印 `Error applying update: N` | 通用失敗訊息，`ota::Trouble` 對照表用不到 |

所以「共 3 步」這個數字是 Skyward 自己定義、寫死在語言檔裡的，與外部程式實際回報無關；在 `update_engine` 路徑上是 3 步，在 `flashtool.sh` 路徑上實際只看到 2 步。

## 想修改時

- 改文案 / 步数文字：`crates/skyward-ui/locales/zh-Hant.toml:707-709`，不用动 Rust；`zh-Hans.toml` 同在 707-709，其餘 13 個語言檔位置不一（例如 `en.toml` 是 807-809），建議直接以 key 名稱搜尋 `update_writing`
- 改何时切到第 2 / 第 3 步：`crates/skyward-install/src/run.rs:739-767` 的判定逻辑
- 改「第 3 步」的觸發條件：`crates/skyward-install/src/ota.rs:30-37` 的 `status()` 只認 `ui_print Step N/N`；若要讓 `flashtool.sh` 也能進第 3 步，得改成認它自己的標記（例如最後的 `Hashing partition 5..9` 或 `Modify active slot`）
- 改进度条算法：`crates/skyward-ui/src/pages.rs:888-906` 的 `update_stage()`
- 讓驗證進度完整：`crates/skyward-install/src/ota.rs:51-63` 的 `log()` 加讀 stdout，或把 `run.rs:701` 的 `.stdout(Stdio::null())` 改成 pipe（目前只讀 stderr）

---

本文依 `crates/skyward-install/src/{lib.rs,run.rs,ota.rs}`、`crates/skyward-ui/src/{pages.rs,app/install.rs}` 與裝置上 `flashtool.sh` 的實際輸出格式整理，未修改任何程式碼。第 5 節的「只出現兩步」是從兩邊程式碼對照推得，尚未實跑一次完整 OTA 驗證。

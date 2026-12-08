# skyward_oneplus_udon_builder
Skyward recovery for OnePlus Ace 2
Skyward is a recovery written in Rust, from scratch.

## 🔔 Device Specifications

| item | value |
|---|---|
| Model | OnePlus Ace 2；中国版 `PHK110`，海外版 `CPH2487`，两者固件互通，这台装的是 `CPH2487`（`ro.build.version.ota` = `CPH2487_11.A.01_001_202411190312`，OTA 号 `CPH2487_14.0.0.810(EX01)`） |
| Code Name | `udon`；Android product 与 `ro.product.*.model` 均为 `ossi` |
| SOC | Qualcomm SM8475（`Snapdragon 8+ Gen 1`） |
| OS | ColorOS 14.1（Android 14）；`ro.build.display.id` = `SKQ1.221119.001 release-keys` |
| Partition | Virtual A/B |
| Display | 6.74", 1240×2772, Tianma NT37705, 120 / 90 / 60 Hz, `ro.sf.lcd_density` = 560 |
| Touch | Synaptics S3910（`/proc/devinfo/tp` 报 AA530027）走 SPI，`synaptics_tcm2` + `oplus_bsp_tp_tcm_S3910`，节点 `/dev/tcm_hbp0`，input 名 `touchpanel`（event8） |
| Haptics | PM8350B `qcom-hv-haptics`（event4，`FF_PERIODIC`），LRA 周期 5882 µs ≈ 170 Hz |
| WLAN | Qualcomm QCA6490 on PCIe（0x1103），`qca_cld3_qca6490` + `icnss2` |
| NFC | `oplus_nfc`：AIDL + NXP HIDL 1.2 + Extns，三个服务常驻 |

This build shares its parts with no other phone: the touchscreen is Synaptics
S3910 with no Goodix and no `hbp_core`, the codec is `wcd938x` (not `wcd939x`),
the speaker amp is `tfa98xx-v6_dlkm`, the NFC chip is `oplus_nfc` (not
`nxp-nci`), an `aw8697` driver is loaded but no such chip sits on the i2c bus,
and `rfkill` is built into the kernel instead of shipping as a module — asking
for it by name aborts the whole module list.

---

## 📊 What this build does on the phone (measured 2026-12-08)

| | item | note |
|---|---|---|
| ✅ | Display and touch | panel mode 1240×2772, `touchpanel` on event8 |
| ✅ | ADB | root shell, no authorization needed |
| ✅ | Vibration | `qcom-hv-haptics` on event4; a click plays 20 ms at 48% and the ticks 108 ms at 41.5% |
| ✅ | Brightness | `panel0-backlight`, `bl_max_level` 4095 |
| ✅ | Keys | `gpio-keys`, `pmic_pwrkey`, `hall_m1120_up/down`, tri-state key |
| ✅ | NFC + key services | nfc@1.2 / nfc_aidl / nfcExtns, keymaster@4.1, keymint, qseecomd, qteeconnector, gatekeeper, boot@1.2 |
| ✅ | Audio | `controlC0` and the pcm devices; `audioadsprpcd` and `pd-mapper` resident |
| ✅ | Wi-Fi link | `wlan0/wlan1/p2p0/wifi-aware0` up, `fs_ready` written, `wpa_supplicant` keeps its control socket |
| ⚠️ | Wi-Fi end to end | the supplicant has to be started by hand or from the UI; scanning from the UI is not yet checked |
| ⚠️ | Decrypting `/data` | the keymaster 4.1 → metadata key path works (dm-17 mounts f2fs), but only when `/tmp/skyward-cli data` is run; the boot sequence does not call it yet |
| ❌ | OTA zip | not implemented |
| ❌ | Plugin manager, Root manager | not implemented |

`servicemanager` and `hwservicemanager` are replaced at boot with the installed
system's own binaries (`/mnt/system/system/bin/...`); the ramdisk ones reject
every AIDL `addService` with `-129`, which keeps the supplicant, keymint and NFC
from registering. The replacement is written to a `.part` file and renamed over
the original, because init is already running the file and a plain write fails
with `Text file busy`.

The ramdisk's own `hwservicemanager` service is renamed and marked `disabled` in
`init.rc` at pack time, so the vendor's `start hwservicemanager` and
`class_start default` both leave it alone and the installed system's one becomes
the single HIDL context manager. With two of them running, every NFC service
registration failed with `-2147483648` and the process aborted once a second.

---

## 📱 Installing Skyward:
Skyward needs an unlocked bootloader. Build the image with the steps below, or
take the zip for this phone from Releases if one is published. Put the phone in
fastboot mode, then flash the image to the recovery partition of the slot the
phone runs from:

```bash
fastboot flash recovery skyward-udon.img
fastboot reboot recovery
```

The phone does not support `fastboot boot`, so the image has to be flashed
before it can be run.

Check the image before flashing it; the slot must match the one the phone boots
from (`ro.boot.slot_suffix`), and a wrong image costs a trip through EDL.

adb in Skyward is a root shell that needs no authorization on the phone: anyone
with the phone and a cable can reach its storage while it is in recovery.

## ⏫️ Feature:
- Display and full touchscreen input
- Vibration and haptic feedback
- Brightness control
- ADB and MTP
- Wi-Fi
- Physical and logical partition flashing
- ZIP and image installation
- Backup and restore
- Factory reset, wipe, and Format Data
- Android data decryption with PIN or password

## ⚠️ Todo:
- Call the decryption job from the boot sequence instead of only from the UI
- Check Wi-Fi scanning end to end from the UI
- Calibrate the motor, or at least keep `lra_frequency_hz` from reading 0
- OTA zip installation
- Plugin system and Plugin Manager
- Root Manager

## 📋 Build
```bash
git clone https://github.com/snowwolf725/skyward_oneplus_udon_builder.git
cd skyward_oneplus_udon_builder
git submodule update --init --remote --recursive
./setup.sh
./build.sh
```

`build.sh` needs the NDK at `ANDROID_NDK_HOME`; a non-interactive shell does not
read `.bashrc`, so export it first:

```bash
export ANDROID_NDK_HOME=$HOME/android-ndk-r30
export PATH=$PATH:$ANDROID_NDK_HOME
```

Without it `cargo ndk` prints *Could not find any NDK* and silently leaves
`target/aarch64-linux-android/release/skyward` at its old build, so only the
packer runs and none of the Rust changes reach the image. Check the log for
`Compiling skyward` before trusting a new image.

When only the packer changed (`crates/skyward-pack`, which rewrites the ramdisk's
`init.rc`), rebuilding just it is enough:

```bash
cargo build --release -p skyward-pack
./target/release/skyward-pack recovery --stock ../stock/recovery_stock.img \
  --binary target/aarch64-linux-android/release/skyward \
  --system-init target/system-init/aarch64-linux-android/release/system-init \
  --config devices/udon.toml \
  --font resources/fonts/MiSansVF.ttf \
  --mono resources/fonts/KirkMono-Regular.ttf \
  --mono-license resources/fonts/KirkMono-OFL.txt \
  --out ../skyward-udon.img
```

To look inside an image without unpacking it:

```bash
./target/release/skyward-pack cat ../skyward-udon.img system/etc/init/hw/init.rc
```

## 🎸 Note
- The device config lives in `skyward/devices/udon.toml`; every value there was
  taken from this phone (`/proc/devinfo`, `ro.sf.lcd_density` in
  `/my_product/build.prop`, `card0-DSI-1/modes`, `/sys/class/qcom-haptics`).
- `ro.build.version.oplusrom` reads empty in recovery, because `/my_product` is
  not mounted there, so the settings page shows `ro.build.display.id` instead of
  a ColorOS version.
- The motor is never calibrated in recovery: `lra_frequency_hz` stays 0 before
  and after a play, so the click is made at the 170 Hz derived from `t_lra_us`.

## 🎉 Credit:
* kirklin
* SorasakiHinaHusband
* TvTzzz

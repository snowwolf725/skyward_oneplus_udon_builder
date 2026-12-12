"""Generate the zhuyin candidate table from Unicode Unihan 16.0.

Usage (in WSL):
    python3 /mnt/c/Users/snowwolf725/AppData/Local/Temp/gen_zhuyin.py \
        > /home/snowwolf725/skyward_oneplus_waffle_builder/skyward/crates/skyward-ui/src/zhuyin_data.rs
"""

import collections
import re
import struct
import sys
import unicodedata

FONT = "/home/snowwolf725/skyward_oneplus_waffle_builder/skyward/resources/fonts/MiSansVF.ttf"

# The five spoken tones. A pinyin syllable without a mark is the neutral tone.
TONE_OF_MARK = {
    "\u0304": "ˉ",  # macron, first tone
    "\u0301": "ˊ",  # acute, second tone
    "\u030c": "ˇ",  # caron, third tone
    "\u0300": "ˋ",  # grave, fourth tone
}
NEUTRAL = "˙"
TONES = ["ˉ", "ˊ", "ˇ", "ˋ", "˙"]


def font_cmap(path):
    """Every code point the UI typeface can draw."""
    data = open(path, "rb").read()
    n = struct.unpack_from(">H", data, 4)[0]
    tables = {}
    for i in range(n):
        tag = data[12 + 16 * i:16 + 16 * i].decode("latin1")
        off, length = struct.unpack_from(">II", data, 12 + 16 * i + 8)
        tables[tag] = (off, length)
    off, _ = tables["cmap"]
    count = struct.unpack_from(">H", data, off + 2)[0]
    subs = []
    for i in range(count):
        pid, eid, at = struct.unpack_from(">HHI", data, off + 4 + 8 * i)
        subs.append(off + at)

    def covers(cp, sub):
        fmt = struct.unpack_from(">H", data, sub)[0]
        if fmt == 4:
            seg_x2 = struct.unpack_from(">H", data, sub + 6)[0]
            ends = sub + 14
            starts = ends + seg_x2 + 2
            deltas = starts + seg_x2
            ranges = deltas + seg_x2
            for k in range(seg_x2 // 2):
                end = struct.unpack_from(">H", data, ends + 2 * k)[0]
                if cp > end:
                    continue
                start = struct.unpack_from(">H", data, starts + 2 * k)[0]
                if cp < start:
                    break
                ro = struct.unpack_from(">H", data, ranges + 2 * k)[0]
                if ro == 0:
                    return True
                delta = struct.unpack_from(">h", data, deltas + 2 * k)[0]
                return (cp + delta) & 0xFFFF != 0 or data[ranges + 2 * k + ro + 2 * (cp - start)] != 0
        if fmt == 12:
            groups = struct.unpack_from(">I", data, sub + 12)[0]
            for k in range(groups):
                start, end, _ = struct.unpack_from(">III", data, sub + 16 + 12 * k)
                if start <= cp <= end:
                    return True
                if cp < start:
                    break
        return False

    return {cp for cp in range(0x4E00, 0xA000) if any(covers(cp, sub) for sub in subs)}


DRAWABLE = font_cmap(FONT)

INITIALS = [
    ("zh", "ㄓ"), ("ch", "ㄔ"), ("sh", "ㄕ"),
    ("b", "ㄅ"), ("p", "ㄆ"), ("m", "ㄇ"), ("f", "ㄈ"),
    ("d", "ㄉ"), ("t", "ㄊ"), ("n", "ㄋ"), ("l", "ㄌ"),
    ("g", "ㄍ"), ("k", "ㄎ"), ("h", "ㄏ"),
    ("j", "ㄐ"), ("q", "ㄑ"), ("x", "ㄒ"),
    ("r", "ㄖ"), ("z", "ㄗ"), ("c", "ㄘ"), ("s", "ㄙ"),
]

FINALS = [
    ("uang", "ㄨㄤ"), ("iang", "ㄧㄤ"), ("iong", "ㄩㄥ"), ("ueng", "ㄨㄥ"),
    ("uan", "ㄨㄢ"), ("ian", "ㄧㄢ"), ("iao", "ㄧㄠ"), ("uai", "ㄨㄞ"),
    ("ang", "ㄤ"), ("eng", "ㄥ"), ("ing", "ㄧㄥ"),
    ("van", "ㄩㄢ"), ("vn", "ㄩㄣ"), ("ve", "ㄩㄝ"),
    ("iou", "ㄧㄡ"), ("uei", "ㄨㄟ"), ("uen", "ㄨㄣ"),
    ("ai", "ㄞ"), ("ei", "ㄟ"), ("ao", "ㄠ"), ("ou", "ㄡ"),
    ("an", "ㄢ"), ("en", "ㄣ"), ("er", "ㄦ"),
    ("ia", "ㄧㄚ"), ("ie", "ㄧㄝ"), ("iu", "ㄧㄡ"), ("in", "ㄧㄣ"),
    ("ua", "ㄨㄚ"), ("uo", "ㄨㄛ"), ("ui", "ㄨㄟ"), ("un", "ㄨㄣ"),
    ("ong", "ㄨㄥ"), ("io", "ㄧㄛ"),
    ("a", "ㄚ"), ("o", "ㄛ"), ("e", "ㄜ"), ("v", "ㄩ"), ("i", "ㄧ"), ("u", "ㄨ"),
]


def plain_and_tone(s):
    """Strip pinyin diacritics, returning the plain syllable and its tone."""
    s = unicodedata.normalize("NFD", s)
    out = []
    tone = NEUTRAL
    for c in s:
        if c in TONE_OF_MARK:
            tone = TONE_OF_MARK[c]
        elif c == "\u0308":  # diaeresis: ü -> v
            if out and out[-1] == "u":
                out[-1] = "v"
            else:
                out.append("v")
        elif unicodedata.category(c) == "Mn":
            pass
        else:
            out.append(c)
    return "".join(out).lower(), tone


def to_zhuyin(pinyin):
    p, _ = plain_and_tone(pinyin)
    if p.startswith("y"):
        r = p[1:]
        if r.startswith("u") and (len(r) == 1 or r[1] in "aen"):
            p = "v" + r[1:]
        elif r.startswith("i"):
            p = r
        else:
            p = "i" + r
    elif p.startswith("w"):
        r = p[1:]
        p = r if r.startswith("u") else "u" + r
    ini = ""
    final = p
    for k, _ in INITIALS:
        if p.startswith(k):
            ini, final = k, p[len(k):]
            break
    zh = dict(INITIALS).get(ini, "")
    if ini in ("j", "q", "x") and final.startswith("u"):
        final = "v" + final[1:]
    if ini in ("zh", "ch", "sh", "r", "z", "c", "s") and final == "i":
        final = ""
    for k, v in FINALS:
        if final == k:
            zh += v
            final = ""
            break
    return (zh, None) if not final else (None, final)


TESTS = {
    "ma": "ㄇㄚ", "bian": "ㄅㄧㄢ", "zhong": "ㄓㄨㄥ", "xian": "ㄒㄧㄢ",
    "lü": "ㄌㄩ", "juan": "ㄐㄩㄢ", "yuan": "ㄩㄢ", "yong": "ㄩㄥ",
    "weng": "ㄨㄥ", "er": "ㄦ", "zhi": "ㄓ", "shi": "ㄕ", "ri": "ㄖ",
    "ju": "ㄐㄩ", "qu": "ㄑㄩ", "xu": "ㄒㄩ", "nü": "ㄋㄩ",
    "you": "ㄧㄡ", "wei": "ㄨㄟ", "yun": "ㄩㄣ", "yi": "ㄧ",
    "wu": "ㄨ", "yin": "ㄧㄣ", "ying": "ㄧㄥ", "yo": "ㄧㄛ",
}
for pinyin, expected in TESTS.items():
    got, rest = to_zhuyin(pinyin)
    assert got == expected, (pinyin, got, expected, rest)
for pinyin, tone in [("mā", "ˉ"), ("má", "ˊ"), ("mǎ", "ˇ"), ("mà", "ˋ"), ("ma", "˙"), ("lǜ", "ˋ")]:
    assert plain_and_tone(pinyin)[1] == tone, (pinyin, plain_and_tone(pinyin))

readings = {}
freq = {}
tghz = set()
xhc = set()
for line in open("/tmp/unihan/Unihan_Readings.txt", encoding="utf-8"):
    if line.startswith("#") or "\t" not in line:
        continue
    p = line.rstrip("\n").split("\t")
    if len(p) < 3:
        continue
    if p[1] == "kMandarin":
        readings[p[0]] = p[2].split()
    elif p[1] == "kHanyuPinlu":
        vals = [int(x) for x in re.findall(r"\(([0-9]+)\)", p[2])]
        freq[p[0]] = max(vals) if vals else 0
    elif p[1] == "kTGHZ2013":
        tghz.add(p[0])
    elif p[1] == "kXHC1983":
        xhc.add(p[0])

unknown = collections.Counter()
plain_groups = collections.defaultdict(list)
toned_groups = collections.defaultdict(list)
for cp, rs in readings.items():
    if not (cp in freq or cp in tghz or cp in xhc):
        continue
    if int(cp[2:], 16) not in DRAWABLE:
        continue
    ch = chr(int(cp[2:], 16))
    rank = (freq.get(cp, 0), cp in tghz, cp in xhc, -int(cp[2:], 16))
    for reading in rs:
        z, rest = to_zhuyin(reading)
        if z is None:
            unknown[rest] += 1
            continue
        _, tone = plain_and_tone(reading)
        plain_groups[z].append((rank, ch))
        toned_groups[z + tone].append((rank, ch))

all_groups = dict(plain_groups)
all_groups.update(toned_groups)
print("plain", len(plain_groups), "toned", len(toned_groups), "chars", sum(len(v) for v in plain_groups.values()), file=sys.stderr)
if unknown:
    print("UNKNOWN", unknown.most_common(20), file=sys.stderr)

q = chr(34)
out = [
    "//! 注音输入法的单字候选表，由 Unicode Unihan 16.0 生成。",
    "//! 数据来源：kMandarin（读音与声调）、kHanyuPinlu（字频）、kTGHZ2013、kXHC1983。",
    "//! Unicode, Inc. Unihan Database，遵守 Unicode Terms of Use。",
    "//! 生成脚本：tools/gen_zhuyin.py。候选按字频降序排列；声调符号附在读音末尾。",
    "",
    "/// 键盘四排的注音符号，比照 Gboard 的排列。",
    "pub const ROWS: [&str; 4] = [",
    "    " + q + "ㄅㄆㄇㄈㄉㄊㄋㄌㄍㄎㄏ" + q + ",",
    "    " + q + "ㄐㄑㄒㄓㄔㄕㄖㄗㄘㄙ" + q + ",",
    "    " + q + "ㄚㄛㄜㄝㄞㄟㄠㄡㄢㄣ" + q + ",",
    "    " + q + "ㄤㄥㄦㄧㄨㄩ" + q + ",",
    "];",
    "",
    "/// 五个声调键；阴平ˉ、阳平ˊ、上声ˇ、去声ˋ、轻声˙。",
    "pub const TONES: &str = " + q + "ˉˊˇˋ˙" + q + ";",
    "",
    "/// 每个读音对应的候选汉字；带声调的键是精确查表，不带声调的是不分调的汇总。",
    "/// 键已排序，可二分查找。",
    "pub const CANDIDATES: &[(&str, &str)] = &[",
]
for z in sorted(all_groups):
    chars = "".join(c for _, c in sorted(all_groups[z], reverse=True))
    out.append("    (" + q + z + q + ", " + q + chars + q + "),")
out += [
    "];",
    "",
    "/// 读音对应的候选汉字；没有这个读音时为空。",
    "pub fn lookup(reading: &str) -> &'static str {",
    "    match CANDIDATES.binary_search_by_key(&reading, |&(key, _)| key) {",
    "        Ok(i) => CANDIDATES[i].1,",
    "        Err(_) => \"\",",
    "    }",
    "}",
    "",
    "#[cfg(test)]",
    "mod tests {",
    "    use super::*;",
    "    #[test]",
    "    fn a_reading_finds_its_characters() {",
    "        assert!(lookup(" + q + "ㄓㄨㄥ" + q + ").starts_with('中'));",
    "        assert!(lookup(" + q + "ㄓㄨㄥˉ" + q + ").starts_with('中'));",
    "        assert!(!lookup(" + q + "ㄇㄚˋ" + q + ").is_empty());",
    "        assert_eq!(lookup(" + q + "ㄉㄉㄉ" + q + "), \"\");",
    "    }",
    "}",
]
sys.stdout.write("\n".join(out) + "\n")

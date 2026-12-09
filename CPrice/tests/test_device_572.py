"""5.72 设备头生成规则回归：偏移表/校验位/skc 末位对齐真机抓包。

真机样本来源：getMoney/5.72.0/http（OnePlus KB2000，443 SNI MITM）。
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "code"))

from dewu572.device import ALT, _OFF_0_12, new_ltk, new_skc, rotate  # noqa: E402

IDX = {c: i for i, c in enumerate(ALT)}

# (s0, 真机校验位) —— 6 个 5.72 真机 ltk 样本
REAL_572_CHECKSUMS = [(45, "6"), (19, "a"), (23, "e"), (17, "8"), (7, "e"), (47, "8")]


def test_off_table_is_572_not_583():
    assert _OFF_0_12 == [0, 45, 14, 31, 10, 37, 29, 13, 23, 36, 18, 17]


def test_ltk_prefix_follows_572_offsets():
    for _ in range(50):
        ltk = new_ltk("abc123")
        assert len(ltk) == 41
        s0 = IDX[ltk[0]]
        for i, off in enumerate(_OFF_0_12):
            assert ltk[i] == ALT[(s0 + off) % 62]
        assert ltk[34:40] == "abc123"


def test_ltk_checksum_matches_real_572_samples():
    for s0, expected in REAL_572_CHECKSUMS:
        got = format(((s0 - 1) % 16 + 2 * (s0 // 32) - 8) % 16, "x")
        assert got == expected, (s0, got, expected)


def test_ltk_checksum_consistent_with_seed():
    for _ in range(50):
        ltk = new_ltk("zzzzzz")
        s0 = IDX[ltk[0]]
        assert ltk[40] == format(((s0 - 1) % 16 + 2 * (s0 // 32) - 8) % 16, "x")


def test_skc_21_ends_with_4():
    for _ in range(50):
        skc = new_skc(21)
        assert len(skc) == 21
        assert skc[-1] == "4"
        assert all(c in ALT for c in skc)


def test_rotate_keeps_lengths_and_suffix():
    headers = {"skc": "a" * 20 + "4", "adi": "x" * 44,
               "ltk": new_ltk("KeepMe"), "shumeiid": "20260101000000" + "f" * 48}
    h = rotate(headers)
    assert len(h["skc"]) == 21 and h["skc"][-1] == "4"
    assert len(h["ltk"]) == 41 and h["ltk"][34:40] == "KeepMe"
    assert len(h["shumeiid"]) == 62

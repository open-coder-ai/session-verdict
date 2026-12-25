"""Made lines, read by `shell_unwrap.unwrapped` and run by bash with stand-in programs: each program bash ran is read.

The seed is fixed. KNOWN holds the numbers of the lines that already differ (the known gaps); a line may leave that set
and none may join it. A new or changed maker in shell_oracle.py makes new lines: list the numbers again then.
"""

import os
import shutil
import subprocess

import pytest
import shell_oracle

SEED, COUNT = 20261225, 1500
KNOWN = frozenset({
    0, 10, 16, 20, 21, 22, 23, 27, 29, 31, 44, 45, 49, 55, 59, 61, 66, 76, 79, 91, 98, 108, 112, 114, 116, 118, 121,
    123, 139, 144, 149, 150, 153, 154, 155, 161, 164, 193, 202, 207, 208, 223, 227, 231, 232, 233, 237, 241, 243,
    246, 248, 254, 257, 258, 259, 261, 268, 269, 278, 279, 284, 297, 309, 312, 314, 323, 330, 331, 332, 339, 343,
    347, 350, 366, 379, 383, 387, 392, 397, 410, 419, 421, 426, 432, 436, 438, 439, 441, 460, 464, 468, 482, 484,
    485, 486, 495, 505, 507, 510, 518, 524, 525, 531, 536, 554, 560, 561, 565, 570, 572, 576, 585, 587, 588, 591,
    595, 599, 600, 601, 615, 625, 626, 632, 638, 651, 654, 661, 663, 665, 667, 683, 692, 701, 704, 711, 712, 728,
    729, 733, 736, 737, 741, 747, 748, 756, 759, 763, 771, 779, 785, 786, 789, 790, 807, 810, 812, 813, 819, 834,
    850, 858, 861, 865, 866, 867, 870, 871, 873, 875, 876, 891, 896, 898, 901, 902, 908, 909, 910, 919, 921, 927,
    934, 941, 947, 953, 962, 964, 968, 971, 978, 980, 988, 993, 995, 997, 1005, 1007, 1008, 1013, 1016, 1029, 1033,
    1035, 1037, 1041, 1047, 1048, 1053, 1073, 1076, 1086, 1099, 1107, 1110, 1111, 1115, 1136, 1144, 1148, 1154,
    1157, 1162, 1163, 1164, 1165, 1167, 1168, 1171, 1180, 1181, 1182, 1188, 1190, 1192, 1219, 1220, 1234, 1238,
    1244, 1248, 1250, 1255, 1256, 1267, 1277, 1279, 1286, 1288, 1292, 1300, 1306, 1316, 1322, 1327, 1339, 1340,
    1346, 1348, 1349, 1360, 1367, 1369, 1375, 1386, 1388, 1390, 1397, 1409, 1419, 1420, 1426, 1441, 1442, 1449,
    1451, 1458, 1459, 1462, 1471, 1472, 1476, 1478, 1481, 1482, 1486, 1488,
})


def _bash_major():
    """The major version of the bash on PATH, 0 where there is none or the stand-ins cannot run (Windows)."""
    if os.name == "nt" or not shutil.which("bash") or not shutil.which("sh") or not shutil.which("xargs"):
        return 0
    out = subprocess.run(["bash", "-c", "echo ${BASH_VERSINFO[0]}"], capture_output=True, text=True, check=False)
    return int(out.stdout.strip() or 0)


@pytest.mark.skipif(_bash_major() < 5, reason="needs bash 5, sh and xargs, and stand-ins that are shell scripts")
def test_each_program_bash_runs_is_read(tmp_path):
    """No line outside the known gaps has a program, or a program's words, that bash ran and the reader did not give."""
    found, taken = shell_oracle.walk(SEED, COUNT, str(tmp_path))
    new = [(n, kind, line, detail) for line, _, kind, detail, n in found if kind != "ghost" and n not in KNOWN]
    assert taken > COUNT * 0.85
    assert not new, f"{len(new)} new differences, the first: {sorted(new)[:5]}"

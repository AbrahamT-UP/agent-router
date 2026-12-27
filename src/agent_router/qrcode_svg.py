"""T14a 纯标准库二维码生成：字节模式、纠错等级 M、版本 1–10，输出 SVG 字符串。

不依赖任何第三方库：
- 数据编码：字节模式（UTF-8），版本 1–9 字符计数 8 位，版本 10 为 16 位
- 纠错：Reed-Solomon（GF(256)，本原多项式 0x11D），等级 M
- 自动选最小可用版本，自动选罚分最低的掩码
- 输出：白底黑模块的 SVG，每格一个 <rect>，四周留 4 格静区
"""

from __future__ import annotations

# 纠错等级 M：每版本对应的（每块纠错码字数，[(块数, 每块数据码字数), ...]）
# 数据来自 QR Code 标准表（版本 1–10，纠错 M）
_RS_BLOCKS_M: dict[int, tuple[int, list[tuple[int, int]]]] = {
    1: (10, [(1, 16)]),
    2: (16, [(1, 28)]),
    3: (26, [(1, 44)]),
    4: (18, [(2, 32)]),
    5: (24, [(2, 43)]),
    6: (16, [(4, 27)]),
    7: (18, [(4, 31)]),
    8: (22, [(2, 38), (2, 39)]),
    9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}

# 各版本的定位校正图案中心坐标
_ALIGN_CENTERS: dict[int, list[int]] = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

MAX_VERSION = 10
ECC_LEVEL_M_FORMAT_BITS = 0


class QrError(Exception):
    """二维码生成失败（消息为中文）。"""


# ---------------------------------------------------------------------------
# GF(256) 与 Reed-Solomon
# ---------------------------------------------------------------------------

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree: int) -> list[int]:
    """生成 (x - α^0)(x - α^1)...(x - α^(degree-1)) 的系数（高次在前）。"""
    gen = [1]
    for i in range(degree):
        nxt = [0] * (len(gen) + 1)
        alpha = _GF_EXP[i]
        for j, coef in enumerate(gen):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, alpha)
        gen = nxt
    return gen


def _rs_encode(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = buf[i]
        if coef:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data):]


# ---------------------------------------------------------------------------
# 数据码字与版本选择
# ---------------------------------------------------------------------------


def _data_capacity_codewords(version: int) -> int:
    _ec, groups = _RS_BLOCKS_M[version]
    return sum(count * size for count, size in groups)


def _total_codewords(version: int) -> int:
    ec_len, groups = _RS_BLOCKS_M[version]
    return _data_capacity_codewords(version) + ec_len * sum(c for c, _s in groups)


def _choose_version(byte_len: int) -> int:
    for version in range(1, MAX_VERSION + 1):
        count_bits = 8 if version <= 9 else 16
        needed_bits = 4 + count_bits + byte_len * 8
        if needed_bits <= _data_capacity_codewords(version) * 8:
            return version
    raise QrError(
        f"内容太长，超出了二维码版本 10 的容量（最多约 {_max_byte_capacity()} 字节）"
    )


def _max_byte_capacity() -> int:
    # 版本 10 字符计数 16 位：4 + 16 + n*8 <= 216*8
    return (216 * 8 - 4 - 16) // 8


def build_data_codewords(text: str | bytes, version: int | None = None) -> tuple[int, list[int]]:
    """按字节模式生成数据码字（含模式指示、字符计数、终止符和补齐字节）。

    返回 (version, data_codewords)；version 传 None 时自动选最小可用版本。
    """
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    ver = int(version) if version else _choose_version(len(data))
    if ver not in _RS_BLOCKS_M:
        raise QrError(f"只支持二维码版本 1–10，不支持版本 {ver}")
    capacity_bits = _data_capacity_codewords(ver) * 8
    count_bits = 8 if ver <= 9 else 16
    if len(data) >= (1 << count_bits):
        raise QrError("内容太长，字符计数放不下")
    needed_bits = 4 + count_bits + len(data) * 8
    if needed_bits > capacity_bits:
        raise QrError(f"内容太长，放不进版本 {ver} 的二维码")

    bits: list[int] = []

    def push(value: int, width: int) -> None:
        for i in range(width - 1, -1, -1):
            bits.append((value >> i) & 1)

    push(0b0100, 4)  # 字节模式
    push(len(data), count_bits)
    for b in data:
        push(b, 8)
    # 终止符最多 4 个 0
    term = min(4, capacity_bits - len(bits))
    bits.extend([0] * term)
    # 补齐到字节边界
    while len(bits) % 8:
        bits.append(0)

    codewords: list[int] = []
    for i in range(0, len(bits), 8):
        value = 0
        for bit in bits[i : i + 8]:
            value = (value << 1) | bit
        codewords.append(value)
    pad_bytes = (0xEC, 0x11)
    idx = 0
    while len(codewords) < _data_capacity_codewords(ver):
        codewords.append(pad_bytes[idx % 2])
        idx += 1
    return ver, codewords


def _split_blocks(data: list[int], version: int) -> tuple[list[list[int]], list[list[int]]]:
    ec_len, groups = _RS_BLOCKS_M[version]
    blocks: list[list[int]] = []
    offset = 0
    for count, size in groups:
        for _ in range(count):
            blocks.append(list(data[offset : offset + size]))
            offset += size
    ec_blocks = [_rs_encode(block, ec_len) for block in blocks]
    return blocks, ec_blocks


def _interleave(data: list[int], version: int) -> list[int]:
    blocks, ec_blocks = _split_blocks(data, version)
    ec_len = _RS_BLOCKS_M[version][0]
    out: list[int] = []
    max_len = max(len(b) for b in blocks)
    for i in range(max_len):
        for block in blocks:
            if i < len(block):
                out.append(block[i])
    for i in range(ec_len):
        for ec in ec_blocks:
            out.append(ec[i])
    if len(out) != _total_codewords(version):
        raise QrError("二维码码字组装出错")
    return out


def _bytes_to_bits(codewords: list[int]) -> list[int]:
    bits: list[int] = []
    for byte in codewords:
        for i in range(7, -1, -1):
            bits.append((byte >> i) & 1)
    return bits


# ---------------------------------------------------------------------------
# 矩阵
# ---------------------------------------------------------------------------


def _size_for(version: int) -> int:
    return 17 + 4 * version


def _draw_finder(mods: list[list[bool]], func: list[list[bool]], top: int, left: int, n: int) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = top + dr, left + dc
            if not (0 <= r < n and 0 <= c < n):
                continue
            func[r][c] = True
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                on_border = dr in (0, 6) or dc in (0, 6)
                in_center = 2 <= dr <= 4 and 2 <= dc <= 4
                mods[r][c] = bool(on_border or in_center)
            else:
                mods[r][c] = False


def _draw_alignment(mods: list[list[bool]], func: list[list[bool]], cr: int, cc: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            dark = max(abs(dr), abs(dc)) != 1
            mods[cr + dr][cc + dc] = dark
            func[cr + dr][cc + dc] = True


def _format_bits(mask: int) -> int:
    data = (ECC_LEVEL_M_FORMAT_BITS << 3) | (mask & 7)
    rem = data
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((data << 10) | rem) ^ 0x5412


def _version_bits(version: int) -> int:
    rem = version
    for _ in range(12):
        rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
    return (version << 12) | rem


def _reserve_format(func: list[list[bool]], n: int) -> None:
    # 第一份：左上角周围
    for i in range(6):
        func[i][8] = True
    func[7][8] = True
    func[8][8] = True
    func[8][7] = True
    for i in range(9, 15):
        func[8][14 - i] = True
    # 第二份：右上 + 左下
    for i in range(8):
        func[8][n - 1 - i] = True
    for i in range(8, 15):
        func[n - 15 + i][8] = True
    func[n - 8][8] = True


def _set_format(mods: list[list[bool]], n: int, mask: int) -> None:
    bits = _format_bits(mask)
    bit = lambda i: bool((bits >> i) & 1)  # noqa: E731
    for i in range(6):
        mods[i][8] = bit(i)
    mods[7][8] = bit(6)
    mods[8][8] = bit(7)
    mods[8][7] = bit(8)
    for i in range(9, 15):
        mods[8][14 - i] = bit(i)
    for i in range(8):
        mods[8][n - 1 - i] = bit(i)
    for i in range(8, 15):
        mods[n - 15 + i][8] = bit(i)
    mods[n - 8][8] = True  # 固定深色模块


def _draw_version_info(mods: list[list[bool]], func: list[list[bool]], version: int, n: int) -> None:
    if version < 7:
        return
    bits = _version_bits(version)
    for i in range(18):
        bit = bool((bits >> i) & 1)
        a = n - 11 + (i % 3)
        b = i // 3
        mods[b][a] = bit
        func[b][a] = True
        mods[a][b] = bit
        func[a][b] = True


def _mask_bit(mask: int, r: int, c: int) -> bool:
    if mask == 0:
        return (r + c) % 2 == 0
    if mask == 1:
        return r % 2 == 0
    if mask == 2:
        return c % 3 == 0
    if mask == 3:
        return (r + c) % 3 == 0
    if mask == 4:
        return (r // 2 + c // 3) % 2 == 0
    if mask == 5:
        return (r * c) % 2 + (r * c) % 3 == 0
    if mask == 6:
        return ((r * c) % 2 + (r * c) % 3) % 2 == 0
    return ((r + c) % 2 + (r * c) % 3) % 2 == 0


def _penalty(mods: list[list[bool]]) -> int:
    n = len(mods)
    score = 0
    # 规则 1：连续同色 >= 5
    for line in mods:
        run = 1
        for i in range(1, n):
            if line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(n):
        run = 1
        for r in range(1, n):
            if mods[r][c] == mods[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    # 规则 2：2x2 同色块
    for r in range(n - 1):
        for c in range(n - 1):
            v = mods[r][c]
            if v == mods[r][c + 1] == mods[r + 1][c] == mods[r + 1][c + 1]:
                score += 3
    # 规则 3：类似定位图案 1011101 + 4 个浅色
    pat = [True, False, True, True, True, False, True]
    def scan_line(line: list[bool]) -> int:
        total = 0
        for i in range(n - 6):
            if line[i : i + 7] != pat:
                continue
            before_light = i >= 4 and not any(line[i - 4 : i])
            after_light = i + 11 <= n and not any(line[i + 7 : i + 11])
            if before_light or after_light:
                total += 40
        return total
    for line in mods:
        score += scan_line(line)
    for c in range(n):
        col = [mods[r][c] for r in range(n)]
        score += scan_line(col)
    # 规则 4：深浅比例
    dark = sum(1 for row in mods for cell in row if cell)
    total = n * n
    # 与 50% 的偏差每 5% 扣 10 分
    deviation = abs(dark * 100 - total * 50) // total
    score += (deviation // 5) * 10
    return score


def _draw_data(
    mods: list[list[bool]],
    func: list[list[bool]],
    bits: list[int],
) -> None:
    n = len(mods)
    i = 0
    right = n - 1
    while right > 0:
        if right == 6:
            right = 5  # 跳过第 6 列（竖向定时图案）
        upward = ((right + 1) & 2) == 0
        for vert in range(n):
            r = (n - 1 - vert) if upward else vert
            for j in range(2):
                c = right - j
                if func[r][c]:
                    continue
                mods[r][c] = bool(bits[i]) if i < len(bits) else False
                i += 1
        right -= 2


def encode_matrix(text: str | bytes, version: int | None = None) -> tuple[list[list[bool]], int, int]:
    """把文本编成二维码矩阵。返回 (modules, version, mask)。

    modules[row][col] 为 True 表示深色模块。
    """
    ver = int(version) if version else _choose_version(
        len(text.encode("utf-8") if isinstance(text, str) else bytes(text))
    )
    ver, data_codewords = build_data_codewords(text, ver)
    full = _interleave(data_codewords, ver)
    bits = _bytes_to_bits(full)

    n = _size_for(ver)
    mods = [[False] * n for _ in range(n)]
    func = [[False] * n for _ in range(n)]

    _draw_finder(mods, func, 0, 0, n)
    _draw_finder(mods, func, 0, n - 7, n)
    _draw_finder(mods, func, n - 7, 0, n)

    # 定时图案
    for i in range(8, n - 8):
        mods[6][i] = i % 2 == 0
        func[6][i] = True
        mods[i][6] = i % 2 == 0
        func[i][6] = True

    # 定位校正图案
    centers = _ALIGN_CENTERS[ver]
    for cr in centers:
        for cc in centers:
            if (cr <= 8 and cc <= 8) or (cr <= 8 and cc >= n - 9) or (cr >= n - 9 and cc <= 8):
                continue
            _draw_alignment(mods, func, cr, cc)

    _reserve_format(func, n)
    _draw_version_info(mods, func, ver, n)
    mods[n - 8][8] = True
    func[n - 8][8] = True

    _draw_data(mods, func, bits)

    best_mods = None
    best_mask = 0
    best_score = None
    for mask in range(8):
        trial = [row[:] for row in mods]
        for r in range(n):
            for c in range(n):
                if not func[r][c] and _mask_bit(mask, r, c):
                    trial[r][c] = not trial[r][c]
        _set_format(trial, n, mask)
        score = _penalty(trial)
        if best_score is None or score < best_score:
            best_score = score
            best_mask = mask
            best_mods = trial
    assert best_mods is not None
    return best_mods, ver, best_mask


# ---------------------------------------------------------------------------
# SVG 输出
# ---------------------------------------------------------------------------


def matrix_to_svg(modules: list[list[bool]], *, border: int = 4, version: int | None = None) -> str:
    """把矩阵转成 SVG 字符串：白底、黑色模块、四周留静区。"""
    n = len(modules)
    dim = n + border * 2
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'width="{dim}" height="{dim}" shape-rendering="crispEdges" '
        f'role="img" aria-label="配对二维码"'
        + (f' data-version="{version}"' if version is not None else "")
        + f' data-modules="{n}">',
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>',
        '<g fill="#000000">',
    ]
    for r, row in enumerate(modules):
        y = r + border
        for c, dark in enumerate(row):
            if dark:
                parts.append(
                    f'<rect x="{c + border}" y="{y}" width="1" height="1" '
                    f'fill="#000000"/>'
                )
    parts.append("</g>")
    parts.append("</svg>")
    return "".join(parts)


def make_svg(text: str, *, border: int = 4) -> tuple[str, int]:
    """生成二维码 SVG 字符串，返回 (svg, version)。"""
    modules, version, _mask = encode_matrix(text)
    return matrix_to_svg(modules, border=border, version=version), version

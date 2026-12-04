"""TikTok 网页请求的 X-Gnarly 签名和原样查询串处理。"""

import hashlib
import random
import struct
import time
from collections.abc import Callable
from dataclasses import dataclass
from math import floor
from urllib.parse import unquote, urlsplit

DEFAULT_GNARLY_VERSION = "5.1.0"
SITE_VERSION = "5.3.3"
SITE_UBCODE = 14
SITE_SDK = "2.0.0.569"
SITE_COUNTERS = (3, 2)
ALPHABET = "u09tbS3UvgDEe6r-ZVMXzLpsAohTn7mdINQlW412GqBjfYiyk8JORCF5/xKHwacP="
SIGNATURE_KEYS = ("X-Bogus", "X-Gnarly")

# 常量表取自 encode.js 参考实现。
_A = (
    4294967295, 138, 1498001188, 211147047, 253, None, 203, 288, 9, 1196819126,
    3212677781, 135, 263, 193, 58, 18, 244, 2931180889, 240, 173, 268, 2157053261,
    261, 175, 14, 5, 171, 270, 156, 258, 13, 15, 3732962506, 185, 169, 2, 6, 132,
    162, 200, 3, 160, 217618912, 62, 2517678443, 44, 164, 4, 96, 183, 2903579748,
    3863347763, 119, 181, 10, 190, 8, 2654435769, 259, 104, 230, 128, 2633865432,
    225, 1, 257, 143, 179, 16, 600974999, 185100057, 32, 188, 53, 2718276124,
    177, 196, 4294967296, 147, 117, 17, 49, 7, 28, 12, 266, 216, 11, 0, 45, 166,
    247, 1451689750,
)  # fmt: skip
_OT = (_A[9], _A[69], _A[51], _A[92])
_MASK = _A[0]
_UINT32 = _A[77]
_MAGIC = 0x4B
_KEY = struct.Struct("<12I")
_BLOCK = struct.Struct("<16I")
_TEXT_FIELDS = frozenset({3, 4, 5, 9, 10})
_ALPHABET_INDEX = {char: idx for idx, char in enumerate(ALPHABET)}


def _encode_base64(data: bytes) -> str:
    """与 webmssdk 一致的自定义 Base64：只编码完整的 3 字节组，不补 '='。"""
    output: list[str] = []
    for offset in range(0, len(data) - 2, 3):
        word = (data[offset] << 16) | (data[offset + 1] << 8) | data[offset + 2]
        output.append(ALPHABET[(word >> 18) & 63])
        output.append(ALPHABET[(word >> 12) & 63])
        output.append(ALPHABET[(word >> 6) & 63])
        output.append(ALPHABET[word & 63])
    return "".join(output)


def _signed32(value: int) -> int:
    value &= _MASK
    return value - _UINT32 if value & 0x80000000 else value


def _rotl(value: int, bits: int) -> int:
    value &= _MASK
    return _signed32((value << bits) | (value >> (32 - bits)))


def _quarter(state: list[int], a: int, b: int, c: int, d: int) -> None:
    state[a] += state[b]
    state[d] = _rotl(state[d] ^ state[a], 16)
    state[c] += state[d]
    state[b] = _rotl(state[b] ^ state[c], 12)
    state[a] += state[b]
    state[d] = _rotl(state[d] ^ state[a], 8)
    state[c] += state[d]
    state[b] = _rotl(state[b] ^ state[c], 7)


def _block(state: list[int], rounds: int) -> list[int]:
    work = state.copy()
    for round_index in range(rounds):
        if round_index % 2 == 0:
            _quarter(work, 0, 4, 8, 12)
            _quarter(work, 1, 5, 9, 13)
            _quarter(work, 2, 6, 10, 14)
            _quarter(work, 3, 7, 11, 15)
        else:
            _quarter(work, 0, 5, 10, 15)
            _quarter(work, 1, 6, 11, 12)
            _quarter(work, 2, 7, 12, 13)
            _quarter(work, 3, 4, 13, 14)
    # 伪随机数用 JavaScript 里未截成 32 位的完整和。
    return [value + initial for value, initial in zip(work, state, strict=True)]


class _Prng:
    def __init__(self, now_ms: int, random_source: Callable[[], float]) -> None:
        self._state = [
            _A[44],
            _A[74],
            _A[10],
            _A[62],
            _A[42],
            _A[17],
            _A[2],
            _A[21],
            _A[3],
            _A[70],
            _A[50],
            _A[32],
            _signed32(now_ms),
        ]
        self._state.extend(int(_UINT32 * random_source()) for _ in range(3))
        self._cursor = _A[88]

    def next(self) -> float:
        block = _block(self._state, 8)
        low = block[self._cursor]
        high = (block[self._cursor + 8] & 0xFFFFF800) >> 11
        self._cursor = (self._cursor + 1) % 8
        if self._cursor == 0:
            self._state[12] = _signed32(self._state[12] + 1)
        return (low + _UINT32 * high) / 2**53


def _crypt_with_rounds(data: bytes, key: bytes, rounds: int) -> bytes:
    words = _KEY.unpack(key)
    state = [*_OT, *words]
    result = bytearray()
    for offset in range(0, len(data), _BLOCK.size):
        stream = _BLOCK.pack(*(word & _MASK for word in _block(state, rounds)))
        result.extend(
            value ^ mask
            for value, mask in zip(data[offset : offset + _BLOCK.size], stream, strict=False)
        )
        state[12] = _signed32(state[12] + 1)
    return bytes(result)


def _crypt(data: bytes, key: bytes) -> bytes:
    words = _KEY.unpack(key)
    rounds = 5 + (sum(word & 15 for word in words) & 15)
    return _crypt_with_rounds(data, key, rounds)


def _encode_fields(fields: dict[int, int | str]) -> bytes:
    payload = bytearray([len(fields)])
    for key, value in sorted(fields.items()):
        if isinstance(value, int):
            encoded = struct.pack(">H", value) if value < 255 * 255 else struct.pack(">I", value)
        else:
            encoded = value.encode("utf-8")
        payload.extend(struct.pack(">BH", key, len(encoded)))
        payload.extend(encoded)
    return bytes(payload)


def gnarly(
    query: str,
    body: str = "",
    user_agent: str = "",
    *,
    version: str = DEFAULT_GNARLY_VERSION,
    ubcode: int = 0,
    counters: tuple[int, int] | None = None,
    extra: dict[int, int | str] | None = None,
    now_ms: int | None = None,
    random_source: Callable[[], float] | None = None,
) -> str:
    """按 X-Gnarly 的 TLV 格式给查询串、正文和 UA 签名。"""
    if now_ms is None:
        now_ms = time.time_ns() // 1_000_000
    fields: dict[int, int | str] = {
        1: 1,
        2: ubcode,
        3: hashlib.md5(query.encode()).hexdigest(),
        4: hashlib.md5(body.encode()).hexdigest(),
        5: hashlib.md5(user_agent.encode()).hexdigest(),
        6: now_ms // 1000,
        7: 1245783967,
        8: (now_ms * 1000) % 2147483648,
        9: version,
    }
    if counters is not None:
        fields[12], fields[13] = counters
    if extra is not None:
        fields.update(extra)
    fields[0] = int(fields[6]) ^ int(fields[7]) ^ int(fields[8]) ^ int(fields[1]) ^ int(fields[2])

    prng = _Prng(now_ms, random.random if random_source is None else random_source)
    key = _KEY.pack(*(floor(_UINT32 * prng.next()) & _MASK for _ in range(12)))
    encrypted = _crypt(_encode_fields(fields), key)
    position = (sum(key) + sum(encrypted)) % (len(encrypted) + 1)
    sealed = bytes([_MAGIC]) + encrypted[:position] + key + encrypted[position:]
    return _encode_base64(sealed)


def raw_bytes(value: str) -> bytes:
    """把自定义 Base64（完整的 4 字符组）解回原始字节。"""
    if not value or any(char not in _ALPHABET_INDEX for char in value):
        raise ValueError("X-Gnarly 含有字母表以外的字符")
    raw = bytearray()
    for offset in range(0, len(value) - 3, 4):
        a = _ALPHABET_INDEX[value[offset]]
        b = _ALPHABET_INDEX[value[offset + 1]]
        c = _ALPHABET_INDEX[value[offset + 2]]
        d = _ALPHABET_INDEX[value[offset + 3]]
        word = (a << 18) | (b << 12) | (c << 6) | d
        raw.extend(((word >> 16) & 0xFF, (word >> 8) & 0xFF, word & 0xFF))
    return bytes(raw)


def _parse_tlv(payload: bytes) -> dict[int, int | str]:
    """读出现有字节里的 TLV 字段（webmssdk 的 Base64 可能丢掉末尾 1–2 个字节）。"""
    if not payload or payload[0] > 20:
        return {}
    fields: dict[int, int | str] = {}
    offset = 1
    for _ in range(payload[0]):
        if offset + 3 > len(payload):
            break
        field, length = struct.unpack_from(">BH", payload, offset)
        start = offset + 3
        offset = start + length
        if field in fields:
            return {}
        data = payload[start : min(offset, len(payload))]
        if field in _TEXT_FIELDS:
            fields[field] = data.decode("latin-1")
        else:
            fields[field] = int.from_bytes(data, "big")
        if offset >= len(payload):
            break
    return fields


def decode_gnarly(value: str) -> dict[int, int | str]:
    """解密 X-Gnarly 签名，取回 TLV 字段。"""
    raw = raw_bytes(value)
    if len(raw) <= _KEY.size + 1 or raw[0] != _MAGIC:
        raise ValueError("X-Gnarly 封装无效")

    sealed = raw[1:]
    # 末尾没丢字节时直接按位置解开。
    fast_pos = sum(sealed) % (len(sealed) - _KEY.size + 1)
    fast_payload = _crypt(
        sealed[:fast_pos] + sealed[fast_pos + _KEY.size :],
        sealed[fast_pos : fast_pos + _KEY.size],
    )
    fast_fields = _parse_tlv(fast_payload)
    if 3 in fast_fields and 9 in fast_fields:
        return fast_fields

    # 真实 webmssdk 签名可能截掉末尾 1–2 个字节，逐个位置和轮数试。
    for cut in range(len(sealed) - _KEY.size + 1):
        key = sealed[cut : cut + _KEY.size]
        cipher = sealed[:cut] + sealed[cut + _KEY.size :]
        for rounds in range(5, 21):
            fields = _parse_tlv(_crypt_with_rounds(cipher, key, rounds))
            if 3 in fields and 9 in fields:
                return fields
    raise ValueError("无法解开 X-Gnarly 内容")


@dataclass(frozen=True)
class SigningParams:
    version: str = SITE_VERSION
    ubcode: int = SITE_UBCODE
    sdk: str = SITE_SDK
    counters: tuple[int, int] = SITE_COUNTERS


def raw_query(url: str) -> str:
    return urlsplit(url).query


def signing_text(query: str) -> str:
    """只从原样查询串里去掉要重签的两个签名。"""
    return "&".join(
        segment
        for segment in query.split("&")
        if segment and segment.partition("=")[0] not in SIGNATURE_KEYS
    )


def replace_param(query: str, name: str, value: str) -> str:
    """原位替换第一个同名参数，没有就追加。"""
    replacement = f"{name}={value}"
    parts = query.split("&") if query else []
    for index, segment in enumerate(parts):
        if segment.partition("=")[0] == name:
            parts[index] = replacement
            break
    else:
        parts.append(replacement)
    return "&".join(parts)


def query_param(query: str, name: str) -> str | None:
    """返回第一个同名参数的原样取值，不做 URL 解码。"""
    for segment in query.split("&"):
        key, sep, value = segment.partition("=")
        if sep and key == name:
            return value
    return None


def extract_signing_params(query: str) -> SigningParams:
    """从拦到的查询串里读签名参数，读不出时用站点默认值。"""
    value = query_param(query, "X-Gnarly")
    if not value:
        return SigningParams()
    try:
        fields = decode_gnarly(unquote(value))
    except ValueError:
        return SigningParams()
    version, ubcode, sdk = fields.get(9), fields.get(2), fields.get(10)
    return SigningParams(
        version=version if isinstance(version, str) else SITE_VERSION,
        ubcode=ubcode if isinstance(ubcode, int) else SITE_UBCODE,
        sdk=sdk if isinstance(sdk, str) else SITE_SDK,
    )


def sign_query(query: str, user_agent: str, *, params: SigningParams = SigningParams()) -> str:
    """在原样的业务参数后追加新签名。"""
    text = signing_text(query)
    value = gnarly(
        text,
        user_agent=user_agent,
        version=params.version,
        ubcode=params.ubcode,
        counters=params.counters,
        extra={
            10: params.sdk,
            11: 1,
            14: (1 << 16) | random.randint(0, 0xFFFF),
            15: random.getrandbits(32),
            16: random.getrandbits(32),
        },
    )
    return f"{text}&X-Bogus=1&X-Gnarly={value}"

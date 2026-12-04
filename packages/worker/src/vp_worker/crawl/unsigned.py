"""免签名作品列表的熔断：平台临时收紧这个接口时先绕开它，直接用签名接口，不再每个达人白跑一趟。

每台节点一个，记最近 WINDOW 次免签名读取的成败；样本够数、成功率低于 SUCCESS_FLOOR 就绕开，
冷却过后放一次试探：读成了恢复先走免签名，没读成冷却加倍（最长 MAX_COOLDOWN）再绕开。
只记接口本身读没读出来（空正文、非 JSON、失败状态、格式不对）；限流、连不上是线路的问题，不记。
"""

import time
from collections import deque

import structlog

log = structlog.stdlib.get_logger(__name__)

WINDOW, MIN_SAMPLES, SUCCESS_FLOOR = 12, 6, 0.3
COOLDOWN, MAX_COOLDOWN = 180.0, 600.0
PROBE_TIMEOUT = 90.0
"""试探这么久没有结论（例如碰上限流、断线）就再放一次。"""


class UnsignedGate:
    def __init__(self) -> None:
        self._outcomes: deque[bool] = deque(maxlen=WINDOW)
        self._cooldown = COOLDOWN
        self._bypass_until: float | None = None
        """绕开到这个时刻（monotonic）；None 表示照常先走免签名。"""
        self._probing = False

    def admit(self) -> bool:
        """这次采集先不先试免签名接口：绕开期间不试，到点后只放一次试探。"""
        if self._bypass_until is None:
            return True
        now = time.monotonic()
        if now < self._bypass_until:
            return False
        self._bypass_until, self._probing = now + PROBE_TIMEOUT, True
        log.info("免签名作品列表冷却到点，放一次试探")
        return True

    def record(self, *, ok: bool) -> None:
        """记一次免签名读取的成败。绕开期间只认试探的结论，绕开前发出的读取不算。"""
        if self._bypass_until is None:
            self._outcomes.append(ok)
            rate = sum(self._outcomes) / len(self._outcomes)
            if len(self._outcomes) >= MIN_SAMPLES and rate < SUCCESS_FLOOR:
                self._bypass(f"最近 {len(self._outcomes)} 次只读成 {rate:.0%}")
        elif self._probing:
            self._probing = False
            if ok:
                self._bypass_until, self._cooldown = None, COOLDOWN
                self._outcomes.clear()
                log.info("免签名作品列表试探读成了，恢复先走它")
            else:
                self._cooldown = min(self._cooldown * 2, MAX_COOLDOWN)
                self._bypass("试探没读成")

    def _bypass(self, reason: str) -> None:
        self._bypass_until = time.monotonic() + self._cooldown
        log.info(
            "免签名作品列表多半读不出，先绕开它直接用签名接口",
            reason=reason,
            seconds=self._cooldown,
        )

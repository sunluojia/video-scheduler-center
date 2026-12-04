"""代理池和线路：文件夹、代理、路由规则、线路状态和线路租约。

节点每次访问外网前按用途（采集、下载）借一条线路，用完归还并报告表现。线路是网站看到的出口：
池里的代理按测出的出口 IP 归并（IPv6 按 /64 网段），动态代理各算一条，直连是节点自己的一条。
线路好坏按用途分开记：一个出口下载被限流，照样可以拿来采集。
租约同时是线路表现的记录，保留一段时间供健康页和数据看板统计。

挑线路用汤普森抽样：每条线路记成功、失败次数（Beta 分布），采集再记平均用时，下载再记平均速度；
借出时按次数抽一个成功率，再乘上相对快慢，取最高的；很久没用的线路按新线路重新试。
每条线路还有节奏间隔：采集的平均用时涨到健康底线的两倍以上（对方开始排队或悄悄限速），
或者被限流、疑似被封，就拉长两次借出之间的间隔，还没报错就先放慢；之后正常又快就慢慢缩回去。
"""

import ipaddress
import random
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID, uuid7

from sqlalchemy import BigInteger, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from vp_center.db.base import Base
from vp_contract import LineUse, Outcome, ProxyProbeResult

MIN_COOLDOWN, MAX_COOLDOWN = 60, 1800
"""失败冷却从 60 秒起，试探失败一次翻一倍，最长 30 分钟。"""
SCORE_LIMIT = 3
"""错误分到这个值，线路进入冷却。"""
THROTTLE_SECONDS = 60
"""限流时对方没给 Retry-After 就等这么久。"""
RATE_LIMITS = (Outcome.THROTTLED, Outcome.RATE_LIMITED)
PRIOR_OK, PRIOR_FAILED = 2.0, 1.0
"""成功、失败次数的起点：新线路按约三分之二的成功率算，抽签时波动大，容易被试到。"""
COUNT_WINDOW, COUNT_DECAY = 40.0, 0.75
"""成功加失败超过 40 次就都打七五折，旧表现慢慢淡出，恢复了的线路很快能重新分到活。"""
FORGET_AFTER = timedelta(minutes=10)
"""这么久没有新表现的线路，旧的次数、用时和速度作废：按新线路抽签，下一次表现从头记，
情况变了的线路（例如慢线路变快了）能重新证明自己。节奏间隔不作废，冷却过后照样从慢节奏恢复。"""
EWMA_WEIGHT = 0.25
"""采集平均用时、下载平均速度（EWMA）里新一次占的比重。"""
SPEED_MIN_BYTES = 2 * 1024 * 1024
"""下载的视频不到 2 MiB 不记速度：小文件的用时主要花在建连接和等首包上，测不出线路快慢。"""
FLOOR_DRIFT = 0.01
"""平均用时高于底线时，底线每次只往上挪差距的 1%：短时拥塞抬不动底线，长期变慢才会被接受。"""
MIN_FLOOR = 100
"""底线不到 100 毫秒时不判拥塞，免得几毫秒的抖动被当成翻倍。"""
CONGESTION = 2.0
"""平均用时超过底线的这么多倍，判为拥塞。"""
CONGESTED_PACE, FAILED_PACE, MAX_PACE = 500, 1000, 15_000
"""节奏间隔（毫秒）：拥塞时从 500 起每次乘 1.5，限流或疑似被封时从 1000 起翻倍，最长 15 秒。"""
IDLE_PACE = 150
"""正常又快时间隔每次打七五折，不到 150 毫秒就归零。"""
SLOW_DOWN = (*RATE_LIMITS, Outcome.SUSPECT, Outcome.PROXY_DOWN)
"""拉长节奏间隔的表现：冷却、限流过后从慢节奏开始恢复，不会一下子又撞上限流。"""


class ProxyKind(StrEnum):
    PROXY = "proxy"
    LOCAL_PORT = "local_port"
    """节点本机的代理端口（例如 VPN 客户端开的），没有主机，只给绑定的节点用。"""


class ProxyProtocol(StrEnum):
    AUTO = "auto"
    """没写协议：测试时先试 SOCKS5 再试 HTTP，按通的写回。"""
    HTTP = "http"
    HTTPS = "https"
    SOCKS5 = "socks5"
    SSH = "ssh"


class ProxyStatus(StrEnum):
    UNTESTED = "untested"
    AVAILABLE = "available"
    UNREACHABLE = "unreachable"
    """测试时连不上或握手失败；重新测试通过才恢复。"""
    AUTH_FAILED = "auth_failed"
    """认证失败；改了凭据重新测试通过才恢复。"""


class RuleKind(StrEnum):
    DIRECT = "direct"
    """节点自己的网络。"""
    POOL = "pool"
    """整个代理池。"""
    FOLDER = "folder"
    """一个文件夹（含子文件夹）里的代理。"""
    PROXY = "proxy"
    """指定的一个代理。"""


class LineState(StrEnum):
    OPEN = "open"
    COOLING = "cooling"
    PROBING = "probing"
    """冷却到期，只放一个申请去试探。"""
    THROTTLED = "throttled"
    """对方限流，期间一个申请都不放。"""


def exit_line(ip: str | None) -> str | None:
    """出口所属的线路：IPv4 按地址，IPv6 按 /64 网段（CDN 通常按 /64 认用户）；不是 IP 时为空。"""
    try:
        address = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return None
    if address.version == 4:
        return str(address)
    return str(ipaddress.ip_network(f"{address}/64", strict=False))


def direct_line(node_id: str) -> str:
    return f"direct:{node_id}"


class ProxyFolder(Base):
    """代理池的文件夹，可以嵌套；同一层按位置排，规则按“优先级”分配时同级沿用这个先后。"""

    __tablename__ = "proxy_folders"

    name: Mapped[str] = mapped_column(String(64))
    position: Mapped[int]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    parent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("proxy_folders.id"), default=None, index=True
    )


class Proxy(Base):
    """一个代理：远程代理，或者绑定在某台节点上的本机端口。"""

    __tablename__ = "proxies"
    __table_args__ = (
        UniqueConstraint("host", "port", "username", "node_id", postgresql_nulls_not_distinct=True),
    )

    port: Mapped[int]
    created_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    kind: Mapped[str] = mapped_column(String(16), default=ProxyKind.PROXY)
    protocol: Mapped[str] = mapped_column(String(8), default=ProxyProtocol.AUTO)
    host: Mapped[str | None] = mapped_column(String(255), default=None)
    username: Mapped[str | None] = mapped_column(String(255), default=None)
    password: Mapped[str | None] = mapped_column(Text, default=None)
    name: Mapped[str] = mapped_column(String(128), default="")
    dynamic: Mapped[bool] = mapped_column(default=False)
    """动态出口：每次连接可能换 IP，按代理单独算一条线路。"""
    refresh_url: Mapped[str | None] = mapped_column(Text, default=None)
    """动态代理换出口的地址，测试前先请求一次。"""
    folder_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("proxy_folders.id"), default=None, index=True
    )
    node_id: Mapped[str | None] = mapped_column(String(128), default=None)
    """只给这台节点用、也只从它测；本机端口必须绑定。"""
    max_leases: Mapped[int | None] = mapped_column(default=None)
    """同时借出的上限；为空用中枢的默认值。"""
    enabled: Mapped[bool] = mapped_column(default=True)
    status: Mapped[str] = mapped_column(String(16), default=ProxyStatus.UNTESTED)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    exit_ip: Mapped[str | None] = mapped_column(String(64), default=None)
    line: Mapped[str | None] = mapped_column(String(160), default=None)
    """所属线路；测试通过才有，没有线路的代理不分配。"""
    latency_ms: Mapped[int | None] = mapped_column(default=None)
    tested_at: Mapped[datetime | None] = mapped_column(default=None)
    tested_by: Mapped[str | None] = mapped_column(String(128), default=None)
    test_task_id: Mapped[UUID | None] = mapped_column(default=None, index=True)
    """还没出结果的测试；作废后迟到的结果不算。"""
    single_mbps: Mapped[float | None] = mapped_column(default=None)
    parallel_mbps: Mapped[float | None] = mapped_column(default=None)
    speed_tested_at: Mapped[datetime | None] = mapped_column(default=None)
    speed_error: Mapped[str | None] = mapped_column(Text, default=None)
    speed_task_id: Mapped[UUID | None] = mapped_column(default=None, index=True)

    @property
    def has_password(self) -> bool:
        return bool(self.password)

    @property
    def testing(self) -> bool:
        return self.test_task_id is not None

    @property
    def measuring(self) -> bool:
        return self.speed_task_id is not None

    @property
    def label(self) -> str:
        if self.name:
            return self.name
        if self.kind == ProxyKind.LOCAL_PORT:
            return f"{self.node_id} 本机端口 {self.port}"
        return f"{self.host}:{self.port}"

    def changed(self, *, address: bool) -> None:
        """地址或凭据改过：重新测试前不分配；地址变了，原来的出口和速度也作废。"""
        self.status, self.error = ProxyStatus.UNTESTED, None
        if address:
            self.exit_ip = self.line = self.latency_ms = None
            self.single_mbps = self.parallel_mbps = self.speed_tested_at = None
            self.speed_error = None

    def tested(self, result: ProxyProbeResult, now: datetime, node_id: str | None) -> None:
        """写回测试结果。只有连不上、握手或认证失败才判代理坏；握手之后的失败算回显服务的问题，
        出口原来测出过就照常可用。"""
        self.test_task_id, self.tested_at, self.tested_by = None, now, node_id
        self.latency_ms, self.error = result.latency_ms, result.error
        if result.protocol and self.protocol == ProxyProtocol.AUTO:
            self.protocol = result.protocol
        outcome, line = result.result, exit_line(result.exit_ip)
        if outcome == "ok" and line is None:
            outcome = "echo_failed"
            self.error = f"回显内容不是 IP 地址：{(result.exit_ip or '')[:60]!r}"
        match outcome:
            case "ok":
                self.status, self.exit_ip = ProxyStatus.AVAILABLE, result.exit_ip
                self.line = f"proxy:{self.id}" if self.dynamic else line
            case "echo_failed":
                self.status = ProxyStatus.AVAILABLE if self.line else ProxyStatus.UNTESTED
            case "auth_failed":
                self.status = ProxyStatus.AUTH_FAILED
            case "unreachable":
                self.status = ProxyStatus.UNREACHABLE


class ProxyRule(Base):
    """路由规则：某个用途走哪里。节点在这个用途上有自己的规则时只用它自己的，否则用全集群的；
    一条规则都没有就直连。数小的优先级先用，这一级都满了、在冷却才用下一级；同一级按权重抽。"""

    __tablename__ = "proxy_rules"
    __table_args__ = (Index("ix_proxy_rules_use", "use", "node_id"),)

    use: Mapped[str] = mapped_column(String(16))
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    node_id: Mapped[str | None] = mapped_column(String(128), default=None)
    """只对这台节点生效；为空对全部节点。"""
    folder_id: Mapped[UUID | None] = mapped_column(ForeignKey("proxy_folders.id"), default=None)
    proxy_id: Mapped[UUID | None] = mapped_column(ForeignKey("proxies.id"), default=None)
    priority: Mapped[int] = mapped_column(default=0)
    weight: Mapped[int] = mapped_column(default=1)
    enabled: Mapped[bool] = mapped_column(default=True)


class ProxyLine(Base):
    """一条线路在一个用途上的状态：错误分、冷却和试探，按 AIMD 调整的同时借出上限，
    以及挑线路用的成功、失败次数、采集用时、下载速度和节奏间隔。

    正常一次错误分减 0.5，可疑加 1、超时这类偶发问题加 0.5，到 3 分冷却；冷却到期只放一个申请
    去试探，成功就恢复，失败冷却时间翻倍。代理连不上直接冷却。限流按 Retry-After 单独记，
    期间一个申请都不放。同时借出的上限：被限流或疑似被封时减半，之后每次正常加 1/上限，
    慢慢涨回满额。

    采集看用时：每个达人的请求量差不多，用时反映出口快慢和对方排队。下载看速度（字节数除以用时）：
    用时取决于视频大小，大文件下得久不说明线路慢。成功、失败次数两种用途都记。
    """

    __tablename__ = "proxy_lines"

    use: Mapped[str] = mapped_column(String(16), primary_key=True)
    key: Mapped[str] = mapped_column(String(160), primary_key=True)
    updated_at: Mapped[datetime]
    score: Mapped[float] = mapped_column(default=0)
    allowed: Mapped[float | None] = mapped_column(default=None)
    """AIMD 调整后的同时借出上限；为空表示满额。"""
    backoff: Mapped[int] = mapped_column(default=0)
    """失败冷却的时长（秒）；不为零表示处在冷却和试探的循环里。"""
    cooldown_until: Mapped[datetime | None] = mapped_column(default=None)
    throttled_until: Mapped[datetime | None] = mapped_column(default=None)
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    ewma_latency_ms: Mapped[float | None] = mapped_column(default=None)
    """采集正常时的平均用时（EWMA，毫秒）；下载不记。"""
    baseline_latency_ms: Mapped[float | None] = mapped_column(default=None)
    """健康时的用时底线：平均用时比它低就立刻跟下来，比它高只慢慢往上挪。"""
    ewma_bps: Mapped[float | None] = mapped_column(default=None)
    """下载正常时的平均速度（EWMA，字节每秒）；只记 2 MiB 以上的视频，采集不记。"""
    alpha_ok: Mapped[float] = mapped_column(default=PRIOR_OK)
    """成功次数（含起点），汤普森抽样用。"""
    beta_fail: Mapped[float] = mapped_column(default=PRIOR_FAILED)
    """失败次数（含起点）。"""
    pacing_ms: Mapped[int] = mapped_column(default=0)
    """两次借出之间至少隔多久（毫秒）；0 表示不限。"""
    next_available_at: Mapped[datetime | None] = mapped_column(default=None)
    """按节奏间隔，下一次最早什么时候能借出；为空或已过表示现在就能借。"""

    @property
    def success_rate(self) -> float:
        return self.alpha_ok / (self.alpha_ok + self.beta_fail)

    @property
    def congested(self) -> bool:
        """采集的平均用时涨到底线的两倍以上：对方开始排队或悄悄限速了。"""
        average, floor = self.ewma_latency_ms, self.baseline_latency_ms
        return (
            average is not None
            and floor is not None
            and floor >= MIN_FLOOR
            and average > CONGESTION * floor
        )

    def state(self, now: datetime) -> LineState:
        if self.throttled_until and self.throttled_until > now:
            return LineState.THROTTLED
        if self.cooldown_until and self.cooldown_until > now:
            return LineState.COOLING
        return LineState.PROBING if self.backoff else LineState.OPEN

    def capacity(self, ceiling: int, now: datetime) -> int:
        """现在最多同时借出几次：平时按 AIMD 上限，试探期只放一个，冷却和限流时不放。"""
        match self.state(now):
            case LineState.OPEN:
                return min(ceiling, int(self.allowed)) if self.allowed else ceiling
            case LineState.PROBING:
                return 1
            case _:
                return 0

    def resume_at(self) -> datetime | None:
        """冷却和限流都结束的时间。"""
        return max((at for at in (self.cooldown_until, self.throttled_until) if at), default=None)

    def paced(self, now: datetime) -> bool:
        """离上一次借出还没到节奏间隔。"""
        return self.next_available_at is not None and self.next_available_at > now

    def dispatch(self, now: datetime) -> None:
        """借出一次：按节奏间隔推迟下一次。"""
        if self.pacing_ms:
            self.next_available_at = now + timedelta(milliseconds=self.pacing_ms)

    def stale(self, now: datetime) -> bool:
        return now - self.updated_at > FORGET_AFTER

    def odds(self, now: datetime) -> tuple[float, float, float | None]:
        """抽签用的成功次数、失败次数和快慢（越大越快：下载是平均速度，采集是平均用时的倒数）；
        很久没有新表现的按新线路算，没有快慢。"""
        if self.stale(now):
            return PRIOR_OK, PRIOR_FAILED, None
        if self.use == LineUse.DOWNLOAD:
            return self.alpha_ok, self.beta_fail, self.ewma_bps
        latency = self.ewma_latency_ms
        return self.alpha_ok, self.beta_fail, 1 / latency if latency else None

    def report(
        self,
        outcome: Outcome,
        now: datetime,
        *,
        probe: bool,
        ceiling: int,
        detail: str | None = None,
        retry_after: float | None = None,
        latency_ms: int | None = None,
        size: int | None = None,
    ) -> None:
        """记下一次使用的表现，size 是下载的视频字节数。认证失败记在代理上，不算线路的。"""
        if self.stale(now):
            self.alpha_ok, self.beta_fail = PRIOR_OK, PRIOR_FAILED
            self.ewma_latency_ms = self.baseline_latency_ms = self.ewma_bps = None
        self.updated_at = now
        if outcome != Outcome.AUTH_FAILED:
            self._learn(outcome, latency_ms, size)
        match outcome:
            case Outcome.NORMAL:
                self.score = max(self.score - 0.5, 0)
                if self.allowed is not None:
                    grown = self.allowed + 1 / self.allowed
                    self.allowed = grown if grown < ceiling else None
                if probe:
                    self.score, self.backoff, self.cooldown_until = 0, 0, None
                    if self.state(now) == LineState.OPEN:
                        self.reason = None
            case Outcome.SUSPECT:
                self._shrink(ceiling)
                self._fail(now, 1, probe, detail)
            case Outcome.TRANSIENT:
                self._fail(now, 0.5, probe, detail)
            case Outcome.PROXY_DOWN:
                self.reason = detail or "代理连不上"
                self._cool(now, min(max(self.backoff * 2, MIN_COOLDOWN), MAX_COOLDOWN))
            case _ if outcome in RATE_LIMITS:
                self._shrink(ceiling)
                until = now + timedelta(seconds=retry_after or THROTTLE_SECONDS)
                self.throttled_until = max(self.throttled_until or until, until)
                self.reason = detail or "被限流"

    def rest(self, now: datetime, seconds: int, reason: str) -> None:
        """歇一会儿，到期直接恢复，不进试探循环；恢复后从慢节奏开始。"""
        self.cooldown_until, self.reason, self.updated_at = (
            now + timedelta(seconds=seconds),
            reason,
            now,
        )
        self._slow_down()

    def _learn(self, outcome: Outcome, latency_ms: int | None, size: int | None) -> None:
        """记成功、失败次数和下载速度，调节奏间隔。"""
        if outcome == Outcome.NORMAL:
            self.alpha_ok += 1
            if latency_ms is not None and self.use == LineUse.CRAWL:
                self._measure(latency_ms)
            else:
                self._ease()
            if latency_ms and size is not None and size >= SPEED_MIN_BYTES:
                self._clock(size * 1000 / latency_ms)
        else:
            self.beta_fail += 1
            if outcome in SLOW_DOWN:
                self._slow_down()
        if self.alpha_ok + self.beta_fail > COUNT_WINDOW:
            self.alpha_ok = max(self.alpha_ok * COUNT_DECAY, 1.0)
            self.beta_fail = max(self.beta_fail * COUNT_DECAY, 1.0)

    def _measure(self, latency_ms: int) -> None:
        """记一次采集用时。底线跟的是平均用时的低点，单次偶然快的请求拉不低它。
        平均用时涨到底线两倍以上就拉长节奏间隔，还没报错先放慢；否则慢慢缩回去。"""
        average = self.ewma_latency_ms
        average = latency_ms if average is None else average + EWMA_WEIGHT * (latency_ms - average)
        floor = self.baseline_latency_ms
        self.ewma_latency_ms = average
        self.baseline_latency_ms = (
            average if floor is None or average < floor else floor + FLOOR_DRIFT * (average - floor)
        )
        if self.congested:
            self.pacing_ms = min(max(int(self.pacing_ms * 1.5), CONGESTED_PACE), MAX_PACE)
        else:
            self._ease()

    def _clock(self, speed: float) -> None:
        """记一次下载速度（字节每秒）。"""
        average = self.ewma_bps
        self.ewma_bps = speed if average is None else average + EWMA_WEIGHT * (speed - average)

    def _ease(self) -> None:
        """正常又不慢：节奏间隔打七五折，太短就归零。"""
        eased = int(self.pacing_ms * 0.75)
        self.pacing_ms = eased if eased >= IDLE_PACE else 0

    def _slow_down(self) -> None:
        self.pacing_ms = min(max(self.pacing_ms * 2, FAILED_PACE), MAX_PACE)

    def _shrink(self, ceiling: int) -> None:
        self.allowed = max(1.0, (self.allowed or ceiling) / 2)

    def _fail(self, now: datetime, weight: float, probe: bool, detail: str | None) -> None:
        """试探失败冷却时间翻倍；平时攒错误分，到线才冷却。试探期间迟到的旧租约不算。"""
        self.reason = detail or self.reason
        if probe:
            self._cool(now, min(max(self.backoff * 2, MIN_COOLDOWN), MAX_COOLDOWN))
        elif self.state(now) == LineState.OPEN:
            self.score += weight
            if self.score >= SCORE_LIMIT:
                self._cool(now, MIN_COOLDOWN)

    def _cool(self, now: datetime, seconds: int) -> None:
        """进入冷却，时长加减 20% 的随机量，免得一批线路同时到期。"""
        self.score, self.backoff = 0, seconds
        self.cooldown_until = now + timedelta(seconds=seconds * random.uniform(0.8, 1.2))


class LineLease(Base):
    """一次借线路：借出时发，归还时附上表现。随节点心跳续期，到期没续上就作废。"""

    __tablename__ = "proxy_leases"
    __table_args__ = (
        Index("ix_proxy_leases_open", "use", "line", postgresql_where=text("released_at IS NULL")),
        Index("ix_proxy_leases_node", "node_id", postgresql_where=text("released_at IS NULL")),
        Index("ix_proxy_leases_acquired_at", "acquired_at"),
        Index("ix_proxy_leases_attempt_id", "attempt_id"),
    )

    node_id: Mapped[str] = mapped_column(String(128))
    session_id: Mapped[UUID]
    """借的时候节点进程的会话；节点重启后旧会话的租约立即收回。"""
    use: Mapped[str] = mapped_column(String(16))
    line: Mapped[str] = mapped_column(String(160))
    acquired_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    id: Mapped[UUID] = mapped_column(primary_key=True, default_factory=uuid7)
    proxy_id: Mapped[UUID | None] = mapped_column(default=None)
    """不设外键：代理删除后记录照常保留。"""
    attempt_id: Mapped[UUID | None] = mapped_column(default=None)
    probe: Mapped[bool] = mapped_column(default=False)
    """试探用的租约：正常就恢复线路，失败冷却时间翻倍。"""
    released_at: Mapped[datetime | None] = mapped_column(default=None)
    outcome: Mapped[str | None] = mapped_column(String(16), default=None)
    """归还时报告的表现；到期或节点重启收回的为空。"""
    detail: Mapped[str | None] = mapped_column(Text, default=None)
    listing_result: Mapped[str | None] = mapped_column(String(16), default=None)
    latency_ms: Mapped[int | None] = mapped_column(default=None)
    """从借到到归还用了多久（毫秒），节点报的。"""
    bytes_transferred: Mapped[int | None] = mapped_column(BigInteger, default=None)
    """下载正常时拉到的视频字节数，节点报的。"""

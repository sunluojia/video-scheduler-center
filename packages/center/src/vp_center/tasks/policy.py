"""失败后怎么办：节点只给失败分类，重试策略由中枢按任务类型决定。"""

from dataclasses import dataclass

from vp_contract import FailClass, FailRequest, TaskKind

LOST = "lost"
"""做到一半就和节点失联、不再重试的失败代码。"""


@dataclass(frozen=True)
class RetryPolicy:
    max_failures: int = 3
    """算次数的失败到这么多次就结束。"""
    backoff: tuple[int, ...] = (60, 300)
    """第 1、2……次失败后各等几秒；次数超出时用最后一个。"""
    wait: int = 30
    """节点说“等一会儿”但没给时间时等几秒。"""
    max_lost: int = 3
    """连续这么多次做到一半就失联（租约到期或节点崩溃重启）就结束，
    免得一个会让节点崩溃的任务反复派下去。"""

    def delay(self, fail: FailRequest, failures: int) -> float | None:
        """多久以后重新排队；None 表示不再重试。failures 已包含这一次。"""
        match fail.fail_class:
            case FailClass.WAIT:
                return self.wait if fail.retry_after is None else fail.retry_after
            case FailClass.RETRY if failures < self.max_failures:
                step = self.backoff[min(failures, len(self.backoff)) - 1]
                return max(step, fail.retry_after or 0)
            case _:
                return None


DEFAULT_POLICY = RetryPolicy()
POLICIES: dict[TaskKind, RetryPolicy] = {
    # 测试结果本身就是结论，不重试。
    TaskKind.PROXY_TEST: RetryPolicy(max_failures=1),
    TaskKind.PROXY_SPEED: RetryPolicy(max_failures=1),
}

"""角色表：每个角色由哪个函数提供处理函数，需要哪些可选依赖。

角色要在 VP_ROLES 里显式打开；装了某个可选依赖只说明“能开”。打开的角色缺依赖时启动即报错，
不等到认领了任务才发现。
处理函数所在模块按需导入，没开的角色不加载它的依赖。
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib import import_module
from importlib.util import find_spec

from vp_contract import Role
from vp_worker.job import RoleHandlers
from vp_worker.settings import WorkerSettings

type Factory = Callable[[WorkerSettings], RoleHandlers]


@dataclass(frozen=True)
class RoleSpec:
    factory: str
    """“模块:函数”，函数收到节点配置，返回这个角色的处理函数。"""
    requires: tuple[str, ...] = ()
    """角色需要的可选依赖（导入名）。"""
    extra: str | None = None
    """提供这些依赖的 vp-worker 可选依赖组。"""


ROLES: dict[Role, RoleSpec] = {
    Role.CRAWL: RoleSpec(
        "vp_worker.crawl.role:handlers", requires=("patchright", "curl_cffi"), extra="crawl"
    ),
    Role.DOWNLOAD: RoleSpec("vp_worker.download:handlers"),
}


class RoleUnavailable(Exception):
    """打开的角色这台机器跑不了。"""


def load(roles: Iterable[Role], settings: WorkerSettings) -> RoleHandlers:
    """检查并加载打开的角色，合并它们的处理函数。"""
    specs = [_spec(role) for role in roles]
    handlers = RoleHandlers()
    for spec in specs:
        module, _, name = spec.factory.partition(":")
        factory: Factory = getattr(import_module(module), name)
        handlers.merge(factory(settings))
    return handlers


def _spec(role: Role) -> RoleSpec:
    if role not in ROLES:
        raise RoleUnavailable(f"角色 {role} 还没有接入")
    spec = ROLES[role]
    if missing := [name for name in spec.requires if find_spec(name) is None]:
        raise RoleUnavailable(
            f"角色 {role} 缺少可选依赖 {'、'.join(missing)}，"
            f"请先安装：uv sync --package vp-worker --extra {spec.extra}"
        )
    return spec

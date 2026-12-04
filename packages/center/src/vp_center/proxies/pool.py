"""代理池和路由规则的维护：文件夹的增删改和整理，代理的添加、导入、修改和批量操作，规则的增删改。

新添加、改过地址或凭据的代理自动派一次测试，通过后才参与分配。停用、删除、改配置只影响之后
借出的线路，正在用的照常用完。被路由规则用着的文件夹和代理不能删，免得线路悄悄变成直连。
"""

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from vp_center.app.errors import Conflict, NotFound, Unprocessable
from vp_center.db.base import utcnow
from vp_center.db.tables import Node
from vp_center.proxies.parsing import parse_line
from vp_center.proxies.probes import Probes
from vp_center.proxies.routing import subtree, tree_order
from vp_center.proxies.schemas import (
    FolderIn,
    FolderPatch,
    FolderView,
    ImportIn,
    ImportResult,
    ImportRow,
    ProxyAction,
    ProxyIn,
    ProxyPage,
    ProxyPatch,
    ProxyView,
    RuleIn,
    RuleView,
)
from vp_center.proxies.tables import (
    LineLease,
    Proxy,
    ProxyFolder,
    ProxyKind,
    ProxyRule,
    RuleKind,
)

CONNECTION = frozenset(
    {"protocol", "host", "port", "username", "password", "dynamic", "refresh_url", "node_id"}
)
"""改了要重新测试的字段。"""
ADDRESS = frozenset({"host", "port", "dynamic", "node_id"})
"""改了出口可能就变了的字段。"""
REQUIRED = frozenset({"protocol", "port", "name", "dynamic", "enabled"})
"""不能清空的字段：修改时给空值等于没给。"""
TARGETS = {RuleKind.DIRECT: "直连", RuleKind.POOL: "整个代理池"}


class Pool:
    def __init__(self, probes: Probes) -> None:
        self._probes = probes

    async def folders(self, session: AsyncSession) -> list[FolderView]:
        """文件夹树，先父后子、同级按位置，带直接放在里面的代理数。"""
        folders = tree_order((await session.scalars(select(ProxyFolder))).all())
        counts = dict(
            (
                await session.execute(
                    select(Proxy.folder_id, func.count())
                    .where(Proxy.folder_id.is_not(None))
                    .group_by(Proxy.folder_id)
                )
            ).all()
        )
        return [
            FolderView.model_validate(folder).model_copy(
                update={"proxies": counts.get(folder.id, 0)}
            )
            for folder in folders
        ]

    async def create_folder(self, session: AsyncSession, body: FolderIn) -> ProxyFolder:
        """新建文件夹，排在同一层最后。"""
        if body.parent_id is not None:
            await _require(session, ProxyFolder, body.parent_id)
        await _unique_name(session, body.name, body.parent_id)
        folder = ProxyFolder(
            name=body.name,
            position=await _next_position(session, body.parent_id),
            parent_id=body.parent_id,
        )
        session.add(folder)
        return folder

    async def change_folder(
        self, session: AsyncSession, folder_id: UUID, body: FolderPatch
    ) -> ProxyFolder:
        """改名、移到别的文件夹下（排在最后），或者调整在同一层的先后。"""
        folder = await _require(session, ProxyFolder, folder_id, lock=True)
        fields = body.model_fields_set
        if "parent_id" in fields and body.parent_id != folder.parent_id:
            if body.parent_id is not None:
                await _require(session, ProxyFolder, body.parent_id)
                everything = (await session.scalars(select(ProxyFolder))).all()
                if body.parent_id in subtree(everything, folder.id):
                    raise Conflict("文件夹不能放进它自己下面")
            folder.parent_id = body.parent_id
            folder.position = await _next_position(session, body.parent_id)
        if body.name is not None:
            await _unique_name(session, body.name, folder.parent_id, folder.id)
            folder.name = body.name
        if body.position is not None:
            others = await session.scalars(
                select(ProxyFolder)
                .where(_children(folder.parent_id), ProxyFolder.id != folder.id)
                .order_by(ProxyFolder.position)
            )
            siblings = list(others)
            siblings.insert(min(body.position, len(siblings)), folder)
            for position, sibling in enumerate(siblings):
                sibling.position = position
        return folder

    async def delete_folder(self, session: AsyncSession, folder_id: UUID) -> None:
        """只删文件夹本身：里面的代理和子文件夹移到上一级。"""
        folder = await _require(session, ProxyFolder, folder_id, lock=True)
        if await session.scalar(select(ProxyRule.id).where(ProxyRule.folder_id == folder.id)):
            raise Conflict("有路由规则用着这个文件夹，先改规则")
        position = await _next_position(session, folder.parent_id)
        children = await session.scalars(
            select(ProxyFolder)
            .where(ProxyFolder.parent_id == folder.id)
            .order_by(ProxyFolder.position)
        )
        for offset, child in enumerate(children):
            child.parent_id, child.position = folder.parent_id, position + offset
        await session.execute(
            update(Proxy).where(Proxy.folder_id == folder.id).values(folder_id=folder.parent_id)
        )
        await session.flush()
        await session.delete(folder)

    async def proxies(
        self,
        session: AsyncSession,
        *,
        folder_id: UUID | None,
        unfiled: bool,
        q: str | None,
        status: str | None,
        offset: int,
        limit: int,
    ) -> ProxyPage:
        """代理列表：选中文件夹时含它的子文件夹；按主机、名称、出口 IP 或节点搜索。"""
        conditions: list[ColumnElement[bool]] = []
        if folder_id is not None:
            everything = (await session.scalars(select(ProxyFolder))).all()
            conditions.append(Proxy.folder_id.in_(subtree(everything, folder_id)))
        elif unfiled:
            conditions.append(Proxy.folder_id.is_(None))
        if q:
            pattern = f"%{q.strip()}%"
            conditions.append(
                or_(
                    Proxy.host.ilike(pattern),
                    Proxy.name.ilike(pattern),
                    Proxy.exit_ip.ilike(pattern),
                    Proxy.node_id.ilike(pattern),
                )
            )
        if status:
            conditions.append(Proxy.status == status)
        total = await session.scalar(select(func.count()).select_from(Proxy).where(*conditions))
        rows = (
            await session.scalars(
                select(Proxy)
                .where(*conditions)
                .order_by(Proxy.created_at, Proxy.id)
                .offset(offset)
                .limit(limit)
            )
        ).all()
        busy = await _leased(session, [proxy.id for proxy in rows])
        return ProxyPage(
            items=[proxy_view(row, busy.get(row.id, 0)) for row in rows], total=total or 0
        )

    async def create(self, session: AsyncSession, body: ProxyIn) -> Proxy:
        await self._references(session, body.folder_id, body.node_id)
        await _no_duplicate(session, body.host, body.port, body.username, body.node_id)
        proxy = Proxy(**body.model_dump(), created_at=utcnow())
        session.add(proxy)
        await self._probes.test(session, [proxy.id])
        return proxy

    async def change(self, session: AsyncSession, proxy_id: UUID, body: ProxyPatch) -> Proxy:
        """只改提交了的字段；地址、协议或凭据变了就作废之前的测试，重新测。"""
        fields = {
            name
            for name in body.model_fields_set
            if name not in REQUIRED or getattr(body, name) is not None
        }
        proxy = await _require(session, Proxy, proxy_id)
        changed = {name for name in fields if getattr(proxy, name) != getattr(body, name)}
        if changed & CONNECTION:  # 先作废没出结果的测试（先锁任务），再锁代理
            [proxy] = await self._probes.forget(session, [proxy_id]) or [None]
        else:
            await session.refresh(proxy, with_for_update=True)
        if proxy is None:
            raise NotFound("没有这个代理")
        if "folder_id" in changed or "node_id" in changed:
            await self._references(session, body.folder_id, body.node_id)
        for name in changed:
            setattr(proxy, name, getattr(body, name))
        if proxy.kind == ProxyKind.LOCAL_PORT and (proxy.node_id is None or proxy.host):
            raise Unprocessable("本机端口要绑定节点，不写主机")
        if proxy.kind == ProxyKind.PROXY and not proxy.host:
            raise Unprocessable("代理要写主机")
        if changed & ADDRESS or "username" in changed:
            await _no_duplicate(
                session, proxy.host, proxy.port, proxy.username, proxy.node_id, proxy.id
            )
        if changed & CONNECTION:
            proxy.changed(address=bool(changed & ADDRESS))
            await self._probes.test(session, [proxy.id])
        return proxy

    async def import_text(self, session: AsyncSession, body: ImportIn) -> ImportResult:
        """逐行识别；认不出的和已有的跳过，其余导入并派测试。预览时只识别。"""
        await self._references(session, body.folder_id, body.node_id)
        existing = await session.execute(
            select(Proxy.host, Proxy.port, Proxy.username, Proxy.node_id)
        )
        known: set[tuple[str | None, int, str | None, str | None]] = {
            (host, port, username, node_id) for host, port, username, node_id in existing
        }
        rows, created, now = [], [], utcnow()
        for number, text in enumerate(body.text.splitlines(), 1):
            if not text.strip() or text.lstrip().startswith("#"):
                continue
            try:
                parsed = parse_line(text)
            except ValueError as error:
                rows.append(ImportRow(line=number, result="invalid", reason=str(error)))
                continue
            key = (parsed.host, parsed.port, parsed.username, body.node_id)
            duplicate = key in known
            known.add(key)
            rows.append(
                ImportRow(
                    line=number,
                    result="duplicate" if duplicate else "new",
                    reason="和已有的代理重复" if duplicate else None,
                    protocol=parsed.protocol,
                    host=parsed.host,
                    port=parsed.port,
                    username=parsed.username,
                    has_password=bool(parsed.password),
                )
            )
            if not duplicate and not body.preview:
                proxy = Proxy(
                    port=parsed.port,
                    created_at=now,
                    protocol=parsed.protocol,
                    host=parsed.host,
                    username=parsed.username,
                    password=parsed.password,
                    folder_id=body.folder_id,
                    node_id=body.node_id,
                )
                session.add(proxy)
                created.append(proxy.id)
        if created:
            await self._probes.test(session, created)
        return ImportResult(rows=rows, created=len(created))

    async def act(self, session: AsyncSession, body: ProxyAction) -> int:
        """批量操作，返回实际处理了几个代理。"""
        chosen = Proxy.id.in_(body.ids)
        match body.action:
            case "enable" | "disable":
                done = await session.scalars(
                    update(Proxy)
                    .where(chosen)
                    .values(enabled=body.action == "enable")
                    .returning(Proxy.id)
                )
                return len(done.all())
            case "move":
                await self._references(session, body.folder_id, None)
                done = await session.scalars(
                    update(Proxy).where(chosen).values(folder_id=body.folder_id).returning(Proxy.id)
                )
                return len(done.all())
            case "delete":
                if await session.scalar(
                    select(ProxyRule.id).where(ProxyRule.proxy_id.in_(body.ids))
                ):
                    raise Conflict("有路由规则用着要删的代理，先改规则")
                proxies = await self._probes.forget(session, body.ids)
                for proxy in proxies:
                    await session.delete(proxy)
                return len(proxies)
            case "test":
                await self._references(session, None, body.node_id)
                return len(await self._probes.test(session, body.ids, body.node_id))
            case "speed":
                await self._references(session, None, body.node_id)
                return len(await self._probes.measure(session, body.ids, body.node_id))

    async def rules(self, session: AsyncSession) -> list[RuleView]:
        rules = await session.scalars(
            select(ProxyRule).order_by(
                ProxyRule.use,
                ProxyRule.node_id.nulls_first(),
                ProxyRule.priority,
                ProxyRule.created_at,
            )
        )
        return [await rule_view(session, rule) for rule in rules]

    async def save_rule(
        self, session: AsyncSession, body: RuleIn, rule_id: UUID | None = None
    ) -> RuleView:
        if body.folder_id is not None:
            await _require(session, ProxyFolder, body.folder_id)
        if body.proxy_id is not None:
            await _require(session, Proxy, body.proxy_id)
        if rule_id is None:
            rule = ProxyRule(**body.model_dump(), created_at=utcnow())
            session.add(rule)
        else:
            rule = await _require(session, ProxyRule, rule_id, lock=True)
            for name, value in body.model_dump().items():
                setattr(rule, name, value)
        return await rule_view(session, rule)

    async def delete_rule(self, session: AsyncSession, rule_id: UUID) -> None:
        await session.delete(await _require(session, ProxyRule, rule_id, lock=True))

    async def _references(
        self, session: AsyncSession, folder_id: UUID | None, node_id: str | None
    ) -> None:
        if folder_id is not None:
            await _require(session, ProxyFolder, folder_id)
        if node_id is not None and await session.get(Node, node_id) is None:
            raise NotFound(f"没有节点 {node_id}")


def proxy_view(proxy: Proxy, in_use: int = 0) -> ProxyView:
    return ProxyView.model_validate(proxy).model_copy(update={"in_use": in_use})


async def rule_view(session: AsyncSession, rule: ProxyRule) -> RuleView:
    """规则连同它指向哪里的名字。"""
    if rule.folder_id is not None:
        target = (await _require(session, ProxyFolder, rule.folder_id)).name
    elif rule.proxy_id is not None:
        target = (await _require(session, Proxy, rule.proxy_id)).label
    else:
        target = TARGETS[RuleKind(rule.kind)]
    return RuleView.model_validate(rule).model_copy(update={"target": target})


async def _leased(session: AsyncSession, proxy_ids: Collection[UUID]) -> dict[UUID, int]:
    rows = await session.execute(
        select(LineLease.proxy_id, func.count())
        .where(
            LineLease.proxy_id.in_(proxy_ids),
            LineLease.released_at.is_(None),
            LineLease.expires_at > utcnow(),
        )
        .group_by(LineLease.proxy_id)
    )
    return {proxy_id: count for proxy_id, count in rows if proxy_id is not None}


LABELS: dict[type, str] = {ProxyFolder: "文件夹", Proxy: "代理", ProxyRule: "路由规则"}


async def _require[T: ProxyFolder | Proxy | ProxyRule](
    session: AsyncSession, model: type[T], key: UUID, *, lock: bool = False
) -> T:
    if (row := await session.get(model, key, with_for_update=lock)) is None:
        raise NotFound(f"没有这个{LABELS[model]}")
    return row


def _children(parent_id: UUID | None) -> ColumnElement[bool]:
    if parent_id is None:
        return ProxyFolder.parent_id.is_(None)
    return ProxyFolder.parent_id == parent_id


async def _next_position(session: AsyncSession, parent_id: UUID | None) -> int:
    last = await session.scalar(select(func.max(ProxyFolder.position)).where(_children(parent_id)))
    return 0 if last is None else last + 1


async def _unique_name(
    session: AsyncSession, name: str, parent_id: UUID | None, folder_id: UUID | None = None
) -> None:
    clash = select(ProxyFolder.id).where(_children(parent_id), ProxyFolder.name == name)
    if folder_id is not None:
        clash = clash.where(ProxyFolder.id != folder_id)
    if await session.scalar(clash):
        raise Conflict("同一层已经有同名的文件夹")


async def _no_duplicate(
    session: AsyncSession,
    host: str | None,
    port: int,
    username: str | None,
    node_id: str | None,
    proxy_id: UUID | None = None,
) -> None:
    """主机、端口、用户名和绑定的节点都相同算重复。"""
    clash = select(Proxy.id).where(
        Proxy.host.is_not_distinct_from(host),
        Proxy.port == port,
        Proxy.username.is_not_distinct_from(username),
        Proxy.node_id.is_not_distinct_from(node_id),
    )
    if proxy_id is not None:
        clash = clash.where(Proxy.id != proxy_id)
    if await session.scalar(clash):
        raise Conflict("已经有相同的代理")

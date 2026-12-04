import { keepPreviousData } from "@tanstack/react-query";
import {
  Activity,
  Gauge,
  LoaderCircle,
  Network,
  Pencil,
  Plus,
  Search,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import { useState } from "react";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { Card, EmptyState, FilterChips, Pager, QueryState } from "@/components/page";
import { StatusOf } from "@/components/status";
import { Button, IconButton } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Checkbox, Input } from "@/components/ui/input";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@/components/ui/menu";
import { Switch } from "@/components/ui/switch";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { confirm } from "@/lib/confirm";
import { ago, count, mbps, millis } from "@/lib/format";
import { nameOf, proxyProtocol, proxyStatus } from "@/lib/labels";
import { useParam } from "@/lib/params";
import { cn } from "@/lib/utils";
import { FolderTree, type Scope } from "./folders";
import { ImportDialog } from "./import-dialog";
import { ProxyDialog } from "./proxy-dialog";
import { folderLabel, useFolders, useNodeIds } from "./shared";

const LIMIT = 100;
const STATUSES = ["", "available", "untested", "unreachable", "auth_failed"];

type Proxy = Schemas["ProxyView"];
type Dialogs = { kind: "proxy"; proxy?: Proxy } | { kind: "import" };

/** 代理池：左边分组，右边代理列表；勾选后批量启用、停用、移动、测试、测速或删除。 */
export function Pool() {
  const [scope, setScope] = useState<Scope>({});
  const [status, setStatus] = useParam("status");
  const [search, setSearch] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<Dialogs>();
  const query = $api.useQuery(
    "get",
    "/api/proxies",
    {
      params: {
        query: {
          folder_id: scope.folderId,
          unfiled: scope.unfiled,
          q: q || undefined,
          status: status || undefined,
          offset,
          limit: LIMIT,
        },
      },
    },
    { placeholderData: keepPreviousData, refetchInterval: 10_000 },
  );
  const narrow = (next: () => void) => {
    next();
    setOffset(0);
    setSelected(new Set());
  };
  const filtered = !!(q || status);
  const actions = (
    <>
      <Button variant="outline" size="sm" onClick={() => setDialog({ kind: "import" })}>
        <Upload />
        批量导入
      </Button>
      <Button size="sm" onClick={() => setDialog({ kind: "proxy" })}>
        <Plus />
        添加代理
      </Button>
    </>
  );

  return (
    <div className="grid gap-6 lg:grid-cols-[208px_minmax(0,1fr)]">
      <aside className="lg:sticky lg:top-6 lg:self-start">
        <FolderTree scope={scope} onChange={(next) => narrow(() => setScope(next))} />
      </aside>
      <div className="min-w-0 space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <FilterChips
            options={STATUSES.map((value) => ({
              value,
              label: value ? proxyStatus[value][0] : "全部状态",
            }))}
            value={status}
            onChange={(value) => narrow(() => setStatus(value))}
          />
          <div className="relative ml-auto w-full sm:w-64">
            <Search className="text-muted-foreground absolute top-2.5 left-2.5 size-4" />
            <Input
              className="pl-8"
              placeholder="名称、主机或出口 IP，回车搜索"
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              onKeyDown={(event) => event.key === "Enter" && narrow(() => setQ(search.trim()))}
            />
          </div>
        </div>

        {selected.size > 0 ? (
          <BatchBar ids={[...selected]} onClear={() => setSelected(new Set())} />
        ) : (
          <div className="flex min-h-10 flex-wrap items-center justify-between gap-2">
            <span className="text-muted-foreground text-sm">
              {query.data && `共 ${count(query.data.total)} 个代理`}
              {q && `，搜索“${q}”`}
            </span>
            <div className="flex gap-2">{actions}</div>
          </div>
        )}

        <Card flush>
          <QueryState
            query={query}
            rows={8}
            isEmpty={(page) => page.items.length === 0}
            empty={
              filtered ? (
                <EmptyState
                  icon={<Search />}
                  title="没有符合条件的代理"
                  action={
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() =>
                        narrow(() => {
                          setStatus("");
                          setSearch("");
                          setQ("");
                        })
                      }
                    >
                      清除筛选
                    </Button>
                  }
                />
              ) : (
                <EmptyState
                  icon={<Network />}
                  title="这里还没有代理"
                  description="添加一个代理，或者粘贴一批代理批量导入；添加后会自动测试。"
                  action={actions}
                />
              )
            }
          >
            {(page) => (
              <>
                <ProxyTable
                  proxies={page.items}
                  selected={selected}
                  onSelect={setSelected}
                  onEdit={(proxy) => setDialog({ kind: "proxy", proxy })}
                />
                <Pager offset={offset} limit={LIMIT} total={page.total} onChange={setOffset} />
              </>
            )}
          </QueryState>
        </Card>
      </div>

      <Dialog open={!!dialog} onOpenChange={(open) => open || setDialog(undefined)}>
        {dialog?.kind === "proxy" && (
          <ProxyDialog
            proxy={dialog.proxy}
            folderId={scope.folderId}
            onDone={() => setDialog(undefined)}
          />
        )}
        {dialog?.kind === "import" && (
          <ImportDialog folderId={scope.folderId} onDone={() => setDialog(undefined)} />
        )}
      </Dialog>
    </div>
  );
}

function ProxyTable({
  proxies,
  selected,
  onSelect,
  onEdit,
}: {
  proxies: Proxy[];
  selected: Set<string>;
  onSelect: (selected: Set<string>) => void;
  onEdit: (proxy: Proxy) => void;
}) {
  const change = $api.useMutation("patch", "/api/proxies/{proxy_id}");
  const all = proxies.every((proxy) => selected.has(proxy.id));
  const toggle = (id: string) => {
    const next = new Set(selected);
    if (!next.delete(id)) next.add(id);
    onSelect(next);
  };
  return (
    <Table>
      <THead>
        <tr>
          <th className="w-8">
            <Checkbox
              aria-label="全选本页"
              checked={all}
              onChange={() => onSelect(new Set(all ? [] : proxies.map((proxy) => proxy.id)))}
            />
          </th>
          <th>代理</th>
          <th>状态 / 出口 IP</th>
          <th className="text-right">延迟</th>
          <th className="text-right">速度</th>
          <th className="text-right">使用中</th>
          <th>启用</th>
          <th />
        </tr>
      </THead>
      <TBody>
        {proxies.map((proxy) => (
          <tr key={proxy.id} className={cn(selected.has(proxy.id) && "bg-primary/5")}>
            <td>
              <Checkbox
                aria-label={`选中 ${proxy.label}`}
                checked={selected.has(proxy.id)}
                onChange={() => toggle(proxy.id)}
              />
            </td>
            <td className="max-w-64">
              <div className="truncate font-medium">{proxy.name || proxy.label}</div>
              <div className="text-muted-foreground truncate text-xs">
                {nameOf(proxyProtocol, proxy.protocol)} ·{" "}
                {proxy.kind === "local_port" ? (
                  <>
                    <span className="font-mono">{proxy.node_id}</span> 本机端口{" "}
                    <span className="font-mono">{proxy.port}</span>
                  </>
                ) : (
                  <span className="font-mono">
                    {proxy.host}:{proxy.port}
                  </span>
                )}
                {proxy.node_id && proxy.kind !== "local_port" && (
                  <>
                    {" "}
                    · 仅 <span className="font-mono">{proxy.node_id}</span> 使用
                  </>
                )}
                {proxy.dynamic && " · 动态 IP"}
              </div>
            </td>
            <td>
              <ProxyState proxy={proxy} />
            </td>
            <td className={cn(numeric, "text-xs whitespace-nowrap")}>{millis(proxy.latency_ms)}</td>
            <td className={cn(numeric, "text-xs whitespace-nowrap")}>
              <ProxySpeed proxy={proxy} />
            </td>
            <td className={cn(numeric, "text-xs")}>
              {proxy.in_use ?? 0}
              {proxy.max_leases && (
                <span className="text-muted-foreground"> / {proxy.max_leases}</span>
              )}
            </td>
            <td>
              <Switch
                checked={proxy.enabled}
                onCheckedChange={(enabled) =>
                  change.mutate({ params: { path: { proxy_id: proxy.id } }, body: { enabled } })
                }
              />
            </td>
            <td>
              <IconButton label="修改" onClick={() => onEdit(proxy)}>
                <Pencil />
              </IconButton>
            </td>
          </tr>
        ))}
      </TBody>
    </Table>
  );
}

function ProxyState({ proxy }: { proxy: Proxy }) {
  const state = proxy.testing ? (
    <span className="text-status-active inline-flex items-center gap-1.5 text-xs">
      <LoaderCircle className="size-3 animate-spin" />
      测试中
    </span>
  ) : (
    <StatusOf labels={proxyStatus} value={proxy.status} />
  );
  const tested = proxy.tested_at
    ? `${ago(proxy.tested_at)}${proxy.tested_by ? `由 ${proxy.tested_by} ` : ""}测试`
    : "还没测试过";
  return (
    <>
      <Tooltip content={proxy.error ? `${tested}：${proxy.error}` : tested}>
        <span className="inline-flex">{state}</span>
      </Tooltip>
      <div className="text-muted-foreground mt-0.5 font-mono text-xs">{proxy.exit_ip ?? "—"}</div>
    </>
  );
}

function ProxySpeed({ proxy }: { proxy: Proxy }) {
  if (proxy.measuring) return <LoaderCircle className="ml-auto size-3 animate-spin" />;
  if (proxy.single_mbps != null)
    return (
      <>
        <div>{mbps(proxy.single_mbps)}</div>
        <div className="text-muted-foreground">并发 {mbps(proxy.parallel_mbps)}</div>
      </>
    );
  if (proxy.speed_error)
    return (
      <Tooltip content={proxy.speed_error}>
        <span className="text-status-failed">测速失败</span>
      </Tooltip>
    );
  return "—";
}

/** 勾选后出现的批量操作条，替换掉列表上方的添加按钮。 */
function BatchBar({ ids, onClear }: { ids: string[]; onClear: () => void }) {
  const { data: folders = [] } = useFolders();
  const nodes = useNodeIds();
  const act = $api.useMutation("post", "/api/proxies/batch");
  const run = (action: Schemas["ProxyAction"]["action"], extra = {}, done = "") =>
    act.mutate(
      { body: { action, ids, ...extra } },
      {
        onSuccess: ({ count: number }) => {
          toast.success(`${done || "已处理"} ${number} 个代理`);
          if (action === "delete" || action === "move") onClear();
        },
      },
    );
  const fromNode = (action: "test" | "speed", verb: string) => (
    <MenuContent align="start">
      <MenuItem onSelect={() => run(action, {}, `已开始${verb}`)}>自动选择节点</MenuItem>
      {nodes.length > 0 && <MenuSeparator />}
      {nodes.map((node) => (
        <MenuItem key={node} onSelect={() => run(action, { node_id: node }, `已开始${verb}`)}>
          用 <span className="font-mono">{node}</span> {verb}
        </MenuItem>
      ))}
    </MenuContent>
  );

  return (
    <div className="border-primary/30 bg-primary/5 flex min-h-10 flex-wrap items-center gap-2 rounded-lg border px-3 py-1.5">
      <span className="mr-1 text-sm">
        已选 <span className="font-semibold tabular-nums">{ids.length}</span> 个
      </span>
      <Button size="sm" variant="outline" onClick={() => run("enable", {}, "已启用")}>
        启用
      </Button>
      <Button size="sm" variant="outline" onClick={() => run("disable", {}, "已停用")}>
        停用
      </Button>
      <Menu>
        <MenuTrigger asChild>
          <Button size="sm" variant="outline">
            移动到…
          </Button>
        </MenuTrigger>
        <MenuContent align="start" className="max-h-80 overflow-y-auto">
          <MenuItem onSelect={() => run("move", { folder_id: null }, "已移出分组")}>
            移出分组
          </MenuItem>
          {folders.length > 0 && <MenuSeparator />}
          {folders.map((folder) => (
            <MenuItem
              key={folder.id}
              className="whitespace-pre"
              onSelect={() => run("move", { folder_id: folder.id }, "已移动")}
            >
              {folderLabel(folder)}
            </MenuItem>
          ))}
        </MenuContent>
      </Menu>
      <Menu>
        <MenuTrigger asChild>
          <Button size="sm" variant="outline">
            <Activity />
            测试
          </Button>
        </MenuTrigger>
        {fromNode("test", "测试")}
      </Menu>
      <Menu>
        <MenuTrigger asChild>
          <Button size="sm" variant="outline">
            <Gauge />
            测速
          </Button>
        </MenuTrigger>
        {fromNode("speed", "测速")}
      </Menu>
      <div className="ml-auto flex gap-2">
        <Button
          size="sm"
          variant="destructive"
          onClick={async () => {
            const ok = await confirm({
              title: `删除选中的 ${ids.length} 个代理？`,
              description: "有路由规则指向的代理不能删，先改规则。",
              action: "删除",
              destructive: true,
            });
            if (ok) run("delete", {}, "已删除");
          }}
        >
          <Trash2 />
          删除
        </Button>
        <Button size="sm" variant="ghost" onClick={onClear}>
          <X />
          取消选择
        </Button>
      </div>
    </div>
  );
}

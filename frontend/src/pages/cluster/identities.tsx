import { Flame, RefreshCw, UserRound, UserX } from "lucide-react";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { Card, EmptyState, FilterChips, QueryState } from "@/components/page";
import { Legend, SegmentBar, Status, StatusOf } from "@/components/status";
import { Button, IconButton } from "@/components/ui/button";
import { NativeSelect } from "@/components/ui/input";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { confirm } from "@/lib/confirm";
import { ago } from "@/lib/format";
import { identityState, segmentsOf } from "@/lib/labels";
import { useParam } from "@/lib/params";
import { cn } from "@/lib/utils";

const STATES = ["", "ready", "in_use", "warming", "cooling", "stale", "retired"] as const;

/** 采集身份：各采集节点心跳报来的身份（未登录的浏览器访客），可以单个重新预热或淘汰。 */
export function Identities() {
  const [nodeId, setNodeId] = useParam("node");
  const [state, setState] = useParam("state");
  const query = $api.useQuery(
    "get",
    "/api/cluster/identities",
    {
      params: {
        query: {
          node_id: nodeId || undefined,
          state: (state || undefined) as Schemas["IdentityState"] | undefined,
        },
      },
    },
    { refetchInterval: 5_000 },
  );
  const refreshPool = $api.useMutation("post", "/api/cluster/nodes/{node_id}/identities/refresh", {
    onSuccess: () => toast.success("已通知节点全部重新预热，下一次心跳生效"),
  });
  const refresh = $api.useMutation(
    "post",
    "/api/cluster/nodes/{node_id}/identities/{identity_id}/refresh",
    { onSuccess: () => toast.success("已通知节点重新预热这个身份") },
  );
  const retire = $api.useMutation(
    "post",
    "/api/cluster/nodes/{node_id}/identities/{identity_id}/retire",
    { onSuccess: () => toast.success("已通知节点淘汰这个身份，随后补一个新的") },
  );

  return (
    <QueryState
      query={query}
      rows={6}
      isEmpty={(board) => board.nodes.length === 0}
      empty={
        <EmptyState
          icon={<UserRound />}
          title="还没有采集节点上报身份"
          description="开了采集角色的节点上线后，会随心跳报来自己的身份池。"
        />
      }
    >
      {(board) => (
        <div className="space-y-6">
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            {board.nodes.map((node) => {
              const segments = segmentsOf(identityState, node.counts ?? {});
              return (
                <Card
                  key={node.node_id}
                  title={
                    <span className="flex items-center gap-2">
                      <span className="font-mono">{node.node_id}</span>
                      <Status
                        label={node.online ? "在线" : "离线"}
                        tone={node.online ? "done" : "failed"}
                      />
                    </span>
                  }
                  extra={
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={!node.online || refreshPool.isPending}
                      onClick={() =>
                        refreshPool.mutate({ params: { path: { node_id: node.node_id } } })
                      }
                    >
                      <Flame />
                      全部重新预热
                    </Button>
                  }
                >
                  <div className="space-y-3">
                    <SegmentBar segments={segments} className="h-2" />
                    <Legend segments={segments} />
                    <p className="text-muted-foreground text-xs">
                      目标 {node.target ?? 0} 个可用 · 最多同时预热 {node.warm_slots ?? 0} 个
                    </p>
                  </div>
                </Card>
              );
            })}
          </div>

          <div className="space-y-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <FilterChips
                options={STATES.map((value) => ({
                  value,
                  label: value ? identityState[value][0] : "全部状态",
                }))}
                value={state}
                onChange={setState}
              />
              <NativeSelect
                className="h-8 w-44"
                value={nodeId}
                onChange={(event) => setNodeId(event.target.value)}
              >
                <option value="">全部节点</option>
                {board.nodes.map((node) => (
                  <option key={node.node_id} value={node.node_id}>
                    {node.node_id}
                  </option>
                ))}
              </NativeSelect>
            </div>
            <Card flush>
              {board.items.length === 0 ? (
                <EmptyState
                  title="没有符合条件的身份"
                  action={
                    (state || nodeId) && (
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          setState("");
                          setNodeId("");
                        }}
                      >
                        清除筛选
                      </Button>
                    )
                  }
                />
              ) : (
                <Table>
                  <THead>
                    <tr>
                      <th>身份</th>
                      <th>节点</th>
                      <th>状态</th>
                      <th className="text-right">连续失败</th>
                      <th>预热线路</th>
                      <th>浏览器</th>
                      <th>预热时间</th>
                      <th>会话过期</th>
                      <th>冷却结束</th>
                      <th>最近使用</th>
                      <th className="text-right">操作</th>
                    </tr>
                  </THead>
                  <TBody>
                    {board.items.map((item) => {
                      const path = {
                        params: { path: { node_id: item.node_id, identity_id: item.id } },
                      };
                      const live = item.online && item.state !== "retired";
                      return (
                        <tr key={`${item.node_id}/${item.id}`}>
                          <td>
                            <Tooltip content={<span className="font-mono">{item.id}</span>}>
                              <span className="font-mono text-xs">{item.id.slice(0, 8)}</span>
                            </Tooltip>
                          </td>
                          <td className="font-mono text-xs">{item.node_id}</td>
                          <td>
                            {item.retire_reason ? (
                              <Tooltip content={`淘汰原因：${item.retire_reason}`}>
                                <span className="inline-flex">
                                  <StatusOf labels={identityState} value={item.state} />
                                </span>
                              </Tooltip>
                            ) : (
                              <StatusOf labels={identityState} value={item.state} />
                            )}
                          </td>
                          <td className={numeric}>{item.strikes ?? 0}</td>
                          <td className="max-w-44 truncate font-mono text-xs">
                            {item.line ?? "—"}
                          </td>
                          <td className="text-xs">{item.browser ?? "—"}</td>
                          <td className="text-xs whitespace-nowrap">{ago(item.warmed_at)}</td>
                          <td className="text-xs whitespace-nowrap">{ago(item.expires_at)}</td>
                          <td
                            className={cn(
                              "text-xs whitespace-nowrap",
                              item.cooldown_until && "text-status-attention-fg",
                            )}
                          >
                            {item.cooldown_until ? ago(item.cooldown_until) : "—"}
                          </td>
                          <td className="text-xs whitespace-nowrap">
                            {item.retired_at
                              ? `${ago(item.retired_at)}淘汰`
                              : ago(item.last_used_at)}
                          </td>
                          <td className="text-right whitespace-nowrap">
                            <IconButton
                              label="立即重新预热（跳过冷却）"
                              disabled={!live}
                              onClick={() => refresh.mutate(path)}
                            >
                              <RefreshCw />
                            </IconButton>
                            <IconButton
                              label="淘汰并补一个新身份"
                              disabled={!live}
                              onClick={async () => {
                                const ok = await confirm({
                                  title: "淘汰这个身份？",
                                  description: "节点会丢掉它的会话，随后预热一个新身份补上。",
                                  action: "淘汰",
                                  destructive: true,
                                });
                                if (ok) retire.mutate(path);
                              }}
                            >
                              <UserX />
                            </IconButton>
                          </td>
                        </tr>
                      );
                    })}
                  </TBody>
                </Table>
              )}
            </Card>
          </div>
        </div>
      )}
    </QueryState>
  );
}

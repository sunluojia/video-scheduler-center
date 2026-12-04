import { HardDrive, ListChecks, UserRound } from "lucide-react";
import { $api } from "@/api/client";
import { ProgressBar } from "@/components/charts";
import { Card, EmptyState, QueryState, StatCard } from "@/components/page";
import { Legend, SegmentBar } from "@/components/status";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { count, sum } from "@/lib/format";
import { identityState, nameOf, SLOT_KINDS, segmentsOf, taskKind } from "@/lib/labels";
import { cn } from "@/lib/utils";

/** 集群现在的样子：各类任务的排队和执行、节点在线、采集身份池合计、对象存储。 */
export function Overview() {
  const query = $api.useQuery("get", "/api/cluster/overview", {}, { refetchInterval: 5_000 });
  return (
    <QueryState query={query} rows={6}>
      {(overview) => {
        const ordered = SLOT_KINDS.filter((kind) => overview.queues[kind]);
        const queues = ordered.map((kind) => overview.queues[kind]);
        const pending = sum(queues.map((queue) => queue.pending ?? 0));
        const running = sum(queues.map((queue) => queue.running ?? 0));
        const pool = overview.identities;
        const counts = pool.counts ?? {};
        const target = pool.target ?? 0;
        const usable = (counts.ready ?? 0) + (counts.in_use ?? 0);
        const identities = segmentsOf(identityState, counts);
        const busiest = Math.max(1, ...queues.map((q) => (q.pending ?? 0) + (q.running ?? 0)));
        return (
          <div className="space-y-6">
            <div className="grid grid-cols-2 gap-4 xl:grid-cols-4">
              <StatCard
                label="在线节点"
                value={overview.nodes.online ?? 0}
                unit="台"
                hint={`离线 ${overview.nodes.offline ?? 0} 台`}
              />
              <StatCard label="排队中的任务" value={count(pending)} unit="个" />
              <StatCard
                label="执行中的任务"
                value={count(running)}
                unit="个"
                tone={running ? "active" : undefined}
              />
              <StatCard
                label="可用身份"
                value={`${usable} / ${target}`}
                unit="个"
                tone={usable < target ? "attention" : undefined}
                hint={`最多同时预热 ${pool.warm_slots ?? 0} 个`}
              />
            </div>

            <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_380px]">
              <Card
                title="任务队列"
                description="各类任务现在排队和执行中的数量"
                extra={
                  <Legend
                    segments={[
                      { key: "running", label: "执行中", tone: "active", count: running },
                      { key: "pending", label: "排队", tone: "idle", count: pending },
                    ]}
                  />
                }
                flush
              >
                {ordered.length ? (
                  <Table>
                    <THead>
                      <tr>
                        <th>任务类型</th>
                        <th className="text-right">排队</th>
                        <th className="text-right">执行中</th>
                        <th className="w-1/2">负载</th>
                      </tr>
                    </THead>
                    <TBody>
                      {ordered.map((kind) => {
                        const waiting = overview.queues[kind].pending ?? 0;
                        const doing = overview.queues[kind].running ?? 0;
                        return (
                          <tr key={kind}>
                            <td>{nameOf(taskKind, kind)}</td>
                            <td className={numeric}>{count(waiting)}</td>
                            <td className={cn(numeric, "text-status-active")}>{count(doing)}</td>
                            <td>
                              <ProgressBar value={doing} rest={waiting} max={busiest} />
                            </td>
                          </tr>
                        );
                      })}
                    </TBody>
                  </Table>
                ) : (
                  <EmptyState icon={<ListChecks />} title="没有排队或执行中的任务" />
                )}
              </Card>

              <div className="space-y-6">
                <Card title="采集身份池" description="在线采集节点的身份合计">
                  {target ? (
                    <div className="space-y-3">
                      <SegmentBar segments={identities} className="h-2" />
                      <Legend segments={identities} />
                    </div>
                  ) : (
                    <EmptyState icon={<UserRound />} title="没有在线的采集节点" className="py-4" />
                  )}
                </Card>
                <Card title="对象存储" description="各存储端点和正在使用它的在线节点" flush>
                  {overview.storage.length ? (
                    <ul className="divide-y">
                      {overview.storage.map((endpoint) => (
                        <li key={endpoint.name} className="flex items-start gap-3 px-4 py-3">
                          <HardDrive className="text-muted-foreground mt-0.5 size-4" />
                          <div className="min-w-0 flex-1">
                            <div className="font-mono text-sm">{endpoint.name}</div>
                            <div className="text-muted-foreground truncate text-xs">
                              {endpoint.nodes.length
                                ? `使用中：${endpoint.nodes.join("、")}`
                                : "没有在线节点使用"}
                            </div>
                          </div>
                          <span className="text-sm tabular-nums">{endpoint.nodes.length} 台</span>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <EmptyState icon={<HardDrive />} title="没有对象存储端点" className="py-6" />
                  )}
                </Card>
              </div>
            </div>
          </div>
        );
      }}
    </QueryState>
  );
}

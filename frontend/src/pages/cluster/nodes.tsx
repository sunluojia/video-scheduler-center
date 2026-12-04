import { ChevronRight, RotateCcw, Server, Trash2 } from "lucide-react";
import { type ReactNode, useState } from "react";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { ProgressBar } from "@/components/charts";
import { Card, EmptyState, Facts, QueryState, Tags } from "@/components/page";
import { Status } from "@/components/status";
import { Button, IconButton } from "@/components/ui/button";
import { Dialog, DialogHeader, SheetContent } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { confirm } from "@/lib/confirm";
import { ago, bytes, count, dateTime, sum } from "@/lib/format";
import { nameOf, role, SLOT_KINDS, taskKind, type Tone } from "@/lib/labels";
import { cn } from "@/lib/utils";

/** 每个角色要做的任务；代理测试和测速由采集、下载节点从自己的网络做。 */
const ROLE_KINDS: Record<Schemas["Role"], Schemas["TaskKind"][]> = {
  crawl: ["crawl", "resolve", "proxy.test", "proxy.speed"],
  download: ["download", "proxy.test", "proxy.speed"],
};

const COMMAND: Record<string, string> = {
  "identity.refresh": "重新预热身份",
  "identity.retire": "淘汰身份",
  "identity.feedback": "身份使用反馈",
};

type Node = Schemas["NodeView"];

/** 节点状态：表格里只放不会跳动的状态，心跳时间放在悬停提示和详情里。 */
function stateOf(node: Node): [label: string, tone: Tone, detail: string] {
  if (node.online) return ["在线", "done", `最近心跳 ${Math.round(node.heartbeat_age)} 秒前`];
  if (node.withdrawn_at) return ["已下线", "idle", `${ago(node.withdrawn_at)}正常退出`];
  return ["失联", "failed", `最后心跳 ${ago(node.last_seen_at)}`];
}

/** 节点列表；点一行打开详情，改并发、看执行中的任务。 */
export function Nodes() {
  const query = $api.useQuery("get", "/api/cluster/nodes", {}, { refetchInterval: 5_000 });
  const [selected, setSelected] = useState<string>();
  return (
    <>
      <Card flush>
        <QueryState
          query={query}
          isEmpty={(nodes) => nodes.length === 0}
          empty={
            <EmptyState
              icon={<Server />}
              title="还没有节点"
              description="在机器上启动 vp-worker，它会自己来登记。"
            />
          }
        >
          {(nodes) => (
            <Table>
              <THead>
                <tr>
                  <th>节点</th>
                  <th>状态</th>
                  <th>角色</th>
                  <th className="text-right">执行中</th>
                  <th className="text-right">可用身份</th>
                  <th>对象存储</th>
                  <th className="w-8" />
                </tr>
              </THead>
              <TBody>
                {nodes.map((node) => {
                  const [label, tone, detail] = stateOf(node);
                  return (
                    <tr
                      key={node.id}
                      className="group cursor-pointer"
                      onClick={() => setSelected(node.id)}
                    >
                      <td>
                        <div className="font-mono font-medium">{node.id}</div>
                        <div className="text-muted-foreground text-xs">{node.version}</div>
                      </td>
                      <td>
                        <Tooltip content={detail}>
                          <span className="inline-flex">
                            <Status label={label} tone={tone} />
                          </span>
                        </Tooltip>
                      </td>
                      <td>
                        <Tags tags={node.roles.map((name) => nameOf(role, name))} />
                      </td>
                      <td className={numeric}>
                        <Tooltip content={runningText(node.running) || "没有执行中的任务"}>
                          <span>{sum(Object.values(node.running))}</span>
                        </Tooltip>
                      </td>
                      <td className={numeric}>{identitySummary(node)}</td>
                      <td className="font-mono text-xs">{node.s3}</td>
                      <td>
                        <ChevronRight className="text-muted-foreground group-hover:text-foreground size-4 transition-colors" />
                      </td>
                    </tr>
                  );
                })}
              </TBody>
            </Table>
          )}
        </QueryState>
      </Card>
      <Dialog open={!!selected} onOpenChange={(open) => open || setSelected(undefined)}>
        {selected && <NodeSheet id={selected} onRemoved={() => setSelected(undefined)} />}
      </Dialog>
    </>
  );
}

function runningText(running: Record<string, number>): string {
  return Object.entries(running)
    .map(([kind, number]) => `${nameOf(taskKind, kind)} ${number}`)
    .join("，");
}

function identitySummary(node: Node): string {
  const pool = node.identities;
  if (!pool) return "—";
  const counts = pool.counts ?? {};
  return `${(counts.ready ?? 0) + (counts.in_use ?? 0)} / ${pool.target ?? 0}`;
}

function NodeSheet({ id, onRemoved }: { id: string; onRemoved: () => void }) {
  const path = { params: { path: { node_id: id } } };
  const query = $api.useQuery("get", "/api/cluster/nodes/{node_id}", path, {
    refetchInterval: 3_000,
  });
  const remove = $api.useMutation("delete", "/api/cluster/nodes/{node_id}", {
    onSuccess: () => {
      toast.success(`已删除节点 ${id} 的记录`);
      onRemoved();
    },
  });
  return (
    <SheetContent className="sm:max-w-2xl">
      <DialogHeader
        title={<span className="font-mono">{id}</span>}
        description={query.data ? <StateLine node={query.data} /> : "节点详情"}
      />
      <QueryState query={query} rows={8}>
        {(node) => (
          // 抽屉是纵向弹性布局，卡片放在普通块里，免得被压扁
          <div className="space-y-5">
            <SettingsEditor node={node} />
            <Running node={node} />
            <Card title="节点信息">
              <Facts
                items={[
                  [
                    "角色",
                    <Tags key="roles" tags={node.roles.map((name) => nameOf(role, name))} />,
                  ],
                  ["版本", node.version],
                  [
                    "对象存储",
                    <span key="s3" className="font-mono">
                      {node.s3}
                    </span>,
                  ],
                  ["首次登记", dateTime(node.registered_at)],
                  ["最近心跳", dateTime(node.last_seen_at)],
                ]}
              />
            </Card>
            {node.commands.length > 0 && (
              <Card title="待节点确认的指令" flush>
                <ul className="divide-y text-sm">
                  {node.commands.map((command) => (
                    <li key={command.id} className="flex justify-between px-4 py-2">
                      {nameOf(COMMAND, command.type)}
                      <span className="text-muted-foreground text-xs">
                        {ago(command.created_at)}
                      </span>
                    </li>
                  ))}
                </ul>
              </Card>
            )}
            <details className="text-sm">
              <summary className="text-muted-foreground hover:text-foreground cursor-pointer text-xs">
                查看心跳原始数据
              </summary>
              <pre className="bg-muted mt-2 max-h-80 overflow-auto rounded-md p-3 text-xs">
                {JSON.stringify(node.snapshot, null, 2)}
              </pre>
            </details>
            {!node.online && (
              <Button
                variant="outline"
                className="text-destructive"
                disabled={remove.isPending}
                onClick={async () => {
                  const ok = await confirm({
                    title: `删除节点 ${id} 的记录？`,
                    description: "只删除登记和设置。节点以后再启动会重新登记，设置回到默认。",
                    action: "删除",
                    destructive: true,
                  });
                  if (ok) remove.mutate(path);
                }}
              >
                <Trash2 />
                删除节点记录
              </Button>
            )}
          </div>
        )}
      </QueryState>
    </SheetContent>
  );
}

function StateLine({ node }: { node: Node }) {
  const [label, tone, detail] = stateOf(node);
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1">
      <Status label={label} tone={tone} />
      {detail}
    </span>
  );
}

const STEP: Record<string, string> = {
  listing: "读取作品列表",
  profile: "读取主页资料",
  downloading: "下载中",
  uploading: "上传中",
};

/** 心跳里一次执行的进度换成中文：下载显示进度条，其余逐项列出；不认识的项原样显示。 */
function progressOf(values: Record<string, unknown>): ReactNode {
  const { stage, received, total, pages, works, ...rest } = values;
  const items: [string, ReactNode][] = [];
  if (stage) items.push(["阶段", nameOf(STEP, String(stage))]);
  if (pages != null) items.push(["已读页数", String(pages)]);
  if (works != null) items.push(["已找到作品", `${works} 条`]);
  for (const [key, value] of Object.entries(rest))
    items.push([key, typeof value === "object" ? JSON.stringify(value) : String(value)]);
  const size = Number(total);
  return (
    <>
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {items.map(([label, value]) => (
          <span key={label} className="inline-flex items-center gap-1.5">
            <span className="text-muted-foreground">{label}</span>
            {value}
          </span>
        ))}
      </div>
      {received != null && (
        <div className="flex items-center gap-3">
          <ProgressBar value={Number(received)} max={size} className="flex-1" />
          <span className="text-muted-foreground tabular-nums">
            {bytes(Number(received))}
            {size ? ` / ${bytes(size)}` : ""}
          </span>
        </div>
      )}
    </>
  );
}

/** 执行中的任务：按类型的数量，加上心跳报来的每次执行的进度。 */
function Running({ node }: { node: Schemas["NodeDetail"] }) {
  const progress = Object.entries(
    (node.snapshot.progress ?? {}) as Record<string, Record<string, unknown>>,
  );
  const total = sum(Object.values(node.running));
  return (
    <Card
      title={`执行中的任务（${total}）`}
      description={runningText(node.running) || undefined}
      flush
    >
      {progress.length ? (
        <ul className="divide-y text-xs">
          {progress.map(([attempt, values]) => (
            <li key={attempt} className="space-y-2 px-4 py-3">
              <Tooltip content={<span className="font-mono">{attempt}</span>}>
                <span className="text-muted-foreground">
                  执行 <span className="font-mono">#{attempt.slice(0, 8)}</span>
                </span>
              </Tooltip>
              {progressOf(values ?? {})}
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="现在没有执行中的任务" className="py-6" />
      )}
    </Card>
  );
}

type Draft = Record<string, string>;

function draftOf(overrides: Schemas["NodeSettings"]): Draft {
  const draft: Draft = {
    identity_target: overrides.identity_target?.toString() ?? "",
    warm_slots: overrides.warm_slots?.toString() ?? "",
  };
  for (const [kind, number] of Object.entries(overrides.slots ?? {})) draft[kind] = String(number);
  return draft;
}

const toValue = (text: string | undefined) => (text ? Number(text) : null);

/** 改并发和身份池参数：留空用默认值，下一次心跳生效，不用重启节点。改过的行标出来，底部统一保存。 */
function SettingsEditor({ node }: { node: Schemas["NodeDetail"] }) {
  const saved = draftOf(node.overrides);
  const [draft, setDraft] = useState(saved);
  const save = $api.useMutation("patch", "/api/cluster/nodes/{node_id}/settings", {
    onSuccess: (result) => {
      setDraft(draftOf(result.overrides));
      toast.success("设置已保存，下一次心跳生效");
    },
  });
  const kinds: string[] = SLOT_KINDS.filter((kind) =>
    node.roles.some((name) => ROLE_KINDS[name].includes(kind)),
  );
  const rows = [
    ...kinds.map((kind) => ({
      key: kind,
      label: `${nameOf(taskKind, kind)}并发`,
      effective: node.settings.slots?.[kind],
    })),
    ...(node.roles.includes("crawl")
      ? [
          {
            key: "identity_target",
            label: "保持可用身份",
            effective: node.settings.identity_target,
          },
          { key: "warm_slots", label: "同时预热身份", effective: node.settings.warm_slots },
        ]
      : []),
  ];
  const changed = rows
    .map(({ key }) => key)
    .filter((key) => (draft[key] ?? "") !== (saved[key] ?? ""));
  const entries = (keys: string[]) =>
    Object.fromEntries(keys.map((key) => [key, toValue(draft[key])]));
  const patch: Schemas["SettingsPatch"] = {
    slots: entries(changed.filter((key) => kinds.includes(key))),
    ...entries(changed.filter((key) => !kinds.includes(key))),
  };

  return (
    <Card
      title="并发与身份设置"
      description="留空用默认值，写 0 表示这台节点不做这类任务；下一次心跳生效，不用重启"
      flush
    >
      <div className="divide-y">
        {rows.map(({ key, label, effective }) => {
          const custom = !!saved[key];
          const modified = changed.includes(key);
          return (
            <div
              key={key}
              className={cn(
                "flex items-center gap-3 px-4 py-2 transition-colors",
                modified && "bg-primary/5",
              )}
            >
              <span className={cn("flex-1 text-sm", modified && "font-medium")}>{label}</span>
              <span
                className={cn(
                  "text-xs",
                  modified ? "text-primary" : custom ? "text-foreground" : "text-muted-foreground",
                )}
              >
                {modified
                  ? draft[key]
                    ? "待保存"
                    : "保存后恢复默认"
                  : custom
                    ? "已自定义"
                    : `默认 ${effective ?? "—"}`}
              </span>
              <Input
                type="number"
                min={0}
                className={cn("h-8 w-20 tabular-nums", modified && "border-primary/50")}
                placeholder={custom ? "默认" : String(effective ?? "")}
                value={draft[key] ?? ""}
                onChange={(event) => setDraft({ ...draft, [key]: event.target.value })}
              />
              <IconButton
                label="恢复默认"
                disabled={!draft[key]}
                onClick={() => setDraft({ ...draft, [key]: "" })}
              >
                <RotateCcw />
              </IconButton>
            </div>
          );
        })}
      </div>
      <div className="bg-muted/40 flex items-center justify-end gap-2 border-t px-4 py-3">
        <span className="text-muted-foreground mr-auto text-xs">
          {changed.length ? `改了 ${count(changed.length)} 项，还没保存` : "没有修改"}
        </span>
        <Button
          size="sm"
          variant="outline"
          disabled={!changed.length}
          onClick={() => setDraft(saved)}
        >
          放弃
        </Button>
        <Button
          size="sm"
          disabled={!changed.length || save.isPending}
          onClick={() => save.mutate({ params: { path: { node_id: node.id } }, body: patch })}
        >
          {changed.length ? `保存 ${changed.length} 项修改` : "保存修改"}
        </Button>
      </div>
    </Card>
  );
}

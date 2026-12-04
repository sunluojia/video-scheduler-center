import { Info, Pencil, Plus, Route, Trash2 } from "lucide-react";
import { Fragment, useState } from "react";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { ProgressBar } from "@/components/charts";
import { Card, EmptyState, Field, QueryState } from "@/components/page";
import { Button, IconButton } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
} from "@/components/ui/dialog";
import { Input, NativeSelect } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { confirm } from "@/lib/confirm";
import { percent, sum } from "@/lib/format";
import { lineUse, nameOf, ruleKind } from "@/lib/labels";
import { cn } from "@/lib/utils";
import { folderLabel, useFolders, useNodeIds } from "./shared";

type Rule = Schemas["RuleView"];
type Editing = { rule?: Rule; use: Schemas["LineUse"] };

/** 按某个键分组，组的顺序按键排；全局规则（空键）排最前。 */
function groupBy<K extends string | number>(rules: Rule[], key: (rule: Rule) => K) {
  const groups = new Map<K, Rule[]>();
  for (const rule of rules) {
    const value = key(rule);
    groups.set(value, [...(groups.get(value) ?? []), rule]);
  }
  return [...groups].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0));
}

/** 路由规则：采集和下载各走哪些线路。节点在一个用途上有自己的规则时只用自己的，否则用全局的。 */
export function Rules() {
  const query = $api.useQuery("get", "/api/proxies/rules");
  const [editing, setEditing] = useState<Editing>();
  return (
    <QueryState query={query} rows={6}>
      {(rules) => (
        <div className="space-y-6">
          <p className="text-muted-foreground flex items-start gap-2 text-sm">
            <Info className="mt-0.5 size-4 shrink-0" />
            优先级数字越小越优先：同一优先级的线路都满了或在冷却，才轮到下一级；同一优先级内按权重分配（1–1000）。节点有自己的规则时只用自己的，否则用全局规则。
          </p>
          {(["crawl", "download"] as const).map((use) => (
            <Card
              key={use}
              title={`${nameOf(lineUse, use)}线路`}
              extra={
                <Button size="sm" variant="outline" onClick={() => setEditing({ use })}>
                  <Plus />
                  添加规则
                </Button>
              }
              flush
            >
              <RuleTable
                rules={rules.filter((rule) => rule.use === use)}
                onEdit={setEditing}
                onAdd={() => setEditing({ use })}
              />
            </Card>
          ))}
          <Dialog open={!!editing} onOpenChange={(open) => open || setEditing(undefined)}>
            {editing && <RuleDialog editing={editing} onDone={() => setEditing(undefined)} />}
          </Dialog>
        </div>
      )}
    </QueryState>
  );
}

/** 规则按生效范围（全局、各节点）分组，组里再按优先级分层，每层算出各规则按权重分到的占比。 */
function RuleTable({
  rules,
  onEdit,
  onAdd,
}: {
  rules: Rule[];
  onEdit: (editing: Editing) => void;
  onAdd: () => void;
}) {
  if (!rules.length) {
    return (
      <EmptyState
        icon={<Route />}
        title="未设置规则，全部直连"
        description="添加规则后，按规则从代理池里挑线路。"
        action={
          <Button size="sm" variant="outline" onClick={onAdd}>
            <Plus />
            添加规则
          </Button>
        }
      />
    );
  }
  return (
    <Table>
      <THead>
        <tr>
          <th>出口</th>
          <th className="text-right">权重</th>
          <th className="w-56">同一优先级内占比</th>
          <th>启用</th>
          <th className="text-right">操作</th>
        </tr>
      </THead>
      <TBody>
        {groupBy(rules, (rule) => rule.node_id ?? "").map(([node, scoped]) => (
          <Fragment key={node}>
            <tr className="bg-muted/50">
              <td colSpan={5} className="text-xs font-medium">
                {node ? (
                  <>
                    节点 <span className="font-mono">{node}</span>
                    <span className="text-muted-foreground font-normal">
                      {" "}
                      · 这台节点只用自己的规则
                    </span>
                  </>
                ) : (
                  <>
                    全局
                    <span className="text-muted-foreground font-normal">
                      {" "}
                      · 没有自己规则的节点都用这些
                    </span>
                  </>
                )}
              </td>
            </tr>
            {groupBy(scoped, (rule) => rule.priority).map(([priority, tier], index) => {
              const weights = sum(tier.filter((rule) => rule.enabled).map((rule) => rule.weight));
              return (
                <Fragment key={priority}>
                  <tr>
                    <td colSpan={5} className="text-muted-foreground pt-3 pb-1 text-xs">
                      第 {index + 1} 优先级
                      <span className="tabular-nums">（优先级数字 {priority}）</span>
                    </td>
                  </tr>
                  {tier.map((rule) => (
                    <RuleRow key={rule.id} rule={rule} weights={weights} onEdit={onEdit} />
                  ))}
                </Fragment>
              );
            })}
          </Fragment>
        ))}
      </TBody>
    </Table>
  );
}

function RuleRow({
  rule,
  weights,
  onEdit,
}: {
  rule: Rule;
  weights: number;
  onEdit: (editing: Editing) => void;
}) {
  const save = $api.useMutation("put", "/api/proxies/rules/{rule_id}");
  const remove = $api.useMutation("delete", "/api/proxies/rules/{rule_id}", {
    onSuccess: () => toast.success("规则已删除"),
  });
  const { id, use, kind, node_id, folder_id, proxy_id, priority, weight, enabled } = rule;
  const body = { use, kind, node_id, folder_id, proxy_id, priority, weight };
  return (
    <tr className={cn(!enabled && "text-muted-foreground")}>
      <td className="pl-6">
        {nameOf(ruleKind, kind)}
        {(kind === "folder" || kind === "proxy") && (
          <span className="text-muted-foreground">：{rule.target}</span>
        )}
      </td>
      <td className={numeric}>{weight}</td>
      <td>
        {enabled ? (
          <div className="flex items-center gap-2">
            <ProgressBar value={weight} max={weights} className="flex-1" />
            <span className="w-10 text-right text-xs tabular-nums">
              {percent(weight / weights, 0)}
            </span>
          </div>
        ) : (
          <span className="text-xs">未启用，不参与分配</span>
        )}
      </td>
      <td>
        <Switch
          checked={enabled}
          onCheckedChange={(next) =>
            save.mutate({ params: { path: { rule_id: id } }, body: { ...body, enabled: next } })
          }
        />
      </td>
      <td className="text-right whitespace-nowrap">
        <IconButton label="修改" onClick={() => onEdit({ rule, use })}>
          <Pencil />
        </IconButton>
        <IconButton
          label="删除"
          onClick={async () => {
            if (await confirm({ title: "删除这条规则？", action: "删除", destructive: true }))
              remove.mutate({ params: { path: { rule_id: id } } });
          }}
        >
          <Trash2 />
        </IconButton>
      </td>
    </tr>
  );
}

function RuleDialog({ editing, onDone }: { editing: Editing; onDone: () => void }) {
  const { rule, use } = editing;
  const { data: folders = [] } = useFolders();
  const nodes = useNodeIds();
  const proxies = $api.useQuery("get", "/api/proxies", { params: { query: { limit: 500 } } });
  const [form, setForm] = useState({
    node_id: rule?.node_id ?? "",
    kind: rule?.kind ?? "pool",
    folder_id: rule?.folder_id ?? "",
    proxy_id: rule?.proxy_id ?? "",
    priority: String(rule?.priority ?? 0),
    weight: String(rule?.weight ?? 1),
    enabled: rule?.enabled ?? true,
  });
  const set = (changes: Partial<typeof form>) => setForm({ ...form, ...changes });
  const saved = { onSuccess: () => (toast.success("规则已保存"), onDone()) };
  const create = $api.useMutation("post", "/api/proxies/rules", saved);
  const update = $api.useMutation("put", "/api/proxies/rules/{rule_id}", saved);

  const submit = () => {
    const body: Schemas["RuleIn"] = {
      use,
      kind: form.kind,
      node_id: form.node_id || null,
      folder_id: form.kind === "folder" ? form.folder_id : null,
      proxy_id: form.kind === "proxy" ? form.proxy_id : null,
      priority: Number(form.priority),
      weight: Number(form.weight),
      enabled: form.enabled,
    };
    if (rule) update.mutate({ params: { path: { rule_id: rule.id } }, body });
    else create.mutate({ body });
  };

  return (
    <DialogContent className="max-w-lg">
      <DialogHeader title={`${rule ? "修改" : "添加"}${nameOf(lineUse, use)}规则`} />
      <form
        className="grid gap-4 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        <Field
          label="生效范围"
          hint="给单台节点设了规则，它在这个用途上只用自己的规则"
          className="sm:col-span-2"
        >
          <NativeSelect
            value={form.node_id}
            onChange={(event) => set({ node_id: event.target.value })}
          >
            <option value="">全局（全部节点）</option>
            {nodes.map((node) => (
              <option key={node} value={node}>
                只对 {node}
              </option>
            ))}
          </NativeSelect>
        </Field>
        <Field label="出口" className="sm:col-span-2">
          <NativeSelect
            value={form.kind}
            onChange={(event) => set({ kind: event.target.value as Schemas["RuleKind"] })}
          >
            {Object.entries(ruleKind).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </NativeSelect>
        </Field>
        {form.kind === "folder" && (
          <Field label="分组" className="sm:col-span-2">
            <NativeSelect
              required
              value={form.folder_id}
              onChange={(event) => set({ folder_id: event.target.value })}
            >
              <option value="">选择分组</option>
              {folders.map((folder) => (
                <option key={folder.id} value={folder.id}>
                  {folderLabel(folder)}
                </option>
              ))}
            </NativeSelect>
          </Field>
        )}
        {form.kind === "proxy" && (
          <Field label="代理" className="sm:col-span-2">
            <NativeSelect
              required
              value={form.proxy_id}
              onChange={(event) => set({ proxy_id: event.target.value })}
            >
              <option value="">选择代理</option>
              {proxies.data?.items.map((proxy) => (
                <option key={proxy.id} value={proxy.id}>
                  {proxy.name || proxy.label}
                </option>
              ))}
            </NativeSelect>
          </Field>
        )}
        <Field label="优先级" hint="数字越小越优先">
          <Input
            type="number"
            required
            value={form.priority}
            onChange={(event) => set({ priority: event.target.value })}
          />
        </Field>
        <Field label="权重" hint="同一优先级内按权重分配（1–1000）">
          <Input
            type="number"
            required
            min={1}
            max={1000}
            value={form.weight}
            onChange={(event) => set({ weight: event.target.value })}
          />
        </Field>
        <label className="flex items-center justify-between gap-3 text-sm sm:col-span-2">
          启用
          <Switch checked={form.enabled} onCheckedChange={(enabled) => set({ enabled })} />
        </label>
        <DialogFooter className="sm:col-span-2">
          <DialogClose asChild>
            <Button type="button" variant="outline">
              取消
            </Button>
          </DialogClose>
          <Button type="submit" disabled={create.isPending || update.isPending}>
            保存
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

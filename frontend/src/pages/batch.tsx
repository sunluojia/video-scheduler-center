import { keepPreviousData } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  ChartColumn,
  ChevronDown,
  Download,
  Ellipsis,
  FileSpreadsheet,
  FileText,
  type LucideIcon,
  Pause,
  Play,
  RotateCcw,
  Search,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { download } from "@/api/files";
import { Card, EmptyState, FilterChips, PageHeader, Pager, QueryState } from "@/components/page";
import { Legend, SegmentBar, StatusOf } from "@/components/status";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Menu, MenuContent, MenuItem, MenuSeparator, MenuTrigger } from "@/components/ui/menu";
import { Table, TBody, THead } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { confirm } from "@/lib/confirm";
import { count, dateTime, shortTime, sum } from "@/lib/format";
import {
  batchStatus,
  conclusion,
  creatorStatus,
  labelOf,
  nameOf,
  segmentsOf,
  toneClass,
  workStatus,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

const LIMIT = 50;

/** 选中的批次：进度、操作和达人列表。 */
export function BatchPanel() {
  const { batchId = "" } = useParams();
  const query = $api.useQuery("get", "/api/batches/{batch_id}", {
    params: { path: { batch_id: batchId } },
  });
  return (
    <QueryState query={query} rows={6}>
      {(batch) => (
        <div className="space-y-6">
          <Link
            to="/batches"
            className="text-muted-foreground hover:text-foreground inline-flex items-center gap-1 text-sm lg:hidden"
          >
            <ArrowLeft className="size-4" />
            全部批次
          </Link>
          <BatchHeader batch={batch} />
          <Callout batch={batch} />
          <Progress batch={batch} />
          <Creators batch={batch} />
        </div>
      )}
    </QueryState>
  );
}

/** 达人列表的筛选写在地址栏里：进度图例、提醒条和待处理事项都可以直接改它。 */
function useFilters() {
  const [params, setParams] = useSearchParams();
  const set = (changes: Record<string, string>) =>
    setParams(
      (current) => {
        for (const [key, value] of Object.entries({ offset: "", ...changes })) {
          if (value) current.set(key, value);
          else current.delete(key);
        }
        return current;
      },
      { replace: true },
    );
  return {
    status: params.get("status") ?? "",
    workFilter: params.get("work_status") ?? "",
    q: params.get("q") ?? "",
    offset: Number(params.get("offset") ?? 0),
    set,
  };
}

/** 菜单项的两行文字：做什么，以及补充说明。 */
function Choice({ title, description }: { title: string; description: string }) {
  return (
    <span className="grid gap-0.5">
      <span>{title}</span>
      <span className="text-muted-foreground text-xs">{description}</span>
    </span>
  );
}

function BatchHeader({ batch }: { batch: Schemas["BatchRow"] }) {
  const navigate = useNavigate();
  const path = { params: { path: { batch_id: batch.id } } };
  const start = $api.useMutation("post", "/api/batches/{batch_id}/start", {
    onSuccess: () => toast.success("批次已开始"),
  });
  const pause = $api.useMutation("post", "/api/batches/{batch_id}/pause", {
    onSuccess: () => toast.success("已暂停采集，已锁定的作品照常下载"),
  });
  const resume = $api.useMutation("post", "/api/batches/{batch_id}/resume", {
    onSuccess: () => toast.success("批次已继续"),
  });
  const cancel = $api.useMutation("post", "/api/batches/{batch_id}/cancel", {
    onSuccess: () => toast.success("批次已取消"),
  });
  const remove = $api.useMutation("delete", "/api/batches/{batch_id}", {
    onSuccess: () => {
      toast.success("批次已删除");
      navigate("/batches");
    },
  });
  const retry = $api.useMutation("post", "/api/batches/{batch_id}/retry-downloads", {
    onSuccess: ({ count }) =>
      toast.success(count ? `已重试 ${count} 条作品` : "没有可以重试的作品"),
  });
  const recrawl = $api.useMutation("post", "/api/batches/{batch_id}/recrawl-failed", {
    onSuccess: ({ count }) =>
      toast.success(count ? `已重新采集 ${count} 位达人` : "没有需要重新采集的达人"),
  });

  const busy = [start, pause, resume].some((mutation) => mutation.isPending);
  const primary: Record<string, { label: string; icon: LucideIcon; run: () => void }> = {
    draft: { label: "开始", icon: Play, run: () => start.mutate(path) },
    running: { label: "暂停", icon: Pause, run: () => pause.mutate(path) },
    paused: { label: "继续", icon: Play, run: () => resume.mutate(path) },
  };
  const action = primary[batch.status];
  const active = batch.status === "running" || batch.status === "paused";
  const open = active || batch.status === "draft";
  const retryable = active || batch.status === "completed";
  const failedWorks = batch.works.failed ?? 0;
  const recrawlCreators = batch.creators.recrawl ?? 0;
  const exports = `/api/batches/${batch.id}`;

  return (
    <PageHeader
      breadcrumb={[{ label: "批次", to: "/batches" }, { label: batch.name }]}
      title={batch.name}
      meta={
        <>
          <StatusOf labels={batchStatus} value={batch.status} pulse />
          <span>{batch.source}</span>
          <span>建于 {dateTime(batch.created_at)}</span>
          {batch.finished_at && <span>结束于 {dateTime(batch.finished_at)}</span>}
          <span>每位达人最多 {batch.max_works} 条作品</span>
        </>
      }
      actions={
        <>
          {action && (
            <Button disabled={busy} onClick={action.run}>
              <action.icon />
              {action.label}
            </Button>
          )}
          <Menu>
            <MenuTrigger asChild>
              <Button
                variant="outline"
                disabled={
                  !retryable ||
                  (!failedWorks && !recrawlCreators) ||
                  retry.isPending ||
                  recrawl.isPending
                }
              >
                <RotateCcw />
                重试失败项
                <ChevronDown className="opacity-60" />
              </Button>
            </MenuTrigger>
            <MenuContent className="w-80">
              <MenuItem disabled={!failedWorks} onSelect={() => retry.mutate(path)}>
                <Choice
                  title={`重试下载失败的作品（${failedWorks} 条）`}
                  description="重新下载视频，地址过期时会先重新获取"
                />
              </MenuItem>
              <MenuItem disabled={!recrawlCreators} onSelect={() => recrawl.mutate(path)}>
                <Choice
                  title={`重新采集需要重采的达人（${recrawlCreators} 位）`}
                  description="重新拿资料和作品列表"
                />
              </MenuItem>
            </MenuContent>
          </Menu>
          <Menu>
            <MenuTrigger asChild>
              <Button variant="outline">
                <Download />
                导出
                <ChevronDown className="opacity-60" />
              </Button>
            </MenuTrigger>
            <MenuContent className="w-72">
              <MenuItem onSelect={() => void download(`${exports}/export.xlsx`)}>
                <FileSpreadsheet className="self-start" />
                <Choice
                  title="交付表（Excel）"
                  description="达人名单及作品下载结果，进行中也能导出"
                />
              </MenuItem>
              <MenuItem onSelect={() => void download(`${exports}/diagnostics.csv`)}>
                <FileText className="self-start" />
                <Choice title="排障明细（CSV）" description="每一次处理尝试的记录" />
              </MenuItem>
            </MenuContent>
          </Menu>
          <Menu>
            <MenuTrigger asChild>
              <Button variant="outline" size="icon" title="更多操作">
                <Ellipsis />
              </Button>
            </MenuTrigger>
            <MenuContent className="w-56">
              <MenuItem asChild>
                <Link to={`/insights?batch=${batch.id}`}>
                  <ChartColumn />
                  查看这个批次的数据统计
                </Link>
              </MenuItem>
              <MenuSeparator />
              <MenuItem
                destructive
                disabled={!open}
                onSelect={async () => {
                  const ok = await confirm({
                    title: `取消批次“${batch.name}”？`,
                    description: "还没做完的采集和下载都会停下，已有结果保留。取消后不能继续。",
                    action: "取消批次",
                    destructive: true,
                  });
                  if (ok) cancel.mutate(path);
                }}
              >
                <XCircle />
                取消批次
              </MenuItem>
              <MenuItem
                destructive
                disabled={active}
                onSelect={async () => {
                  const ok = await confirm({
                    title: `删除批次“${batch.name}”？`,
                    description: "将删除批次、达人和作品记录。已下载视频将于保留期结束后清理。",
                    action: "删除",
                    destructive: true,
                  });
                  if (ok) remove.mutate(path);
                }}
              >
                <Trash2 />
                删除批次
              </MenuItem>
            </MenuContent>
          </Menu>
        </>
      }
    />
  );
}

/** 提醒需要重采的达人，点一下筛出来。 */
function Callout({ batch }: { batch: Schemas["BatchRow"] }) {
  const { set } = useFilters();
  const recrawl = batch.creators.recrawl ?? 0;
  if (!recrawl) return null;
  const link = "text-status-attention-fg font-medium underline-offset-4 hover:underline";
  return (
    <div className="border-status-attention/40 bg-status-attention/10 flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border px-4 py-2.5 text-sm">
      <AlertTriangle className="text-status-attention-fg size-4 shrink-0" />
      <button type="button" className={link} onClick={() => set({ status: "recrawl" })}>
        {recrawl} 位达人需要重新采集
      </button>
      <span className="text-muted-foreground text-xs">看过后可以用“重试失败项”重新处理</span>
    </div>
  );
}

/** 达人和作品各状态的分布；点图例筛选下面的达人。 */
function Progress({ batch }: { batch: Schemas["BatchRow"] }) {
  const { status, workFilter, set } = useFilters();
  const rows = [
    {
      label: "达人",
      unit: "位",
      segments: segmentsOf(creatorStatus, batch.creators),
      selected: status,
      select: (key: string) => set({ status: key === status ? "" : key }),
    },
    {
      label: "作品",
      unit: "条",
      segments: segmentsOf(workStatus, batch.works),
      selected: workFilter,
      select: (key: string) => set({ work_status: key === workFilter ? "" : key }),
    },
  ];
  return (
    <Card>
      <div className="grid gap-6 md:grid-cols-2">
        {rows.map(({ label, unit, segments, selected, select }) => (
          <div key={label} className="space-y-2">
            <div className="flex items-baseline justify-between text-sm">
              <span className="font-medium">{label}</span>
              <span className="tabular-nums">
                {count(sum(segments.map((segment) => segment.count)))}{" "}
                <span className="text-muted-foreground text-xs">{unit}</span>
              </span>
            </div>
            <SegmentBar segments={segments} className="h-2" />
            <Legend segments={segments} selected={selected} onSelect={select} />
          </div>
        ))}
      </div>
    </Card>
  );
}

/** 达人列表；整行可以点进达人详情。 */
function Creators({ batch }: { batch: Schemas["BatchRow"] }) {
  const navigate = useNavigate();
  const { status, workFilter, q, offset, set } = useFilters();
  const query = $api.useQuery(
    "get",
    "/api/batches/{batch_id}/creators",
    {
      params: {
        path: { batch_id: batch.id },
        query: {
          status: status || undefined,
          work_status: workFilter || undefined,
          q: q || undefined,
          offset,
          limit: LIMIT,
        },
      },
    },
    { placeholderData: keepPreviousData },
  );
  const failed = batch.works.failed ?? 0;
  const filtered = !!(status || workFilter || q);
  const statusChips = [
    { value: "", label: "全部达人" },
    ...segmentsOf(creatorStatus, batch.creators).map((segment) => ({
      value: segment.key,
      label: segment.label,
      count: segment.count,
    })),
  ];

  return (
    <Card
      flush
      title="达人"
      extra={
        <div className="relative w-full sm:w-64">
          <Search className="text-muted-foreground absolute top-2.5 left-2.5 size-4" />
          <Input
            key={q}
            className="px-8"
            placeholder="名称、账号或 oecuid"
            defaultValue={q}
            onKeyDown={(event) => event.key === "Enter" && set({ q: event.currentTarget.value })}
            onBlur={(event) => event.target.value !== q && set({ q: event.target.value })}
          />
          {q && (
            <button
              type="button"
              title="清除搜索"
              className="text-muted-foreground hover:text-foreground absolute top-2.5 right-2.5"
              onClick={() => set({ q: "" })}
            >
              <X className="size-4" />
            </button>
          )}
        </div>
      }
    >
      <div className="flex flex-wrap items-center gap-3 border-b px-4 py-3">
        <FilterChips
          options={statusChips}
          value={status}
          onChange={(value) => set({ status: value })}
        />
        {(failed > 0 || workFilter) && (
          <FilterChips
            options={[
              { value: "", label: "全部作品" },
              { value: "failed", label: "有失败作品", count: failed },
            ]}
            value={workFilter}
            onChange={(value) => set({ work_status: value })}
          />
        )}
      </div>
      <QueryState
        query={query}
        rows={6}
        isEmpty={(page) => page.items.length === 0}
        empty={
          <EmptyState
            title={filtered ? "没有符合条件的达人" : "这个批次还没有达人"}
            action={
              filtered && (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => set({ status: "", work_status: "", q: "" })}
                >
                  清除筛选
                </Button>
              )
            }
          />
        }
      >
        {(page) => (
          <>
            <Table className="min-w-xl">
              <THead>
                <tr>
                  <th className="w-12">#</th>
                  <th>达人</th>
                  <th>状态</th>
                  <th>作品</th>
                  <th>说明</th>
                </tr>
              </THead>
              <TBody>
                {page.items.map((creator) => (
                  <CreatorRow
                    key={creator.id}
                    creator={creator}
                    open={() => navigate(`/creators/${creator.id}`)}
                  />
                ))}
              </TBody>
            </Table>
            <Pager
              offset={offset}
              limit={LIMIT}
              total={page.total}
              onChange={(next) => set({ offset: next ? String(next) : "" })}
            />
          </>
        )}
      </QueryState>
    </Card>
  );
}

function CreatorRow({ creator, open }: { creator: Schemas["CreatorRow"]; open: () => void }) {
  const note =
    creator.note ?? (creator.crawl_conclusion && nameOf(conclusion, creator.crawl_conclusion));
  const title = creator.nickname || creator.name;
  const handle = creator.handle && `@${creator.handle}`;
  return (
    <tr
      className="cursor-pointer"
      onClick={(event) => {
        // 行里的链接（名称、作品格子）自己跳转，不再按整行处理
        if (!(event.target as HTMLElement).closest("a")) open();
      }}
    >
      <td className="text-muted-foreground tabular-nums">{creator.position}</td>
      <td className="max-w-56">
        <Link to={`/creators/${creator.id}`} className="block truncate font-medium hover:underline">
          {title}
        </Link>
        {handle && handle !== title && (
          <span className="text-muted-foreground block truncate font-mono text-xs">{handle}</span>
        )}
      </td>
      <td>
        <StatusOf labels={creatorStatus} value={creator.status} />
      </td>
      <td>
        <WorkStrip works={creator.works} />
      </td>
      <td className="text-muted-foreground max-w-56 truncate text-xs" title={note ?? undefined}>
        {note || (creator.crawled_at ? `采集于 ${shortTime(creator.crawled_at)}` : "—")}
      </td>
    </tr>
  );
}

/** 达人的作品一格一条，颜色是作品状态，悬停看说明，点进去看详情；后面是完成数 / 总数。 */
function WorkStrip({ works }: { works: Schemas["WorkView"][] }) {
  if (!works.length) return <span className="text-muted-foreground text-xs">—</span>;
  const done = works.filter((work) => work.status === "completed").length;
  return (
    <div className="flex items-center gap-2">
      <div className="flex w-max max-w-52 flex-wrap gap-1">
        {works.map((work) => {
          const [label, tone] = labelOf(workStatus, work.status);
          return (
            <Tooltip
              key={work.id}
              content={`第 ${work.position} 条 · ${label}${work.error ? `：${work.error}` : ""}`}
            >
              <Link
                to={`/works/${work.id}`}
                aria-label={`第 ${work.position} 条作品`}
                className={cn(
                  "ring-primary size-3.5 rounded-[3px] ring-offset-1 transition-shadow hover:ring-2",
                  toneClass[tone].dot,
                )}
              />
            </Tooltip>
          );
        })}
      </div>
      <span className="text-muted-foreground text-xs tabular-nums">
        {done}/{works.length}
      </span>
    </div>
  );
}

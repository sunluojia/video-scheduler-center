import { Activity, History } from "lucide-react";
import { type ReactNode, useState } from "react";
import { $api, type Schemas } from "@/api/client";
import { Card, EmptyState, FilterChips, QueryState, SegmentedControl } from "@/components/page";
import { StatusOf } from "@/components/status";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { Tooltip } from "@/components/ui/tooltip";
import { bytes, millis, percent, shortTime, speed } from "@/lib/format";
import {
  labelOf,
  lineState,
  lineUse,
  listingResult,
  nameOf,
  outcome,
  toneClass,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

const USES = [
  { value: "crawl", label: "采集" },
  { value: "download", label: "下载" },
] as const;
const HOURS = [
  { value: "24", label: "24 小时" },
  { value: "72", label: "3 天" },
  { value: "168", label: "7 天" },
];

/** 热力图每格的颜色：按这一小时失败的占比。 */
const HEAT = [
  { label: "正常", note: "失败 <10%", className: "bg-status-done" },
  { label: "偏高", note: "失败 <40%", className: "bg-status-attention" },
  { label: "异常", note: "失败 ≥40%", className: "bg-status-failed" },
  { label: "没有使用", note: "", className: "bg-muted" },
];

function heatOf(cell: Schemas["HourCell"]) {
  const total = cell.normal + cell.failed;
  const rate = total ? cell.failed / total : 0;
  return HEAT[!total ? 3 : rate < 0.1 ? 0 : rate < 0.4 ? 1 : 2];
}

type Use = (typeof USES)[number]["value"];

/** 线路健康：每条线路的状态和最近每小时的表现（热力图），以及最近的使用记录。 */
export function Health() {
  const [use, setUse] = useState<Use>("crawl");
  const [hours, setHours] = useState("24");
  const lines = $api.useQuery(
    "get",
    "/api/proxies/lines",
    { params: { query: { use, hours: Number(hours) } } },
    { refetchInterval: 15_000 },
  );
  const events = $api.useQuery(
    "get",
    "/api/proxies/events",
    { params: { query: { use, limit: 100 } } },
    { refetchInterval: 15_000 },
  );
  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center gap-3">
        <FilterChips options={[...USES]} value={use} onChange={setUse} />
        <SegmentedControl options={HOURS} value={hours} onChange={setHours} />
      </div>

      <Card
        title="线路"
        description="一条线路是一个出口（直连或某个代理的出口 IP）。按成功率和快慢挑线路：采集看平均用时，下载看平均速度；变慢或被限流时自动拉长调用间隔，连续被封、限流的线路自动冷却，过后再试探。"
        extra={<HeatLegend />}
        flush
      >
        <QueryState
          query={lines}
          isEmpty={(rows) => rows.length === 0}
          empty={<EmptyState icon={<Activity />} title="这段时间没有使用过线路" />}
        >
          {(rows) => (
            <div className="divide-y">
              {rows.map((line) => (
                <LineRow key={line.key} line={line} />
              ))}
            </div>
          )}
        </QueryState>
      </Card>

      <Card title={`最近使用记录（${nameOf(lineUse, use)}）`} flush>
        <QueryState
          query={events}
          isEmpty={(rows) => rows.length === 0}
          empty={<EmptyState icon={<History />} title="还没有使用记录" />}
        >
          {(rows) => (
            <Table containerClassName="max-h-[480px]">
              <THead>
                <tr>
                  <th>开始使用</th>
                  <th>线路</th>
                  <th>节点</th>
                  <th>结果</th>
                  <th className="text-right">用时</th>
                  {use === "download" && <th className="text-right">速度</th>}
                  <th>说明</th>
                </tr>
              </THead>
              <TBody className="text-xs">
                {rows.map((event) => (
                  <tr key={event.id}>
                    <td className="whitespace-nowrap">{shortTime(event.acquired_at)}</td>
                    <td className="max-w-48 truncate">
                      <span className="font-mono">{event.line}</span>
                      {event.probe && <span className="text-muted-foreground"> · 试探</span>}
                    </td>
                    <td className="font-mono">{event.node_id}</td>
                    <td>
                      {event.outcome ? (
                        <StatusOf labels={outcome} value={event.outcome} />
                      ) : (
                        <span className="text-status-active">使用中</span>
                      )}
                    </td>
                    <td className={cn(numeric, "whitespace-nowrap")}>{millis(event.latency_ms)}</td>
                    {use === "download" && (
                      <td className={cn(numeric, "whitespace-nowrap")}>
                        {rate(event)}
                        {event.bytes_transferred != null && (
                          <div className="text-muted-foreground">
                            视频 {bytes(event.bytes_transferred)}
                          </div>
                        )}
                      </td>
                    )}
                    <td className="text-muted-foreground max-w-64 truncate">
                      {[
                        event.listing_result && nameOf(listingResult, event.listing_result),
                        event.detail,
                      ]
                        .filter(Boolean)
                        .join(" · ") || "—"}
                    </td>
                  </tr>
                ))}
              </TBody>
            </Table>
          )}
        </QueryState>
      </Card>
    </div>
  );
}

function HeatLegend() {
  return (
    <div className="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs">
      {HEAT.map((item) => (
        <span key={item.label} className="inline-flex items-center gap-1.5">
          <span className={cn("size-2.5 rounded-[2px]", item.className)} />
          {item.label}
          {item.note && <span className="tabular-nums">{item.note}</span>}
        </span>
      ))}
    </div>
  );
}

function LineRow({ line }: { line: Schemas["LineView"] }) {
  const [, tone] = labelOf(lineState, line.state);
  const until = line.cooldown_until ?? line.throttled_until;
  const first = line.hours.at(0);
  return (
    <div className="space-y-2 px-4 py-3">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
        <span className="font-mono font-medium">{line.key}</span>
        <StatusOf labels={lineState} value={line.state} />
        {line.proxies.length > 0 && (
          <span className="text-muted-foreground truncate text-xs">
            {line.proxies.map((proxy) => proxy.label).join("、")}
          </span>
        )}
        <span className="text-muted-foreground ml-auto flex flex-wrap gap-x-3 text-xs">
          <Figure label="成功率" tip="最近使用的成功率，越早的表现占比越小">
            {percent(line.success_rate, 0)}
          </Figure>
          {line.ewma_latency_ms != null && (
            <Figure label="平均用时" tip={`健康时的基准 ${millis(line.baseline_latency_ms)}`}>
              {millis(line.ewma_latency_ms)}
            </Figure>
          )}
          {line.ewma_bps != null && (
            <Figure label="平均速度" tip="下载 2 MiB 以上视频的平均速度，越早的表现占比越小">
              {speed(line.ewma_bps)}
            </Figure>
          )}
          {line.pacing_ms > 0 && (
            <Figure
              label="调用间隔"
              tip="变慢或被限流后自动拉长，正常了再慢慢缩回"
              className="text-status-attention-fg"
            >
              {millis(line.pacing_ms)}
            </Figure>
          )}
          <Figure label="使用中">{line.in_use}</Figure>
          {line.allowed != null && (
            <Figure label="并发上限" tip="被限流后自动减半，恢复后再慢慢放开">
              {Math.floor(line.allowed)}
            </Figure>
          )}
          <Figure label="评分" tip="综合成功率和快慢，分高的先用">
            {line.score.toFixed(2)}
          </Figure>
        </span>
      </div>
      {(line.reason || until) && (
        <p className={cn("text-xs", toneClass[tone].text)}>
          {line.reason}
          {until && ` · 到 ${shortTime(until)}`}
        </p>
      )}
      <div className="flex gap-px">
        {line.hours.map((cell) => {
          const heat = heatOf(cell);
          const total = cell.normal + cell.failed;
          return (
            <Tooltip
              key={cell.at}
              content={
                total
                  ? `${shortTime(cell.at)} 起一小时：正常 ${cell.normal} 次，失败 ${cell.failed} 次（${heat.label}）`
                  : `${shortTime(cell.at)} 起一小时：没有使用`
              }
            >
              <span className={cn("h-5 flex-1 rounded-[2px]", heat.className)} />
            </Tooltip>
          );
        })}
      </div>
      {first && (
        <div className="text-muted-foreground flex justify-between text-[11px] tabular-nums">
          <span>{shortTime(first.at)}</span>
          <span>现在</span>
        </div>
      )}
    </div>
  );
}

/** 一次下载的速度：视频字节数除以用时。 */
function rate({ bytes_transferred: size, latency_ms: ms }: Schemas["LineEvent"]) {
  return size != null && ms ? speed((size * 1000) / ms) : "—";
}

function Figure({
  label,
  tip,
  className,
  children,
}: {
  label: string;
  tip?: string;
  className?: string;
  children: ReactNode;
}) {
  const figure = (
    <span className={cn(tip && "cursor-help")}>
      {label} <span className={cn("text-foreground tabular-nums", className)}>{children}</span>
    </span>
  );
  return tip ? <Tooltip content={tip}>{figure}</Tooltip> : figure;
}

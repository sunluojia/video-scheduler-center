import { keepPreviousData } from "@tanstack/react-query";
import { AlertTriangle, ArrowRight, CalendarSearch, ChevronDown, Info, Plus } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { $api, type Schemas } from "@/api/client";
import { BarList, ProgressBar, TrendChart } from "@/components/charts";
import { Card, EmptyState, PageHeader, QueryState, StatCard } from "@/components/page";
import { PeriodFilter } from "@/components/period-filter";
import { Legend, SegmentBar } from "@/components/status";
import { Button } from "@/components/ui/button";
import { numeric, Table, TBody, THead } from "@/components/ui/table";
import { count, millis, percent, seconds, shortTime, sum } from "@/lib/format";
import {
  conclusion,
  creatorStatus,
  nameOf,
  PIPELINE,
  type Segment,
  segmentsOf,
  taskKind,
  type Tone,
  workStatus,
} from "@/lib/labels";
import { type Period, SPANS, usePeriod } from "@/lib/period";
import { cn } from "@/lib/utils";

/** 数据统计：一段时间（或一个批次）里各环节做了多少、成功率、趋势、卡在哪、以及用时。 */
export function InsightsPage() {
  const period = usePeriod();
  const query = $api.useQuery(
    "get",
    "/api/insights",
    { params: { query: period.query } },
    { placeholderData: keepPreviousData, refetchInterval: 60_000 },
  );
  return (
    <div className="rise space-y-6">
      <PageHeader
        title="数据统计"
        meta={
          query.data
            ? `${shortTime(query.data.since)} 至 ${shortTime(query.data.until)}`
            : "各环节处理了多少、成功率、用时和失败原因"
        }
      />
      <PeriodFilter period={period} />
      <QueryState query={query} rows={10}>
        {(insights) =>
          isIdle(insights) ? <Idle period={period} /> : <Board insights={insights} />
        }
      </QueryState>
    </div>
  );
}

/** 这段时间各环节都没有动静，现在也没有达人、作品在处理。 */
function isIdle(insights: Schemas["Insights"]) {
  return (
    insights.totals.crawled === 0 &&
    insights.funnel.every((step) => step.succeeded + step.failed === 0) &&
    sum(Object.values(insights.standing.creators)) === 0 &&
    sum(Object.values(insights.standing.works)) === 0
  );
}

function Idle({ period }: { period: Period }) {
  const batches = $api.useQuery("get", "/api/batches", { params: { query: { limit: 200 } } });
  // 只给比现在更长的时间范围；按批次看时两个都给
  const current = period.batchId ? 0 : SPANS.findIndex((span) => span.value === period.span);
  return (
    <Card>
      <EmptyState
        icon={<CalendarSearch />}
        title="这段时间没有处理记录"
        description={
          period.batchId ? "这个批次还没开始处理。" : "换一个更长的时间范围看看，或者新建一个批次。"
        }
        action={
          <>
            {SPANS.slice(current + 1).map((span) => (
              <Button
                key={span.value}
                variant="outline"
                size="sm"
                onClick={() => period.set({ span: span.value, batchId: "" })}
              >
                看最近 {span.label}
              </Button>
            ))}
            {batches.data?.total === 0 && (
              <Button size="sm" asChild>
                <Link to="/batches?new=1">
                  <Plus />
                  新建批次
                </Link>
              </Button>
            )}
          </>
        }
      />
    </Card>
  );
}

function Board({ insights }: { insights: Schemas["Insights"] }) {
  const { totals } = insights;
  const scope = insights.batch_id ? "这个批次" : "这段时间有变化";
  return (
    <div className="space-y-6">
      {insights.findings.length > 0 && <Findings findings={insights.findings} />}

      <Card title="各环节处理情况" description="重新采集和重新下载都会再算一次">
        <Pipeline steps={insights.funnel} totals={totals} />
      </Card>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="达人趋势（位）">
          <TrendChart
            data={insights.trend}
            bucket={insights.bucket}
            unit="位"
            metric="listed"
            label="采集成功"
          />
        </Card>
        <Card title="作品趋势（条）">
          <TrendChart
            data={insights.trend}
            bucket={insights.bucket}
            unit="条"
            metric="downloaded"
            label="下载完成"
          />
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="当前进度分布" description={`${scope}的达人和作品现在走到哪一步`}>
          <div className="space-y-5">
            <Standing
              label="达人"
              segments={segmentsOf(creatorStatus, insights.standing.creators)}
            />
            <Standing label="作品" segments={segmentsOf(workStatus, insights.standing.works)} />
          </div>
        </Card>
        <Card title="各环节耗时" description="成功的处理从开始到结束用了多久" flush>
          <Durations durations={insights.durations} />
        </Card>
      </div>

      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="失败原因 Top" flush>
          <Failures failures={insights.failures} />
        </Card>
        <Card title="采集结果分布" description="每次采集的结论">
          {Object.keys(insights.conclusions).length ? (
            <BarList
              items={Object.entries(insights.conclusions)
                .sort(([, a], [, b]) => b - a)
                .map(([key, value]) => ({ key, label: nameOf(conclusion, key), value }))}
              format={(value) => `${count(value)} 次`}
            />
          ) : (
            <EmptyState title="这段时间没有采集" className="py-6" />
          )}
        </Card>
      </div>

      <Lines lines={insights.lines} />
    </div>
  );
}

function Findings({ findings }: { findings: Schemas["Finding"][] }) {
  return (
    <Card title="需要关注" flush>
      <ul className="divide-y">
        {findings.map((finding, index) => {
          const warning = finding.level === "warning";
          const Icon = warning ? AlertTriangle : Info;
          return (
            <li key={index} className="flex items-start gap-3 px-4 py-3 text-sm">
              <Icon
                className={cn(
                  "mt-0.5 size-4 shrink-0",
                  warning ? "text-status-attention-fg" : "text-status-active",
                )}
              />
              {finding.text}
            </li>
          );
        })}
      </ul>
    </Card>
  );
}

/** 采集和下载分别显示成功数、失败数和成功率。 */
function Pipeline({
  steps,
  totals,
}: {
  steps: Schemas["FunnelStep"][];
  totals: Schemas["Counts"];
}) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      {PIPELINE.map(({ step, label, unit }, index) => {
        const row = steps.find((item) => item.step === step);
        const ok = row?.succeeded ?? 0;
        const failed = row?.failed ?? 0;
        const tone: Tone = failed && ok / (ok + failed) < 0.9 ? "attention" : "done";
        const notes = step === "crawl" ? `发现视频 ${count(totals.videos_found)} 条` : undefined;
        return (
          <StatCard
            key={step}
            label={
              <span className="flex items-center justify-between gap-2">
                {label}
                {index < PIPELINE.length - 1 && (
                  <ArrowRight className="text-muted-foreground hidden size-4 sm:block" />
                )}
              </span>
            }
            value={count(ok)}
            unit={unit}
            hint={notes}
            className="shadow-none"
          >
            {ok + failed ? (
              <div className="space-y-1.5">
                <ProgressBar value={ok} max={ok + failed} tone={tone} />
                <div className="flex justify-between text-xs tabular-nums">
                  <span className="text-muted-foreground">
                    成功 {count(ok)} ·{" "}
                    <span className={cn(failed > 0 && "text-status-failed")}>
                      失败 {count(failed)}
                    </span>
                  </span>
                  <span className="font-medium">{percent(row?.rate)}</span>
                </div>
              </div>
            ) : (
              <div className="space-y-1.5">
                <ProgressBar value={0} max={0} />
                <div className="text-muted-foreground text-xs">无数据</div>
              </div>
            )}
          </StatCard>
        );
      })}
    </div>
  );
}

function Standing({ label, segments }: { label: string; segments: Segment[] }) {
  return (
    <div className="space-y-2">
      <div className="flex items-baseline justify-between text-sm">
        <span className="font-medium">{label}</span>
        <span className="tabular-nums">{count(sum(segments.map((item) => item.count)))}</span>
      </div>
      <SegmentBar segments={segments} className="h-2" />
      <Legend segments={segments} />
    </div>
  );
}

function Durations({ durations }: { durations: Schemas["Duration"][] }) {
  if (!durations.length) return <EmptyState title="这段时间没有完成的处理" className="py-8" />;
  return (
    <Table>
      <THead>
        <tr>
          <th>环节</th>
          <th className="text-right">次数</th>
          <th className="text-right">平均</th>
          <th className="text-right">中位数</th>
          <th className="text-right" title="九成的处理在这个时间内完成">
            九成以内
          </th>
        </tr>
      </THead>
      <TBody>
        {durations.map((row) => (
          <tr key={row.stage}>
            <td>{nameOf(taskKind, row.stage)}</td>
            <td className={numeric}>{count(row.count)}</td>
            <td className={numeric}>{seconds(row.average)}</td>
            <td className={numeric}>{seconds(row.median)}</td>
            <td className={numeric}>{seconds(row.p90)}</td>
          </tr>
        ))}
      </TBody>
    </Table>
  );
}

function Failures({ failures }: { failures: Schemas["FailureRow"][] }) {
  if (!failures.length) return <EmptyState title="这段时间没有失败" className="py-8" />;
  return (
    <Table>
      <THead>
        <tr>
          <th className="w-24">环节</th>
          <th>原因</th>
          <th className="w-20 text-right">次数</th>
        </tr>
      </THead>
      <TBody>
        {failures.map((row, index) => (
          <tr key={index}>
            <td className="whitespace-nowrap">{nameOf(taskKind, row.stage)}</td>
            <td className="text-muted-foreground max-w-[48rem] break-words">{row.reason}</td>
            <td className={numeric}>{count(row.count)}</td>
          </tr>
        ))}
      </TBody>
    </Table>
  );
}

/** 采集线路表现：排障时才看，默认收起；线路本身在代理页管理。 */
function Lines({ lines }: { lines: Schemas["CrawlLine"][] }) {
  const [open, setOpen] = useState(false);
  return (
    <Card
      flush
      title={`采集线路表现（${lines.length}）`}
      description="每条出口线路的使用次数、结果和现在的调度情况"
      extra={
        <>
          <Button variant="ghost" size="sm" asChild>
            <Link to="/proxies?tab=health">查看线路健康</Link>
          </Button>
          <Button variant="outline" size="sm" onClick={() => setOpen(!open)}>
            {open ? "收起" : "展开"}
            <ChevronDown className={cn("transition-transform", open && "rotate-180")} />
          </Button>
        </>
      }
    >
      {open &&
        (lines.length ? (
          <LineTable lines={lines} />
        ) : (
          <EmptyState title="这段时间没有使用采集线路" className="py-8" />
        ))}
    </Card>
  );
}

function LineTable({ lines }: { lines: Schemas["CrawlLine"][] }) {
  return (
    <Table>
      <THead>
        <tr>
          <th>线路</th>
          <th className="w-44">占比</th>
          <th className="text-right">使用次数</th>
          <th className="text-right">正常</th>
          <th className="text-right">疑似被封或限流</th>
          <th className="text-right">无法连接</th>
          <th className="text-right">列表完整 / 空</th>
          <th className="text-right">采到达人</th>
          <th className="text-right" title="线路最近使用的成功率，越早的表现占比越小">
            成功率
          </th>
          <th className="text-right" title="线路现在的平均用时，以及变慢或被限流后拉长的使用间隔">
            平均用时
          </th>
        </tr>
      </THead>
      <TBody>
        {lines.map((line) => (
          <tr key={line.line}>
            <td>
              <div className="font-mono text-xs">{line.line}</div>
              <div className="text-muted-foreground text-xs">{line.proxy ?? "直连"}</div>
            </td>
            <td>
              <div className="flex items-center gap-2">
                <ProgressBar value={line.share} max={1} className="flex-1" />
                <span className="w-10 text-right text-xs tabular-nums">
                  {percent(line.share, 0)}
                </span>
              </div>
            </td>
            <td className={numeric}>{count(line.leases)}</td>
            <td className={numeric}>{count(line.normal)}</td>
            <td className={cn(numeric, line.risky && "text-status-attention-fg")}>{line.risky}</td>
            <td className={cn(numeric, line.failed && "text-status-failed")}>{line.failed}</td>
            <td className={numeric}>
              {line.complete} / {line.empty}
            </td>
            <td className={numeric}>{count(line.creators)}</td>
            <td className={numeric}>{percent(line.success_rate, 0)}</td>
            <td className={cn(numeric, "whitespace-nowrap")}>
              <div>{millis(line.ewma_latency_ms)}</div>
              {line.pacing_ms > 0 && (
                <div className="text-status-attention-fg text-xs">
                  间隔 {millis(line.pacing_ms)}
                </div>
              )}
            </td>
          </tr>
        ))}
      </TBody>
    </Table>
  );
}

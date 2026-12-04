import { ChartLine } from "lucide-react";
import type { ReactNode } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { EmptyState } from "@/components/page";
import { compact, count, slot } from "@/lib/format";
import { type Tone, toneClass } from "@/lib/labels";
import { cn } from "@/lib/utils";

/** 进度条：灰色底槽上按 value / max 填色；rest 是接在后面的浅灰一段（如排队数）；max 为 0 时只显示底槽。 */
export function ProgressBar({
  value,
  max,
  rest = 0,
  tone = "active",
  className,
}: {
  value: number;
  max: number;
  rest?: number;
  tone?: Tone;
  className?: string;
}) {
  const width = (part: number) => `${max ? Math.min(part / max, 1) * 100 : 0}%`;
  return (
    <div className={cn("bg-muted flex h-1.5 w-full overflow-hidden rounded-full", className)}>
      <div
        className={cn(
          "h-full rounded-full transition-[width] duration-500",
          toneClass[tone].bar,
          rest > 0 && "rounded-r-none",
        )}
        style={{ width: width(value) }}
      />
      {rest > 0 && (
        <div
          className={cn("h-full transition-[width] duration-500", toneClass.idle.bar)}
          style={{ width: width(rest) }}
        />
      )}
    </div>
  );
}

/** 按整点或零点展示趋势，悬停查看各时段计数。 */
export function TrendChart({
  data,
  metric,
  label,
  bucket,
  unit,
}: {
  data: ({ at: string } & Record<string, unknown>)[];
  metric: string;
  label: string;
  bucket: string;
  unit: string;
}) {
  const height = 220;
  const empty = data.every((row) => !row[metric]);
  if (empty) {
    return (
      <div style={{ height }} className="grid place-items-center">
        <EmptyState icon={<ChartLine />} title="这段时间没有数据" className="py-0" />
      </div>
    );
  }
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="text-muted-foreground text-xs">{label}</span>
      </div>
      <ResponsiveContainer width="100%" height={height}>
        <LineChart data={data} margin={{ top: 4, right: 8, bottom: 0, left: -12 }}>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="at"
            tickFormatter={(value: string) => slot(value, bucket)}
            tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
            tickLine={false}
            axisLine={{ stroke: "var(--border)" }}
            minTickGap={24}
          />
          <YAxis
            allowDecimals={false}
            tickFormatter={(value: number) => compact(value)}
            tick={{ fontSize: 11, fill: "var(--muted-foreground)" }}
            tickLine={false}
            axisLine={false}
          />
          <Tooltip
            cursor={{ stroke: "var(--muted-foreground)", strokeWidth: 1 }}
            content={({ active, payload, label: at }) =>
              active && payload?.length ? (
                <ChartTip title={slot(String(at), bucket)}>
                  <TipRow label={label} value={`${count(Number(payload[0].value))} ${unit}`} />
                </ChartTip>
              ) : null
            }
          />
          <Line
            dataKey={metric}
            stroke="var(--series-1)"
            strokeWidth={2}
            strokeLinecap="round"
            strokeLinejoin="round"
            dot={false}
            activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--card)" }}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
    </div>
  );
}

function ChartTip({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="bg-popover min-w-36 space-y-1 rounded-md border px-3 py-2 text-xs shadow-md">
      <div className="font-medium">{title}</div>
      {children}
    </div>
  );
}

function TipRow({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex items-center gap-2">
      <span className="bg-series-1 size-2 rounded-full" />
      <span className="text-muted-foreground">{label}</span>
      <span className="ml-auto tabular-nums">{value}</span>
    </div>
  );
}

/** 横向条形：一项一行，名称在左、灰色底槽上按最大值比例填色，数值在右。 */
export function BarList({
  items,
  format,
}: {
  items: { key: string; label: ReactNode; value: number }[];
  format: (value: number) => string;
}) {
  const max = Math.max(1, ...items.map((item) => item.value));
  return (
    <div className="space-y-2">
      {items.map((item) => (
        <div
          key={item.key}
          className="grid grid-cols-[minmax(4rem,9rem)_minmax(0,1fr)_4.5rem] items-center gap-3 text-sm"
        >
          <span className="truncate">{item.label}</span>
          <span className="bg-muted h-2 overflow-hidden rounded-full">
            <span
              className="bg-series-1 block h-full rounded-full"
              style={{ width: `${(item.value / max) * 100}%`, minWidth: 4 }}
            />
          </span>
          <span className="text-muted-foreground text-right text-xs tabular-nums">
            {format(item.value)}
          </span>
        </div>
      ))}
    </div>
  );
}

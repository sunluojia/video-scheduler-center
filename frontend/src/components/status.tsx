import { labelOf, type Labels, type Segment, type Tone, toneClass } from "@/lib/labels";
import { cn } from "@/lib/utils";

/** 状态标记：浅底圆角标签加色点；pulse 让进行中的色点呼吸，只在需要强调时用（如页头）。 */
export function Status({
  label,
  tone,
  pulse,
  className,
}: {
  label: string;
  tone: Tone;
  pulse?: boolean;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-xs font-medium whitespace-nowrap",
        toneClass[tone].soft,
        className,
      )}
    >
      <span className="relative flex size-1.5">
        {pulse && tone === "active" && (
          <span
            className={cn(
              "absolute inline-flex size-full animate-ping rounded-full opacity-60",
              toneClass[tone].dot,
            )}
          />
        )}
        <span className={cn("relative inline-flex size-1.5 rounded-full", toneClass[tone].dot)} />
      </span>
      {label}
    </span>
  );
}

/** 按状态表显示一个状态值。 */
export function StatusOf({
  labels,
  value,
  pulse,
}: {
  labels: Labels;
  value: string;
  pulse?: boolean;
}) {
  const [label, tone] = labelOf(labels, value);
  return <Status label={label} tone={tone} pulse={pulse} />;
}

/** 分段进度条：各状态按数量占比排列，悬停显示数量；没有数量时只留底槽，旁边写“暂无”。 */
export function SegmentBar({ segments, className }: { segments: Segment[]; className?: string }) {
  const total = segments.reduce((value, segment) => value + segment.count, 0);
  const bar = (
    <div className={cn("bg-muted flex h-1.5 w-full overflow-hidden rounded-full", className)}>
      {segments.map((segment) => (
        <div
          key={segment.key}
          title={`${segment.label} ${segment.count}`}
          className={cn("h-full transition-[width] duration-500", toneClass[segment.tone].bar)}
          style={{ width: `${(segment.count / Math.max(total, 1)) * 100}%` }}
        />
      ))}
    </div>
  );
  if (total) return bar;
  return (
    <div className="flex items-center gap-2">
      {bar}
      <span className="text-muted-foreground shrink-0 text-xs">暂无</span>
    </div>
  );
}

/** 分段的图例和数量；给了 onSelect 时每项可以点，用来筛选，selected 是当前选中的那项。 */
export function Legend({
  segments,
  selected,
  onSelect,
}: {
  segments: Segment[];
  selected?: string;
  onSelect?: (key: string) => void;
}) {
  return (
    <div className="-mx-1.5 flex flex-wrap gap-x-1 gap-y-1">
      {segments.map((segment) => {
        const content = (
          <>
            <span className={cn("size-2 rounded-[2px]", toneClass[segment.tone].dot)} />
            {segment.label}
            <span className="text-foreground tabular-nums">{segment.count}</span>
          </>
        );
        const base = "inline-flex items-center gap-1.5 rounded-md px-1.5 py-0.5 text-xs";
        return onSelect ? (
          <button
            key={segment.key}
            type="button"
            aria-pressed={selected === segment.key}
            onClick={() => onSelect(segment.key)}
            className={cn(
              base,
              "text-muted-foreground hover:bg-accent hover:text-foreground transition-colors",
              selected === segment.key && "bg-primary/10 text-primary hover:bg-primary/10",
            )}
          >
            {content}
          </button>
        ) : (
          <span key={segment.key} className={cn(base, "text-muted-foreground")}>
            {content}
          </span>
        );
      })}
    </div>
  );
}

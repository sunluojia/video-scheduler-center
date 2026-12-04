import type { ReactNode } from "react";
import type { Schemas } from "@/api/client";
import { EmptyState } from "@/components/page";
import { Status } from "@/components/status";
import { between, bytes, dateTime } from "@/lib/format";
import {
  attemptStatus,
  conclusion,
  eventKind,
  failClass,
  labelOf,
  nameOf,
  taskKind,
  type Tone,
  toneClass,
} from "@/lib/labels";
import { cn } from "@/lib/utils";

/** 事件内容里各字段怎么显示；没收录的字段不显示（多是给排障看的内部值）。 */
const PAYLOAD: Record<string, (value: unknown) => ReactNode> = {
  conclusion: (value) => `结论：${nameOf(conclusion, String(value))}`,
  works: (value) => `作品 ${value} 条`,
  videos: (value) => `其中视频 ${value} 条`,
  stage: (value) => `环节：${nameOf(taskKind, String(value))}`,
  reason: (value) => String(value),
  code: (value) => <span className="font-mono">{String(value)}</span>,
  size: (value) => `文件大小 ${bytes(Number(value))}`,
  source: (value) => String(value),
  creators: (value) => `达人 ${value} 位`,
  revoked: (value) => (value ? `撤回 ${value} 个进行中的尝试` : null),
  tasks: (value) => (value ? `取消 ${value} 个任务` : null),
};

const EVENT_TONE: Record<string, Tone> = {
  "creator.crawl_failed": "failed",
  "work.failed": "failed",
  "batch.completed": "done",
  "creator.crawled": "done",
  "work.downloaded": "done",
};

/** 处理记录：各任务的每次尝试和业务事件按时间排在一条线上，最新的在上面。 */
export function Timeline({ items }: { items: Schemas["TimelineItem"][] }) {
  if (!items.length) return <EmptyState title="还没有处理记录" className="py-6" />;
  return (
    <ol className="relative space-y-4 border-l pl-5">
      {[...items].reverse().map((item, index) => (
        <li key={index} className="relative">
          {item.attempt ? (
            <AttemptItem item={item} attempt={item.attempt} />
          ) : (
            <EventItem item={item} />
          )}
        </li>
      ))}
    </ol>
  );
}

function Dot({ tone }: { tone: Tone }) {
  return (
    <span
      className={cn(
        "ring-card absolute top-1.5 -left-[25px] size-2.5 rounded-full ring-4",
        toneClass[tone].dot,
      )}
    />
  );
}

function AttemptItem({
  item,
  attempt,
}: {
  item: Schemas["TimelineItem"];
  attempt: Schemas["AttemptView"];
}) {
  const [label, tone] = labelOf(attemptStatus, attempt.status);
  return (
    <>
      <Dot tone={tone} />
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        <span className="font-medium">
          {nameOf(taskKind, item.kind)}
          {attempt.run > 1 && ` · 第 ${attempt.run} 轮`} · 第 {attempt.attempt_no} 次
        </span>
        <Status label={label} tone={tone} />
        <span className="text-muted-foreground font-mono text-xs">{attempt.node_id}</span>
      </div>
      <div className="text-muted-foreground mt-0.5 text-xs">
        {dateTime(attempt.claimed_at)} · 用时 {between(attempt.claimed_at, attempt.ended_at)}
        {attempt.fail_class && ` · ${nameOf(failClass, attempt.fail_class)}`}
      </div>
      {attempt.error && (
        <p className="text-status-failed mt-1 text-xs break-words">{attempt.error}</p>
      )}
    </>
  );
}

function EventItem({ item }: { item: Schemas["TimelineItem"] }) {
  const details = Object.entries(item.payload ?? {})
    .map(([key, value]) => value != null && PAYLOAD[key]?.(value))
    .filter(Boolean);
  return (
    <>
      <Dot tone={EVENT_TONE[item.kind] ?? "idle"} />
      <div className="text-sm font-medium">{nameOf(eventKind, item.kind)}</div>
      <div className="text-muted-foreground mt-0.5 text-xs">{dateTime(item.at)}</div>
      {details.length > 0 && (
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-0.5 text-xs">
          {details.map((detail, index) => (
            <span key={index}>{detail}</span>
          ))}
        </div>
      )}
    </>
  );
}

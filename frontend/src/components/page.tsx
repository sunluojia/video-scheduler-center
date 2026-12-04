import { AlertTriangle, ChevronLeft, ChevronRight, Inbox } from "lucide-react";
import { Fragment, isValidElement, type ReactNode } from "react";
import { Link } from "react-router";
import { errorText } from "@/api/client";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/table";
import { type Tone, toneClass } from "@/lib/labels";
import { cn } from "@/lib/utils";

type Crumb = { label: string; to?: string };

/** 页面标题区：上方是所在位置（面包屑），右侧放操作。 */
export function PageHeader({
  breadcrumb,
  title,
  meta,
  actions,
}: {
  breadcrumb?: Crumb[];
  title: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-x-4 gap-y-3">
      <div className="min-w-0 space-y-1.5">
        {breadcrumb && <Breadcrumb items={breadcrumb} />}
        <h1 className="truncate text-xl font-semibold">{title}</h1>
        {meta && (
          <div className="text-muted-foreground flex flex-wrap items-center gap-x-4 gap-y-1 text-sm">
            {meta}
          </div>
        )}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

function Breadcrumb({ items }: { items: Crumb[] }) {
  return (
    <nav aria-label="所在位置" className="text-muted-foreground flex min-w-0 items-center text-xs">
      {items.map((item, index) => (
        <Fragment key={index}>
          {index > 0 && <span className="text-border mx-1.5">/</span>}
          {item.to ? (
            <Link to={item.to} className="hover:text-foreground truncate transition-colors">
              {item.label}
            </Link>
          ) : (
            <span className="text-foreground truncate">{item.label}</span>
          )}
        </Fragment>
      ))}
    </nav>
  );
}

/** 卡片：标题、说明和右侧操作在卡片头部，下面是内容；表格、列表这类贴边内容用 flush，没有内容时只剩头部。 */
export function Card({
  title,
  description,
  extra,
  flush,
  className,
  children,
}: {
  title?: ReactNode;
  description?: ReactNode;
  extra?: ReactNode;
  flush?: boolean;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <section className={cn("bg-card overflow-hidden rounded-lg border shadow-xs", className)}>
      {(title || extra) && (
        <header
          className={cn(
            "flex flex-wrap items-center justify-between gap-x-3 gap-y-2 px-4 py-3",
            children && "border-b",
          )}
        >
          <div className="min-w-0">
            <h2 className="text-sm font-semibold">{title}</h2>
            {description && <p className="text-muted-foreground mt-0.5 text-xs">{description}</p>}
          </div>
          {extra && <div className="flex flex-wrap items-center gap-2">{extra}</div>}
        </header>
      )}
      {children && <div className={flush ? undefined : "p-4"}>{children}</div>}
    </section>
  );
}

/** 独立的指标卡片：数值带单位；tone 给数值上色，children 放进度条之类的补充。 */
export function StatCard({
  label,
  value,
  unit,
  hint,
  tone,
  className,
  children,
}: {
  label: ReactNode;
  value: ReactNode;
  unit?: ReactNode;
  hint?: ReactNode;
  tone?: Tone;
  className?: string;
  children?: ReactNode;
}) {
  return (
    <div className={cn("bg-card min-w-0 space-y-2 rounded-lg border p-4 shadow-xs", className)}>
      <div className="text-muted-foreground text-sm">{label}</div>
      <div className="flex items-baseline gap-1.5">
        <span className={cn("text-2xl font-semibold tabular-nums", tone && toneClass[tone].text)}>
          {value}
        </span>
        {unit && <span className="text-muted-foreground text-xs">{unit}</span>}
      </div>
      {children}
      {hint && <div className="text-muted-foreground text-xs">{hint}</div>}
    </div>
  );
}

/** 空状态：图标、一句话说明，以及下一步能做什么。 */
export function EmptyState({
  icon = <Inbox />,
  title,
  description,
  action,
  className,
}: {
  icon?: ReactNode;
  title: ReactNode;
  description?: ReactNode;
  action?: ReactNode;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "flex flex-col items-center justify-center gap-2 px-4 py-10 text-center",
        className,
      )}
    >
      <div className="bg-muted text-muted-foreground mb-1 grid size-10 place-items-center rounded-full [&_svg]:size-5">
        {icon}
      </div>
      <div className="text-sm font-medium">{title}</div>
      {description && <div className="text-muted-foreground max-w-md text-sm">{description}</div>}
      {action && <div className="mt-2 flex flex-wrap justify-center gap-2">{action}</div>}
    </div>
  );
}

/** 查询的加载、出错和空状态；有数据时渲染内容。empty 可以是一句话，也可以是完整的 EmptyState。 */
export function QueryState<T>({
  query,
  empty,
  isEmpty,
  rows = 3,
  children,
}: {
  query: { data: T | undefined; error: unknown; isPending: boolean; refetch?: () => unknown };
  empty?: ReactNode;
  isEmpty?: (data: T) => boolean;
  rows?: number;
  children: (data: T) => ReactNode;
}) {
  if (query.isPending) {
    return (
      <div className="space-y-2 p-4">
        {Array.from({ length: rows }, (_, index) => (
          <Skeleton key={index} className="h-8 w-full" />
        ))}
      </div>
    );
  }
  if (query.data === undefined) {
    return (
      <EmptyState
        icon={<AlertTriangle className="text-status-failed" />}
        title="没能读取数据"
        description={errorText(query.error)}
        action={
          query.refetch && (
            <Button variant="outline" size="sm" onClick={() => void query.refetch?.()}>
              重试
            </Button>
          )
        }
      />
    );
  }
  if (isEmpty?.(query.data)) {
    return isValidElement(empty) ? empty : <EmptyState title={empty ?? "暂无数据"} />;
  }
  return children(query.data);
}

/** 标签列表。 */
export function Tags({ tags }: { tags: string[] }) {
  if (!tags.length) return <span className="text-muted-foreground">—</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {tags.map((tag) => (
        <span key={tag} className="bg-secondary rounded px-1.5 py-0.5 text-xs">
          {tag}
        </span>
      ))}
    </span>
  );
}

/** 键值信息列表。 */
export function Facts({ items }: { items: [label: string, value: ReactNode][] }) {
  return (
    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-6 gap-y-2 text-sm">
      {items.map(([label, value]) => (
        <div key={label} className="contents">
          <dt className="text-muted-foreground whitespace-nowrap">{label}</dt>
          <dd className="min-w-0 break-words">{value ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}

/** 表单里的一项：标题、输入和说明。 */
export function Field({
  label,
  hint,
  children,
  className,
}: {
  label: ReactNode;
  hint?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  return (
    <label className={cn("grid gap-1.5 text-sm", className)}>
      <span className="font-medium">{label}</span>
      {children}
      {hint && <span className="text-muted-foreground text-xs">{hint}</span>}
    </label>
  );
}

type Option<T extends string> = { value: T; label: ReactNode; count?: number };

/** 筛选标签：一组可切换的筛选项，选中的是浅蓝底，可以带数量。 */
export function FilterChips<T extends string>({
  options,
  value,
  onChange,
}: {
  options: Option<T>[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className="flex flex-wrap gap-1.5">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={option.value === value}
          onClick={() => onChange(option.value)}
          className={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-full border px-3 text-xs transition-colors",
            option.value === value
              ? "border-primary/30 bg-primary/10 text-primary font-medium"
              : "bg-card text-muted-foreground hover:bg-accent hover:text-foreground",
          )}
        >
          {option.label}
          {option.count !== undefined && <span className="tabular-nums">{option.count}</span>}
        </button>
      ))}
    </div>
  );
}

/** 分段切换：几种互斥的看法（如统计时段）里选一种。 */
export function SegmentedControl<T extends string>({
  options,
  value,
  onChange,
}: {
  options: Option<T>[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div role="radiogroup" className="bg-muted inline-flex rounded-md p-0.5">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={option.value === value}
          onClick={() => onChange(option.value)}
          className={cn(
            "inline-flex h-7 items-center gap-1.5 rounded-[5px] px-3 text-xs transition-colors",
            option.value === value
              ? "bg-card text-foreground font-medium shadow-xs"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {option.label}
          {option.count !== undefined && <span className="tabular-nums">{option.count}</span>}
        </button>
      ))}
    </div>
  );
}

/** 翻页：第几条到第几条、共多少条，加上一页、下一页。 */
export function Pager({
  offset,
  limit,
  total,
  onChange,
}: {
  offset: number;
  limit: number;
  total: number;
  onChange: (offset: number) => void;
}) {
  if (total <= limit) return null;
  return (
    <div className="text-muted-foreground flex items-center justify-end gap-2 border-t px-3 py-2 text-xs">
      <span className="mr-1 tabular-nums">
        第 {offset + 1}–{Math.min(offset + limit, total)} 条，共 {total} 条
      </span>
      <Button
        variant="outline"
        size="icon-sm"
        title="上一页"
        disabled={offset === 0}
        onClick={() => onChange(Math.max(offset - limit, 0))}
      >
        <ChevronLeft />
      </Button>
      <Button
        variant="outline"
        size="icon-sm"
        title="下一页"
        disabled={offset + limit >= total}
        onClick={() => onChange(offset + limit)}
      >
        <ChevronRight />
      </Button>
    </div>
  );
}

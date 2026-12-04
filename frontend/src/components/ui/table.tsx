import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

/** 数字列：靠右、等宽数字，方便上下对齐比较。 */
export const numeric = "text-right tabular-nums";

/** 表格；给 containerClassName 设最大高度时，表格在框里滚动，表头吸顶。 */
export function Table({
  className,
  containerClassName,
  ...props
}: ComponentProps<"table"> & { containerClassName?: string }) {
  return (
    <div className={cn("relative w-full overflow-auto", containerClassName)}>
      <table className={cn("w-full text-[13px]", className)} {...props} />
    </div>
  );
}

export function THead({ className, ...props }: ComponentProps<"thead">) {
  return (
    <thead
      className={cn(
        "text-muted-foreground [&_th]:bg-table-head [&_th]:sticky [&_th]:top-0 [&_th]:h-9 [&_th]:px-3 [&_th]:text-xs [&_th]:font-medium [&_th]:whitespace-nowrap [&_tr]:border-b",
        className,
      )}
      {...props}
    />
  );
}

export function TBody({ className, ...props }: ComponentProps<"tbody">) {
  return (
    <tbody
      className={cn(
        "[&_tr:hover]:bg-muted/40 [&_td]:px-3 [&_td]:py-2.5 [&_td]:align-middle [&_tr]:border-b [&_tr]:transition-colors [&_tr:last-child]:border-0",
        className,
      )}
      {...props}
    />
  );
}

export function Skeleton({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("bg-muted animate-pulse rounded-md", className)} {...props} />;
}

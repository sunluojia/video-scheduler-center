import type { ComponentProps } from "react";
import { cn } from "@/lib/utils";

const field =
  "bg-card w-full min-w-0 rounded-md border border-input px-3 text-sm shadow-xs outline-none transition-[color,box-shadow] placeholder:text-muted-foreground focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/30 disabled:cursor-not-allowed disabled:opacity-50";

export function Input({ className, ...props }: ComponentProps<"input">) {
  return <input className={cn(field, "h-9 py-1", className)} {...props} />;
}

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  return <textarea className={cn(field, "min-h-20 py-2", className)} {...props} />;
}

/** 原生下拉框：选项不多、不用搜索时最省事，键盘操作也最顺手。 */
export function NativeSelect({ className, ...props }: ComponentProps<"select">) {
  return <select className={cn(field, "select-chevron h-9 pr-8", className)} {...props} />;
}

export function Checkbox({ className, ...props }: Omit<ComponentProps<"input">, "type">) {
  return <input type="checkbox" className={cn("accent-primary size-4", className)} {...props} />;
}

import { useSearchParams } from "react-router";
import type { Schemas } from "@/api/client";

/** 统计范围：最近 24 小时、7 天、30 天，或者一个批次从建立到现在；写在地址栏里。 */

export const SPANS = [
  { value: "24h", label: "24 小时" },
  { value: "7d", label: "7 天" },
  { value: "30d", label: "30 天" },
] as const;

export type Period = {
  span: Schemas["Span"];
  batchId?: string;
  query: { period: Schemas["Span"]; batch_id?: string };
  set: (changes: { span?: string; batchId?: string }) => void;
};

export function usePeriod(): Period {
  const [params, setParams] = useSearchParams();
  const raw = params.get("period");
  const span = SPANS.some((item) => item.value === raw) ? (raw as Schemas["Span"]) : "24h";
  const batchId = params.get("batch") || undefined;
  return {
    span,
    batchId,
    query: { period: span, batch_id: batchId },
    set: ({ span: nextSpan, batchId: nextBatch }) =>
      setParams(
        (current) => {
          if (nextSpan !== undefined) current.set("period", nextSpan);
          if (nextBatch !== undefined) {
            if (nextBatch) current.set("batch", nextBatch);
            else current.delete("batch");
          }
          return current;
        },
        { replace: true },
      ),
  };
}

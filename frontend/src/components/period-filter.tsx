import { useState } from "react";
import { $api } from "@/api/client";
import { SegmentedControl } from "@/components/page";
import { NativeSelect } from "@/components/ui/input";
import { type Period, SPANS } from "@/lib/period";

const MODES = [...SPANS, { value: "batch", label: "按批次" }] as const;

/** 统计范围：最近 24 小时、7 天、30 天，或者按批次看（一个批次从建立到现在）。 */
export function PeriodFilter({ period }: { period: Period }) {
  const batches = $api.useQuery("get", "/api/batches", { params: { query: { limit: 200 } } });
  // 点了“按批次”但还没选批次时，先显示下拉框，统计范围不变
  const [picking, setPicking] = useState(false);
  const mode = period.batchId || picking ? "batch" : period.span;
  return (
    <div className="flex flex-wrap items-center gap-3">
      <SegmentedControl
        options={[...MODES]}
        value={mode}
        onChange={(next) => {
          setPicking(next === "batch");
          if (next !== "batch") period.set({ span: next, batchId: "" });
        }}
      />
      {mode === "batch" && (
        <>
          <NativeSelect
            className="h-8 w-60"
            value={period.batchId ?? ""}
            onChange={(event) => period.set({ batchId: event.target.value })}
          >
            <option value="" disabled>
              选择批次
            </option>
            {batches.data?.items.map((batch) => (
              <option key={batch.id} value={batch.id}>
                {batch.name}
              </option>
            ))}
          </NativeSelect>
          {period.batchId && (
            <span className="text-muted-foreground text-xs">按批次统计：从创建到现在</span>
          )}
        </>
      )}
    </div>
  );
}

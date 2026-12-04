import {
  AlertCircle,
  Ban,
  Download,
  ExternalLink,
  Film,
  LoaderCircle,
  RotateCcw,
} from "lucide-react";
import { useParams } from "react-router";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { useFileUrl } from "@/api/files";
import { Card, EmptyState, Facts, PageHeader, QueryState, Tags } from "@/components/page";
import { StatusOf } from "@/components/status";
import { Timeline } from "@/components/timeline";
import { Button } from "@/components/ui/button";
import { confirm } from "@/lib/confirm";
import { bytes, dateTime, seconds } from "@/lib/format";
import { workStatus } from "@/lib/labels";

const REDOWNLOADABLE = ["completed", "failed", "abandoned"];

/** 作品详情：查看原始视频、发布信息和处理记录。 */
export function WorkPage() {
  const { workId = "" } = useParams();
  const query = $api.useQuery("get", "/api/works/{work_id}", {
    params: { path: { work_id: workId } },
  });
  return (
    <QueryState query={query} rows={8}>
      {(detail) => <Work detail={detail} />}
    </QueryState>
  );
}

function Work({ detail }: { detail: Schemas["WorkDetail"] }) {
  const { work, creator, raw } = detail;
  const batch = $api.useQuery("get", "/api/batches/{batch_id}", {
    params: { path: { batch_id: work.batch_id } },
  });
  const path = { params: { path: { work_id: work.id } } };
  const retry = $api.useMutation("post", "/api/works/{work_id}/retry", {
    onSuccess: () => toast.success("已安排重新下载"),
  });
  const abandon = $api.useMutation("post", "/api/works/{work_id}/abandon", {
    onSuccess: () => toast.success("已放弃这条作品"),
  });
  const busy = retry.isPending || abandon.isPending;
  const kind = work.kind === "photo" ? "图文" : "视频";

  return (
    <div className="rise space-y-6">
      <PageHeader
        breadcrumb={[
          { label: "批次", to: "/batches" },
          { label: batch.data?.name ?? "…", to: `/batches/${work.batch_id}` },
          { label: creator.nickname || creator.name, to: `/creators/${creator.id}` },
          { label: `第 ${work.position} 条` },
        ]}
        title={work.description || `${kind} · ${work.platform_id}`}
        meta={
          <>
            <StatusOf labels={workStatus} value={work.status} pulse />
            <span>{kind}</span>
            <a
              href={work.url}
              target="_blank"
              rel="noreferrer"
              className="hover:text-foreground inline-flex items-center gap-1 font-mono text-xs"
            >
              {work.platform_id}
              <ExternalLink className="size-3" />
            </a>
          </>
        }
        actions={
          <>
            {work.kind === "video" && REDOWNLOADABLE.includes(work.status) && (
              <Button
                disabled={busy || batch.data?.status === "cancelled"}
                onClick={() => retry.mutate(path)}
              >
                <RotateCcw />
                重新下载
              </Button>
            )}
            {work.status === "failed" && (
              <Button
                variant="outline"
                disabled={busy}
                onClick={async () => {
                  const ok = await confirm({
                    title: "放弃这条作品？",
                    description: "放弃后，这条作品将退出当前下载流程。",
                    action: "放弃",
                    destructive: true,
                  });
                  if (ok) abandon.mutate(path);
                }}
              >
                <Ban />
                放弃
              </Button>
            )}
          </>
        }
      />

      {work.error && (
        <div className="border-status-failed/30 bg-status-failed/5 flex items-start gap-3 rounded-lg border px-4 py-3 text-sm">
          <AlertCircle className="text-status-failed mt-0.5 size-4 shrink-0" />
          <div className="min-w-0 break-words">
            {work.error}
            {work.error_code && (
              <span className="text-muted-foreground ml-2 font-mono text-xs">
                {work.error_code}
              </span>
            )}
          </div>
        </div>
      )}

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_400px]">
        <div className="min-w-0 space-y-6">
          <RawVideo key={`${work.id}:${raw?.expires_at ?? ""}`} work={work} raw={raw} />
          <Card title="处理记录">
            <Timeline items={detail.timeline} />
          </Card>
        </div>
        <Card title="作品信息" className="min-w-0 self-start">
          <Facts
            items={[
              ["发布描述", work.description || null],
              ["发布话题", <Tags key="topics" tags={work.topics} />],
              ["发布时间", dateTime(work.published_at)],
              ["视频时长", seconds(work.duration_seconds)],
              ["文件大小", work.raw_size == null ? null : bytes(work.raw_size)],
              [
                "SHA-256",
                work.raw_sha256 && (
                  <span className="font-mono text-xs break-all">{work.raw_sha256}</span>
                ),
              ],
              ["保留至", dateTime(raw?.expires_at)],
            ]}
          />
        </Card>
      </div>
    </div>
  );
}

/** 一次带令牌读取，同时供播放器和下载按钮使用。 */
function RawVideo({ work, raw }: { work: Schemas["WorkView"]; raw: Schemas["RawVideo"] | null }) {
  const photo = work.kind === "photo";
  const { url, error, status } = useFileUrl(
    raw && !photo ? `/api/works/${work.id}/raw` : undefined,
  );
  let content;
  if (photo) {
    content = <EmptyState icon={<Film />} title="图文作品已跳过下载" className="py-8" />;
  } else if (status === 410 || (!raw && work.status === "completed")) {
    content = (
      <EmptyState
        icon={<Film />}
        title="原始视频已过保留期"
        description="需要时可以重新下载。"
        className="py-8"
      />
    );
  } else if (!raw || status === 404) {
    content = <EmptyState icon={<Film />} title="作品还没有原始视频" className="py-8" />;
  } else if (error) {
    content = <EmptyState title="暂时无法读取原始视频" description={error} className="py-8" />;
  } else if (url) {
    content = (
      <video
        aria-label="原始视频"
        controls
        preload="metadata"
        src={url}
        className="mx-auto block max-h-[56dvh] w-full rounded-md bg-black"
      />
    );
  } else {
    content = (
      <EmptyState
        icon={<LoaderCircle className="animate-spin" />}
        title="正在读取原始视频…"
        className="py-8"
      />
    );
  }
  return (
    <Card
      title="原始视频"
      extra={
        url && (
          <Button asChild variant="outline" size="sm">
            <a href={url} download={`${work.platform_id}.mp4`}>
              <Download />
              下载原始视频
            </a>
          </Button>
        )
      }
    >
      {content}
    </Card>
  );
}

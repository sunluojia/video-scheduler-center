import { ExternalLink, QrCode, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { FileImage } from "@/components/media";
import { Card, EmptyState, Facts, PageHeader, QueryState } from "@/components/page";
import { StatusOf } from "@/components/status";
import { Timeline } from "@/components/timeline";
import { Button } from "@/components/ui/button";
import { Table, TBody, THead } from "@/components/ui/table";
import { confirm } from "@/lib/confirm";
import { bytes, dateTime, seconds, shortTime, sum } from "@/lib/format";
import { conclusion, creatorStatus, nameOf, workStatus } from "@/lib/labels";

const RECRAWLABLE = ["completed", "failed", "recrawl"];

/** 达人详情：作品、处理记录，右侧是资料和二维码。 */
export function CreatorPage() {
  const { creatorId = "" } = useParams();
  const query = $api.useQuery("get", "/api/creators/{creator_id}", {
    params: { path: { creator_id: creatorId } },
  });
  return (
    <QueryState query={query} rows={8}>
      {(detail) => <Creator detail={detail} />}
    </QueryState>
  );
}

function Creator({ detail }: { detail: Schemas["CreatorDetail"] }) {
  const { creator, batch, tasks } = detail;
  const path = { params: { path: { creator_id: creator.id } } };
  const recrawl = $api.useMutation("post", "/api/creators/{creator_id}/recrawl", {
    onSuccess: () => toast.success("已重新开始采集"),
  });
  const name = creator.nickname || creator.name;
  const attempts = sum(tasks.map((task) => task.attempts));
  const failures = sum(tasks.map((task) => task.failures));
  return (
    <div className="rise space-y-6">
      <PageHeader
        breadcrumb={[
          { label: "批次", to: "/batches" },
          { label: batch.name, to: `/batches/${batch.id}` },
          { label: name },
        ]}
        title={name}
        meta={
          <>
            <StatusOf labels={creatorStatus} value={creator.status} pulse />
            {creator.handle && (
              <a
                href={creator.profile_url ?? `https://www.tiktok.com/@${creator.handle}`}
                target="_blank"
                rel="noreferrer"
                className="hover:text-foreground inline-flex items-center gap-1 font-mono text-xs"
              >
                @{creator.handle}
                <ExternalLink className="size-3" />
              </a>
            )}
            {creator.row && <span>名单第 {creator.row} 行</span>}
            {creator.crawled_at && <span>采集于 {dateTime(creator.crawled_at)}</span>}
          </>
        }
        actions={
          <Button
            variant="outline"
            disabled={
              batch.status === "cancelled" ||
              !RECRAWLABLE.includes(creator.status) ||
              recrawl.isPending
            }
            onClick={async () => {
              const ok = await confirm({
                title: `重新采集“${name}”？`,
                description: `重新采集会删除现有的 ${creator.works.length} 条作品和已下载视频。`,
                action: "重新采集",
                destructive: true,
              });
              if (ok) recrawl.mutate(path);
            }}
          >
            <RefreshCw />
            重新采集
          </Button>
        }
      />

      <div className="grid gap-6 xl:grid-cols-[minmax(0,1fr)_360px]">
        <div className="min-w-0 space-y-6">
          <Card title={`作品（${creator.works.length}）`} flush>
            <Works works={creator.works} />
          </Card>
          <Card
            title="处理记录"
            description={
              tasks.length > 0 &&
              `采集 ${tasks.length} 轮，共尝试 ${attempts} 次${failures ? `，失败 ${failures} 次` : ""}`
            }
          >
            <Timeline items={detail.timeline} />
          </Card>
        </div>

        <Card title="达人信息" className="self-start" flush>
          <div className="divide-y">
            <InfoBlock title="资料">
              <Facts
                items={[
                  ["名单名称", creator.name],
                  ["昵称", creator.nickname],
                  [
                    "平台 ID",
                    creator.platform_user_id && (
                      <span className="font-mono text-xs">{creator.platform_user_id}</span>
                    ),
                  ],
                  [
                    "oecuid",
                    creator.oecuid && <span className="font-mono text-xs">{creator.oecuid}</span>,
                  ],
                  [
                    "采集结论",
                    creator.crawl_conclusion && nameOf(conclusion, creator.crawl_conclusion),
                  ],
                  ["说明", creator.note],
                  ["更新于", dateTime(creator.updated_at)],
                ]}
              />
            </InfoBlock>
            <InfoBlock title="二维码">
              <FileImage
                path={`/api/creators/${creator.id}/qr`}
                alt="达人二维码"
                className="mx-auto aspect-square w-44 rounded-md object-contain"
                notFound={
                  <EmptyState icon={<QrCode />} title="名单里没有二维码" className="py-4" />
                }
              />
            </InfoBlock>
          </div>
        </Card>
      </div>
    </div>
  );
}

function InfoBlock({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="space-y-2 p-4">
      <h3 className="text-muted-foreground text-xs font-medium">{title}</h3>
      {children}
    </div>
  );
}

/** 作品列表；整行可以点进作品详情。 */
function Works({ works }: { works: Schemas["WorkView"][] }) {
  const navigate = useNavigate();
  if (!works.length) return <EmptyState title="还没有作品" className="py-8" />;
  return (
    <Table>
      <THead>
        <tr>
          <th className="w-10">#</th>
          <th>发布描述</th>
          <th>类型</th>
          <th className="text-right">时长</th>
          <th className="text-right">文件大小</th>
          <th>状态</th>
          <th>错误</th>
          <th>发布</th>
        </tr>
      </THead>
      <TBody>
        {works.map((work) => (
          <tr
            key={work.id}
            className="cursor-pointer"
            onClick={(event) => {
              if (!(event.target as HTMLElement).closest("a")) navigate(`/works/${work.id}`);
            }}
          >
            <td className="text-muted-foreground tabular-nums">{work.position}</td>
            <td className="max-w-72">
              <Link to={`/works/${work.id}`} className="line-clamp-2 hover:underline">
                {work.description ||
                  `${work.kind === "photo" ? "图文" : "视频"} · ${work.platform_id}`}
              </Link>
            </td>
            <td className="whitespace-nowrap">{work.kind === "photo" ? "图文" : "视频"}</td>
            <td className="text-right whitespace-nowrap tabular-nums">
              {seconds(work.duration_seconds)}
            </td>
            <td className="text-right whitespace-nowrap tabular-nums">
              {work.raw_size == null ? "—" : bytes(work.raw_size)}
            </td>
            <td className="whitespace-nowrap">
              <StatusOf labels={workStatus} value={work.status} />
            </td>
            <td
              className="text-status-failed max-w-48 truncate text-xs"
              title={work.error ?? undefined}
            >
              {work.error ?? "—"}
            </td>
            <td className="text-muted-foreground whitespace-nowrap tabular-nums">
              {shortTime(work.published_at)}
            </td>
          </tr>
        ))}
      </TBody>
    </Table>
  );
}

import { keepPreviousData } from "@tanstack/react-query";
import { FileSpreadsheet, Layers, Link2, LoaderCircle, Plus, QrCode } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, Outlet, useMatch, useNavigate } from "react-router";
import { toast } from "sonner";
import { $api, formData, type Schemas } from "@/api/client";
import { ProgressBar } from "@/components/charts";
import { Card, EmptyState, Field, FilterChips, Pager, QueryState } from "@/components/page";
import { StatusOf } from "@/components/status";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
} from "@/components/ui/dialog";
import { Input, Textarea } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { Table, TBody, THead } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ago, count, sum } from "@/lib/format";
import { batchStatus } from "@/lib/labels";
import { useParam } from "@/lib/params";
import { cn } from "@/lib/utils";

const LIMIT = 50;
const FILTERS = [
  { value: "", label: "全部" },
  { value: "running", label: "进行中" },
  { value: "paused", label: "已暂停" },
  { value: "draft", label: "草稿" },
  { value: "completed", label: "已完成" },
  { value: "cancelled", label: "已取消" },
];
/** 达人走到这些状态就算处理完了：完成、无法访问、无法识别。 */
const SETTLED = ["completed", "failed", "invalid"];

/** 批次工作台：左边批次列表，右边是选中的批次；窄屏选中批次后只显示批次详情。 */
export function BatchesPage() {
  const selected = useMatch("/batches/:batchId");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const query = $api.useQuery(
    "get",
    "/api/batches",
    { params: { query: { status: status || undefined, offset, limit: LIMIT } } },
    { placeholderData: keepPreviousData },
  );
  return (
    <div className="rise grid gap-6 lg:grid-cols-[300px_minmax(0,1fr)]">
      <aside
        className={cn("space-y-3 lg:sticky lg:top-6 lg:block lg:self-start", selected && "hidden")}
      >
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-base font-semibold">批次</h2>
          <NewBatch />
        </div>
        <FilterChips
          options={FILTERS}
          value={status}
          onChange={(value) => {
            setStatus(value);
            setOffset(0);
          }}
        />
        <Card flush>
          <QueryState
            query={query}
            isEmpty={(page) => page.items.length === 0}
            empty={status ? "没有这种状态的批次" : "还没有批次，点右上角新建"}
          >
            {(page) => (
              <>
                <ul className="divide-y lg:max-h-[calc(100dvh-200px)] lg:overflow-y-auto">
                  {page.items.map((batch) => (
                    <BatchItem key={batch.id} batch={batch} />
                  ))}
                </ul>
                <Pager offset={offset} limit={LIMIT} total={page.total} onChange={setOffset} />
              </>
            )}
          </QueryState>
        </Card>
      </aside>
      <div className="min-w-0">
        <Outlet />
      </div>
    </div>
  );
}

/** 列表里的一个批次：达人完成度和待重采的数量。 */
function BatchItem({ batch }: { batch: Schemas["BatchRow"] }) {
  const creators = sum(Object.values(batch.creators));
  const settled = sum(SETTLED.map((key) => batch.creators[key] ?? 0));
  const works = sum(Object.values(batch.works));
  const recrawl = batch.creators.recrawl ?? 0;
  return (
    <li>
      <NavLink
        to={`/batches/${batch.id}`}
        className={({ isActive }) =>
          cn(
            "hover:bg-muted/50 relative block space-y-2 px-4 py-3 transition-colors",
            isActive &&
              "bg-primary/5 hover:bg-primary/5 before:bg-primary before:absolute before:inset-y-0 before:left-0 before:w-0.5",
          )
        }
      >
        <div className="flex items-center justify-between gap-3">
          <span className="truncate text-sm font-medium">{batch.name}</span>
          <StatusOf labels={batchStatus} value={batch.status} />
        </div>
        <div className="flex items-center gap-2">
          <ProgressBar value={settled} max={creators} tone="done" className="flex-1" />
          <span className="text-muted-foreground w-16 text-right text-xs tabular-nums">
            完成 {creators ? Math.floor((settled / creators) * 100) : 0}%
          </span>
        </div>
        <div className="text-muted-foreground flex flex-wrap items-center gap-x-3 gap-y-1 text-xs tabular-nums">
          <span>
            {count(creators)} 位达人 · {count(works)} 条作品
          </span>
          {recrawl > 0 && (
            <span className="bg-status-attention/15 text-status-attention-fg rounded-full px-1.5 font-medium">
              待重采 {recrawl}
            </span>
          )}
          <span className="ml-auto">{ago(batch.created_at)}</span>
        </div>
      </NavLink>
    </li>
  );
}

/** 没选批次时提示从列表选择。 */
export function NoBatch() {
  return (
    <Card>
      <EmptyState
        icon={<Layers />}
        title="从左边选一个批次查看进度"
        description="也可以新建一个批次，上传 Excel 名单或粘贴主页链接。"
      />
    </Card>
  );
}

type Source = "file" | "links";

/** 文件名去掉扩展名，用作默认批次名。 */
const stem = (file?: File) => file?.name.replace(/\.[^.]+$/, "") ?? "";

/**
 * 新建批次：上传 Excel 名单或粘贴主页链接，选好就自动预览识别结果。
 * 对话框开关写在地址栏的 new 参数里，别的页面可以直接链过来新建。
 */
function NewBatch() {
  const navigate = useNavigate();
  const [creating, setCreating] = useParam("new");
  const [name, setName] = useState("");
  const [source, setSource] = useState<Source>("file");
  const [file, setFile] = useState<File>();
  const [links, setLinks] = useState("");
  const [callbackUrl, setCallbackUrl] = useState("");
  const [start, setStart] = useState(true);
  const preview = $api.useMutation("post", "/api/batches/preview");
  const reset = () => {
    setName("");
    setFile(undefined);
    setLinks("");
    setCallbackUrl("");
    setStart(true);
    preview.reset();
  };
  const create = $api.useMutation("post", "/api/batches", {
    // 跳到新批次，地址栏里没有 new 参数了，对话框随之关闭
    onSuccess: (batch) => {
      toast.success(start ? "批次已建好并开始" : "批次已保存为草稿");
      navigate(`/batches/${batch.id}`);
      reset();
    },
  });
  const roster = source === "file" ? { file } : { links };
  const ready = source === "file" ? !!file : !!links.trim();

  // 选了文件马上预览；粘贴、输入链接时停顿一会儿再预览
  const { mutate: check } = preview;
  useEffect(() => {
    const input = source === "file" ? file && { file } : links.trim() && { links };
    if (!input) return;
    const timer = setTimeout(
      () => check({ body: {}, bodySerializer: () => formData(input) }),
      source === "file" ? 0 : 500,
    );
    return () => clearTimeout(timer);
  }, [check, source, file, links]);

  return (
    <Dialog
      open={creating === "1"}
      onOpenChange={(open) => {
        setCreating(open ? "1" : "");
        if (!open) reset();
      }}
    >
      <Button size="sm" onClick={() => setCreating("1")}>
        <Plus />
        新建批次
      </Button>
      <DialogContent className="max-w-2xl">
        <DialogHeader title="新建批次" description="名单里每行一位达人，采集完成后自动下载视频。" />
        <form
          className="grid gap-4"
          onSubmit={(event) => {
            event.preventDefault();
            create.mutate({
              body: { name: name.trim(), start, callback_url: callbackUrl.trim() || undefined },
              bodySerializer: (body) => formData({ ...body, ...roster }),
            });
          }}
        >
          <Field label="批次名">
            <Input
              required
              maxLength={128}
              value={name}
              placeholder="例如：12 月美妆达人"
              onChange={(event) => setName(event.target.value)}
            />
          </Field>
          <Tabs
            value={source}
            onValueChange={(value) => {
              setSource(value as Source);
              preview.reset();
            }}
          >
            <TabsList>
              <TabsTrigger value="file">
                <FileSpreadsheet className="mr-1.5 inline size-4" />
                上传 Excel
              </TabsTrigger>
              <TabsTrigger value="links">
                <Link2 className="mr-1.5 inline size-4" />
                粘贴链接
              </TabsTrigger>
            </TabsList>
            <TabsContent value="file" className="pt-3">
              <Field
                label="名单文件"
                hint="达人名称、账号或主页链接一列；带二维码的名单会一并读出二维码。"
              >
                <Input
                  type="file"
                  accept=".xlsx"
                  className="py-1.5"
                  onChange={(event) => {
                    const next = event.target.files?.[0];
                    // 批次名没填或还是上一个文件名时，换成这个文件名
                    if (!name.trim() || name === stem(file)) setName(stem(next));
                    setFile(next);
                  }}
                />
              </Field>
            </TabsContent>
            <TabsContent value="links" className="pt-3">
              <Field label="达人" hint="每行一个：账号、@账号或主页链接。">
                <Textarea
                  rows={6}
                  className="font-mono text-xs"
                  value={links}
                  placeholder={"@alice\nhttps://www.tiktok.com/@bob"}
                  onChange={(event) => setLinks(event.target.value)}
                />
              </Field>
            </TabsContent>
          </Tabs>

          {ready && preview.isPending && (
            <p className="text-muted-foreground flex items-center gap-2 text-xs">
              <LoaderCircle className="size-3.5 animate-spin" />
              正在识别名单…
            </p>
          )}
          {ready && preview.data && <RosterPreview preview={preview.data} />}

          <Field label="回调地址（可选）" hint="批次完成或取消时向此地址发送通知。">
            <Input
              type="url"
              maxLength={2048}
              value={callbackUrl}
              onChange={(event) => setCallbackUrl(event.target.value)}
            />
          </Field>
          <div className="rounded-md border p-3">
            <label className="flex items-center justify-between gap-4 text-sm">
              <span>
                建好立即开始
                <span className="text-muted-foreground block text-xs">关闭后先保存为草稿</span>
              </span>
              <Switch checked={start} onCheckedChange={setStart} />
            </label>
          </div>

          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="outline">
                取消
              </Button>
            </DialogClose>
            <Button type="submit" disabled={!ready || !name.trim() || create.isPending}>
              {start ? "建好并开始" : "保存为草稿"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

function RosterPreview({ preview }: { preview: Schemas["RosterPreview"] }) {
  const invalid = preview.total - preview.valid;
  return (
    <div className="overflow-hidden rounded-md border">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 border-b px-3 py-2 text-xs tabular-nums">
        <span className="text-muted-foreground">{preview.source}</span>
        <span>共 {preview.total} 位</span>
        <span className="text-status-done">能识别 {preview.valid}</span>
        {invalid > 0 && <span className="text-status-failed">无法识别 {invalid}</span>}
      </div>
      <Table containerClassName="max-h-56">
        <THead>
          <tr>
            <th>行</th>
            <th>名称</th>
            <th>账号</th>
            <th>oecuid</th>
            <th>二维码</th>
          </tr>
        </THead>
        <TBody>
          {preview.rows.map((row, index) => (
            <tr key={index} className={cn(!row.handle && "text-status-failed")}>
              <td className="tabular-nums">{row.row ?? index + 1}</td>
              <td>{row.name}</td>
              <td className="font-mono text-xs">{row.handle ? `@${row.handle}` : "无法识别"}</td>
              <td className="font-mono text-xs">{row.oecuid ?? "—"}</td>
              <td>{row.has_qr && <QrCode className="size-3.5" />}</td>
            </tr>
          ))}
        </TBody>
      </Table>
    </div>
  );
}

import { useQueryClient } from "@tanstack/react-query";
import {
  BellRing,
  ChartColumn,
  ChevronRight,
  CircleCheck,
  Clapperboard,
  KeyRound,
  Layers,
  Network,
  Server,
} from "lucide-react";
import { useState } from "react";
import { Link, NavLink, Outlet } from "react-router";
import { $api, type Schemas } from "@/api/client";
import { type Connection, useLiveUpdates } from "@/api/live";
import { DEFAULT_URL, token, useToken } from "@/api/token";
import { EmptyState } from "@/components/page";
import { Button, IconButton } from "@/components/ui/button";
import { Dialog, DialogContent, DialogFooter, DialogHeader } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Popover, PopoverClose, PopoverContent, PopoverTrigger } from "@/components/ui/menu";
import { answer, useConfirmRequest } from "@/lib/confirm";
import { cn } from "@/lib/utils";

const NAV = [
  {
    title: "工作",
    items: [
      { to: "/batches", label: "批次", icon: Layers },
      { to: "/insights", label: "数据统计", icon: ChartColumn },
    ],
  },
  {
    title: "资源与配置",
    items: [
      { to: "/cluster", label: "集群", icon: Server },
      { to: "/proxies", label: "代理", icon: Network },
    ],
  },
];

const CONNECTION: Record<Connection, [string, string]> = {
  open: ["实时更新中", "bg-status-done"],
  connecting: ["正在连接", "bg-status-attention"],
  closed: ["已断开", "bg-status-failed"],
};

/** 全站外壳：左侧导航、待处理事项、实时更新状态和连接设置，右侧是当前页面。窄屏时侧栏只留图标。 */
export function Shell() {
  const connection = useLiveUpdates();
  const [label, dot] = CONNECTION[connection];
  const [editing, setEditing] = useState(false);
  return (
    <div className="flex min-h-screen">
      <aside className="bg-card sticky top-0 flex h-dvh w-14 shrink-0 flex-col border-r sm:w-56">
        <Link
          to="/batches"
          className="flex h-14 items-center justify-center gap-2.5 border-b px-2 sm:justify-start sm:px-5"
        >
          <Clapperboard aria-hidden="true" className="text-primary size-5" />
          <span className="sr-only text-[15px] font-semibold sm:not-sr-only">视频平台</span>
        </Link>
        <nav className="flex-1 space-y-5 overflow-y-auto px-2 py-4 sm:px-3">
          {NAV.map((group) => (
            <div key={group.title} className="space-y-0.5">
              <div className="text-muted-foreground hidden px-3 pb-1 text-xs sm:block">
                {group.title}
              </div>
              {group.items.map(({ to, label: text, icon: Icon }) => (
                <NavLink
                  key={to}
                  to={to}
                  title={text}
                  className={({ isActive }) =>
                    cn(
                      "relative flex items-center justify-center gap-3 rounded-md px-2 py-2 text-sm transition-colors sm:justify-start sm:px-3",
                      isActive
                        ? "bg-primary/8 text-primary before:bg-primary font-medium before:absolute before:inset-y-1.5 before:left-0 before:w-0.5 before:rounded-full"
                        : "text-muted-foreground hover:bg-accent hover:text-foreground",
                    )
                  }
                >
                  <Icon aria-hidden="true" className="size-4" />
                  <span className="sr-only sm:not-sr-only">{text}</span>
                </NavLink>
              ))}
            </div>
          ))}
        </nav>
        <div className="space-y-3 border-t px-2 py-3 sm:px-3">
          <AttentionTray />
          <div className="flex flex-col items-center gap-1 sm:flex-row sm:justify-between sm:pl-2">
            <span
              title={label}
              className="text-muted-foreground inline-flex items-center gap-1.5 rounded-full text-xs sm:border sm:px-2.5 sm:py-1"
            >
              <span className={cn("size-1.5 rounded-full", dot)} />
              <span className="sr-only sm:not-sr-only">{label}</span>
            </span>
            <IconButton
              label="连接设置：中枢地址和令牌"
              className="text-muted-foreground hover:text-foreground size-7"
              onClick={() => setEditing(true)}
            >
              <KeyRound />
            </IconButton>
          </div>
        </div>
      </aside>
      <main className="min-w-0 flex-1">
        <div className="mx-auto max-w-[1680px] space-y-6 px-3 py-6 sm:px-6">
          <Outlet />
        </div>
      </main>
      <TokenDialog editing={editing} onClose={() => setEditing(false)} />
      <ConfirmHost />
    </div>
  );
}

/** 待处理事项去哪里处理。 */
function targetOf(item: Schemas["AttentionItem"]): string {
  switch (item.kind) {
    case "proxy_auth_failed":
      return "/proxies?status=auth_failed";
    case "proxy_unreachable":
      return "/proxies?status=unreachable";
    case "identity_short":
      return "/cluster?tab=identities";
    default:
      return "/cluster?tab=nodes";
  }
}

/** 侧栏的待处理事项：有事时显示琥珀色数量，点开列出每件事和去处。 */
function AttentionTray() {
  const { data } = $api.useQuery("get", "/api/attention", {}, { refetchInterval: 30_000 });
  const count = data?.length ?? 0;
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button
          type="button"
          title="待处理"
          className={cn(
            "hover:bg-accent relative flex w-full items-center justify-center gap-3 rounded-md px-2 py-2 text-sm transition-colors sm:justify-start sm:px-3",
            count ? "text-foreground" : "text-muted-foreground",
          )}
        >
          <BellRing
            aria-hidden="true"
            className={cn("size-4", count && "text-status-attention-fg")}
          />
          <span className="sr-only sm:not-sr-only">待处理</span>
          {count > 0 && (
            <span className="bg-status-attention/15 text-status-attention-fg absolute top-1 right-1 min-w-4 rounded-full px-1 text-center text-[10px] leading-4 font-semibold tabular-nums sm:static sm:ml-auto sm:px-1.5 sm:text-xs sm:leading-5">
              {count}
            </span>
          )}
        </button>
      </PopoverTrigger>
      <PopoverContent side="right" align="end" className="w-96 p-0">
        <div className="border-b px-4 py-3 text-sm font-semibold">待处理</div>
        {count === 0 ? (
          <EmptyState icon={<CircleCheck />} title="一切正常，没有要处理的事" className="py-8" />
        ) : (
          <ul className="divide-y">
            {data?.map((item) => (
              <li key={`${item.kind}:${item.title}`}>
                <PopoverClose asChild>
                  <Link
                    to={targetOf(item)}
                    className="hover:bg-accent flex items-center gap-3 px-4 py-3 text-sm transition-colors"
                  >
                    <span className="bg-status-attention size-1.5 shrink-0 rounded-full" />
                    <span className="min-w-0 flex-1">
                      <span className="block">{item.title}</span>
                      {item.subjects?.length ? (
                        <span className="text-muted-foreground block truncate text-xs">
                          {item.subjects.join("、")}
                        </span>
                      ) : null}
                    </span>
                    <ChevronRight className="text-muted-foreground size-4" />
                  </Link>
                </PopoverClose>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  );
}

/**
 * 令牌和中枢地址。中枢回 401 时自动弹出，填好令牌才能继续；也可以从侧栏随时打开，换令牌或换中枢。
 * 保存后所有数据重新读取，实时更新按新的令牌和地址重新连接。
 */
function TokenDialog({ editing, onClose }: { editing: boolean; onClose: () => void }) {
  const { rejected } = useToken();
  const keepOpen = (event: Event) => {
    if (rejected) event.preventDefault();
  };
  return (
    <Dialog open={rejected || editing} onOpenChange={(open) => open || onClose()}>
      <DialogContent
        onEscapeKeyDown={keepOpen}
        onPointerDownOutside={keepOpen}
        className={cn(rejected && "[&>button:last-child]:hidden")}
      >
        <TokenForm onDone={onClose} />
      </DialogContent>
    </Dialog>
  );
}

/** 对话框每次打开时重新挂载：令牌被拒时从空白填起，自己打开时带上现在的令牌和地址，只改要改的。 */
function TokenForm({ onDone }: { onDone: () => void }) {
  const { rejected, value, customUrl } = useToken();
  const queryClient = useQueryClient();
  const [draft, setDraft] = useState(rejected ? "" : value);
  const [url, setUrl] = useState(customUrl);
  const finish = () => {
    onDone();
    void queryClient.resetQueries();
  };
  return (
    <>
      <DialogHeader
        title={
          <span className="flex items-center gap-2">
            <KeyRound className="text-primary size-5" />
            {rejected ? (value ? "令牌无效，请重新输入" : "输入令牌") : "连接设置"}
          </span>
        }
        description={`${rejected ? "中枢要求令牌才能访问。" : ""}令牌就是部署时设的 VP_CENTER_TOKEN，和节点用的是同一个；令牌和中枢地址只保存在这台浏览器里。`}
      />
      <form
        className="grid gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          token.save(draft.trim(), url);
          finish();
        }}
      >
        <Input
          type="password"
          autoFocus
          autoComplete="current-password"
          placeholder="VP_CENTER_TOKEN"
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
        />
        <details open={!!customUrl} className="group">
          <summary className="text-muted-foreground hover:text-foreground flex cursor-pointer list-none items-center gap-1.5 text-xs transition-colors [&::-webkit-details-marker]:hidden">
            <ChevronRight className="size-3.5 transition-transform group-open:rotate-90" />
            自定义中枢地址（留空默认{DEFAULT_URL || "当前站点"}）
          </summary>
          <Input
            type="url"
            className="mt-2"
            placeholder="例如 https://api.example.com"
            value={url}
            onChange={(event) => setUrl(event.target.value)}
          />
        </details>
        <DialogFooter>
          {!rejected && (
            <>
              <Button
                type="button"
                variant="ghost"
                className="text-destructive mr-auto"
                onClick={() => {
                  token.clear();
                  setDraft("");
                  finish();
                }}
              >
                清除令牌
              </Button>
              <Button type="button" variant="outline" onClick={onDone}>
                取消
              </Button>
            </>
          )}
          <Button type="submit" disabled={!draft.trim()}>
            {rejected ? "确认" : "保存"}
          </Button>
        </DialogFooter>
      </form>
    </>
  );
}

function ConfirmHost() {
  const request = useConfirmRequest();
  return (
    <Dialog open={!!request} onOpenChange={(open) => open || answer(false)}>
      {request && (
        <DialogContent className="max-w-md">
          <DialogHeader title={request.title} description={request.description} />
          <DialogFooter>
            <Button variant="outline" onClick={() => answer(false)}>
              取消
            </Button>
            <Button
              autoFocus
              variant={request.destructive ? "destructive" : "default"}
              onClick={() => answer(true)}
            >
              {request.action ?? "确定"}
            </Button>
          </DialogFooter>
        </DialogContent>
      )}
    </Dialog>
  );
}

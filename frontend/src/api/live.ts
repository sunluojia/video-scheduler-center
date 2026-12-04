import { type QueryClient, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { apiUrl, authHeaders, token, useToken } from "./token";

/**
 * 实时更新：订阅中枢的 /api/events/stream，数据变了就让受影响的查询重新读取。
 * 浏览器自带的 EventSource 不能带令牌，这里用 fetch 读事件流，断线后自己重连，
 * 重连后整体刷新一次（断线期间的变化收不到通知）。换了令牌或中枢地址就断开，按新的重新连接。
 */

export type Connection = "connecting" | "open" | "closed";

const MERGE_MS = 800;
const RETRY_MS = 3000;
/** 数据统计查询量较大，由页面定时刷新。 */
const SELF_PACED = /^\/api\/insights(?:\/|$)/;

/** 话题（batch:{id}、nodes、tasks、*）影响哪些接口。 */
function affects(topic: string, path: string): boolean {
  if (topic === "nodes") return /^\/api\/(cluster|attention)/.test(path);
  if (topic.startsWith("batch:")) return /^\/api\/(batches|creators|works|attention)/.test(path);
  return !SELF_PACED.test(path);
}

export function useLiveUpdates(): Connection {
  const queryClient = useQueryClient();
  const { value, baseUrl } = useToken();
  const [connection, setConnection] = useState<Connection>("connecting");
  const [restored, setRestored] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    const refresh = merger(queryClient);
    void listen(controller.signal, refresh.push, setConnection);
    // 离开页面时浏览器可能把它留在往返缓存里，事件流不关会一直占着连接，几次刷新后接口就排不上队；
    // 离开时断开，从缓存里回来时重新连接。
    const hide = () => controller.abort();
    const show = (event: PageTransitionEvent) =>
      event.persisted && setRestored((count) => count + 1);
    window.addEventListener("pagehide", hide);
    window.addEventListener("pageshow", show);
    return () => {
      controller.abort();
      refresh.stop();
      window.removeEventListener("pagehide", hide);
      window.removeEventListener("pageshow", show);
    };
  }, [queryClient, value, baseUrl, restored]);
  return connection;
}

/** 短时间里的通知合并成一次刷新。 */
function merger(queryClient: QueryClient) {
  const topics = new Set<string>();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const flush = () => {
    timer = undefined;
    const changed = [...topics];
    topics.clear();
    void queryClient.invalidateQueries({
      predicate: (query) => changed.some((topic) => affects(topic, String(query.queryKey[1]))),
    });
  };
  return {
    push(changed: string[]) {
      for (const topic of changed) topics.add(topic);
      timer ??= setTimeout(flush, MERGE_MS);
    },
    stop: () => clearTimeout(timer),
  };
}

async function listen(
  signal: AbortSignal,
  changed: (topics: string[]) => void,
  setConnection: (connection: Connection) => void,
) {
  let reconnect = false;
  while (!signal.aborted) {
    try {
      const response = await fetch(apiUrl("/api/events/stream"), {
        headers: authHeaders(),
        signal,
      });
      if (response.status === 401) {
        token.reject();
        setConnection("closed");
        return;
      }
      if (!response.ok || !response.body) throw new Error(response.statusText);
      setConnection("open");
      if (reconnect) changed(["*"]);
      reconnect = true;
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        const events = (buffer + value).split(/\r?\n\r?\n/);
        buffer = events.pop() ?? "";
        for (const event of events) {
          const data = event.match(/^data: ?(.*)$/m)?.[1];
          if (data) changed(JSON.parse(data));
        }
      }
    } catch {
      // 断线或者页面关掉了连接，下面统一处理
    }
    if (signal.aborted) return;
    setConnection("connecting");
    await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
  }
}

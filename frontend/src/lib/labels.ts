/**
 * 后端状态和类型的中文名与色调。后端用英文值，页面上一律显示这里的中文；
 * 没收录的值原样显示，不至于空白。
 */

export type Tone = "idle" | "active" | "done" | "attention" | "failed";

/** 各色调的样式：dot 色点、text 文字、bar 进度条、soft 浅底标签。 */
export const toneClass: Record<Tone, { dot: string; text: string; bar: string; soft: string }> = {
  idle: {
    dot: "bg-status-idle",
    text: "text-muted-foreground",
    bar: "bg-status-idle/60",
    soft: "bg-muted text-muted-foreground",
  },
  active: {
    dot: "bg-status-active",
    text: "text-status-active",
    bar: "bg-status-active",
    soft: "bg-status-active/10 text-status-active",
  },
  done: {
    dot: "bg-status-done",
    text: "text-status-done",
    bar: "bg-status-done",
    soft: "bg-status-done/10 text-status-done",
  },
  attention: {
    dot: "bg-status-attention",
    text: "text-status-attention-fg",
    bar: "bg-status-attention",
    soft: "bg-status-attention/15 text-status-attention-fg",
  },
  failed: {
    dot: "bg-status-failed",
    text: "text-status-failed",
    bar: "bg-status-failed",
    soft: "bg-status-failed/10 text-status-failed",
  },
};

export type Labels = Record<string, [label: string, tone: Tone]>;

export const batchStatus: Labels = {
  draft: ["草稿", "idle"],
  running: ["进行中", "active"],
  paused: ["已暂停", "attention"],
  completed: ["已完成", "done"],
  cancelled: ["已取消", "idle"],
};

export const creatorStatus: Labels = {
  pending: ["等待采集", "idle"],
  crawling: ["采集中", "active"],
  downloading: ["下载中", "active"],
  completed: ["已完成", "done"],
  failed: ["无法访问", "failed"],
  recrawl: ["需重新采集", "attention"],
  invalid: ["无法识别", "idle"],
};

export const workStatus: Labels = {
  pending: ["等待下载", "idle"],
  downloading: ["下载中", "active"],
  completed: ["已完成", "done"],
  failed: ["失败", "failed"],
  skipped: ["图文跳过", "idle"],
  abandoned: ["已放弃", "idle"],
};

export const attemptStatus: Labels = {
  running: ["进行中", "active"],
  completed: ["成功", "done"],
  failed: ["失败", "failed"],
  revoked: ["已撤销", "idle"],
  expired: ["节点失联", "attention"],
};

export const proxyStatus: Labels = {
  untested: ["未测试", "idle"],
  available: ["可用", "done"],
  unreachable: ["无法连接", "failed"],
  auth_failed: ["认证失败", "failed"],
};

export const lineState: Labels = {
  open: ["正常", "done"],
  cooling: ["冷却中", "attention"],
  probing: ["恢复中", "active"],
  throttled: ["限流中", "failed"],
};

export const identityState: Labels = {
  ready: ["可用", "done"],
  in_use: ["使用中", "active"],
  warming: ["预热中", "active"],
  cooling: ["冷却中", "attention"],
  stale: ["需重新预热", "idle"],
  retired: ["已淘汰", "idle"],
};

export const outcome: Labels = {
  normal: ["正常", "done"],
  unused: ["没用上", "idle"],
  suspect: ["疑似被封", "failed"],
  proxy_down: ["代理无法连接", "failed"],
  auth_failed: ["代理认证失败", "failed"],
  throttled: ["被限流", "attention"],
  transient: ["超时或太慢", "attention"],
  rate_limited: ["频率限制", "attention"],
};

export const taskKind: Record<string, string> = {
  crawl: "采集",
  resolve: "解析下载地址",
  download: "下载",
  "proxy.test": "代理测试",
  "proxy.speed": "代理测速",
};

/** 页面上能设并发的任务类型，按流水线顺序。 */
export const SLOT_KINDS = ["crawl", "resolve", "download", "proxy.test", "proxy.speed"] as const;

export const role: Record<string, string> = {
  crawl: "采集",
  download: "下载",
};

/** 采集按达人计数，下载按作品计数。 */
export const PIPELINE = [
  { step: "crawl", label: "采集", unit: "位达人" },
  { step: "download", label: "下载", unit: "条作品" },
] as const;

export const lineUse: Record<string, string> = { crawl: "采集", download: "下载" };

/** 采集时作品列表读得怎么样。 */
export const listingResult: Record<string, string> = {
  complete: "列表完整",
  empty_response: "列表为空",
  read_failed: "列表读取失败",
};

export const conclusion: Record<string, string> = {
  ok: "拿到作品列表",
  private: "私密账号",
  not_found: "找不到账号",
  login_required: "需要登录",
  failed: "采集失败",
};

export const failClass: Record<string, string> = {
  wait: "环境问题，稍后再试",
  retry: "算一次失败，稍后重试",
  gone: "内容已不存在，不再重试",
};

export const eventKind: Record<string, string> = {
  "batch.created": "建立批次",
  "batch.started": "开始批次",
  "batch.paused": "暂停批次",
  "batch.resumed": "继续批次",
  "batch.cancelled": "取消批次",
  "batch.completed": "批次完成",
  "creator.crawled": "采集完成",
  "creator.crawl_failed": "采集失败",
  "creator.recrawl": "重新采集",
  "work.downloaded": "下载完成",
  "work.failed": "作品失败",
  "work.retry": "重新下载",
  "work.abandoned": "放弃作品",
};

export const proxyProtocol: Record<string, string> = {
  auto: "自动识别",
  http: "HTTP",
  https: "HTTPS",
  socks5: "SOCKS5",
  ssh: "SSH",
};

export const ruleKind: Record<string, string> = {
  direct: "直连",
  pool: "整个代理池",
  folder: "分组",
  proxy: "单个代理",
};

export function labelOf(labels: Labels, value: string): [string, Tone] {
  return labels[value] ?? [value, "idle"];
}

export function nameOf(names: Record<string, string>, value: string | null | undefined): string {
  return value ? (names[value] ?? value) : "—";
}

export type Segment = { key: string; label: string; tone: Tone; count: number };

/** 按状态表把 {状态: 数量} 排成分段，顺序跟状态表一致。 */
export function segmentsOf(labels: Labels, counts: Record<string, number>): Segment[] {
  const keys = [...Object.keys(labels), ...Object.keys(counts).filter((key) => !(key in labels))];
  return keys
    .filter((key) => counts[key])
    .map((key) => {
      const [label, tone] = labelOf(labels, key);
      return { key, label, tone, count: counts[key] };
    });
}

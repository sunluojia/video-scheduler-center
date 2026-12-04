/** 时间、数量和比例的显示；时间按浏览器所在时区。 */

const pad = (value: number) => String(value).padStart(2, "0");

export function dateTime(value: string | null | undefined): string {
  if (!value) return "—";
  const at = new Date(value);
  return `${at.getFullYear()}-${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}:${pad(at.getSeconds())}`;
}

export function shortTime(value: string | null | undefined): string {
  if (!value) return "—";
  const at = new Date(value);
  return `${pad(at.getMonth() + 1)}-${pad(at.getDate())} ${pad(at.getHours())}:${pad(at.getMinutes())}`;
}

/** 坐标轴上的时段：按小时的显示“14:00”，按天的显示“12-03”。 */
export function slot(value: string, bucket: string): string {
  const at = new Date(value);
  return bucket === "hour"
    ? `${pad(at.getHours())}:00`
    : `${pad(at.getMonth() + 1)}-${pad(at.getDate())}`;
}

const relative = new Intl.RelativeTimeFormat("zh-CN", { numeric: "auto" });

/** 离现在多久：刚刚、3 分钟前、2 小时后。 */
export function ago(value: string | null | undefined): string {
  if (!value) return "—";
  const delta = (new Date(value).getTime() - Date.now()) / 1000;
  const size = Math.abs(delta);
  if (size < 45) return "刚刚";
  if (size < 3600) return relative.format(Math.round(delta / 60), "minute");
  if (size < 86400) return relative.format(Math.round(delta / 3600), "hour");
  return relative.format(Math.round(delta / 86400), "day");
}

/** 时长统一写法：850 毫秒、8.3 秒、2 分 5 秒、1 小时 3 分。秒数用 seconds，毫秒数用 millis。 */
export function seconds(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value < 1) return `${Math.round(value * 1000)} 毫秒`;
  if (value < 60) return `${value.toFixed(value < 10 ? 1 : 0)} 秒`;
  if (value < 3600) return `${Math.floor(value / 60)} 分 ${Math.floor(value % 60)} 秒`;
  return `${Math.floor(value / 3600)} 小时 ${Math.floor((value % 3600) / 60)} 分`;
}

export function millis(value: number | null | undefined): string {
  return value == null ? "—" : seconds(value / 1000);
}

/** 两个时间之间多久；没结束时算到现在。 */
export function between(start: string | null | undefined, end?: string | null): string {
  if (!start) return "—";
  const until = end ? new Date(end).getTime() : Date.now();
  return seconds(Math.max(until - new Date(start).getTime(), 0) / 1000);
}

export function bytes(value: number): string {
  const units = ["B", "KB", "MB", "GB", "TB"];
  let size = value;
  let unit = 0;
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024;
    unit += 1;
  }
  return `${size.toFixed(unit ? 1 : 0)} ${units[unit]}`;
}

/** 每秒字节数显示为速度：850 KB/s、3.2 MB/s。 */
export function speed(value: number | null | undefined): string {
  return value == null ? "—" : `${bytes(value)}/s`;
}

/** 测速结果（兆比特每秒）换成和线路速度一样的写法：1.2 MB/s。 */
export function mbps(value: number | null | undefined): string {
  return value == null ? "—" : speed(value * 125_000);
}

/** 数量：带千分位，1,284。 */
export function count(value: number): string {
  return value.toLocaleString("zh-CN");
}

/** 比例显示为百分比；没有分母时显示破折号。 */
export function percent(rate: number | null | undefined, digits = 1): string {
  return rate == null ? "—" : `${(rate * 100).toFixed(digits)}%`;
}

/** 大数字缩写：1,284 / 12.9万 / 3.4亿。 */
export function compact(value: number): string {
  if (value >= 1e8) return `${(value / 1e8).toFixed(1)}亿`;
  if (value >= 1e4) return `${(value / 1e4).toFixed(1)}万`;
  return count(value);
}

export function sum(values: Iterable<number>): number {
  let total = 0;
  for (const value of values) total += value;
  return total;
}

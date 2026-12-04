import { useSyncExternalStore } from "react";

/**
 * 访问中枢要的两样东西，页面上填的都存在这台浏览器的 localStorage 里：
 * - 中枢地址：页面上填的优先，其次是构建时的 VITE_API_BASE_URL；都没有就是空串，表示页面所在的站点，
 *   由 Nginx（--profile web）或 Vite 开发服务器把 /api 转发给中枢。
 * - 令牌（授权码）：和节点用的是同一个 VP_CENTER_TOKEN，接口和实时更新都以 Bearer 方式带上。
 *   中枢回 401 时标记为被拒，页面弹出输入框。
 */

const TOKEN_KEY = "vp-token";
const URL_KEY = "vp-center-url";

/** 去掉首尾空白和末尾的斜杠，后面直接接 /api/... */
const normalize = (url: string) => url.trim().replace(/\/+$/, "");

/** 构建时指定的中枢地址，空串表示页面所在的站点。 */
export const DEFAULT_URL = normalize(import.meta.env.VITE_API_BASE_URL ?? "");

type State = {
  value: string;
  /** 页面上填的中枢地址，空串表示没填。 */
  customUrl: string;
  /** 实际访问的中枢地址。 */
  baseUrl: string;
  rejected: boolean;
};

function stateOf(value: string, url: string): State {
  const customUrl = normalize(url);
  return { value, customUrl, baseUrl: customUrl || DEFAULT_URL, rejected: false };
}

let state = stateOf(localStorage.getItem(TOKEN_KEY) ?? "", localStorage.getItem(URL_KEY) ?? "");
const listeners = new Set<() => void>();

function update(next: State) {
  state = next;
  for (const listener of listeners) listener();
}

export const token = {
  /** 保存令牌和中枢地址（留空用默认的），之后的请求立刻按新的来。 */
  save(value: string, url: string) {
    const next = stateOf(value, url);
    localStorage.setItem(TOKEN_KEY, next.value);
    localStorage.setItem(URL_KEY, next.customUrl);
    update(next);
  },
  /** 忘掉令牌，马上请人重新输入。 */
  clear() {
    localStorage.removeItem(TOKEN_KEY);
    update({ ...state, value: "", rejected: true });
  },
  reject() {
    if (!state.rejected) update({ ...state, rejected: true });
  },
};

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useToken(): State {
  return useSyncExternalStore(subscribe, () => state);
}

export function authHeaders(): HeadersInit {
  return state.value ? { Authorization: `Bearer ${state.value}` } : {};
}

/** 接口的完整地址：path 是 /api/... 这样的路径，接在当前的中枢地址后面。 */
export function apiUrl(path: string): string {
  return state.baseUrl + path;
}

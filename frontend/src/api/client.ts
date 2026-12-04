import createFetchClient from "openapi-fetch";
import createClient from "openapi-react-query";
import type { components, paths } from "./schema";
import { apiUrl, authHeaders, token } from "./token";

/**
 * openapi-fetch 先用路径字符串建好请求，再交给中间件和 fetch；建好后再改地址就得带着请求体重建一个，
 * 所以在建请求这一步接上当前的中枢地址，页面上换了地址，下一次请求就发到新的中枢。
 */
class CenterRequest extends Request {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(typeof input === "string" ? apiUrl(input) : input, init);
  }
}

/** 中枢的接口，类型由 `pnpm api` 从中枢的 OpenAPI 生成。数据由 React Query 管缓存，不走浏览器缓存。 */
const client = createFetchClient<paths>({ Request: CenterRequest, cache: "no-store" });

client.use({
  onRequest({ request }) {
    for (const [name, value] of Object.entries(authHeaders())) request.headers.set(name, value);
    return request;
  },
  onResponse({ response }) {
    if (response.status === 401) token.reject();
    return response;
  },
});

export const $api = createClient(client);

export type Schemas = components["schemas"];

/** 接口错误的说明：后端统一返回 {detail}，校验错误时 detail 是列表。 */
export function errorText(error: unknown): string {
  if (error && typeof error === "object" && "detail" in error) {
    const { detail } = error as { detail: unknown };
    if (typeof detail === "string") return detail;
    if (Array.isArray(detail)) {
      return detail
        .map((item: { loc?: unknown[]; msg?: string }) => {
          const field = item.loc?.filter((part) => part !== "body").join(".");
          return field ? `${field}：${item.msg}` : (item.msg ?? String(item));
        })
        .join("；");
    }
  }
  return error instanceof Error ? error.message : "请求失败，请稍后重试";
}

/** 上传表单：名单文件、粘贴的链接和其他字段；没填的字段不发。 */
export function formData(fields: Record<string, string | boolean | Blob | null | undefined>) {
  const data = new FormData();
  for (const [key, value] of Object.entries(fields)) {
    if (value != null && value !== "")
      data.append(key, value instanceof Blob ? value : String(value));
  }
  return data;
}

/** 直接请求中枢（文件、下载、实时更新），带上令牌；401 时请人重新输入。 */
export async function authFetch(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(apiUrl(path), {
    ...init,
    headers: { ...authHeaders(), ...init?.headers },
  });
  if (response.status === 401) token.reject();
  if (!response.ok) {
    const body = await response.json().catch(() => null);
    throw Object.assign(new Error(body ? errorText(body) : response.statusText), {
      status: response.status,
    });
  }
  return response;
}

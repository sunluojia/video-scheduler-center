import { useEffect, useState } from "react";
import { toast } from "sonner";
import { authFetch, errorText } from "./client";
import { useToken } from "./token";

/**
 * 原始视频和二维码需要带令牌读取。
 * 读取后交给页面一个本地地址，换了令牌或中枢地址就重新读取。
 */
type FileResult = { url?: string; error?: string; status?: number };

export function useFileUrl(path: string | undefined): FileResult {
  const { value, baseUrl } = useToken();
  const [file, setFile] = useState<FileResult & { path: string; value: string; baseUrl: string }>();
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let url: string | undefined;
    authFetch(path, { signal: controller.signal })
      .then((response) => response.blob())
      .then((blob) => {
        if (controller.signal.aborted) return;
        url = URL.createObjectURL(blob);
        setFile({ path, value, baseUrl, url });
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        const status =
          error instanceof Error && "status" in error ? Number(error.status) : undefined;
        setFile({ path, value, baseUrl, error: errorText(error), status });
      });
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [path, value, baseUrl]);
  return file?.path === path && file?.value === value && file?.baseUrl === baseUrl ? file : {};
}

/** 下载中枢生成的文件，文件名取响应头里的。 */
export async function download(path: string) {
  try {
    const response = await authFetch(path);
    const name = response.headers
      .get("Content-Disposition")
      ?.match(/filename\*=UTF-8''([^;]+)/)?.[1];
    const url = URL.createObjectURL(await response.blob());
    const link = Object.assign(document.createElement("a"), {
      href: url,
      download: name ? decodeURIComponent(name) : path.split("/").pop(),
    });
    link.click();
    URL.revokeObjectURL(url);
  } catch (error) {
    toast.error(errorText(error));
  }
}

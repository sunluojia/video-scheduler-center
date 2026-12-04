import { ImageOff, LoaderCircle } from "lucide-react";
import type { ReactNode } from "react";
import { useFileUrl } from "@/api/files";
import { cn } from "@/lib/utils";

/** 带令牌读取达人二维码，缺失时显示对应的空状态。 */
export function FileImage({
  path,
  alt,
  className,
  notFound,
}: {
  path: string;
  alt: string;
  className?: string;
  notFound?: ReactNode;
}) {
  const { url, error, status } = useFileUrl(path);
  if (url) return <img src={url} alt={alt} className={className} />;
  if (status === 404 && notFound) return notFound;
  return (
    <div
      title={error}
      className={cn(
        "bg-muted text-muted-foreground grid place-items-center gap-1 p-2 text-center text-xs",
        className,
      )}
    >
      {error ? <ImageOff className="size-4" /> : <LoaderCircle className="size-4 animate-spin" />}
      {error && <span className="line-clamp-2">{error}</span>}
    </div>
  );
}

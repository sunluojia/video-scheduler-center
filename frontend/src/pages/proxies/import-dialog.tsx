import { useState } from "react";
import { toast } from "sonner";
import { $api } from "@/api/client";
import { Field } from "@/components/page";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogContent, DialogFooter, DialogHeader } from "@/components/ui/dialog";
import { NativeSelect, Textarea } from "@/components/ui/input";
import { Table, TBody, THead } from "@/components/ui/table";
import { nameOf, proxyProtocol } from "@/lib/labels";
import { cn } from "@/lib/utils";
import { folderLabel, useFolders, useNodeIds } from "./shared";

const RESULT = {
  new: ["新增", "text-status-done"],
  duplicate: ["已存在", "text-muted-foreground"],
  invalid: ["无法识别", "text-status-failed"],
} as const;

/** 批量导入：粘贴文本，每行一个代理，先预览识别结果再导入。 */
export function ImportDialog({ folderId, onDone }: { folderId?: string; onDone: () => void }) {
  const { data: folders = [] } = useFolders();
  const nodes = useNodeIds();
  const [text, setText] = useState("");
  const [folder, setFolder] = useState(folderId ?? "");
  const [node, setNode] = useState("");
  const preview = $api.useMutation("post", "/api/proxies/import");
  const save = $api.useMutation("post", "/api/proxies/import", {
    onSuccess: ({ created }) => {
      toast.success(`已导入 ${created} 个代理，正在测试`);
      onDone();
    },
  });
  const body = { text, folder_id: folder || null, node_id: node || null, preview: false };
  const rows = preview.data?.rows ?? [];
  const tally = (result: string) => rows.filter((row) => row.result === result).length;
  const fresh = tally("new");

  return (
    <DialogContent className="max-w-2xl">
      <DialogHeader
        title="批量导入代理"
        description="每行一个：主机:端口、主机:端口:用户名:密码、用户名:密码@主机:端口，或者 协议://用户名:密码@主机:端口。没写协议的自动识别。"
      />
      <div className="grid gap-4">
        <Textarea
          rows={8}
          className="font-mono text-xs"
          placeholder={"1.2.3.4:8080\nsocks5://user:pass@5.6.7.8:1080"}
          value={text}
          onChange={(event) => {
            setText(event.target.value);
            preview.reset();
          }}
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="放进分组">
            <NativeSelect value={folder} onChange={(event) => setFolder(event.target.value)}>
              <option value="">不分组</option>
              {folders.map((item) => (
                <option key={item.id} value={item.id}>
                  {folderLabel(item)}
                </option>
              ))}
            </NativeSelect>
          </Field>
          <Field label="绑定节点">
            <NativeSelect value={node} onChange={(event) => setNode(event.target.value)}>
              <option value="">不绑定</option>
              {nodes.map((item) => (
                <option key={item} value={item}>
                  {item}
                </option>
              ))}
            </NativeSelect>
          </Field>
        </div>
        {rows.length > 0 && (
          <div className="space-y-2">
            <div className="text-muted-foreground flex gap-4 text-xs tabular-nums">
              {Object.entries(RESULT).map(([result, [label, color]]) => (
                <span key={result}>
                  {label} <span className={cn("font-medium", color)}>{tally(result)}</span>
                </span>
              ))}
            </div>
            <Table containerClassName="max-h-64 rounded-md border">
              <THead>
                <tr>
                  <th>行</th>
                  <th>识别结果</th>
                  <th>协议</th>
                  <th>地址</th>
                  <th>用户名</th>
                </tr>
              </THead>
              <TBody className="text-xs">
                {rows.map((row) => (
                  <tr key={row.line}>
                    <td className="tabular-nums">{row.line}</td>
                    <td className={RESULT[row.result][1]}>
                      {RESULT[row.result][0]}
                      {row.reason && `：${row.reason}`}
                    </td>
                    <td>{row.protocol ? nameOf(proxyProtocol, row.protocol) : "—"}</td>
                    <td className="font-mono">{row.host ? `${row.host}:${row.port}` : "—"}</td>
                    <td className="font-mono">
                      {row.username ?? "—"}
                      {row.has_password && " · 有密码"}
                    </td>
                  </tr>
                ))}
              </TBody>
            </Table>
          </div>
        )}
      </div>
      <DialogFooter>
        <DialogClose asChild>
          <Button variant="ghost">取消</Button>
        </DialogClose>
        <Button
          variant="outline"
          disabled={!text.trim() || preview.isPending}
          onClick={() => preview.mutate({ body: { ...body, preview: true } })}
        >
          预览
        </Button>
        <Button
          disabled={!preview.data || fresh === 0 || save.isPending}
          onClick={() => save.mutate({ body })}
        >
          {preview.data ? `导入 ${fresh} 个新代理` : "导入"}
        </Button>
      </DialogFooter>
    </DialogContent>
  );
}

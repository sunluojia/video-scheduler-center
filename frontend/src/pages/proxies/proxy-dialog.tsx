import { useState } from "react";
import { toast } from "sonner";
import { $api, type Schemas } from "@/api/client";
import { Field } from "@/components/page";
import { Button } from "@/components/ui/button";
import { DialogClose, DialogContent, DialogFooter, DialogHeader } from "@/components/ui/dialog";
import { Input, NativeSelect } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { proxyProtocol } from "@/lib/labels";
import { folderLabel, useFolders, useNodeIds } from "./shared";

type Proxy = Schemas["ProxyView"];

/** 添加或修改一个代理。本机端口是节点自己机器上的代理端口（例如本地翻墙软件），只给那台节点用。 */
export function ProxyDialog({
  proxy,
  folderId,
  onDone,
}: {
  proxy?: Proxy;
  folderId?: string;
  onDone: () => void;
}) {
  const { data: folders = [] } = useFolders();
  const nodes = useNodeIds();
  const [form, setForm] = useState({
    kind: proxy?.kind ?? "proxy",
    protocol: proxy?.protocol ?? "auto",
    host: proxy?.host ?? "",
    port: proxy?.port.toString() ?? "",
    username: proxy?.username ?? "",
    password: "",
    name: proxy?.name ?? "",
    dynamic: proxy?.dynamic ?? false,
    refresh_url: proxy?.refresh_url ?? "",
    folder_id: proxy?.folder_id ?? folderId ?? "",
    node_id: proxy?.node_id ?? "",
    max_leases: proxy?.max_leases?.toString() ?? "",
    enabled: proxy?.enabled ?? true,
  });
  const set = (changes: Partial<typeof form>) => setForm({ ...form, ...changes });
  const local = form.kind === "local_port";
  const saved = {
    onSuccess: () => (toast.success(proxy ? "已保存" : "已添加，正在测试"), onDone()),
  };
  const create = $api.useMutation("post", "/api/proxies", saved);
  const change = $api.useMutation("patch", "/api/proxies/{proxy_id}", saved);

  const submit = () => {
    const body = {
      protocol: form.protocol as Schemas["ProxyProtocol"],
      host: local ? null : form.host.trim(),
      port: Number(form.port),
      username: form.username.trim() || null,
      name: form.name.trim(),
      dynamic: form.dynamic,
      refresh_url: form.dynamic ? form.refresh_url.trim() || null : null,
      folder_id: form.folder_id || null,
      node_id: form.node_id || null,
      max_leases: form.max_leases ? Number(form.max_leases) : null,
      enabled: form.enabled,
      ...(form.password && { password: form.password }),
    };
    if (proxy) change.mutate({ params: { path: { proxy_id: proxy.id } }, body });
    else create.mutate({ body: { ...body, kind: form.kind as Schemas["ProxyKind"] } });
  };

  return (
    <DialogContent className="max-w-xl">
      <DialogHeader
        title={proxy ? "修改代理" : "添加代理"}
        description="改了地址、协议或凭据会重新测试，测试通过之前不分配给节点。"
      />
      <form
        className="grid gap-4 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          submit();
        }}
      >
        {!proxy && (
          <Field label="类型" className="sm:col-span-2">
            <NativeSelect value={form.kind} onChange={(event) => set({ kind: event.target.value })}>
              <option value="proxy">代理服务器</option>
              <option value="local_port">节点本机端口</option>
            </NativeSelect>
          </Field>
        )}
        <Field label="协议">
          <NativeSelect
            value={form.protocol}
            onChange={(event) => set({ protocol: event.target.value })}
          >
            {Object.entries(proxyProtocol).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </NativeSelect>
        </Field>
        {local ? (
          <Field label="端口">
            <Input
              required
              type="number"
              min={1}
              max={65535}
              value={form.port}
              onChange={(event) => set({ port: event.target.value })}
            />
          </Field>
        ) : (
          <div className="grid grid-cols-[1fr_6rem] gap-2">
            <Field label="主机">
              <Input
                required
                value={form.host}
                onChange={(event) => set({ host: event.target.value })}
              />
            </Field>
            <Field label="端口">
              <Input
                required
                type="number"
                min={1}
                max={65535}
                value={form.port}
                onChange={(event) => set({ port: event.target.value })}
              />
            </Field>
          </div>
        )}
        <Field label="用户名">
          <Input
            autoComplete="off"
            value={form.username}
            onChange={(event) => set({ username: event.target.value })}
          />
        </Field>
        <Field label="密码" hint={proxy?.has_password ? "已设置，留空表示不修改" : undefined}>
          <Input
            type="password"
            autoComplete="new-password"
            value={form.password}
            onChange={(event) => set({ password: event.target.value })}
          />
        </Field>
        <Field label="名称" hint="不填就显示地址">
          <Input
            maxLength={128}
            value={form.name}
            onChange={(event) => set({ name: event.target.value })}
          />
        </Field>
        <Field label="分组">
          <NativeSelect
            value={form.folder_id}
            onChange={(event) => set({ folder_id: event.target.value })}
          >
            <option value="">不分组</option>
            {folders.map((folder) => (
              <option key={folder.id} value={folder.id}>
                {folderLabel(folder)}
              </option>
            ))}
          </NativeSelect>
        </Field>
        <Field label="绑定节点" hint={local ? "本机端口必须绑定节点" : "绑定后只有这台节点使用"}>
          <NativeSelect
            required={local}
            value={form.node_id}
            onChange={(event) => set({ node_id: event.target.value })}
          >
            <option value="">{local ? "选择节点" : "不绑定"}</option>
            {nodes.map((node) => (
              <option key={node} value={node}>
                {node}
              </option>
            ))}
          </NativeSelect>
        </Field>
        <Field label="最大同时使用数" hint="不填按中枢的默认值">
          <Input
            type="number"
            min={1}
            max={64}
            value={form.max_leases}
            onChange={(event) => set({ max_leases: event.target.value })}
          />
        </Field>
        <label className="flex items-center justify-between gap-3 text-sm sm:col-span-2">
          <span>
            动态 IP
            <span className="text-muted-foreground block text-xs">
              出口 IP 会变；可以填换 IP 接口
            </span>
          </span>
          <Switch checked={form.dynamic} onCheckedChange={(dynamic) => set({ dynamic })} />
        </label>
        {form.dynamic && (
          <Field
            label="换 IP 接口"
            hint="调用这个地址会让代理换一个出口 IP"
            className="sm:col-span-2"
          >
            <Input
              type="url"
              value={form.refresh_url}
              onChange={(event) => set({ refresh_url: event.target.value })}
            />
          </Field>
        )}
        <label className="flex items-center justify-between gap-3 text-sm sm:col-span-2">
          启用
          <Switch checked={form.enabled} onCheckedChange={(enabled) => set({ enabled })} />
        </label>
        <DialogFooter className="sm:col-span-2">
          <DialogClose asChild>
            <Button type="button" variant="outline">
              取消
            </Button>
          </DialogClose>
          <Button type="submit" disabled={create.isPending || change.isPending}>
            {proxy ? "保存" : "添加并测试"}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

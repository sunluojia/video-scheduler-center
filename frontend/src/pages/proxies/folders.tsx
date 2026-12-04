import { Ellipsis, Folder as FolderIcon, FolderPlus, Inbox, Layers } from "lucide-react";
import { type ReactNode, useState } from "react";
import { $api } from "@/api/client";
import { Card, Field } from "@/components/page";
import { Button, IconButton } from "@/components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogFooter,
  DialogHeader,
} from "@/components/ui/dialog";
import { Input, NativeSelect } from "@/components/ui/input";
import { Menu, MenuContent, MenuItem, MenuTrigger } from "@/components/ui/menu";
import { confirm } from "@/lib/confirm";
import { sum } from "@/lib/format";
import { cn } from "@/lib/utils";
import { type Folder, folderLabel, useFolders } from "./shared";

/** 选中的范围：全部代理、未分组的，或者某个分组（含子分组）。 */
export type Scope = { folderId?: string; unfiled?: boolean };

type Editing = { folder?: Folder; parentId?: string };

/** 分组树：选中后右边只看这个分组；每个分组后面的“⋯”里新建子分组、改名移动和删除。 */
export function FolderTree({
  scope,
  onChange,
}: {
  scope: Scope;
  onChange: (scope: Scope) => void;
}) {
  const { data: folders = [] } = useFolders();
  const all = $api.useQuery("get", "/api/proxies", { params: { query: { limit: 1 } } });
  const [editing, setEditing] = useState<Editing>();
  const remove = $api.useMutation("delete", "/api/proxies/folders/{folder_id}");
  const total = all.data?.total;
  // 分组上的数量只算直接放在里面的，所以没分组的 = 全部 - 各分组之和
  const unfiled = total === undefined ? undefined : total - sum(folders.map((f) => f.proxies));

  return (
    <Card flush className="p-2">
      <div className="flex items-center justify-between px-2 pt-1 pb-2">
        <span className="text-muted-foreground text-xs font-medium">分组</span>
        <IconButton label="新建分组" onClick={() => setEditing({})}>
          <FolderPlus />
        </IconButton>
      </div>
      <div className="space-y-0.5">
        <Item
          active={!scope.folderId && !scope.unfiled}
          icon={<Layers />}
          label="全部代理"
          count={total}
          onClick={() => onChange({})}
        />
        <Item
          active={!!scope.unfiled}
          icon={<Inbox />}
          label="未分组"
          count={unfiled}
          onClick={() => onChange({ unfiled: true })}
        />
        {folders.map((folder) => (
          <Item
            key={folder.id}
            active={scope.folderId === folder.id}
            icon={<FolderIcon />}
            label={folder.name}
            count={folder.proxies}
            indent={folder.depth}
            onClick={() => onChange({ folderId: folder.id })}
          >
            <Menu>
              <MenuTrigger asChild>
                <button
                  type="button"
                  aria-label={`分组“${folder.name}”的操作`}
                  className="text-muted-foreground/70 hover:bg-muted hover:text-foreground grid size-6 shrink-0 place-items-center rounded transition-colors"
                >
                  <Ellipsis className="size-4" />
                </button>
              </MenuTrigger>
              <MenuContent>
                <MenuItem onSelect={() => setEditing({ parentId: folder.id })}>新建子分组</MenuItem>
                <MenuItem onSelect={() => setEditing({ folder })}>改名或移动</MenuItem>
                <MenuItem
                  destructive
                  onSelect={async () => {
                    const ok = await confirm({
                      title: `删除分组“${folder.name}”？`,
                      description: "只删除分组本身，里面的代理和子分组移到上一级。",
                      action: "删除",
                      destructive: true,
                    });
                    if (!ok) return;
                    await remove.mutateAsync({ params: { path: { folder_id: folder.id } } });
                    if (scope.folderId === folder.id) onChange({});
                  }}
                >
                  删除
                </MenuItem>
              </MenuContent>
            </Menu>
          </Item>
        ))}
      </div>
      <Dialog open={!!editing} onOpenChange={(open) => open || setEditing(undefined)}>
        {editing && (
          <FolderDialog editing={editing} folders={folders} onDone={() => setEditing(undefined)} />
        )}
      </Dialog>
    </Card>
  );
}

/** 树里的一项：图标、名称、代理数，children 放操作菜单。 */
function Item({
  active,
  icon,
  label,
  count,
  indent = 0,
  onClick,
  children,
}: {
  active: boolean;
  icon: ReactNode;
  label: string;
  count?: number;
  indent?: number;
  onClick: () => void;
  children?: ReactNode;
}) {
  return (
    <div
      className={cn(
        "hover:bg-accent flex h-8 items-center gap-1 rounded-md pr-1 text-sm transition-colors",
        active && "bg-primary/8 text-primary font-medium",
      )}
      style={{ paddingLeft: 8 + indent * 14 }}
    >
      <button
        type="button"
        className="flex h-full min-w-0 flex-1 items-center gap-2 text-left"
        onClick={onClick}
      >
        <span
          className={cn(
            "shrink-0 [&_svg]:size-4",
            active ? "text-primary" : "text-muted-foreground",
          )}
        >
          {icon}
        </span>
        <span className="truncate">{label}</span>
        <span className="text-muted-foreground ml-auto pr-1 text-xs font-normal tabular-nums">
          {count}
        </span>
      </button>
      {children ?? <span className="size-6 shrink-0" />}
    </div>
  );
}

function FolderDialog({
  editing,
  folders,
  onDone,
}: {
  editing: Editing;
  folders: Folder[];
  onDone: () => void;
}) {
  const { folder } = editing;
  const [name, setName] = useState(folder?.name ?? "");
  const [parentId, setParentId] = useState(folder?.parent_id ?? editing.parentId ?? "");
  const create = $api.useMutation("post", "/api/proxies/folders", { onSuccess: onDone });
  const change = $api.useMutation("patch", "/api/proxies/folders/{folder_id}", {
    onSuccess: onDone,
  });
  // 不能移到自己或自己的子分组下面
  const below = new Set<string>(folder ? [folder.id] : []);
  for (const item of folders) if (item.parent_id && below.has(item.parent_id)) below.add(item.id);

  return (
    <DialogContent className="max-w-md">
      <DialogHeader title={folder ? "改名或移动分组" : "新建分组"} />
      <form
        className="grid gap-4"
        onSubmit={(event) => {
          event.preventDefault();
          const body = { name: name.trim(), parent_id: parentId || null };
          if (folder) change.mutate({ params: { path: { folder_id: folder.id } }, body });
          else create.mutate({ body });
        }}
      >
        <Field label="名称">
          <Input
            required
            maxLength={64}
            autoFocus
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </Field>
        <Field label="放在">
          <NativeSelect value={parentId} onChange={(event) => setParentId(event.target.value)}>
            <option value="">最上层</option>
            {folders
              .filter((item) => !below.has(item.id))
              .map((item) => (
                <option key={item.id} value={item.id}>
                  {folderLabel(item)}
                </option>
              ))}
          </NativeSelect>
        </Field>
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant="outline">
              取消
            </Button>
          </DialogClose>
          <Button type="submit" disabled={!name.trim() || create.isPending || change.isPending}>
            保存
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  );
}

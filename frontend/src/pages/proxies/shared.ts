import { $api, type Schemas } from "@/api/client";

export type Folder = Schemas["FolderView"] & { depth: number };

/** 接口按树的先后返回分组（先父后子），这里补上层级，显示时缩进。 */
export function useFolders() {
  return $api.useQuery(
    "get",
    "/api/proxies/folders",
    {},
    {
      select: (folders): Folder[] => {
        const depth = new Map<string, number>();
        return folders.map((folder) => {
          const level = folder.parent_id ? (depth.get(folder.parent_id) ?? 0) + 1 : 0;
          depth.set(folder.id, level);
          return { ...folder, depth: level };
        });
      },
    },
  );
}

/** 登记过的节点名，给“绑定节点”“从哪台测试”这类选项用。 */
export function useNodeIds(): string[] {
  const { data } = $api.useQuery("get", "/api/cluster/nodes");
  return data?.map((node) => node.id) ?? [];
}

/** 分组选项的显示名：按层级缩进。 */
export function folderLabel(folder: Folder): string {
  return `${"　".repeat(folder.depth)}${folder.name}`;
}

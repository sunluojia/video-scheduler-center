import { PageHeader } from "@/components/page";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTab } from "@/lib/params";
import { Identities } from "./identities";
import { Nodes } from "./nodes";
import { Overview } from "./overview";

const TABS = ["overview", "nodes", "identities"] as const;

/** 集群：总览看全局，节点看每台机器和改并发，采集身份看采集节点的身份池。 */
export function ClusterPage() {
  const [tab, setTab] = useTab(TABS);
  return (
    <div className="rise space-y-6">
      <PageHeader title="集群" meta="查看各节点的运行情况，并按节点调整并发" />
      <Tabs value={tab} onValueChange={setTab} className="space-y-6">
        <TabsList>
          <TabsTrigger value="overview">总览</TabsTrigger>
          <TabsTrigger value="nodes">节点</TabsTrigger>
          <TabsTrigger value="identities">采集身份</TabsTrigger>
        </TabsList>
        <TabsContent value="overview">
          <Overview />
        </TabsContent>
        <TabsContent value="nodes">
          <Nodes />
        </TabsContent>
        <TabsContent value="identities">
          <Identities />
        </TabsContent>
      </Tabs>
    </div>
  );
}

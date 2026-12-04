import { PageHeader } from "@/components/page";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useTab } from "@/lib/params";
import { Health } from "./health";
import { Pool } from "./pool";
import { Rules } from "./rules";

const TABS = ["pool", "health", "rules"] as const;

/** 代理：维护一个代理池，看每条出口线路的表现，再给全集群或单台节点配路由规则。 */
export function ProxiesPage() {
  const [tab, setTab] = useTab(TABS);
  return (
    <div className="rise space-y-6">
      <PageHeader
        title="代理"
        meta="代理池里放代理，路由规则决定采集和下载从哪条线路出去，线路健康看每条出口的表现"
      />
      <Tabs value={tab} onValueChange={setTab} className="space-y-6">
        <TabsList>
          <TabsTrigger value="pool">代理池</TabsTrigger>
          <TabsTrigger value="health">线路健康</TabsTrigger>
          <TabsTrigger value="rules">路由规则</TabsTrigger>
        </TabsList>
        <TabsContent value="pool">
          <Pool />
        </TabsContent>
        <TabsContent value="health">
          <Health />
        </TabsContent>
        <TabsContent value="rules">
          <Rules />
        </TabsContent>
      </Tabs>
    </div>
  );
}

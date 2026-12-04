import { MutationCache, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { createBrowserRouter, Link, redirect, RouterProvider } from "react-router";
import { Toaster, toast } from "sonner";
import { errorText } from "@/api/client";
import { Shell } from "@/app/shell";
import { EmptyState } from "@/components/page";
import { Button } from "@/components/ui/button";
import { TooltipProvider } from "@/components/ui/tooltip";
import "@/index.css";

const queryClient: QueryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, staleTime: 5_000 } },
  // 操作失败统一提示原因，成功后重新读取页面数据。
  mutationCache: new MutationCache({
    onError: (error) => toast.error(errorText(error)),
    onSuccess: () => queryClient.invalidateQueries(),
  }),
});

// 页面按路由拆包，打开时再加载
const router = createBrowserRouter([
  {
    element: <Shell />,
    hydrateFallbackElement: <div className="min-h-screen" />,
    children: [
      { index: true, loader: () => redirect("/batches") },
      {
        path: "batches",
        lazy: () => import("@/pages/batches").then((m) => ({ Component: m.BatchesPage })),
        children: [
          {
            index: true,
            lazy: () => import("@/pages/batches").then((m) => ({ Component: m.NoBatch })),
          },
          {
            path: ":batchId",
            lazy: () => import("@/pages/batch").then((m) => ({ Component: m.BatchPanel })),
          },
        ],
      },
      {
        path: "creators/:creatorId",
        lazy: () => import("@/pages/creator").then((m) => ({ Component: m.CreatorPage })),
      },
      {
        path: "works/:workId",
        lazy: () => import("@/pages/work").then((m) => ({ Component: m.WorkPage })),
      },
      {
        path: "cluster",
        lazy: () => import("@/pages/cluster").then((m) => ({ Component: m.ClusterPage })),
      },
      {
        path: "proxies",
        lazy: () => import("@/pages/proxies").then((m) => ({ Component: m.ProxiesPage })),
      },
      {
        path: "insights",
        lazy: () => import("@/pages/insights").then((m) => ({ Component: m.InsightsPage })),
      },
      {
        path: "*",
        element: (
          <EmptyState
            title="没有这个页面"
            action={
              <Button variant="outline" size="sm" asChild>
                <Link to="/batches">回到批次</Link>
              </Button>
            }
          />
        ),
      },
    ],
  },
]);

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <TooltipProvider>
        <RouterProvider router={router} />
      </TooltipProvider>
      <Toaster position="top-right" richColors />
    </QueryClientProvider>
  </StrictMode>,
);

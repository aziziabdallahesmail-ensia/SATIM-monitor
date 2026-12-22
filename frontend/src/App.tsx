import { LoaderIcon, MapIcon } from "lucide-react"
import { createBrowserRouter, Link, Navigate, Outlet, RouterProvider, useLocation } from "react-router"

import { EmptyState } from "@/components/states"
import { Button } from "@/components/ui/button"
import { useAuth } from "@/lib/auth"
import { LoginPage } from "@/pages/login"

/** Every operator screen sits behind this guard. */
function RequireAuth() {
  const { status } = useAuth()
  const location = useLocation()
  if (status === "checking")
    return (
      <div className="flex min-h-svh items-center justify-center gap-2 text-sm text-muted-foreground" role="status">
        <LoaderIcon className="size-4 animate-spin" />
        Verifying access…
      </div>
    )
  if (status === "signed_out") return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />
  return <Outlet />
}

function NotFound() {
  return (
    <EmptyState
      icon={MapIcon}
      title="Page not found"
      description="This address does not match any screen."
      action={
        <Button variant="outline" size="sm" nativeButton={false} render={<Link to="/" />}>
          Back to overview
        </Button>
      }
    />
  )
}

const router = createBrowserRouter([
  { path: "/login", element: <LoginPage /> },
  {
    element: <RequireAuth />,
    children: [
      {
        lazy: async () => ({ Component: (await import("@/components/app-shell")).AppShell }),
        children: [
          { index: true, lazy: async () => ({ Component: (await import("@/pages/dashboard")).DashboardPage }) },
          { path: "merchants", lazy: async () => ({ Component: (await import("@/pages/merchants")).MerchantsPage }) },
          { path: "merchants/:merchantId", lazy: async () => ({ Component: (await import("@/pages/merchant-detail")).MerchantDetailPage }) },
          { path: "profiling", lazy: async () => ({ Component: (await import("@/pages/profiling")).ProfilingPage }) },
          { path: "profiling/clusters/:clusterId", lazy: async () => ({ Component: (await import("@/pages/profile-cluster")).ProfileClusterPage }) },
          { path: "transactions", lazy: async () => ({ Component: (await import("@/pages/transactions")).TransactionsPage }) },
          { path: "anomalies", lazy: async () => ({ Component: (await import("@/pages/anomalies")).AnomaliesPage }) },
          { path: "anomalies/:anomalyId", lazy: async () => ({ Component: (await import("@/pages/anomaly-detail")).AnomalyDetailPage }) },
          { path: "merchants/:merchantId/brief", lazy: async () => ({ Component: (await import("@/pages/merchant-brief")).MerchantBriefPage }) },
          { path: "triage", lazy: async () => ({ Component: (await import("@/pages/triage")).TriagePage }) },
          { path: "network", lazy: async () => ({ Component: (await import("@/pages/network")).NetworkPage }) },
          { path: "forecast", lazy: async () => ({ Component: (await import("@/pages/forecast")).ForecastPage }) },
          { path: "value-case", lazy: async () => ({ Component: (await import("@/pages/value-case")).ValueCasePage }) },
          { path: "alerts", lazy: async () => ({ Component: (await import("@/pages/alerts")).AlertsPage }) },
          { path: "system", lazy: async () => ({ Component: (await import("@/pages/system")).SystemPage }) },
          { path: "*", element: <NotFound /> },
        ],
      },
    ],
  },
])

export function App() {
  return <RouterProvider router={router} />
}

export default App

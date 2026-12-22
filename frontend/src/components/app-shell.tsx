import {
  ActivityIcon,
  BellRingIcon,
  ArrowLeftRightIcon,
  CalendarIcon,
  CoinsIcon,
  LayoutDashboardIcon,
  ListChecksIcon,
  LogOutIcon,
  MoonIcon,
  ServerCogIcon,
  ShieldAlertIcon,
  ShieldCheckIcon,
  SirenIcon,
  StoreIcon,
  UsersRoundIcon,
  SunIcon,
} from "lucide-react"
import * as React from "react"
import { Link, NavLink, Outlet, useLocation } from "react-router"

import { FreshnessIndicator, RefreshControls } from "@/components/freshness"
import { useTheme } from "@/components/theme-provider"
import { Button } from "@/components/ui/button"
import { Separator } from "@/components/ui/separator"
import {
  Sidebar,
  SidebarContent,
  SidebarFooter,
  SidebarGroup,
  SidebarGroupContent,
  SidebarGroupLabel,
  SidebarHeader,
  SidebarInset,
  SidebarMenu,
  SidebarMenuButton,
  SidebarMenuItem,
  SidebarProvider,
  SidebarRail,
  SidebarTrigger,
} from "@/components/ui/sidebar"
import { useAuth } from "@/lib/auth"
import { leaveReplay, replay } from "@/lib/replay"
import { rememberView, useScreenLink } from "@/lib/filters"

const AssistantPanel = React.lazy(() => import("@/components/assistant-panel").then((m) => ({ default: m.AssistantPanel })))

const NAV = [
  { to: "/", label: "Network overview", icon: LayoutDashboardIcon, end: true },
  { to: "/anomalies", label: "Anomalies", icon: SirenIcon },
  { to: "/triage", label: "Triage queue", icon: ListChecksIcon },
  { to: "/network", label: "Network incidents", icon: ShieldAlertIcon },
  { to: "/forecast", label: "Forecast", icon: CalendarIcon },
  { to: "/merchants", label: "Merchants", icon: StoreIcon },
  { to: "/profiling", label: "Merchant profiling", icon: UsersRoundIcon },
  { to: "/transactions", label: "Transactions", icon: ArrowLeftRightIcon },
  { to: "/value-case", label: "Value case", icon: CoinsIcon },
]

const SYSTEM_NAV = [
  { to: "/system", label: "Pipeline status", icon: ServerCogIcon },
  { to: "/alerts", label: "Alerts", icon: BellRingIcon },
]

// Collapsed rail: 40px buttons with centred 18px icons (rail width set on SidebarProvider).
const RAIL_BUTTON =
  "[&_svg]:size-[1.125rem] group-data-[collapsible=icon]:size-10! group-data-[collapsible=icon]:p-[11px]!"

function NavItems({ items }: { items: typeof NAV }) {
  const link = useScreenLink()
  const { pathname } = useLocation()
  return (
    <SidebarMenu className="gap-1 group-data-[collapsible=icon]:gap-2">
      {items.map((item) => {
        const active = item.end ? pathname === item.to : pathname.startsWith(item.to)
        return (
          <SidebarMenuItem key={item.to}>
            <SidebarMenuButton isActive={active} tooltip={item.label} className={`${RAIL_BUTTON} h-11 text-[0.95rem] font-medium data-active:bg-sidebar-accent data-active:font-semibold`} render={<NavLink to={link(item.to)} end={item.end} />}>
              <item.icon />
              <span>{item.label}</span>
            </SidebarMenuButton>
          </SidebarMenuItem>
        )
      })}
    </SidebarMenu>
  )
}

function ThemeToggle() {
  const { theme, setTheme } = useTheme()
  const dark =
    theme === "dark" || (theme === "system" && typeof window !== "undefined" && window.matchMedia("(prefers-color-scheme: dark)").matches)
  return (
    <Button variant="outline" size="icon" className="size-9" onClick={() => setTheme(dark ? "light" : "dark")} aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}>
      {dark ? <SunIcon /> : <MoonIcon />}
    </Button>
  )
}

export function AppShell() {
  const { signOut, operator } = useAuth()
  const location = useLocation()
  React.useEffect(() => {
    rememberView(location.pathname, location.search)
  }, [location.pathname, location.search])
  return (
    <SidebarProvider style={{ "--sidebar-width-icon": "3.5rem" } as React.CSSProperties}>
      <Sidebar collapsible="icon">
        <SidebarHeader>
          <SidebarMenu>
            <SidebarMenuItem>
              <SidebarMenuButton size="lg" className="group-data-[collapsible=icon]:size-10! group-data-[collapsible=icon]:p-1!" render={<Link to="/" />}>
                <div className="flex aspect-square size-8 items-center justify-center rounded-lg bg-primary text-primary-foreground">
                  <ActivityIcon className="size-4" />
                </div>
                <div className="grid flex-1 text-left text-sm leading-tight">
                  <span className="truncate text-base font-bold tracking-tight">SATIM Monitor</span>
                  <span className="truncate text-xs text-muted-foreground">Payment anomaly intelligence</span>
                </div>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarHeader>
        <SidebarContent>
          <SidebarGroup>
            <SidebarGroupLabel>Monitoring</SidebarGroupLabel>
            <SidebarGroupContent>
              <NavItems items={NAV} />
            </SidebarGroupContent>
          </SidebarGroup>
          <SidebarGroup>
            <SidebarGroupLabel>Platform</SidebarGroupLabel>
            <SidebarGroupContent>
              <NavItems items={replay ? SYSTEM_NAV.filter((item) => item.to !== "/alerts") : SYSTEM_NAV} />
            </SidebarGroupContent>
          </SidebarGroup>
        </SidebarContent>
        <SidebarFooter>
          <SidebarMenu className="gap-1 group-data-[collapsible=icon]:gap-2">
            <SidebarMenuItem>
              <SidebarMenuButton tooltip="Signed-in operator" className={`${RAIL_BUTTON} cursor-default`}>
                <ShieldCheckIcon />
                <span className="truncate">
                  Operator · <span className="text-muted-foreground">{operator?.role ?? "…"}</span>
                </span>
              </SidebarMenuButton>
            </SidebarMenuItem>
            <SidebarMenuItem>
              <SidebarMenuButton tooltip="Sign out" className={RAIL_BUTTON} onClick={() => signOut()}>
                <LogOutIcon />
                <span>Sign out</span>
              </SidebarMenuButton>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>
      <SidebarInset className="min-w-0">
        <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center gap-3 border-b bg-background/80 px-3 backdrop-blur-xl md:px-6">
          <SidebarTrigger aria-label="Toggle navigation" />
          <Separator orientation="vertical" className="mr-1 data-[orientation=vertical]:h-5" />
          <FreshnessIndicator />
          <div className="ml-auto flex items-center gap-1.5">
            {replay ? <Button variant="outline" size="sm" onClick={leaveReplay}>Exit replay</Button> : <React.Suspense><AssistantPanel /></React.Suspense>}
            <RefreshControls />
            <ThemeToggle />
          </div>
        </header>
        <main className="mx-auto flex w-full max-w-[110rem] min-w-0 flex-1 flex-col gap-5 p-3 md:p-7" id="main">
          {replay && (
            <div className="rounded-lg border border-primary/30 bg-primary/5 px-4 py-2 text-sm" role="status">
              CSV replay · Isolated transaction data
            </div>
          )}
          <Outlet />
        </main>
      </SidebarInset>
    </SidebarProvider>
  )
}

export function PageHeader({
  title,
  description,
  actions,
  children,
}: {
  title: React.ReactNode
  description?: React.ReactNode
  actions?: React.ReactNode
  children?: React.ReactNode
}) {
  return (
    <div className="animate-rise flex flex-col gap-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold tracking-tight md:text-[2rem]">{title}</h1>
          {description && <p className="mt-1 text-[0.95rem] text-muted-foreground">{description}</p>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
    </div>
  )
}

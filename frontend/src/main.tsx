import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import { StrictMode } from "react"
import { createRoot } from "react-dom/client"

import "./index.css"
import App from "./App.tsx"
import { ThemeProvider } from "@/components/theme-provider.tsx"
import { Toaster } from "@/components/ui/sonner"
import { TooltipProvider } from "@/components/ui/tooltip"
import { ApiError } from "@/lib/api"
import { AuthProvider } from "@/lib/auth"

// After a redeploy, an open tab still references the old build's page chunks,
// which no longer exist. Reload once to pick up the new build instead of
// showing an error (the guard prevents a reload loop if the server is down).
window.addEventListener("vite:preloadError", (event) => {
  const key = "satim.chunk-reload-at"
  try {
    const last = Number(sessionStorage.getItem(key))
    if (Date.now() - last < 10_000) return
    sessionStorage.setItem(key, String(Date.now()))
  } catch {
    // storage unavailable: still reload once
  }
  event.preventDefault()
  window.location.reload()
})

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      staleTime: 20_000,
      refetchOnWindowFocus: true,
      // Never retry client errors (401/404/422); retry transient failures twice.
      retry: (count, error) =>
        !(
          error instanceof ApiError &&
          ["unauthorized", "not_found", "invalid"].includes(error.kind)
        ) && count < 2,
    },
  },
})

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ThemeProvider defaultTheme="dark" storageKey="satim.theme">
      <QueryClientProvider client={queryClient}>
        <AuthProvider>
          <TooltipProvider>
            <App />
            <Toaster richColors position="bottom-right" />
          </TooltipProvider>
        </AuthProvider>
      </QueryClientProvider>
    </ThemeProvider>
  </StrictMode>
)

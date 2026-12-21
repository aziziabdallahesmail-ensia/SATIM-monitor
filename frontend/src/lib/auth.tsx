// Operator session. The backend authenticates with a private bearer token
// (API_TOKEN in .env). The operator enters it once on the sign-in screen; it is
// verified against GET /auth/me and kept in sessionStorage (or localStorage when
// "keep me signed in" is ticked). Any 401 from the backend ends the session.

import * as React from "react"
import { useQueryClient } from "@tanstack/react-query"

import { ApiError, createApi, onUnauthorized, type Api } from "@/lib/api"
import { replay } from "@/lib/replay"
import type { Operator } from "@/lib/types"

const STORAGE_KEY = replay ? `satim.operator-token.${replay.id}` : "satim.operator-token"

function readStoredToken(): string | null {
  try {
    return sessionStorage.getItem(STORAGE_KEY) ?? (replay ? null : localStorage.getItem(STORAGE_KEY))
  } catch {
    return null
  }
}

function storeToken(token: string | null, remember = false) {
  try {
    sessionStorage.removeItem(STORAGE_KEY)
    localStorage.removeItem(STORAGE_KEY)
    if (token) (remember && !replay ? localStorage : sessionStorage).setItem(STORAGE_KEY, token)
  } catch {
    // Storage unavailable (private mode): the session lives in memory only.
  }
}

type AuthState = {
  token: string | null
  operator: Operator | null
  status: "checking" | "signed_in" | "signed_out"
  expired: boolean
  api: Api
  signIn: (token: string, remember: boolean) => Promise<void>
  signOut: (options?: { expired?: boolean }) => void
}

const AuthContext = React.createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const queryClient = useQueryClient()
  const [token, setToken] = React.useState<string | null>(readStoredToken)
  const [operator, setOperator] = React.useState<Operator | null>(null)
  const [status, setStatus] = React.useState<AuthState["status"]>(token ? "checking" : "signed_out")
  const [expired, setExpired] = React.useState(false)
  const api = React.useMemo(() => createApi(token), [token])

  const signOut = React.useCallback(
    (options?: { expired?: boolean }) => {
      storeToken(null)
      setToken(null)
      setOperator(null)
      setStatus("signed_out")
      setExpired(Boolean(options?.expired))
      queryClient.clear()
    },
    [queryClient]
  )

  // Validate a stored token on first load.
  React.useEffect(() => {
    if (!token || status !== "checking") return
    const controller = new AbortController()
    createApi(token)
      .me(controller.signal)
      .then((me) => {
        setOperator(me)
        setStatus("signed_in")
      })
      .catch((error: unknown) => {
        if ((error as Error).name === "AbortError") return
        if (error instanceof ApiError && error.kind === "unauthorized") signOut({ expired: true })
        else {
          // Backend temporarily unreachable: keep the session, screens show their own states.
          setOperator({ subject: "backend", authentication: "backend_token", role: "admin" })
          setStatus("signed_in")
        }
      })
    return () => controller.abort()
  }, [token, status, signOut])

  React.useEffect(() => {
    onUnauthorized(() => signOut({ expired: true }))
    return () => onUnauthorized(null)
  }, [signOut])

  const signIn = React.useCallback(async (candidate: string, remember: boolean) => {
    const me = await createApi(candidate).me()
    storeToken(candidate, remember)
    setToken(candidate)
    setOperator(me)
    setExpired(false)
    setStatus("signed_in")
  }, [])

  const value = React.useMemo(
    () => ({ token, operator, status, expired, api, signIn, signOut }),
    [token, operator, status, expired, api, signIn, signOut]
  )
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth() {
  const context = React.useContext(AuthContext)
  if (!context) throw new Error("useAuth must be used within AuthProvider")
  return context
}

export function useApi() {
  return useAuth().api
}

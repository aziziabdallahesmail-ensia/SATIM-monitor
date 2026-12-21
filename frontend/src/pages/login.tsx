import { ActivityIcon, EyeIcon, EyeOffIcon, KeyRoundIcon, LoaderIcon } from "lucide-react"
import * as React from "react"
import { Navigate, useLocation, useNavigate } from "react-router"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card"
import { Field, FieldDescription, FieldError, FieldGroup, FieldLabel } from "@/components/ui/field"
import { Input } from "@/components/ui/input"
import { NetworkBackdrop } from "@/components/motion"
import { ApiError } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { leaveReplay, replay } from "@/lib/replay"

export function LoginPage() {
  const { signIn, status, expired } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const from = (location.state as { from?: string } | null)?.from ?? "/"
  const [token, setToken] = React.useState("")
  const [remember, setRemember] = React.useState(false)
  const [visible, setVisible] = React.useState(false)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)

  if (status === "signed_in") return <Navigate to={from} replace />

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      await signIn(token.trim(), remember)
      navigate(from, { replace: true })
    } catch (err) {
      if (err instanceof ApiError && err.kind === "unauthorized") setError("This access token was not accepted.")
      else if (err instanceof ApiError && (err.kind === "network" || err.kind === "unavailable"))
        setError("The monitoring service is unreachable. Check that the platform is running.")
      else setError("Sign-in failed. Please try again.")
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="relative flex min-h-svh items-center justify-center overflow-hidden bg-background p-4">
      <NetworkBackdrop />
      <div className="pointer-events-none absolute inset-0 bg-[radial-gradient(ellipse_at_center,transparent_0%,var(--background)_75%)]" aria-hidden />
      <div className="relative flex w-full max-w-md flex-col gap-7">
        <div className="animate-rise flex flex-col items-center gap-3 text-center">
          <div className="flex size-12 items-center justify-center rounded-2xl bg-primary text-primary-foreground shadow-[0_0_40px_-8px_var(--primary)]">
            <ActivityIcon className="size-6" />
          </div>
          <div>
            <h1 className="text-2xl font-bold tracking-tight">SATIM Monitor</h1>
            <p className="text-sm text-muted-foreground">Payment activity &amp; anomaly intelligence</p>
          </div>
        </div>
        <Card className="bg-card/85 backdrop-blur-md" style={{ ["--i" as string]: 1 }}>
          <CardHeader className="text-center">
            <CardTitle className="text-xl">{replay ? "Replay sign-in" : "Operator sign-in"}</CardTitle>
            <CardDescription>Payment activity monitoring is restricted to authorised SATIM operators.</CardDescription>
          </CardHeader>
          <CardContent>
            {expired && (
              <Alert className="mb-4">
                <KeyRoundIcon />
                <AlertTitle>Session ended</AlertTitle>
                <AlertDescription>Your access was refused by the server. Please sign in again.</AlertDescription>
              </Alert>
            )}
            <form onSubmit={submit}>
              <FieldGroup>
                <Field data-invalid={Boolean(error)}>
                  <FieldLabel htmlFor="token">Access token</FieldLabel>
                  <div className="relative">
                    <Input
                      id="token"
                      type={visible ? "text" : "password"}
                      autoComplete="current-password"
                      autoFocus
                      required
                      value={token}
                      onChange={(e) => setToken(e.target.value)}
                      aria-invalid={Boolean(error)}
                      className="h-11 pr-10"
                    />
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-xs"
                      className="absolute top-1/2 right-1.5 -translate-y-1/2"
                      onClick={() => setVisible((v) => !v)}
                      aria-label={visible ? "Hide token" : "Show token"}
                    >
                      {visible ? <EyeOffIcon /> : <EyeIcon />}
                    </Button>
                  </div>
                  <FieldDescription>{replay ? "Enter the temporary token from the file printed by the replay launcher." : "The backend API token configured by your administrator (API_TOKEN)."}</FieldDescription>
                  {error && <FieldError>{error}</FieldError>}
                </Field>
                {!replay && <label className="flex items-center gap-2 text-sm">
                  <input type="checkbox" className="size-4 accent-primary" checked={remember} onChange={(e) => setRemember(e.target.checked)} />
                  Keep me signed in on this device
                </label>}
                <Button type="submit" disabled={busy || token.trim().length === 0} className="h-11 w-full text-sm font-semibold">
                  {busy && <LoaderIcon data-icon="inline-start" className="animate-spin" />}
                  Sign in
                </Button>
                {replay && <Button type="button" variant="ghost" onClick={leaveReplay}>Return to live monitoring</Button>}
              </FieldGroup>
            </form>
          </CardContent>
        </Card>
        <p className="animate-rise text-center text-xs text-muted-foreground" style={{ ["--i" as string]: 2 }}>Each green pulse is a payment crossing the network. Card numbers are never displayed.</p>
      </div>
    </div>
  )
}

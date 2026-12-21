const REPLAY_KEY = "satim.replay"

function loadReplay() {
  if (!["localhost", "127.0.0.1"].includes(window.location.hostname)) return null
  const initial = new URL(window.location.href)
  const selected = initial.searchParams.get("replay")
  let value = selected
  try {
    if (selected) sessionStorage.setItem(REPLAY_KEY, selected)
    else value = sessionStorage.getItem(REPLAY_KEY)
  } catch {
    // A restricted browser can still open the launcher link.
  }
  if (selected) {
    initial.searchParams.delete("replay")
    window.history.replaceState(window.history.state, "", initial)
  }
  const match = /^(sim_[a-f0-9]{12})\.(\d{1,5})$/.exec(value ?? "")
  if (!match || Number(match[2]) < 1 || Number(match[2]) > 65535) return null
  return { id: match[1], apiBase: `http://127.0.0.1:${Number(match[2])}` }
}

export const replay = loadReplay()

export function leaveReplay() {
  try {
    sessionStorage.removeItem(REPLAY_KEY)
    if (replay) sessionStorage.removeItem(`satim.operator-token.${replay.id}`)
  } finally {
    window.location.assign("/")
  }
}

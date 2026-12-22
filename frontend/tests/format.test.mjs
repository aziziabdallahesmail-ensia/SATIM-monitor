import assert from "node:assert/strict"
import { test } from "node:test"

import { fmtDate, fmtDateTime } from "../src/lib/format.ts"

test("timestamps use Algiers time and date-only values keep their day", () => {
  const before = process.env.TZ
  try {
    for (const timezone of ["UTC", "America/New_York", "Asia/Tokyo"]) {
      process.env.TZ = timezone
      assert.equal(fmtDateTime("2026-12-20T23:05:00Z"), "21 Dec 2026, 00:05:00")
      assert.equal(fmtDate("2026-12-21"), "21 Dec 2026")
    }
    assert.equal(fmtDateTime("not-a-timestamp"), "—")
  } finally {
    if (before === undefined) delete process.env.TZ
    else process.env.TZ = before
  }
})

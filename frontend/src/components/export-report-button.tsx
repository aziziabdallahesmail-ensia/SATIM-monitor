import { FileDownIcon } from "lucide-react"
import * as React from "react"

import { Button } from "@/components/ui/button"

const ExportReportDialog = React.lazy(() => import("./export-report-dialog").then((m) => ({ default: m.ExportReportDialog })))

export function ExportReportButton() {
  const [open, setOpen] = React.useState(false)
  return (
    <>
      <Button
        variant="outline"
        className="h-9 bg-card font-medium"
        onClick={() => {
          setOpen(true)
        }}
      >
        <FileDownIcon data-icon="inline-start" />
        Export report
      </Button>
      {open && <React.Suspense><ExportReportDialog open={open} onOpenChange={setOpen} /></React.Suspense>}
    </>
  )
}


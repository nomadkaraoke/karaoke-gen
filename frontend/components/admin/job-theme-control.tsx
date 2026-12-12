"use client"

import { useEffect, useState } from "react"
import { adminApi, adminThemesApi, type AdminThemeSummary, type Job } from "@/lib/api"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Label } from "@/components/ui/label"
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle,
} from "@/components/ui/dialog"
import { useToast } from "@/hooks/use-toast"
import { Loader2 } from "lucide-react"

// Admin page (English-only, like the rest of /admin).

/** How a theme is labelled in the job's theme picker. */
export function themeOptionLabel(theme: AdminThemeSummary): string {
  if (theme.tenant_name) return `${theme.name} (${theme.tenant_name} portal)`
  return theme.published ? theme.name : `${theme.name} (unpublished)`
}

interface JobThemeControlProps {
  job: Job
  /** Reload the job after a change. */
  onApplied: () => void
}

/**
 * The job's theme as a picker of every theme (published or not). Applying one
 * copies its style onto the job; screens are regenerated for jobs in review, and
 * finished jobs are offered a re-render.
 */
export function JobThemeControl({ job, onApplied }: JobThemeControlProps) {
  const { toast } = useToast()
  const [themes, setThemes] = useState<AdminThemeSummary[] | null>(null)
  const [loadError, setLoadError] = useState(false)
  const current = job.theme_id || ""
  const [selected, setSelected] = useState(current)
  const [applying, setApplying] = useState(false)
  const [rerenderOpen, setRerenderOpen] = useState(false)
  const [notifyCustomer, setNotifyCustomer] = useState(false)
  const [rerendering, setRerendering] = useState(false)

  useEffect(() => { setSelected(current) }, [current, job.job_id])

  useEffect(() => {
    let cancelled = false
    adminThemesApi.list()
      .then((list) => { if (!cancelled) setThemes(list) })
      .catch(() => { if (!cancelled) setLoadError(true) })
    return () => { cancelled = true }
  }, [])

  const apply = async () => {
    if (!selected) return
    setApplying(true)
    try {
      const result = await adminThemesApi.applyToJob(job.job_id, selected)
      toast({
        title: result.error ? "Theme applied, screens not regenerated" : "Theme applied",
        description: result.error ? `${result.message} ${result.error}` : result.message,
        variant: result.error ? "destructive" : "default",
      })
      if (result.needs_rerender) {
        // Reload the job only once the dialog closes: the reload unmounts this
        // control (and the dialog with it) while the job page shows its spinner.
        setNotifyCustomer(false)
        setRerenderOpen(true)
      } else {
        onApplied()
      }
    } catch (err: any) {
      toast({ title: "Couldn't apply the theme", description: err?.message, variant: "destructive" })
    } finally {
      setApplying(false)
    }
  }

  const rerender = async () => {
    setRerendering(true)
    try {
      await adminApi.rerenderJob(job.job_id, notifyCustomer)
      toast({ title: "Re-render started", description: "The videos will be replaced when it finishes." })
      closeRerender()
    } catch (err: any) {
      toast({ title: "Couldn't start the re-render", description: err?.message, variant: "destructive" })
    } finally {
      setRerendering(false)
    }
  }

  const closeRerender = () => {
    setRerenderOpen(false)
    onApplied()
  }

  const known = themes?.some((t) => t.id === current)
  // Apply / Reapply only for a theme that exists (not an unknown current id).
  const selectedExists = !!themes?.some((t) => t.id === selected)
  return (
    <div className="flex items-center gap-2" data-testid="job-theme-control">
      <span className="text-[10px] font-medium text-muted-foreground uppercase w-20 shrink-0">Theme</span>
      <div className="flex items-center gap-1 flex-1 min-w-0">
        {loadError ? (
          <span className="text-xs">{current || "default"} <span className="text-muted-foreground">(themes couldn&apos;t load)</span></span>
        ) : (
          <select
            aria-label="Theme"
            className="h-6 min-w-0 flex-1 rounded border border-input bg-transparent px-1 text-xs"
            value={selected}
            disabled={!themes || applying}
            onChange={(e) => setSelected(e.target.value)}
          >
            {!themes && <option value={current}>{current || "default"}</option>}
            {themes && !known && <option value={current}>{current || "none"}</option>}
            {themes?.map((t) => <option key={t.id} value={t.id}>{themeOptionLabel(t)}</option>)}
          </select>
        )}
        {selectedExists && (
          <Button
            size="sm"
            variant={selected === current ? "ghost" : "default"}
            className="h-6 px-2 text-xs"
            onClick={apply}
            disabled={applying}
            title={selected === current ? "Copy the theme's latest version onto this job" : undefined}
            data-testid="apply-theme"
          >
            {applying ? <Loader2 className="w-3 h-3 animate-spin" /> : selected === current ? "Reapply" : "Apply"}
          </Button>
        )}
      </div>

      <Dialog open={rerenderOpen} onOpenChange={(o) => { if (!o && !rerendering) closeRerender() }}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Re-render with the new theme?</DialogTitle>
            <DialogDescription>
              This job is finished, so its videos still have the old theme. A re-render replaces them (same brand
              code; the YouTube video is re-uploaded).
            </DialogDescription>
          </DialogHeader>
          <div className="flex items-center gap-2">
            <Checkbox id="theme-rerender-notify" checked={notifyCustomer}
              onCheckedChange={(v) => setNotifyCustomer(v === true)} />
            <Label htmlFor="theme-rerender-notify" className="text-sm font-normal">
              Email the customer when it&apos;s done
            </Label>
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={closeRerender} disabled={rerendering}>Not now</Button>
            <Button onClick={rerender} disabled={rerendering} data-testid="confirm-theme-rerender">
              {rerendering ? <><Loader2 className="w-4 h-4 mr-2 animate-spin" /> Starting</> : "Re-render"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

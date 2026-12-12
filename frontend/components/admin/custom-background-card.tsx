"use client"

import { useRef, useState } from "react"
import { adminApi, api, Job } from "@/lib/api"
import { Button } from "@/components/ui/button"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { useToast } from "@/hooks/use-toast"
import { Loader2 } from "lucide-react"

// Admin page (English-only, like the rest of /admin).

export const BACKGROUND_SLOTS = [
  { fileType: "style_intro_background", assetKey: "intro_background", label: "Title screen" },
  { fileType: "style_karaoke_background", assetKey: "karaoke_background", label: "Lyrics video" },
  { fileType: "style_end_background", assetKey: "end_background", label: "End screen" },
] as const

// Before screens exist, an upload is simply used when they're made.
// While the job waits for review, screens are regenerated after the upload.
// Mirrors STYLE_UPLOAD_CUTOFF_STATUSES minus the admin window in file_upload.py.
const SCREENS_READY_STATUSES = new Set(["awaiting_review", "in_review"])
const LOCKED_STATUSES = new Set([
  "generating_screens", "applying_padding", "review_complete", "rendering_video",
  "render_pending_capacity", "awaiting_instrumental_selection", "instrumental_selected",
  "generating_video", "encoding", "packaging", "uploading", "notifying", "complete",
  "prep_complete", "failed", "cancelled",
])

export function backgroundEditState(status: string): "before_screens" | "screens_ready" | "locked" {
  if (SCREENS_READY_STATUSES.has(status)) return "screens_ready"
  if (LOCKED_STATUSES.has(status)) return "locked"
  return "before_screens"
}

/** "jobs/x/style/karaoke_background.jpg" → custom; theme paths → theme default. */
function describeAsset(path: string | undefined): string {
  if (!path) return "None"
  const name = path.split("/").pop() || path
  return path.startsWith("themes/") ? `Theme (${name})` : `Custom (${name})`
}

interface CustomBackgroundCardProps {
  job: Job
  onApplied: () => void
}

export function CustomBackgroundCard({ job, onApplied }: CustomBackgroundCardProps) {
  const { toast } = useToast()
  const fileInputRef = useRef<HTMLInputElement>(null)
  const [file, setFile] = useState<File | null>(null)
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(BACKGROUND_SLOTS.map((s) => s.fileType)),
  )
  const [applying, setApplying] = useState(false)

  const editState = backgroundEditState(job.status)
  const assets = job.style_assets || {}

  const toggle = (fileType: string) => {
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(fileType)) next.delete(fileType)
      else next.add(fileType)
      return next
    })
  }

  const apply = async () => {
    if (!file || selected.size === 0) return
    const fileTypes = BACKGROUND_SLOTS.map((s) => s.fileType).filter((ft) => selected.has(ft))
    const contentType = file.type || "image/png"
    setApplying(true)
    try {
      const { upload_urls } = await api.getStyleUploadUrls(
        job.job_id,
        fileTypes.map((file_type) => ({ filename: file.name, content_type: contentType, file_type })),
      )
      for (const u of upload_urls) {
        await api.uploadFileToSignedUrl(u.upload_url, file, contentType)
      }
      await api.completeStyleUploads(job.job_id, fileTypes)

      // The background is saved from here on: always refresh the job, and report a
      // failed screen regeneration separately from a failed upload.
      setFile(null)
      if (fileInputRef.current) fileInputRef.current.value = ""

      const screensChanged = fileTypes.some((ft) => ft !== "style_karaoke_background")
      if (editState === "screens_ready" && screensChanged) {
        let regenError: string | null = null
        try {
          const regen = await adminApi.regenerateScreens(job.job_id)
          if (!regen.worker_triggered) regenError = regen.error || regen.message
        } catch (err: any) {
          regenError = err?.message || "request failed"
        }
        if (regenError) {
          toast({
            title: "Background saved, screens not regenerated",
            description: `${regenError}. Use Regenerate Screens on this page to retry.`,
            variant: "destructive",
          })
        } else {
          toast({
            title: "Background applied",
            description: "Title and end screens are regenerating (about a minute). The lyrics video uses it when rendered after review.",
          })
        }
      } else {
        toast({ title: "Background applied", description: "It will be used for the selected parts of the video." })
      }
      onApplied()
    } catch (err: any) {
      toast({
        title: "Background not applied",
        description: err?.message || "Upload failed. Check the job logs.",
        variant: "destructive",
      })
    } finally {
      setApplying(false)
    }
  }

  return (
    <Card data-testid="custom-background-card">
      <CardHeader className="py-2 px-3 bg-muted/30">
        <CardTitle className="text-xs font-medium">Custom background</CardTitle>
      </CardHeader>
      <CardContent className="pt-3 space-y-3">
        <div className="space-y-1">
          {BACKGROUND_SLOTS.map((slot) => (
            <label key={slot.fileType} className="flex items-center gap-2 text-xs">
              <input
                type="checkbox"
                checked={selected.has(slot.fileType)}
                onChange={() => toggle(slot.fileType)}
                disabled={editState === "locked" || applying}
                className="w-3.5 h-3.5"
              />
              <span className="w-24 shrink-0">{slot.label}</span>
              <span className="text-muted-foreground truncate">{describeAsset(assets[slot.assetKey])}</span>
            </label>
          ))}
        </div>

        {editState === "locked" ? (
          <p className="text-xs text-muted-foreground">
            Backgrounds can be changed before the screens are made or while the job waits for review.
            This job is {job.status.replace(/_/g, " ")}.
          </p>
        ) : (
          <div className="flex items-center gap-2 flex-wrap">
            <input
              ref={fileInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp"
              aria-label="Background image"
              onChange={(e) => setFile(e.target.files?.[0] || null)}
              disabled={applying}
              className="text-xs max-w-[220px]"
            />
            <Button
              size="sm"
              className="h-7 px-2 text-xs"
              onClick={apply}
              disabled={!file || selected.size === 0 || applying}
            >
              {applying && <Loader2 className="w-3 h-3 mr-1 animate-spin" />}
              Apply to selected
            </Button>
          </div>
        )}
        {editState === "screens_ready" && (
          <p className="text-[11px] text-muted-foreground">
            Use a 16:9 image (3840×2160 is best). Submit the review only after the screens have regenerated.
          </p>
        )}
      </CardContent>
    </Card>
  )
}

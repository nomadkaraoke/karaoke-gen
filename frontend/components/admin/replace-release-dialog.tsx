"use client"

import { useCallback, useEffect, useRef, useState } from "react"
import {
  adminApi,
  ReleaseReplacementPreview,
  ReleaseReplacementResult,
  ReleaseReplacementYouTubeAction,
} from "@/lib/api"
import { Button } from "@/components/ui/button"
import { Checkbox } from "@/components/ui/checkbox"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog"
import { Loader2 } from "lucide-react"

// Admin page (English-only, like the rest of /admin).

interface Props {
  jobId: string
  open: boolean
  onOpenChange: (open: boolean) => void
}

const YOUTUBE_ACTIONS: { value: ReleaseReplacementYouTubeAction; label: string; hint: string }[] = [
  { value: "delete", label: "Delete", hint: "Its views, comments and links are gone for good." },
  { value: "unlisted", label: "Make unlisted", hint: "Old links keep working; it leaves search and the channel." },
  { value: "keep", label: "Leave it", hint: "Only the files are removed." },
]

function fileName(path: string): string {
  return path.split("/").pop() || path
}

function folderOf(gcsName: string): string {
  const parts = gcsName.split("/")
  return parts.length > 1 ? parts[parts.length - 2] : ""
}

export function ReplaceReleaseDialog({ jobId, open, onOpenChange }: Props) {
  const [preview, setPreview] = useState<ReleaseReplacementPreview | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [oldCode, setOldCode] = useState("")
  const [videoIds, setVideoIds] = useState<string[]>([])
  const [selectedVideos, setSelectedVideos] = useState<Set<string>>(new Set())
  const [extraVideo, setExtraVideo] = useState("")
  const [youtubeAction, setYoutubeAction] = useState<ReleaseReplacementYouTubeAction>("delete")
  const [running, setRunning] = useState(false)
  const [result, setResult] = useState<ReleaseReplacementResult | null>(null)
  const knownRef = useRef<Set<string>>(new Set())

  const load = useCallback(async (code: string | null, ids: string[] | null) => {
    setLoading(true)
    setError(null)
    try {
      const p = await adminApi.previewReleaseReplacement(jobId, code, ids)
      setPreview(p)
      setExtraVideo("")
      setOldCode(p.old_brand_code || "")
      const found = p.youtube_videos.map((v) => v.video_id)
      setVideoIds(found)
      // Keep the admin's earlier choices; pre-select only newly listed videos whose
      // details loaded (never one they couldn't see).
      const known = knownRef.current
      knownRef.current = new Set([...known, ...found])
      setSelectedVideos((prev) => new Set(p.youtube_videos
        .filter((v) => v.found === true && (prev.has(v.video_id) || !known.has(v.video_id)))
        .map((v) => v.video_id)))
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setLoading(false)
    }
  }, [jobId])

  useEffect(() => {
    if (!open) return
    setPreview(null)
    setResult(null)
    setSelectedVideos(new Set())
    knownRef.current = new Set()
    setExtraVideo("")
    setYoutubeAction("delete")
    load(null, null)
  }, [open, load])

  const lookUp = () => load(oldCode.trim() || null, extraVideo.trim() ? [...videoIds, extraVideo.trim()] : videoIds)

  const confirm = async () => {
    if (!preview?.old_brand_code) return
    setRunning(true)
    setError(null)
    try {
      const r = await adminApi.replaceRelease(
        jobId, preview.old_brand_code, videoIds.filter((id) => selectedVideos.has(id)), youtubeAction,
      )
      setResult(r)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setRunning(false)
    }
  }

  const old = preview?.old
  const changedInputs = preview && (oldCode.trim().toUpperCase() !== (preview.old_brand_code || "") || !!extraVideo.trim())
  const nothingToDo = !!old && old.gcs.length + old.gdrive.length + old.dropbox.length === 0 && selectedVideos.size === 0
  const blocked = !preview?.old_brand_code || !!changedInputs || (preview?.new_release_problems.length ?? 0) > 0
    || (old?.errors.length ?? 0) > 0 || nothingToDo

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[85vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Replace an older version</DialogTitle>
          <DialogDescription>
            {preview
              ? `${preview.new.brand_code} · ${preview.new.artist} - ${preview.new.title} replaces the release below. Its brand code is retired, not reused.`
              : "Finds an earlier release of this song and removes it once you confirm."}
          </DialogDescription>
        </DialogHeader>

        {loading && !preview && (
          <div className="flex items-center gap-2 text-sm text-muted-foreground py-6">
            <Loader2 className="w-4 h-4 animate-spin" /> Looking for older versions…
          </div>
        )}

        {error && <p className="text-sm text-red-600 dark:text-red-400" role="alert">{error}</p>}

        {result && (
          <div className="space-y-2 text-sm" data-testid="replace-release-result">
            <p className="font-medium">
              {result.status === "complete"
                ? `${result.old_brand_code} removed. The KJ box drops it on its next sync.`
                : `${result.old_brand_code} was only partly removed. Run it again to retry what's left.`}
            </p>
            <ul className="text-xs text-muted-foreground space-y-1">
              {result.results.youtube.map((y) => (
                <li key={y.video_id}>YouTube {y.video_id}: {y.action || y.reason || y.status}{y.error ? ` (${y.error})` : ""}</li>
              ))}
              {Object.entries(result.results.drive_fill || {}).map(([kind, f]) => (
                <li key={kind}>Drive copy {f.name || kind}: {f.reason || f.status}{f.error ? ` (${f.error})` : ""}</li>
              ))}
              <li>Storage files: {result.results.gcs.deleted?.length ?? 0} deleted{result.results.gcs.failed?.length ? `, ${result.results.gcs.failed.length} failed` : ""}</li>
              <li>Google Drive: {result.results.gdrive.status}{result.results.gdrive.error ? ` (${result.results.gdrive.error})` : ""}</li>
              {result.results.dropbox.map((d) => (
                <li key={d.path}>Dropbox {fileName(d.path)}: {d.status}</li>
              ))}
              {result.manifest.status !== "success" && (
                <li className="text-red-600">The KJ box list wasn&apos;t updated: {result.manifest.error}</li>
              )}
            </ul>
          </div>
        )}

        {preview && !result && (
          <div className="space-y-5 text-sm">
            {preview.new_release_problems.length > 0 && (
              <div className="text-orange-700 dark:text-orange-400">
                <p className="font-medium">Finish publishing this version first:</p>
                <ul className="list-disc pl-5">
                  {preview.new_release_problems.map((p) => <li key={p}>{p}</li>)}
                </ul>
              </div>
            )}

            <section className="space-y-2">
              <Label htmlFor="replace-old-code">Old version</Label>
              {preview.candidates.length > 1 && (
                <div className="flex flex-wrap gap-2">
                  {preview.candidates.map((c) => (
                    <Button key={c.brand_code} size="sm" variant={c.brand_code === oldCode ? "default" : "outline"}
                      className="h-7 text-xs" onClick={() => load(c.brand_code, videoIds)}>
                      {c.brand_code}
                    </Button>
                  ))}
                </div>
              )}
              <div className="flex gap-2">
                <Input id="replace-old-code" value={oldCode} placeholder="NOMAD-0165"
                  onChange={(e) => setOldCode(e.target.value)} className="h-8 font-mono" />
                <Button size="sm" variant="outline" className="h-8" onClick={lookUp} disabled={loading}>
                  {loading ? <Loader2 className="w-3 h-3 animate-spin" /> : "Look up"}
                </Button>
              </div>
              {!preview.old_brand_code && (
                <p className="text-muted-foreground">No older release of this song was found. Enter its brand code.</p>
              )}
            </section>

            {Object.keys(preview.drive_fill || {}).length > 0 && (
              <section className="space-y-1">
                <p className="font-medium">Google Drive keeps {preview.old_brand_code} as a copy of {preview.new.brand_code}</p>
                <p className="text-xs text-muted-foreground">So the public share has no gap in its numbering.</p>
                <ul className="text-xs space-y-0.5 break-all">
                  {Object.values(preview.drive_fill).map((name) => <li key={name}>{name}</li>)}
                </ul>
              </section>
            )}

            {old && (
              <section className="space-y-1">
                <p className="font-medium">Files that will be deleted</p>
                {old.errors.map((e) => <p key={e} className="text-red-600 dark:text-red-400">{e}</p>)}
                <ul className="text-xs space-y-0.5 break-all">
                  {old.gcs.map((o) => (
                    <li key={o.name}><span className="text-muted-foreground">{folderOf(o.name)}:</span> {fileName(o.name)}</li>
                  ))}
                  {old.dropbox.map((d) => (
                    <li key={d}><span className="text-muted-foreground">Dropbox folder:</span> {fileName(d)}</li>
                  ))}
                  {old.gdrive.length > 0 && (
                    <li><span className="text-muted-foreground">Google Drive:</span> {old.gdrive.length} file{old.gdrive.length === 1 ? "" : "s"}</li>
                  )}
                </ul>
                {old.gcs.length + old.dropbox.length + old.gdrive.length === 0 && (
                  <p className="text-muted-foreground">No files left for {preview.old_brand_code}.</p>
                )}
              </section>
            )}

            <section className="space-y-2">
              <p className="font-medium">Old YouTube video</p>
              {preview.youtube_videos.length === 0 && (
                <p className="text-muted-foreground">
                  None found. Publishing usually deletes a same-titled video already. Paste a link below if one is left.
                </p>
              )}
              {preview.youtube_videos.map((v) => (
                <label key={v.video_id} className="flex items-start gap-2">
                  <Checkbox
                    checked={selectedVideos.has(v.video_id)}
                    disabled={v.found !== true}
                    onCheckedChange={(checked) => {
                      const next = new Set(selectedVideos)
                      if (checked) next.add(v.video_id)
                      else next.delete(v.video_id)
                      setSelectedVideos(next)
                    }}
                  />
                  <span>
                    <a href={v.url} target="_blank" rel="noreferrer" className="underline">{v.title || v.video_id}</a>
                    <span className="block text-xs text-muted-foreground">
                      {v.found === false
                        ? "Already gone from YouTube"
                        : v.error
                          ? `Couldn't load details: ${v.error}`
                          : `${(v.view_count ?? 0).toLocaleString()} views · ${v.comment_count ?? 0} comments · ${v.privacy_status} · ${v.published_at?.slice(0, 10)}`}
                    </span>
                  </span>
                </label>
              ))}
              <Input value={extraVideo} placeholder="Another YouTube link (optional), then Look up"
                onChange={(e) => setExtraVideo(e.target.value)} className="h-8" />
              {selectedVideos.size > 0 && (
                <RadioGroup value={youtubeAction}
                  onValueChange={(v) => setYoutubeAction(v as ReleaseReplacementYouTubeAction)} className="gap-1 pt-1">
                  {YOUTUBE_ACTIONS.map((a) => (
                    <label key={a.value} className="flex items-start gap-2">
                      <RadioGroupItem value={a.value} className="mt-0.5" />
                      <span>{a.label} <span className="text-xs text-muted-foreground">{a.hint}</span></span>
                    </label>
                  ))}
                </RadioGroup>
              )}
            </section>

            {changedInputs && <p className="text-muted-foreground">Press Look up to check the new choice before deleting.</p>}
          </div>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>{result ? "Close" : "Cancel"}</Button>
          {preview && !result && (
            <Button variant="destructive" onClick={confirm} disabled={blocked || running || loading}>
              {running && <Loader2 className="w-4 h-4 mr-1 animate-spin" />}
              {preview.old_brand_code ? `Delete ${preview.old_brand_code}` : "Delete old version"}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

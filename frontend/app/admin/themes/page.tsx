"use client"

import { useCallback, useEffect, useMemo, useRef, useState } from "react"
import { adminThemesApi, type AdminThemeSummary } from "@/lib/api"
import { Card, CardContent } from "@/components/ui/card"
import { Button } from "@/components/ui/button"
import { Input } from "@/components/ui/input"
import { Label } from "@/components/ui/label"
import { Skeleton } from "@/components/ui/skeleton"
import { Switch } from "@/components/ui/switch"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import {
  Dialog, DialogContent, DialogHeader, DialogTitle, DialogDescription, DialogFooter,
} from "@/components/ui/dialog"
import { Copy, Loader2, Pencil, Plus, RefreshCw } from "lucide-react"
import { useToast } from "@/hooks/use-toast"
import { TenantThemeEditorDialog } from "@/components/tenant-theme/TenantThemeEditorDialog"

const selectClass =
  "h-9 w-full rounded-md border border-input bg-transparent px-2 text-sm focus:outline-none focus:ring-1 focus:ring-ring"

function formatDate(value?: string | null) {
  if (!value) return ""
  const d = new Date(value)
  return Number.isNaN(d.getTime()) ? "" : d.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" })
}

export default function AdminThemesPage() {
  const { toast } = useToast()
  const [themes, setThemes] = useState<AdminThemeSummary[] | null>(null)
  const [loading, setLoading] = useState(false)
  // Themes with a publish/unpublish request in flight (one at a time per theme).
  const [pendingIds, setPendingIds] = useState<Set<string>>(() => new Set())
  // Bumped by every change, so a list read that started earlier can't overwrite it.
  const changeSeq = useRef(0)
  const [editingId, setEditingId] = useState<string | null>(null)
  const [createOpen, setCreateOpen] = useState(false)
  const [createName, setCreateName] = useState("")
  const [createDescription, setCreateDescription] = useState("")
  const [createSource, setCreateSource] = useState("")
  const [creating, setCreating] = useState(false)

  const load = useCallback(async () => {
    setLoading(true)
    const seq = changeSeq.current
    try {
      const list = await adminThemesApi.list()
      if (seq === changeSeq.current) setThemes(list)
      // A publish landed meanwhile: this list may be stale, so fetch a fresh one
      // (it may also hold rows the publish response can't add, e.g. a new theme).
      else setTimeout(() => loadRef.current(), 0)
    } catch (err: any) {
      toast({ title: "Couldn't load themes", description: err?.message, variant: "destructive" })
    } finally {
      setLoading(false)
    }
  }, [toast])

  const loadRef = useRef(load)
  loadRef.current = load
  useEffect(() => { load() }, [load])

  const defaultThemeId = themes?.find((t) => t.is_default)?.id ?? "nomad"
  const editing = themes?.find((t) => t.id === editingId) ?? null
  const editorApi = useMemo(() => (editingId ? adminThemesApi.editorApi(editingId) : null), [editingId])

  const openCreate = (sourceId?: string) => {
    const source = themes?.find((t) => t.id === sourceId)
    setCreateSource(sourceId || defaultThemeId)
    setCreateName(source ? `${source.name} copy` : "")
    setCreateDescription(source?.description || "")
    setCreateOpen(true)
  }

  const handleCreate = async () => {
    if (!createName.trim()) return
    setCreating(true)
    try {
      const created = await adminThemesApi.create({
        name: createName.trim(),
        description: createDescription.trim(),
        source_theme_id: createSource || undefined,
      })
      setCreateOpen(false)
      await load()
      setEditingId(created.theme_id)
    } catch (err: any) {
      toast({ title: "Couldn't create the theme", description: err?.message, variant: "destructive" })
    } finally {
      setCreating(false)
    }
  }

  const togglePublished = async (theme: AdminThemeSummary, published: boolean) => {
    changeSeq.current += 1
    setPendingIds((ids) => new Set(ids).add(theme.id))
    try {
      const updated = await adminThemesApi.update(theme.id, { published })
      changeSeq.current += 1
      setThemes((list) => list?.map((t) => (t.id === theme.id ? { ...t, ...updated } : t)) ?? null)
      toast({
        title: published ? `${theme.name} is published` : `${theme.name} is unpublished`,
        description: published
          ? "Customers can now choose it when they create a job."
          : "Customers can no longer choose it. You can still apply it to jobs.",
      })
    } catch (err: any) {
      toast({ title: "Couldn't update the theme", description: err?.message, variant: "destructive" })
    } finally {
      setPendingIds((ids) => {
        const next = new Set(ids)
        next.delete(theme.id)
        return next
      })
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Themes</h1>
          <p className="text-sm text-muted-foreground">
            Published themes are offered to every customer when they create a job. Unpublished themes can only be
            applied to a job from its admin page.
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant="outline" size="sm" onClick={load} disabled={loading} aria-label="Reload themes">
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          </Button>
          <Button size="sm" onClick={() => openCreate()} data-testid="new-theme">
            <Plus className="h-4 w-4 mr-1" /> New theme
          </Button>
        </div>
      </div>

      <Card>
        <CardContent className="pt-6">
          {!themes ? (
            <div className="space-y-2">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-16 w-full" />)}</div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="w-[136px]">Preview</TableHead>
                  <TableHead>Theme</TableHead>
                  <TableHead>Available to</TableHead>
                  <TableHead>Updated</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {themes.map((theme) => (
                  <TableRow key={theme.id} data-testid={`theme-row-${theme.id}`}>
                    <TableCell>
                      {theme.thumbnail_url ? (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img src={theme.thumbnail_url} alt="" className="h-[68px] w-[120px] rounded object-cover bg-muted" />
                      ) : (
                        <div className="h-[68px] w-[120px] rounded bg-muted" />
                      )}
                    </TableCell>
                    <TableCell>
                      <div className="font-medium">{theme.name}</div>
                      <div className="text-xs text-muted-foreground font-mono">{theme.id}</div>
                      {theme.description && (
                        <div className="text-xs text-muted-foreground mt-1 max-w-md">{theme.description}</div>
                      )}
                    </TableCell>
                    <TableCell>
                      {theme.tenant_name ? (
                        <span className="text-sm text-muted-foreground">{theme.tenant_name} portal only</span>
                      ) : (
                        <label className="flex items-center gap-2 text-sm">
                          <Switch
                            checked={theme.published}
                            disabled={pendingIds.has(theme.id) || (theme.is_default && theme.published)}
                            onCheckedChange={(v) => togglePublished(theme, v)}
                            aria-label={`Publish ${theme.name}`}
                            data-testid={`publish-${theme.id}`}
                          />
                          {theme.published ? "All customers" : "Admin only"}
                        </label>
                      )}
                    </TableCell>
                    <TableCell className="text-sm text-muted-foreground">{formatDate(theme.updated_at)}</TableCell>
                    <TableCell className="text-right">
                      <div className="flex justify-end gap-1">
                        <Button variant="ghost" size="sm" onClick={() => setEditingId(theme.id)} data-testid={`edit-${theme.id}`}>
                          <Pencil className="h-4 w-4 mr-1" /> Edit
                        </Button>
                        <Button variant="ghost" size="sm" onClick={() => openCreate(theme.id)} data-testid={`duplicate-${theme.id}`}>
                          <Copy className="h-4 w-4 mr-1" /> Duplicate
                        </Button>
                      </div>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </CardContent>
      </Card>

      <Dialog open={createOpen} onOpenChange={(o) => !creating && setCreateOpen(o)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>New theme</DialogTitle>
            <DialogDescription>
              Starts as a copy of another theme and stays unpublished until you publish it.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-3">
            <div className="space-y-1">
              <Label htmlFor="theme-name">Name</Label>
              <Input id="theme-name" value={createName} maxLength={80} onChange={(e) => setCreateName(e.target.value)}
                placeholder="Christmas" />
            </div>
            <div className="space-y-1">
              <Label htmlFor="theme-description">Description</Label>
              <Input id="theme-description" value={createDescription} maxLength={300}
                onChange={(e) => setCreateDescription(e.target.value)} />
            </div>
            <div className="space-y-1">
              <Label htmlFor="theme-source">Copy from</Label>
              <select id="theme-source" className={selectClass} value={createSource}
                onChange={(e) => setCreateSource(e.target.value)}>
                {themes?.map((t) => <option key={t.id} value={t.id}>{t.name}</option>)}
              </select>
            </div>
          </div>
          <DialogFooter>
            <Button variant="ghost" onClick={() => setCreateOpen(false)} disabled={creating}>Cancel</Button>
            <Button onClick={handleCreate} disabled={creating || !createName.trim()} data-testid="create-theme">
              {creating ? <><Loader2 className="h-4 w-4 mr-2 animate-spin" /> Creating</> : "Create and edit"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {editingId && editorApi && (
        <TenantThemeEditorDialog
          key={editingId}
          open
          onClose={() => setEditingId(null)}
          api={editorApi}
          cdgEnabled
          title={editing ? `Edit theme: ${editing.name}` : "Edit theme"}
          description={editing?.tenant_name
            ? `This is the ${editing.tenant_name} portal's theme. Saving also updates that portal's tracks that haven't rendered yet.`
            : "Changes apply to jobs created after you save. To update an existing job, apply the theme again from the job's admin page."}
          footerNote="Jobs keep the copy of the theme they were made with until you apply the theme to them again."
          sampleArtist="Artist Name"
          onSaved={load}
        />
      )}
    </div>
  )
}

"use client"

import { useMemo, useState } from "react"
import { useTranslations } from "next-intl"
import { api, BulkSettings } from "@/lib/api"
import { useAuth } from "@/lib/auth"
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs"
import { Disc3, ListPlus } from "lucide-react"
import { NegativeBalanceNotice } from "@/components/credits/NegativeBalanceNotice"
import { negativeBalanceFromError } from "@/lib/credit-errors"
import { BuyCreditsDialog } from "@/components/credits/BuyCreditsDialog"
import { BulkTextMode } from "./BulkTextMode"
import { BulkAlbumMode } from "./BulkAlbumMode"
import { BulkBatchSettings } from "./BulkBatchSettings"
import { BulkSubmitBar } from "./BulkSubmitBar"
import { BulkBatchProgress } from "./BulkBatchProgress"
import { BulkSongRow } from "./types"

const MAX_SONGS = 100

const DEFAULT_SETTINGS: BulkSettings = {
  auto_select_if_lossless: true,
  is_private: false,
  skip_audio_edit: true,
  skip_customization: true,
}

interface BulkModeProps {
  onJobsChanged?: () => void
  onBuyCredits?: () => void
}

export function BulkMode({ onJobsChanged, onBuyCredits }: BulkModeProps) {
  const t = useTranslations("bulk")
  const { user } = useAuth()
  const isAdmin = user?.role === "admin" || !!user?.email?.endsWith("@nomadkaraoke.com")
  const credits = user?.credits ?? null

  const [subMode, setSubMode] = useState<"text" | "album">("album")
  const [textRows, setTextRows] = useState<BulkSongRow[]>([])
  const [albumRows, setAlbumRows] = useState<BulkSongRow[]>([])
  const [settings, setSettings] = useState<BulkSettings>(DEFAULT_SETTINGS)
  const [isSubmitting, setIsSubmitting] = useState(false)
  // Persist the last batch so a returning user can finish its review queue
  // (parked awaiting-selection jobs are hidden from the main jobs list).
  const [batchId, setBatchId] = useState<string | null>(() => {
    if (typeof window === "undefined") return null
    try {
      return localStorage.getItem("nomad-bulk-last-batch")
    } catch {
      return null
    }
  })
  const [error, setError] = useState("")
  const [refusedBalance, setRefusedBalance] = useState<number | null>(null)
  const [showBuyCredits, setShowBuyCredits] = useState(false)
  const negativeBalance = refusedBalance ?? (!isAdmin && credits !== null && credits < 0 ? credits : null)

  const activeRows = subMode === "text" ? textRows : albumRows
  const selectedRows = useMemo(
    () => activeRows.filter((r) => r.selected && r.artist.trim() && r.title.trim()),
    [activeRows]
  )

  async function handleSubmit() {
    setIsSubmitting(true)
    setError("")
    setRefusedBalance(null)
    try {
      // Album mode: rows share the album they were picked from, so the backend
      // can find the album's torrent once instead of searching every track.
      const album = subMode === "album" ? selectedRows.find((r) => r.album)?.album : undefined
      const resp = await api.bulkSubmit({
        songs: selectedRows.map((r) => ({
          artist: r.artist.trim(),
          title: r.title.trim(),
          display_artist: r.display_artist?.trim() || undefined,
          display_title: r.display_title?.trim() || undefined,
          position: album ? r.position ?? null : undefined,
        })),
        settings,
        album,
      })
      setBatchId(resp.batch_id)
      if (typeof window !== "undefined") {
        try {
          localStorage.setItem("nomad-bulk-last-batch", resp.batch_id)
        } catch {
          // Non-fatal: progress still shows this session; just won't survive refresh.
        }
      }
      onJobsChanged?.()
    } catch (e: any) {
      const refused = negativeBalanceFromError(e)
      if (refused !== null) setRefusedBalance(refused)
      else setError(e?.message || t("submitError"))
    } finally {
      setIsSubmitting(false)
    }
  }

  function startAnother() {
    setBatchId(null)
    if (typeof window !== "undefined") {
      try {
        localStorage.removeItem("nomad-bulk-last-batch")
      } catch {
        // Non-fatal: React state is already cleared.
      }
    }
    setTextRows([])
    setAlbumRows([])
  }

  if (batchId) {
    return (
      <BulkBatchProgress
        batchId={batchId}
        onStartAnother={startAnother}
        onJobsChanged={onJobsChanged}
      />
    )
  }

  return (
    <div className="space-y-4">
      {negativeBalance !== null && <NegativeBalanceNotice balance={negativeBalance} />}
      <Tabs value={subMode} onValueChange={(v) => setSubMode(v as "text" | "album")}>
        <TabsList className="grid w-full grid-cols-2">
          <TabsTrigger value="album" className="gap-1.5"><Disc3 className="w-4 h-4" />{t("byAlbum")}</TabsTrigger>
          <TabsTrigger value="text" className="gap-1.5"><ListPlus className="w-4 h-4" />{t("byText")}</TabsTrigger>
        </TabsList>
        <TabsContent value="album" className="mt-3">
          <BulkAlbumMode rows={albumRows} onChange={setAlbumRows} onSwitchToText={() => setSubMode("text")} disabled={isSubmitting} />
        </TabsContent>
        <TabsContent value="text" className="mt-3">
          <BulkTextMode rows={textRows} onChange={setTextRows} maxSongs={MAX_SONGS} disabled={isSubmitting} />
        </TabsContent>
      </Tabs>

      {/* Album mode has nothing to configure or submit until a tracklist is loaded. */}
      {(subMode === "text" || albumRows.length > 0) && (
        <>
          <BulkBatchSettings settings={settings} onChange={setSettings} disabled={isSubmitting} />

          {error && <p className="text-sm" style={{ color: "#ef4444" }}>{error}</p>}

          <BulkSubmitBar
            selectedCount={selectedRows.length}
            credits={credits}
            isAdmin={isAdmin}
            isSubmitting={isSubmitting}
            onSubmit={handleSubmit}
            onBuyCredits={onBuyCredits ?? (() => setShowBuyCredits(true))}
            maxSongs={MAX_SONGS}
          />
        </>
      )}
      <BuyCreditsDialog open={showBuyCredits} onClose={() => setShowBuyCredits(false)} />
    </div>
  )
}

'use client'

import { useTranslations } from 'next-intl'
import { useRef, useState } from 'react'
import { Dialog, DialogContent, DialogHeader, DialogTitle, DialogFooter } from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { CorrectionData, InstrumentalOption } from '@/lib/lyrics-review/types'
import { AlertTriangle, ArrowLeft, ArrowRight, Loader2 } from 'lucide-react'
import PreviewVideoSection, { InstrumentalChoice, PreviewVideoHandle } from '../PreviewVideoSection'
import BackingVocalsWaveform from '../BackingVocalsWaveform'
import type { LateInstrumentalStatus } from '@/lib/lyrics-review/hooks/useLateInstrumentalStems'
import { useAuth } from '@/lib/auth'
import type { BackingMixInfo, BackingSource } from '@/lib/api'
import { BackingLevelControl } from '@/components/instrumental-review/BackingLevelControl'

interface WaveformDataResult {
  amplitudes: number[]
  duration_seconds?: number
  duration?: number
}

interface ApiClient {
  generatePreviewVideo: (data: CorrectionData, isDuet?: boolean, options?: { useBackgroundImage?: boolean }) => Promise<{
    status: string
    message?: string
    preview_hash?: string
  }>
  getPreviewVideoStatus: (hash: string) => Promise<{
    status: string
    message?: string
  }>
  getPreviewVideoUrl: (hash: string) => string
  getWaveformData?: (numPoints?: number, source?: BackingSource) => Promise<WaveformDataResult>
  refreshInstrumentalUrls?: () => Promise<InstrumentalOption[]>
}

interface ReviewChangesModalProps {
  open: boolean
  onClose: () => void
  data: CorrectionData
  /** Instrumental stems to offer — overrides `data.instrumental_options` (the page
   *  passes stems that arrived after load here, keeping `data` itself untouched). */
  instrumentalOptions?: InstrumentalOption[]
  /** Late-stems poll state: `waiting` = audio separation still running, so the
   *  instrumental choice isn't available yet; `gave_up` = it didn't arrive in time. */
  stemsStatus?: LateInstrumentalStatus
  /** `syncReference` is set only for admins who ticked (or un-ticked a previously
   *  saved) "perfectly synced" mark; the caller saves it after the timing is saved. */
  onSubmit: (opts?: { syncReference?: { verified: boolean; notes?: string } }) => void
  isSubmitting?: boolean
  apiClient?: ApiClient | null
  timingOffsetMs?: number
  isDuet?: boolean
  /** Job's post-review translation language, if any (shown as a preview caveat). */
  translationLanguage?: string | null
  /** When true (e.g. tenant / uploaded-instrumental jobs) approving here completes the
   *  track directly — there is no instrumental-review step — so the CTA reflects that. */
  completesReview?: boolean
  /** Show the inline instrumental chooser ("Your karaoke video will use:") — true
   *  whenever both a clean and a with-backing stem exist, so the reviewer picks the
   *  instrumental here and the heavy /instrumental screen becomes an opt-in ("Advanced
   *  mode"). Independent of scorer confidence. */
  offerInlineChoice?: boolean
  /** The auto-scorer was confident about the backing decision → the recommended
   *  option gets a green "✓ recommended" badge + the confident helper copy. When
   *  false the recommended option is a softer "suggested" default. */
  autoConfident?: boolean
  /** Which instrumental to badge + preselect ("clean" | "with_backing"). */
  recommendedSelection?: InstrumentalChoice | null
  /** The instrumental currently chosen for the produced video. */
  currentSelection?: InstrumentalChoice
  onSelectInstrumental?: (choice: InstrumentalChoice) => void
  /** Whether the reviewer opted into the full instrumental screen ("Advanced mode"). */
  reviewInstrumentalAnyway?: boolean
  onToggleReviewInstrumental?: (val: boolean) => void
  /** Live backing-level preview info; the level control shows only once it has loaded. */
  backingMix?: BackingMixInfo | null
  /** Backing vocals level for a backing selection (1 = natural). */
  backingLevel?: number
  onBackingLevelChange?: (level: number) => void
}

export default function ReviewChangesModal({
  open,
  onClose,
  data,
  instrumentalOptions: instrumentalOptionsProp,
  stemsStatus = 'idle',
  onSubmit,
  isSubmitting = false,
  apiClient = null,
  timingOffsetMs = 0,
  isDuet,
  translationLanguage = null,
  completesReview = false,
  offerInlineChoice = false,
  autoConfident = false,
  recommendedSelection = null,
  currentSelection,
  onSelectInstrumental,
  reviewInstrumentalAnyway = false,
  onToggleReviewInstrumental,
  backingMix = null,
  backingLevel = 1,
  onBackingLevelChange,
}: ReviewChangesModalProps) {
  const t = useTranslations('lyricsReview.modals.reviewChanges')
  // Instrumental variant labels are shared with the preview toggle.
  const tPreview = useTranslations('lyricsReview.previewVideo')
  const corrections = data.corrections || []
  const totalSegments = data.corrected_segments?.length || 0
  const hasNoLyrics = totalSegments === 0

  // Check if there are manual corrections (user-made changes)
  const hasManualCorrections = corrections.some(c => c.handler === 'ManualCorrector' || c.handler === 'UserEdit')

  const previewRef = useRef<PreviewVideoHandle>(null)
  const [previewTime, setPreviewTime] = useState(0)
  const instrumentalOptions = instrumentalOptionsProp ?? data.instrumental_options
  // Separation still running: the choice (and the backing-vocals waveform) appears
  // here automatically once the stems + analysis land. The CTA stays usable — it
  // proceeds to the full instrumental review screen, which waits for the stems
  // itself — so a reviewer in a hurry (e.g. happy with clean) needn't wait here.
  const waitingForStems = stemsStatus === 'waiting'
  const getWaveformData = apiClient?.getWaveformData
  const hasBackingStem = !!instrumentalOptions?.some(
    (o) => o.id === 'with_backing' && o.audio_url
  )
  // A second separation pass took something out of the backing vocals, so there are two
  // versions of them to compare.
  const hasReducedStem = !!instrumentalOptions?.some(
    (o) => o.id === 'reduced_backing' && o.audio_url
  )
  const hasCleanStem = !!instrumentalOptions?.some(
    (o) => o.id === 'clean' && o.audio_url
  )

  // Render the "Your karaoke video will use:" chooser when both stems exist (the
  // reviewer picks inline) or when a confident single-stem verdict still wants the
  // recommended-option + Advanced-mode framing.
  const showChoiceBlock = offerInlineChoice || autoConfident
  // The instrumental currently chosen for the produced video (ignoring Advanced).
  const selected: InstrumentalChoice =
    currentSelection ?? recommendedSelection ?? (hasBackingStem ? 'with_backing' : 'clean')

  // Always show the backing-vocals waveform whenever a playable backing stem exists — even
  // when "clean" is selected — so the reviewer can see (and click to hear) the backing vocals
  // they'd be discarding, rather than accepting the clean default sight-unseen.
  const showBackingWaveform =
    !reviewInstrumentalAnyway && hasBackingStem && !!getWaveformData

  // The backing level control + live preview: for a backing selection whose ratio loaded.
  const levelSource =
    !reviewInstrumentalAnyway && selected !== 'clean' ? backingMix?.sources[selected as BackingSource] : undefined
  const showLevelControl = showChoiceBlock && !!levelSource && !!onBackingLevelChange
  const levelPreviewIds =
    showChoiceBlock && !reviewInstrumentalAnyway && onBackingLevelChange ? Object.keys(backingMix?.sources ?? {}) : []
  const backingPreview = showLevelControl && levelSource
    ? { source: selected, level: backingLevel, ratio: levelSource.ratio, backingUrl: levelSource.backing_audio_url }
    : null

  const chooseInstrumental = (choice: InstrumentalChoice) => {
    onToggleReviewInstrumental?.(false)
    onSelectInstrumental?.(choice)
    previewRef.current?.auditionInstrumental(choice)
  }
  const chooseAdvanced = () => onToggleReviewInstrumental?.(true)

  // A firm "✓ recommended" badge next to the recommended option — only when the
  // scorer was confident. When it wasn't, the option is still preselected but
  // carries no badge (the neutral "have a listen and choose" prompt says it's the
  // reviewer's call), avoiding a subtle recommended-vs-suggested distinction that
  // doesn't survive translation.
  const recommendedBadge = (value: InstrumentalChoice) => {
    // Nor when there are two versions of the backing vocals: that is a matter of taste.
    if (!autoConfident || hasReducedStem || recommendedSelection !== value) return null
    return (
      <span className="text-xs text-green-600 dark:text-green-400 whitespace-nowrap">
        ✓ {t('recommended')}
      </span>
    )
  }

  // Admin-only "perfectly synced" mark: verified jobs join the word-timing reference
  // set used to train and evaluate the aligner. Unticked = unverified. Starts from
  // the saved mark so a re-review can see and revoke it.
  const isAdmin = useAuth((s) => s.user?.role === 'admin')
  const savedVerified = !!data.sync_reference?.verified
  const [syncVerified, setSyncVerified] = useState(savedVerified)
  const [syncNotes, setSyncNotes] = useState(data.sync_reference?.notes || '')
  // Once touched, always send the current state: a mark saved earlier in this
  // session (then a failed submit) must still be revocable by un-ticking.
  const [syncTouched, setSyncTouched] = useState(false)

  const handleSubmit = () => {
    if (isSubmitting) return
    if (isAdmin && (syncVerified || savedVerified || syncTouched)) {
      onSubmit({ syncReference: { verified: syncVerified, notes: syncNotes.trim() || undefined } })
    } else {
      onSubmit()
    }
  }

  return (
    <Dialog open={open} onOpenChange={(isOpen) => !isOpen && onClose()}>
      <DialogContent className="max-w-4xl max-h-[90vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>{t('previewTitle')}</DialogTitle>
        </DialogHeader>

        {/* Video Preview Section */}
        <PreviewVideoSection
          ref={previewRef}
          apiClient={apiClient}
          isModalOpen={open}
          updatedData={data}
          timingOffsetMs={timingOffsetMs}
          isDuet={isDuet}
          translationLanguage={translationLanguage}
          instrumentalOptions={instrumentalOptions}
          autoSelection={selected}
          onTimeUpdate={setPreviewTime}
          backingPreview={backingPreview}
          levelPreviewIds={levelPreviewIds}
        />

        {/* No lyrics warning */}
        {hasNoLyrics && (
          <div className="flex items-start gap-3 rounded-lg border border-yellow-500/50 bg-yellow-500/10 p-4">
            <AlertTriangle className="h-5 w-5 text-yellow-500 mt-0.5 shrink-0" />
            <div className="text-sm space-y-2">
              <p className="font-medium text-yellow-500">{t('noLyricsTitle')}</p>
              <p className="text-muted-foreground">
                {t('noLyricsDesc')}
              </p>
              <p className="text-muted-foreground">
                {t('noLyricsHint')}
              </p>
            </div>
          </div>
        )}

        {/* Info text — only surfaced when the user made manual edits. */}
        {!hasNoLyrics && hasManualCorrections && (
          <div className="text-sm text-muted-foreground">
            <p>{t('manualCorrectionsDetected')}</p>
          </div>
        )}

        {/* "Your karaoke video will use:" — the explicit final-output choice,
            separate from the preview-audio toggle above (which only controls what
            you hear). Shown whenever both stems exist so the reviewer picks the
            instrumental here; the full /instrumental screen is the "Advanced mode"
            opt-in. When the scorer was confident the recommended option carries a
            green ✓; otherwise it's a softer preselected "suggested" default. */}
        {waitingForStems && (
          <div
            data-testid="stems-waiting"
            className="flex items-start gap-3 rounded-lg border border-purple-500/40 bg-purple-500/5 p-3 text-sm"
          >
            <Loader2 className="h-4 w-4 mt-0.5 shrink-0 animate-spin text-purple-500" />
            <div className="space-y-1">
              <p className="font-medium">{t('stemsWaitingTitle')}</p>
              <p className="text-muted-foreground">{t('stemsWaitingDesc')}</p>
              <p className="text-muted-foreground">{t('stemsWaitingProceed')}</p>
            </div>
          </div>
        )}

        {stemsStatus === 'gave_up' && !showChoiceBlock && (
          <p data-testid="stems-gave-up" className="text-sm text-muted-foreground">
            {t('stemsGaveUp')}
          </p>
        )}

        {showChoiceBlock && (
          <div className="rounded-lg border border-purple-500/40 bg-purple-500/5 p-3 text-sm space-y-3">
            <p className="font-medium">🎬 {t('finalChoiceLabel')}</p>
            <div role="radiogroup" className="space-y-2">
              {hasBackingStem && (
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="final-instrumental"
                    className="h-4 w-4"
                    checked={!reviewInstrumentalAnyway && selected === 'with_backing'}
                    onChange={() => chooseInstrumental('with_backing')}
                  />
                  <span>{tPreview('audioInstrumentalBacking')}</span>
                  {recommendedBadge('with_backing')}
                </label>
              )}

              {hasReducedStem && (
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="final-instrumental"
                    className="h-4 w-4"
                    checked={!reviewInstrumentalAnyway && selected === 'reduced_backing'}
                    onChange={() => chooseInstrumental('reduced_backing')}
                  />
                  <span>{tPreview('audioInstrumentalReduced')}</span>
                </label>
              )}

              {hasCleanStem && (
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="radio"
                    name="final-instrumental"
                    className="h-4 w-4"
                    checked={!reviewInstrumentalAnyway && selected === 'clean'}
                    onChange={() => chooseInstrumental('clean')}
                  />
                  <span>{tPreview('audioInstrumentalClean')}</span>
                  {recommendedBadge('clean')}
                </label>
              )}

              {/* Advanced — opt into the full instrumental review screen */}
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="radio"
                  name="final-instrumental"
                  className="h-4 w-4"
                  checked={!!reviewInstrumentalAnyway}
                  onChange={chooseAdvanced}
                />
                <span>
                  {recommendedSelection === 'clean' ? t('advancedModeClean') : t('advancedMode')}
                </span>
              </label>
            </div>

            {showLevelControl && onBackingLevelChange && (
              <BackingLevelControl
                level={backingLevel}
                maxLevel={backingMix?.max_level ?? 1.5}
                onChange={(level) => {
                  onBackingLevelChange(level)
                  // Dragging is listening: make sure the preview plays the instrumental.
                  previewRef.current?.auditionInstrumental(selected)
                }}
              />
            )}

            {/* Context for the current choice */}
            {!reviewInstrumentalAnyway && (
              <>
                {hasReducedStem ? (
                  <p className="text-muted-foreground">{t('twoBackingVersionsPrompt')}</p>
                ) : !autoConfident ? (
                  <p className="text-muted-foreground">{t('chooseInstrumentalPrompt')}</p>
                ) : selected === 'with_backing' ? (
                  <p className="text-muted-foreground">{t('autoInstrumentalBacking')}</p>
                ) : recommendedSelection === 'clean' ? (
                  <p className="text-muted-foreground">{t('autoInstrumentalClean')}</p>
                ) : (
                  <p className="text-muted-foreground">{t('autoInstrumentalCleanChosen')}</p>
                )}
                {showBackingWaveform && getWaveformData &&
                  (hasReducedStem
                    ? (['with_backing', 'reduced_backing'] as const)
                    : (['with_backing'] as const)
                  ).map((source) => (
                    <BackingVocalsWaveform
                      key={source}
                      source={source}
                      label={
                        !hasReducedStem
                          ? undefined
                          : source === 'reduced_backing'
                            ? tPreview('backingVersionReduced')
                            : tPreview('backingVersionFull')
                      }
                      getWaveformData={getWaveformData}
                      currentTime={previewTime}
                      kept={selected === source}
                      onSeek={(time) => {
                        // Clicking a backing-vocals waveform to hear it also picks that
                        // version for the final video: it's almost always the reviewer's choice.
                        onSelectInstrumental?.(source)
                        previewRef.current?.auditionInstrumental(source, time)
                      }}
                    />
                  ))}
              </>
            )}
          </div>
        )}

        {isAdmin && (
          <div className="rounded-md border border-dashed p-3 text-sm space-y-2" data-testid="sync-reference">
            <label className="flex items-start gap-2 cursor-pointer">
              <input
                type="checkbox"
                className="mt-1"
                checked={syncVerified}
                onChange={(e) => { setSyncVerified(e.target.checked); setSyncTouched(true) }}
                data-testid="sync-reference-checkbox"
              />
              <span>
                <span className="font-medium">{t('syncReferenceLabel')}</span>
                <span className="block text-muted-foreground text-xs">{t('syncReferenceHelp')}</span>
              </span>
            </label>
            {syncVerified && (
              <input
                type="text"
                value={syncNotes}
                onChange={(e) => setSyncNotes(e.target.value)}
                placeholder={t('syncReferenceNotesPlaceholder')}
                className="w-full rounded border bg-background px-2 py-1 text-xs"
                data-testid="sync-reference-notes"
              />
            )}
          </div>
        )}

        <DialogFooter className="border-t pt-4">
          <Button variant="ghost" onClick={onClose} disabled={isSubmitting} className="text-primary">
            <ArrowLeft className="h-4 w-4 mr-2" />
            Cancel
          </Button>
          <Button
            onClick={handleSubmit}
            disabled={isSubmitting || hasNoLyrics}
            className="bg-green-600 hover:bg-green-700"
          >
            {isSubmitting ? (
              <>
                <Loader2 className="h-4 w-4 mr-2 animate-spin" />
                {t('saving')}
              </>
            ) : (
              <>
                {completesReview ? t('completeTrack') : t('proceedToInstrumental')}
                <ArrowRight className="h-4 w-4 ml-2" />
              </>
            )}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

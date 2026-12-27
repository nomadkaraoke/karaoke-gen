'use client'

import { useLocale, useTranslations } from 'next-intl'
import {
  useState,
  useEffect,
  useMemo,
  useRef,
  useCallback,
  useImperativeHandle,
  forwardRef,
  RefObject,
} from 'react'
import { Button } from '@/components/ui/button'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Loader2 } from 'lucide-react'
import { CorrectionData, InstrumentalOption } from '@/lib/lyrics-review/types'
import { applyOffsetToCorrectionData } from '@/lib/lyrics-review/utils/timingUtils'
import { useBackingMixPreview } from '@/hooks/useBackingMixPreview'

const POLL_INTERVAL_MS = 3000
// Cold-starting a fallback encoder VM can take 2-3 minutes; give up after 5.
const ENCODE_TIMEOUT_MS = 5 * 60 * 1000
// After this long, explain the wait (an encoder VM is probably cold-starting).
const SLOW_ENCODE_THRESHOLD_MS = 30 * 1000
// Keep the overlaid instrumental audio within this many seconds of the video.
const AUDIO_SYNC_TOLERANCE_S = 0.25

interface ApiClient {
  generatePreviewVideo: (data: CorrectionData, isDuet?: boolean, options?: { useBackgroundImage?: boolean }) => Promise<{
    status: string
    message?: string
    preview_hash?: string
    /** Seconds of countdown intro prepended to the preview (0 when none). */
    countdown_padding_seconds?: number
    /** false when a background image was requested but the preview is black */
    background_rendered?: boolean
  }>
  getPreviewVideoStatus: (hash: string) => Promise<{
    status: string
    message?: string
    /** "background_unavailable": the background-image render failed */
    code?: string
  }>
  getPreviewVideoUrl: (hash: string) => string
  /** Re-fetch freshly-signed instrumental stem URLs (used when the baked-in
   *  signed URL expires mid-review and the overlaid audio fails to load). */
  refreshInstrumentalUrls?: () => Promise<InstrumentalOption[]>
}

// Cap how many times we silently re-fetch fresh signed URLs per modal open, so a
// genuinely-broken stem (404, not just expiry) can't spin in a refresh→error loop.
const MAX_URL_REFRESHES = 3

export type InstrumentalChoice = 'clean' | 'with_backing' | 'reduced_backing'

/** Play a backing selection as clean + backing at `level` (live level preview). */
export interface BackingPreview {
  /** The instrumental option this applies to ("with_backing" | "reduced_backing"). */
  source: string
  level: number
  /** Natural backing level against the clean instrumental. */
  ratio: number
  backingUrl: string
}

export interface PreviewVideoHandle {
  /** Switch preview audio to the given instrumental stem (so the reviewer hears
   *  the variant they just chose in the decision control), optionally seeking the
   *  video to `seekTime` and playing from there. This is audition only — it does
   *  NOT change the reviewer's final-output decision (the modal owns that). */
  auditionInstrumental: (id: string, seekTime?: number) => void
}

interface PreviewVideoSectionProps {
  apiClient: ApiClient | null
  isModalOpen: boolean
  updatedData: CorrectionData
  videoRef?: RefObject<HTMLVideoElement>
  timingOffsetMs?: number
  isDuet?: boolean
  /** Instrumental stem options (from the combined-review correction data). */
  instrumentalOptions?: InstrumentalOption[]
  /** The auto-selected instrumental id ("clean" | "with_backing") — the stem the
   *  "Instrumental" preview pill plays until the reviewer auditions another. */
  autoSelection?: string | null
  /** Reports the video's current playback time (drives the backing-vocals playhead). */
  onTimeUpdate?: (currentTime: number) => void
  /** Job's translation language: translations are generated after review, so they
   *  can't appear in this preview — say so rather than surprise the reviewer. */
  translationLanguage?: string | null
  /** When set and its source is the selected option, the stem plays at the chosen level. */
  backingPreview?: BackingPreview | null
  /** Every option that plays at a live level (through the clean stem), so an audition
   *  can tell before the selection changes which stem it will play. */
  levelPreviewIds?: string[]
}

type PreviewState =
  | { status: 'generating' }
  | { status: 'encoding'; slow: boolean }
  | { status: 'ready'; videoUrl: string }
  | { status: 'error'; error: string }

function PreviewVideoSection(
  {
    apiClient,
    isModalOpen,
    updatedData,
    videoRef,
    timingOffsetMs = 0,
    isDuet,
    instrumentalOptions,
    autoSelection,
    onTimeUpdate,
    translationLanguage = null,
    backingPreview = null,
    levelPreviewIds = [],
  }: PreviewVideoSectionProps,
  ref: React.Ref<PreviewVideoHandle>
) {
  const t = useTranslations('lyricsReview.previewVideo')
  const uiLocale = useLocale()
  const translationLanguageName = useMemo(() => {
    if (!translationLanguage) return null
    try {
      return new Intl.DisplayNames([uiLocale], { type: 'language' }).of(translationLanguage) ?? translationLanguage
    } catch {
      return translationLanguage
    }
  }, [translationLanguage, uiLocale])
  const [previewState, setPreviewState] = useState<PreviewState>({ status: 'generating' })
  const [retryNonce, setRetryNonce] = useState(0)
  // Always starts on black (fast). Deliberately not remembered between reviews:
  // trying the image background once must not make every later preview slow.
  const [useBackgroundImage, setUseBackgroundImage] = useState(false)
  // What the current preview was actually rendered over (the server falls back
  // to black when it can't use the image).
  const [renderedWithBackground, setRenderedWithBackground] = useState(useBackgroundImage)
  // Whether the instrumental stem (vs the original with-vocals audio) is playing.
  const [isInstrumental, setIsInstrumental] = useState(false)
  // Whether the stem is audibly playing standalone (no video yet) — drives the
  // stop control shown during encoding.
  const [standalonePlaying, setStandalonePlaying] = useState(false)
  // Play was requested but no sound yet (stem still downloading/buffering) — shows a
  // loading indicator instead of claiming "Playing" over silence.
  const [standaloneBuffering, setStandaloneBuffering] = useState(false)
  const onPlayRejected = useCallback(() => {
    setStandalonePlaying(false)
    setStandaloneBuffering(false)
  }, [])

  const internalVideoRef = useRef<HTMLVideoElement | null>(null)
  // Seconds of countdown intro ("3... 2... 1...") the backend prepended to this
  // preview, exactly as the final render does for songs whose vocals start within
  // 3s. The video's timeline is song time + this offset; the instrumental stem and
  // the waveform playhead run on song time, so every sync point converts.
  const introOffsetRef = useRef(0)
  const instrumentalAudioRef = useRef<HTMLAudioElement | null>(null)
  const isInstrumentalRef = useRef(false)
  isInstrumentalRef.current = isInstrumental

  // Pending seek/play for the standalone stem player (used while the preview is
  // still encoding and there's no <video> to slave to). Set when an audition
  // swaps the stem src mid-flight; applied once the swapped src is committed.
  const standaloneCueRef = useRef<{ time: number | null; play: boolean } | null>(null)

  // Signed stem URLs expire (120 min) and can outlive a long review session — the
  // overlaid <audio> then fails to load. On that error we re-fetch fresh URLs and
  // hold them here, overriding the (now-stale) prop options for playback.
  const [refreshedOptions, setRefreshedOptions] = useState<InstrumentalOption[] | null>(null)
  const refreshingRef = useRef(false)
  const refreshCountRef = useRef(0)

  const options = useMemo(
    () => (refreshedOptions ?? instrumentalOptions)?.filter((o) => o.audio_url) ?? [],
    [refreshedOptions, instrumentalOptions]
  )
  const cleanOption = options.find((o) => o.id === 'clean')

  // Which instrumental stem the "Instrumental" preview pill plays. Defaults to the
  // auto-selected option (falling back to clean, then the first available); the
  // reviewer's decision control auditions others via `auditionInstrumental`.
  const defaultOption =
    options.find((o) => o.id === autoSelection) ?? cleanOption ?? options[0]
  const [selectedId, setSelectedId] = useState<string | undefined>(defaultOption?.id)
  const selectedOption = options.find((o) => o.id === selectedId) ?? defaultOption
  // A backing selection with a live level plays the clean stem plus the backing-only stem
  // (a second, slaved <audio>) instead of the pre-mixed stem.
  const levelPreview =
    backingPreview && selectedOption?.id === backingPreview.source && cleanOption?.audio_url
      ? backingPreview
      : null
  const instrumentalUrl = (levelPreview ? cleanOption?.audio_url : selectedOption?.audio_url) ?? null
  const backingAudioRef = useRef<HTMLAudioElement | null>(null)
  useBackingMixPreview(
    instrumentalAudioRef,
    backingAudioRef,
    !!levelPreview && !!instrumentalUrl,
    levelPreview?.level ?? 1,
    levelPreview?.ratio ?? 1,
    levelPreview?.backingUrl,
  )

  // The "Instrumental" preview pill names the variant it will play so it's clear
  // whether you're auditioning the clean or the with-backing stem (it tracks the
  // reviewer's final-output choice in the modal below).
  const instrumentalPillLabel =
    selectedOption?.id === 'with_backing'
      ? t('audioInstrumentalPillBacking')
      : selectedOption?.id === 'clean'
        ? t('audioInstrumentalPillClean')
        : selectedOption?.id === 'reduced_backing'
          ? t('audioInstrumentalPillReduced')
        : t('audioInstrumental')

  const setVideoEl = useCallback(
    (el: HTMLVideoElement | null) => {
      internalVideoRef.current = el
      if (videoRef) {
        ;(videoRef as React.MutableRefObject<HTMLVideoElement | null>).current = el
      }
      // The preview just became ready. If the reviewer was mid-audition on a stem
      // standalone (while encoding), start the video from the stem's position so
      // playback continues seamlessly instead of jumping back to 0.
      if (el && isInstrumentalRef.current) {
        const audio = instrumentalAudioRef.current
        if (audio && !audio.paused && audio.currentTime > 0) {
          el.currentTime = audio.currentTime + introOffsetRef.current
        }
      }
    },
    [videoRef]
  )

  // Generate preview when modal opens (or when Retry is clicked).
  // The POST returns quickly: "success" when the video already exists (cache
  // hit / local render), or "generating" when encoding continues on a GCE
  // worker — in that case we poll the status endpoint until the mp4 exists.
  useEffect(() => {
    if (!isModalOpen || !apiClient) return

    let cancelled = false
    let pollTimer: ReturnType<typeof setTimeout> | undefined

    const sleep = (ms: number) =>
      new Promise<void>((resolve) => {
        pollTimer = setTimeout(resolve, ms)
      })

    const setReady = (hash: string) => {
      setPreviewState({ status: 'ready', videoUrl: apiClient.getPreviewVideoUrl(hash) })
    }

    const pollUntilReady = async (hash: string) => {
      const startedAt = Date.now()
      while (!cancelled) {
        await sleep(POLL_INTERVAL_MS)
        if (cancelled) return
        if (Date.now() - startedAt > ENCODE_TIMEOUT_MS) {
          setPreviewState({ status: 'error', error: t('timedOut') })
          return
        }
        try {
          const result = await apiClient.getPreviewVideoStatus(hash)
          if (cancelled) return
          if (result.status === 'ready') {
            setReady(hash)
            return
          }
          if (result.status === 'error') {
            setPreviewState({
              status: 'error',
              error: result.code === 'background_unavailable'
                ? t('backgroundUnavailable')
                : result.message || t('failed'),
            })
            return
          }
        } catch {
          // Transient poll failure (network blip) — keep polling until timeout
        }
        if (cancelled) return
        setPreviewState({
          status: 'encoding',
          slow: Date.now() - startedAt > SLOW_ENCODE_THRESHOLD_MS,
        })
      }
    }

    const generatePreview = async () => {
      setPreviewState({ status: 'generating' })
      try {
        // Apply timing offset if needed
        const dataToPreview =
          timingOffsetMs !== 0
            ? applyOffsetToCorrectionData(updatedData, timingOffsetMs)
            : updatedData

        const response = await apiClient.generatePreviewVideo(dataToPreview, isDuet, { useBackgroundImage })
        if (cancelled) return
        // The server may fall back to a black render; label what was rendered
        setRenderedWithBackground(useBackgroundImage && response.background_rendered !== false)
        introOffsetRef.current = Math.max(0, Number(response.countdown_padding_seconds) || 0)

        if (response.status === 'error' || !response.preview_hash) {
          setPreviewState({
            status: 'error',
            error: response.message || t('failed'),
          })
          return
        }

        if (response.status === 'generating') {
          setPreviewState({ status: 'encoding', slow: false })
          await pollUntilReady(response.preview_hash)
          return
        }

        setReady(response.preview_hash)
      } catch (error) {
        if (!cancelled) {
          setPreviewState({
            status: 'error',
            error: (error as Error).message || t('failed'),
          })
        }
      }
    }

    generatePreview()

    return () => {
      cancelled = true
      if (pollTimer) clearTimeout(pollTimer)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- `t` is not referentially stable across renders
  }, [isModalOpen, apiClient, updatedData, timingOffsetMs, isDuet, retryNonce, useBackgroundImage])

  // Reset to the original audio each time a fresh preview generation starts, and
  // silence any standalone stem when the encode fails (the stop control lives in
  // the encoding block). The selected instrumental variant persists (it's the
  // reviewer's choice). While 'encoding', the stem can play standalone (below).
  useEffect(() => {
    if (previewState.status === 'generating' || previewState.status === 'error') {
      setIsInstrumental(false)
    }
  }, [previewState.status])

  // While the preview is still encoding there is no <video> to slave to — drive
  // the stem <audio> directly so the reviewer can audition backing vocals while
  // waiting. Forwards the stem's clock to the waveform playhead and applies any
  // cue (seek/resume) left by auditionInstrumental across a stem-src swap.
  const videoMounted = previewState.status === 'ready'
  useEffect(() => {
    if (videoMounted) {
      setStandalonePlaying(false)
      setStandaloneBuffering(false)
      return
    }
    const audio = instrumentalAudioRef.current
    if (!audio) return
    audio.muted = !isInstrumental
    if (!isInstrumental) {
      audio.pause()
      setStandalonePlaying(false)
      setStandaloneBuffering(false)
      return
    }
    const cue = standaloneCueRef.current
    if (cue) {
      standaloneCueRef.current = null
      if (cue.time != null) audio.currentTime = cue.time
      if (cue.play) {
        audio.play()?.catch(onPlayRejected)
        setStandalonePlaying(true)
        setStandaloneBuffering(true)
      }
    }
    const onTime = () => onTimeUpdate?.(audio.currentTime)
    const onPlay = () => setStandalonePlaying(true)
    const onStop = () => {
      setStandalonePlaying(false)
      setStandaloneBuffering(false)
    }
    // 'playing' = sound has actually started; 'waiting' = stalled for data mid-play.
    const onPlaying = () => setStandaloneBuffering(false)
    const onWaiting = () => {
      if (!audio.paused) setStandaloneBuffering(true)
    }
    const onSeeked = () => {
      if (!audio.paused && audio.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) {
        setStandaloneBuffering(false)
      }
    }
    audio.addEventListener('timeupdate', onTime)
    audio.addEventListener('play', onPlay)
    audio.addEventListener('pause', onStop)
    audio.addEventListener('ended', onStop)
    audio.addEventListener('error', onStop)
    audio.addEventListener('playing', onPlaying)
    audio.addEventListener('waiting', onWaiting)
    audio.addEventListener('seeked', onSeeked)
    return () => {
      audio.removeEventListener('timeupdate', onTime)
      audio.removeEventListener('play', onPlay)
      audio.removeEventListener('pause', onStop)
      audio.removeEventListener('ended', onStop)
      audio.removeEventListener('error', onStop)
      audio.removeEventListener('playing', onPlaying)
      audio.removeEventListener('waiting', onWaiting)
      audio.removeEventListener('seeked', onSeeked)
    }
  }, [videoMounted, isInstrumental, instrumentalUrl, onTimeUpdate, onPlayRejected])

  // Keep the overlaid instrumental audio in lock-step with the video element.
  // The video always carries the original (with-vocals) audio; when the user
  // switches to "instrumental" we mute the video and play the stem in sync so
  // the position is preserved on toggle.
  useEffect(() => {
    const video = internalVideoRef.current
    const audio = instrumentalAudioRef.current
    if (!video) return

    const instrumentalActive = () => isInstrumentalRef.current && !!audio
    // Song time for the current video position (negative during the countdown intro).
    const songTime = () => video.currentTime - introOffsetRef.current
    // Put the stem where the video is: parked at 0 during the intro (silence in the
    // video too), playing from the matching song position after it.
    const syncAudio = (forceSeek: boolean) => {
      if (!audio) return
      const target = songTime()
      if (target < 0) {
        if (!audio.paused) audio.pause()
        if (audio.currentTime !== 0) audio.currentTime = 0
        return
      }
      // A drift check mid-seek reads a stale position and would restart the seek
      // (a stall each time); wait for it to land.
      if (forceSeek || (!audio.seeking && Math.abs(audio.currentTime - target) > AUDIO_SYNC_TOLERANCE_S)) {
        audio.currentTime = target
      }
      if (!video.paused && audio.paused) audio.play()?.catch(() => {})
    }

    const applyMode = () => {
      const active = instrumentalActive()
      video.muted = active
      if (!audio) return
      audio.muted = !active
      if (active) {
        audio.playbackRate = video.playbackRate
        syncAudio(false)
      } else {
        audio.pause()
      }
    }

    const onPlay = () => {
      if (!audio || !instrumentalActive()) return
      syncAudio(true)
    }
    const onPause = () => audio?.pause()
    const onSeeked = () => {
      if (!audio) return
      if (instrumentalActive()) syncAudio(true)
      else audio.currentTime = Math.max(0, songTime())
    }
    const onRateChange = () => {
      if (audio) audio.playbackRate = video.playbackRate
    }
    const onTimeUpdateEvt = () => {
      onTimeUpdate?.(Math.max(0, songTime()))
      if (!audio || !instrumentalActive()) return
      syncAudio(false)
    }

    applyMode()
    video.addEventListener('play', onPlay)
    video.addEventListener('pause', onPause)
    video.addEventListener('seeked', onSeeked)
    video.addEventListener('ratechange', onRateChange)
    video.addEventListener('timeupdate', onTimeUpdateEvt)
    return () => {
      video.removeEventListener('play', onPlay)
      video.removeEventListener('pause', onPause)
      video.removeEventListener('seeked', onSeeked)
      video.removeEventListener('ratechange', onRateChange)
      video.removeEventListener('timeupdate', onTimeUpdateEvt)
    }
  }, [isInstrumental, previewState.status, instrumentalUrl, onTimeUpdate])

  // Allow a fresh batch of refreshes each time the modal (re)opens.
  useEffect(() => {
    if (isModalOpen) refreshCountRef.current = 0
  }, [isModalOpen])

  // The overlaid stem failed to load — most often the baked-in signed URL expired
  // during a long review session. Re-fetch freshly-signed URLs and swap them in;
  // the sync effect (keyed on instrumentalUrl) then resumes playback in-place.
  const handleInstrumentalAudioError = useCallback(() => {
    if (refreshingRef.current) return
    if (refreshCountRef.current >= MAX_URL_REFRESHES) return
    const refresh = apiClient?.refreshInstrumentalUrls
    if (!refresh) return
    refreshingRef.current = true
    refreshCountRef.current += 1
    refresh()
      .then((fresh) => {
        if (fresh && fresh.length > 0) setRefreshedOptions(fresh)
      })
      .catch(() => {})
      .finally(() => {
        refreshingRef.current = false
      })
  }, [apiClient])

  useImperativeHandle(
    ref,
    () => ({
      auditionInstrumental: (id: string, seekTime?: number) => {
        // Switch the preview to the requested stem (if it's playable) and start it.
        if ((instrumentalOptions ?? []).some((o) => o.id === id && o.audio_url)) {
          setSelectedId(id)
        }
        if (instrumentalUrl) setIsInstrumental(true)
        const seekTo =
          seekTime != null && Number.isFinite(seekTime) ? Math.max(0, seekTime) : null
        const video = internalVideoRef.current
        if (video) {
          if (seekTo != null) {
            video.currentTime = seekTo + introOffsetRef.current
            video.play()?.catch(() => {})
          }
          return
        }
        // Preview still encoding — no video yet, so drive the stem audio itself.
        const audio = instrumentalAudioRef.current
        if (!audio) return
        const wasPlaying = !audio.paused
        // A backing option with a live level plays the clean stem (+ the slaved backing).
        const nextUrl =
          (levelPreviewIds.includes(id) ? cleanOption?.audio_url : undefined) ??
          options.find((o) => o.id === id && o.audio_url)?.audio_url ?? instrumentalUrl
        if (nextUrl === instrumentalUrl) {
          if (seekTo != null) audio.currentTime = seekTo
          if (seekTo != null || wasPlaying) {
            // Buffering until 'playing' fires; if enough is already buffered that's
            // near-instant so the loading state never visibly flashes.
            if (audio.paused || audio.readyState < HTMLMediaElement.HAVE_FUTURE_DATA) {
              setStandaloneBuffering(true)
            }
            audio.play()?.catch(onPlayRejected)
            setStandalonePlaying(true)
          }
        } else {
          // The stem src is about to swap; cue the seek/resume for after commit.
          standaloneCueRef.current = {
            time: seekTo ?? (wasPlaying ? audio.currentTime : null),
            play: seekTo != null || wasPlaying,
          }
        }
      },
    }),
    [instrumentalOptions, instrumentalUrl, options, onPlayRejected, levelPreviewIds, cleanOption]
  )

  if (!apiClient) return null

  const showToggle = previewState.status === 'ready' && !!instrumentalUrl
  // While encoding, the stem can play standalone (waveform clicks) — offer a way
  // to stop it, since the video controls don't exist yet.
  const showStandaloneStop = !videoMounted && standalonePlaying && !!instrumentalUrl

  return (
    <div className="mb-4">
      {/* Hidden stem player. Mounted in every preview state (not just 'ready') so
          the instrumental can be auditioned standalone while the video encodes. */}
      {instrumentalUrl && (
        <audio
          ref={instrumentalAudioRef}
          src={instrumentalUrl}
          preload="auto"
          onError={handleInstrumentalAudioError}
        />
      )}
      {instrumentalUrl && levelPreview && (
        <audio ref={backingAudioRef} src={levelPreview.backingUrl} preload="auto" data-testid="backing-level-audio" />
      )}

      {(previewState.status === 'generating' || previewState.status === 'encoding') && (
        <div className="flex flex-col items-center justify-center p-8 text-center">
          <div className="h-8 w-8 animate-spin rounded-full border-4 border-gray-200 border-t-blue-500 mb-4" />
          <p className="text-sm">
            {previewState.status === 'generating' ? t('generating') : t('encoding')}
          </p>
          {previewState.status === 'encoding' && previewState.slow && (
            <p className="mt-2 text-sm text-gray-600">{t('startingEncoder')}</p>
          )}
          {showStandaloneStop && (
            <div className="mt-4 flex items-center justify-center gap-2">
              {standaloneBuffering ? (
                <span
                  className="flex items-center gap-1.5 text-xs text-muted-foreground"
                  data-testid="standalone-audio-loading"
                >
                  <span className="h-3 w-3 animate-spin rounded-full border-2 border-gray-300 border-t-blue-500" />
                  {t('loadingAudio', { stem: instrumentalPillLabel })}
                </span>
              ) : (
                <span className="text-xs text-muted-foreground">
                  {t('playingWhileEncoding', { stem: instrumentalPillLabel })}
                </span>
              )}
              <Button variant="outline" size="sm" onClick={() => setIsInstrumental(false)}>
                {t('stopAudio')}
              </Button>
            </div>
          )}
        </div>
      )}

      {previewState.status === 'error' && (
        <Alert variant="destructive" className="mb-4">
          <AlertDescription className="flex items-center justify-between">
            <span>{previewState.error}</span>
            <Button
              variant="ghost"
              size="sm"
              onClick={() => setRetryNonce((n) => n + 1)}
            >
              {t('retry')}
            </Button>
          </AlertDescription>
        </Alert>
      )}

      {previewState.status === 'ready' && (
        <div className="w-full">
          <video
            ref={setVideoEl}
            controls
            autoPlay
            src={previewState.videoUrl}
            // Cap the height so the audio toggle + final-output choice below stay
            // visible without scrolling; keep the aspect ratio (works for portrait too).
            className="mx-auto block h-auto max-h-[45vh] w-auto max-w-full"
          >
            {t('unsupportedBrowser')}
          </video>
        </div>
      )}

      {/* The preview is a fast sync check, not the final render — without this,
          reviewers expecting a WYSIWYG preview read the black background (and missing
          translation row) as a problem with their video. */}
      <p className="mt-2 text-center text-xs text-muted-foreground" data-testid="preview-differs-note">
        {renderedWithBackground ? t('previewWithBackgroundNote') : t('previewDiffersNote')}
        {translationLanguageName && (
          <> {t('previewNoTranslationNote', { language: translationLanguageName })}</>
        )}
      </p>

      <div className="mt-3 flex items-center justify-center gap-2" data-testid="preview-background-toggle">
        <span className="text-xs text-muted-foreground mr-1">{t('backgroundLabel')}</span>
        <div className="inline-flex rounded-md border border-border overflow-hidden">
          <button
            type="button"
            aria-pressed={!useBackgroundImage}
            onClick={() => setUseBackgroundImage(false)}
            className={`px-3 py-1 text-sm transition-colors ${
              !useBackgroundImage
                ? 'bg-primary text-primary-foreground'
                : 'bg-muted text-muted-foreground hover:bg-muted/70'
            }`}
          >
            {t('backgroundPlain')}
          </button>
          <button
            type="button"
            aria-pressed={useBackgroundImage}
            onClick={() => setUseBackgroundImage(true)}
            className={`px-3 py-1 text-sm transition-colors ${
              useBackgroundImage
                ? 'bg-primary text-primary-foreground'
                : 'bg-muted text-muted-foreground hover:bg-muted/70'
            }`}
          >
            {t('backgroundImage')}
          </button>
        </div>
      </div>

      {showToggle && (
        // Preview audio is audition only — it changes what you hear while checking
        // the preview, NOT which instrumental the final video uses. The final-output
        // choice lives in the modal's "Your karaoke video will use:" control.
        <div className="mt-3 flex items-center justify-center gap-2">
          <span className="text-xs text-muted-foreground mr-1">{t('audioLabel')}</span>
          <div className="inline-flex rounded-md border border-border overflow-hidden">
            <button
              type="button"
              onClick={() => setIsInstrumental(false)}
              className={`px-3 py-1 text-sm transition-colors ${
                !isInstrumental
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-muted text-muted-foreground hover:bg-muted/70'
              }`}
            >
              {t('audioOriginal')}
            </button>
            <button
              type="button"
              onClick={() => setIsInstrumental(true)}
              className={`px-3 py-1 text-sm transition-colors ${
                isInstrumental
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-muted text-muted-foreground hover:bg-muted/70'
              }`}
            >
              {instrumentalPillLabel}
            </button>
          </div>
        </div>
      )}
    </div>
  )
}

export default forwardRef(PreviewVideoSection)

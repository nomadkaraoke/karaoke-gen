import { useEffect, type RefObject } from 'react'

/**
 * Keep the backing-only audio within this many seconds of the clean instrumental.
 * Not tighter: Firefox lands a seeked element ~80 ms behind, so a 40 ms tolerance
 * re-seeked on every timeupdate (each seek a stall), which played back choppy.
 */
const DRIFT_TOLERANCE_S = 0.1

/**
 * Element volumes that play `clean + level * ratio * backing`. `<audio>.volume` stops at 1,
 * so when the backing must be louder than the clean track both are scaled down together.
 */
export function backingPreviewVolumes(level: number, ratio: number): { clean: number; backing: number } {
  const gain = Math.max(0, level * ratio)
  const scale = 1 / Math.max(1, gain)
  return { clean: scale, backing: Math.min(1, gain * scale) }
}

/**
 * Live preview of the backing vocals at a chosen level: `mainRef` plays the clean
 * instrumental (driven by its own player), `backingRef` plays the backing-only stem and
 * follows it (play, pause, seek, rate, mute, drift). While `enabled` is false the backing is
 * paused and the main element's volume is restored. `backingSrc` re-syncs after the backing
 * element's source changes.
 */
export function useBackingMixPreview(
  mainRef: RefObject<HTMLAudioElement | null>,
  backingRef: RefObject<HTMLAudioElement | null>,
  enabled: boolean,
  level: number,
  ratio: number,
  backingSrc?: string | null,
): void {
  // Volumes: cheap, runs on every slider move.
  useEffect(() => {
    const main = mainRef.current
    const backing = backingRef.current
    if (!main) return
    if (!enabled || !backing) {
      main.volume = 1
      return
    }
    const volumes = backingPreviewVolumes(level, ratio)
    main.volume = volumes.clean
    backing.volume = volumes.backing
  }, [mainRef, backingRef, enabled, level, ratio, backingSrc])

  // Following the main element's transport.
  useEffect(() => {
    const main = mainRef.current
    const backing = backingRef.current
    if (!enabled || !main || !backing) return

    const syncTime = () => {
      // A seek still in flight reports a stale position; seeking again would only restart it.
      if (backing.seeking) return
      if (Math.abs(backing.currentTime - main.currentTime) > DRIFT_TOLERANCE_S) {
        backing.currentTime = main.currentTime
      }
    }
    const onPlay = () => {
      syncTime()
      backing.play()?.catch(() => {})
    }
    const onPause = () => backing.pause()
    const onRate = () => { backing.playbackRate = main.playbackRate }
    const onVolume = () => { backing.muted = main.muted }

    backing.muted = main.muted
    backing.playbackRate = main.playbackRate
    syncTime()
    if (!main.paused) backing.play()?.catch(() => {})

    const listeners: Array<[string, () => void]> = [
      ['play', onPlay],
      ['playing', onPlay],
      ['pause', onPause],
      ['ended', onPause],
      ['waiting', onPause],
      ['seeked', syncTime],
      ['timeupdate', syncTime],
      ['ratechange', onRate],
      ['volumechange', onVolume],
    ]
    listeners.forEach(([event, fn]) => main.addEventListener(event, fn))
    // A main seek that landed while the backing was still seeking was skipped above; if main
    // is paused no timeupdate follows, so catch up once the backing's seek lands. Not while
    // playing: timeupdate covers that, and a seek-on-seeked chain could loop on a laggy device.
    const onBackingSeeked = () => {
      if (main.paused) syncTime()
    }
    backing.addEventListener('seeked', onBackingSeeked)
    return () => {
      listeners.forEach(([event, fn]) => main.removeEventListener(event, fn))
      backing.removeEventListener('seeked', onBackingSeeked)
      backing.pause()
    }
  }, [mainRef, backingRef, enabled, backingSrc])
}

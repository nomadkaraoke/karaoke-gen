import { renderHook } from '@testing-library/react'
import { backingPreviewVolumes, useBackingMixPreview } from '../useBackingMixPreview'

describe('backingPreviewVolumes', () => {
  it('sets the backing to level × ratio against a full-volume clean track', () => {
    expect(backingPreviewVolumes(0.7, 1.2)).toEqual({ clean: 1, backing: expect.closeTo(0.84) })
  })

  it('scales both down when the backing must be louder than the clean track', () => {
    const v = backingPreviewVolumes(1.5, 2)
    expect(v.backing).toBe(1)
    expect(v.backing / v.clean).toBeCloseTo(3)
  })

  it('silences the backing at 0', () => {
    expect(backingPreviewVolumes(0, 1.3)).toEqual({ clean: 1, backing: 0 })
  })
})

function elements() {
  const main = document.createElement('audio')
  const backing = document.createElement('audio')
  const play = jest.spyOn(backing, 'play').mockResolvedValue(undefined)
  const pause = jest.spyOn(backing, 'pause').mockImplementation(() => {})
  return { main, backing, play, pause, mainRef: { current: main }, backingRef: { current: backing } }
}

describe('useBackingMixPreview', () => {
  it('sets volumes and follows the main element', () => {
    const { main, backing, play, pause, mainRef, backingRef } = elements()
    const { rerender } = renderHook(
      ({ level }) => useBackingMixPreview(mainRef, backingRef, true, level, 0.5),
      { initialProps: { level: 1 } },
    )
    expect(main.volume).toBe(1)
    expect(backing.volume).toBeCloseTo(0.5)

    rerender({ level: 0.4 })
    expect(backing.volume).toBeCloseTo(0.2)

    main.currentTime = 12
    main.dispatchEvent(new Event('play'))
    expect(backing.currentTime).toBe(12)
    expect(play).toHaveBeenCalled()

    main.dispatchEvent(new Event('pause'))
    expect(pause).toHaveBeenCalled()

    main.muted = true
    main.dispatchEvent(new Event('volumechange'))
    expect(backing.muted).toBe(true)
  })

  it('leaves small drift alone and corrects larger drift', () => {
    const { main, backing, mainRef, backingRef } = elements()
    renderHook(() => useBackingMixPreview(mainRef, backingRef, true, 1, 1))
    main.currentTime = 5
    backing.currentTime = 5.02
    main.dispatchEvent(new Event('timeupdate'))
    expect(backing.currentTime).toBe(5.02)
    // Firefox lands a seeked element ~80 ms behind; re-seeking on that looped forever
    // (a seek every timeupdate = choppy audio), so drift that small is left alone too.
    backing.currentTime = 4.92
    main.dispatchEvent(new Event('timeupdate'))
    expect(backing.currentTime).toBe(4.92)
    backing.currentTime = 5.3
    main.dispatchEvent(new Event('timeupdate'))
    expect(backing.currentTime).toBe(5)
  })

  it('does not re-seek the backing while its previous seek is still in flight', () => {
    const { main, backing, mainRef, backingRef } = elements()
    renderHook(() => useBackingMixPreview(mainRef, backingRef, true, 1, 1))
    let seeking = true
    Object.defineProperty(backing, 'seeking', { get: () => seeking })
    main.currentTime = 20
    backing.currentTime = 10
    main.dispatchEvent(new Event('timeupdate'))
    expect(backing.currentTime).toBe(10)
    seeking = false
    main.dispatchEvent(new Event('timeupdate'))
    expect(backing.currentTime).toBe(20)
  })

  it('catches up after a skipped sync once the backing seek lands while paused', () => {
    const { main, backing, mainRef, backingRef } = elements()
    renderHook(() => useBackingMixPreview(mainRef, backingRef, true, 1, 1))
    let seeking = true
    Object.defineProperty(backing, 'seeking', { get: () => seeking })
    backing.currentTime = 10
    main.currentTime = 30
    main.dispatchEvent(new Event('seeked'))
    expect(backing.currentTime).toBe(10)
    seeking = false
    backing.dispatchEvent(new Event('seeked'))
    expect(backing.currentTime).toBe(30)
  })

  it('restores the main volume and stops following when disabled', () => {
    const { main, backing, play, pause, mainRef, backingRef } = elements()
    const { rerender } = renderHook(
      ({ enabled }) => useBackingMixPreview(mainRef, backingRef, enabled, 1.5, 2),
      { initialProps: { enabled: true } },
    )
    expect(main.volume).toBeLessThan(1)
    rerender({ enabled: false })
    expect(main.volume).toBe(1)
    expect(pause).toHaveBeenCalled()
    play.mockClear()
    main.dispatchEvent(new Event('play'))
    expect(play).not.toHaveBeenCalled()
    expect(backing.paused).toBe(true)
  })
})

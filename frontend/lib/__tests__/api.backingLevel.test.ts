/**
 * Backing vocals level in the API client: sent with the selection, and the preview info's
 * audio URLs made playable.
 */
import { api, lyricsReviewApi } from "../api"

global.fetch = jest.fn()
const ok = (body: unknown) => ({ ok: true, json: async () => body })
const sentBody = () => JSON.parse((global.fetch as jest.Mock).mock.calls[0][1].body)

describe("backing vocals level", () => {
  beforeEach(() => jest.clearAllMocks())

  it("completeReview sends the level only when given", async () => {
    ;(global.fetch as jest.Mock).mockResolvedValue(ok({ status: "success" }))
    await lyricsReviewApi.completeReview("j", { corrections: [] } as any, "with_backing", false, 0.55)
    expect(sentBody()).toMatchObject({ instrumental_selection: "with_backing", backing_vocals_level: 0.55 })

    ;(global.fetch as jest.Mock).mockClear()
    await lyricsReviewApi.completeReview("j", { corrections: [] } as any, "clean", false, null)
    expect(sentBody()).not.toHaveProperty("backing_vocals_level")
  })

  it("createCustomInstrumental sends the level with the regions", async () => {
    ;(global.fetch as jest.Mock).mockResolvedValue(ok({ status: "success" }))
    await api.createCustomInstrumental("j", [{ start_seconds: 1, end_seconds: 2 }], "reduced_backing", 1.1)
    expect(sentBody()).toEqual({
      mute_regions: [{ start_seconds: 1, end_seconds: 2 }],
      backing_source: "reduced_backing",
      backing_vocals_level: 1.1,
    })
  })

  it("getBackingMix makes relative audio paths absolute and keeps absolute ones", async () => {
    ;(global.fetch as jest.Mock).mockResolvedValue(ok({
      default_level: 0.7, max_level: 1.5, saved_level: null,
      sources: {
        with_backing: { ratio: 1.2, backing_audio_url: "/api/review/j/instrumental-audio/backing_vocals" },
        reduced_backing: { ratio: 1.1, backing_audio_url: "http://127.0.0.1:8000/dev-audio" },
      },
    }))
    const info = await lyricsReviewApi.getBackingMix("j")
    expect((global.fetch as jest.Mock).mock.calls[0][0]).toMatch(/\/api\/review\/j\/backing-mix$/)
    expect(info.sources.with_backing?.backing_audio_url).toMatch(/\/api\/review\/j\/instrumental-audio\/backing_vocals(\?token=.+)?$/)
    expect(info.sources.reduced_backing?.backing_audio_url).toBe("http://127.0.0.1:8000/dev-audio")
    expect(info.sources.with_backing?.ratio).toBe(1.2)
  })
})

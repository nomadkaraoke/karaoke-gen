import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { ReplaceReleaseDialog } from "../replace-release-dialog"
import type { ReleaseReplacementPreview } from "@/lib/api"

const mockPreview = jest.fn()
const mockReplace = jest.fn()
jest.mock("@/lib/api", () => ({
  adminApi: {
    previewReleaseReplacement: (...a: unknown[]) => mockPreview(...a),
    replaceRelease: (...a: unknown[]) => mockReplace(...a),
  },
}))

function preview(overrides: Partial<ReleaseReplacementPreview> = {}): ReleaseReplacementPreview {
  return {
    new: { job_id: "j1", brand_code: "NOMAD-1986", artist: "This Is Me Smiling", title: "So Excited to Sleep" },
    new_release_problems: [],
    candidates: [{ brand_code: "NOMAD-0165", filename: "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4" }],
    candidate_youtube_video_ids: ["OLDVIDEO001"],
    old_brand_code: "NOMAD-0165",
    old: {
      gcs: [{ name: "files/Nomad Karaoke/MP4/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4" }],
      gdrive: ["d1", "d2"],
      dropbox: ["/Tracks/NOMAD-0165 - This Is Me Smiling - So Excited to Sleep"],
      errors: [],
    },
    youtube_videos: [{
      video_id: "OLDVIDEO001", url: "https://www.youtube.com/watch?v=OLDVIDEO001", found: true,
      title: "This Is Me Smiling - So Excited to Sleep (Karaoke)", view_count: 1234, comment_count: 2,
      privacy_status: "public", published_at: "2023-06-12T02:48:59Z",
    }],
    existing_replacement: null,
    drive_fill: { mp4: "NOMAD-0165 - This Is Me Smiling - So Excited to Sleep.mp4" },
    ...overrides,
  }
}

beforeEach(() => jest.clearAllMocks())

it("lists the old copies and deletes them with the chosen YouTube action", async () => {
  mockPreview.mockResolvedValue(preview())
  mockReplace.mockResolvedValue({
    old_brand_code: "NOMAD-0165", new_brand_code: "NOMAD-1986", status: "complete",
    results: { youtube: [{ video_id: "OLDVIDEO001", status: "success", action: "unlisted" }],
      gdrive: { status: "success" }, dropbox: [], gcs: { status: "success", deleted: ["x"] } },
    manifest: { status: "success", count: 1 },
  })
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)

  expect(await screen.findByText(/2 files/)).toBeInTheDocument()
  expect(screen.getByText("Google Drive keeps NOMAD-0165 as a copy of NOMAD-1986")).toBeInTheDocument()
  expect(screen.getByText(/1,234 views/)).toBeInTheDocument()
  expect(mockPreview).toHaveBeenCalledWith("j1", null, null)

  fireEvent.click(screen.getByRole("radio", { name: /Make unlisted/ }))
  fireEvent.click(screen.getByRole("button", { name: "Delete NOMAD-0165" }))

  await waitFor(() => expect(mockReplace).toHaveBeenCalledWith("j1", "NOMAD-0165", ["OLDVIDEO001"], "unlisted"))
  expect(await screen.findByText(/NOMAD-0165 removed/)).toBeInTheDocument()
})

it("won't delete until the new version is published", async () => {
  mockPreview.mockResolvedValue(preview({ new_release_problems: ["The new version has no YouTube video yet."] }))
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)
  expect(await screen.findByText(/no YouTube video yet/)).toBeInTheDocument()
  expect(screen.getByRole("button", { name: "Delete NOMAD-0165" })).toBeDisabled()
})

it("asks for a look-up after the brand code is edited", async () => {
  mockPreview.mockResolvedValue(preview())
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)
  const input = await screen.findByLabelText("Old version")
  fireEvent.change(input, { target: { value: "NOMAD-0200" } })
  expect(screen.getByRole("button", { name: "Delete NOMAD-0165" })).toBeDisabled()

  mockPreview.mockResolvedValue(preview({ old_brand_code: "NOMAD-0200", candidates: [] }))
  fireEvent.click(screen.getByRole("button", { name: "Look up" }))
  await waitFor(() => expect(mockPreview).toHaveBeenLastCalledWith("j1", "NOMAD-0200", ["OLDVIDEO001"]))
  expect(await screen.findByRole("button", { name: "Delete NOMAD-0200" })).toBeEnabled()
})

it("shows when nothing older was found", async () => {
  mockPreview.mockResolvedValue(preview({ candidates: [], old_brand_code: null, old: null, youtube_videos: [] }))
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)
  expect(await screen.findByText(/No older release of this song was found/)).toBeInTheDocument()
  expect(screen.getByRole("button", { name: "Delete old version" })).toBeDisabled()
})

it("shows a lookup error", async () => {
  mockPreview.mockRejectedValue(new Error("Only public Nomad Karaoke releases"))
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)
  expect(await screen.findByRole("alert")).toHaveTextContent("Only public")
})

it("keeps an unchecked video unchecked after Look up", async () => {
  mockPreview.mockResolvedValue(preview())
  mockReplace.mockResolvedValue({
    old_brand_code: "NOMAD-0165", new_brand_code: "NOMAD-1986", status: "complete",
    results: { youtube: [], gdrive: { status: "success" }, dropbox: [], gcs: { status: "success" } },
    manifest: { status: "success" },
  })
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)
  fireEvent.click(await screen.findByRole("checkbox"))
  fireEvent.click(screen.getByRole("button", { name: "Look up" }))
  await waitFor(() => expect(mockPreview).toHaveBeenCalledTimes(2))
  await waitFor(() => expect(screen.getByRole("checkbox")).not.toBeChecked())
  fireEvent.click(screen.getByRole("button", { name: "Delete NOMAD-0165" }))
  await waitFor(() => expect(mockReplace).toHaveBeenCalledWith("j1", "NOMAD-0165", [], "delete"))
})

it("never pre-selects a video whose details didn't load", async () => {
  mockPreview.mockResolvedValue(preview({
    youtube_videos: [{ video_id: "OLDVIDEO001", url: "u", found: null, error: "quota" }],
  }))
  render(<ReplaceReleaseDialog jobId="j1" open onOpenChange={() => {}} />)
  expect(await screen.findByText(/Couldn't load details: quota/)).toBeInTheDocument()
  expect(screen.getByRole("checkbox")).not.toBeChecked()
  expect(screen.getByRole("checkbox")).toBeDisabled()
})

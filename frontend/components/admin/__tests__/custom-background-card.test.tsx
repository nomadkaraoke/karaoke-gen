import { render, screen, fireEvent, waitFor } from "@testing-library/react"
import { CustomBackgroundCard, backgroundEditState } from "../custom-background-card"
import type { Job } from "@/lib/api"

const mockToast = jest.fn()
jest.mock("@/hooks/use-toast", () => ({ useToast: () => ({ toast: mockToast }) }))

const mockApi = {
  getStyleUploadUrls: jest.fn(),
  uploadFileToSignedUrl: jest.fn(),
  completeStyleUploads: jest.fn(),
}
const mockAdminApi = { regenerateScreens: jest.fn() }
jest.mock("@/lib/api", () => ({
  api: {
    getStyleUploadUrls: (...a: unknown[]) => mockApi.getStyleUploadUrls(...a),
    uploadFileToSignedUrl: (...a: unknown[]) => mockApi.uploadFileToSignedUrl(...a),
    completeStyleUploads: (...a: unknown[]) => mockApi.completeStyleUploads(...a),
  },
  adminApi: { regenerateScreens: (...a: unknown[]) => mockAdminApi.regenerateScreens(...a) },
}))

function makeJob(status: string): Job {
  return {
    job_id: "a3274203",
    status,
    progress: 0,
    created_at: "2026-12-12T00:00:00Z",
    updated_at: "2026-12-12T00:00:00Z",
    style_assets: {
      intro_background: "themes/nomad/assets/title.png",
      karaoke_background: "jobs/a3274203/style/karaoke_background.jpg",
    },
  } as Job
}

function pickFile() {
  const file = new File(["img"], "xmas.jpg", { type: "image/jpeg" })
  fireEvent.change(screen.getByLabelText("Background image"), { target: { files: [file] } })
  return file
}

beforeEach(() => {
  jest.clearAllMocks()
  mockApi.getStyleUploadUrls.mockImplementation((_id: string, files: Array<{ file_type: string }>) =>
    Promise.resolve({ upload_urls: files.map((f) => ({ file_type: f.file_type, upload_url: `https://u/${f.file_type}` })) }))
  mockApi.uploadFileToSignedUrl.mockResolvedValue(undefined)
  mockApi.completeStyleUploads.mockResolvedValue({ status: "success" })
  mockAdminApi.regenerateScreens.mockResolvedValue({ worker_triggered: true })
})

describe("backgroundEditState", () => {
  it("classifies statuses", () => {
    expect(backgroundEditState("awaiting_audio_selection")).toBe("before_screens")
    expect(backgroundEditState("transcribing")).toBe("before_screens")
    expect(backgroundEditState("awaiting_review")).toBe("screens_ready")
    expect(backgroundEditState("in_review")).toBe("screens_ready")
    expect(backgroundEditState("generating_screens")).toBe("locked")
    expect(backgroundEditState("review_complete")).toBe("locked")
    expect(backgroundEditState("complete")).toBe("locked")
  })
})

describe("CustomBackgroundCard", () => {
  it("shows which backgrounds are theme defaults and which are custom", () => {
    render(<CustomBackgroundCard job={makeJob("awaiting_review")} onApplied={jest.fn()} />)
    expect(screen.getByText("Theme (title.png)")).toBeInTheDocument()
    expect(screen.getByText("Custom (karaoke_background.jpg)")).toBeInTheDocument()
  })

  it("uploads to all three slots and regenerates screens while awaiting review", async () => {
    const onApplied = jest.fn()
    render(<CustomBackgroundCard job={makeJob("awaiting_review")} onApplied={onApplied} />)
    const file = pickFile()
    fireEvent.click(screen.getByRole("button", { name: /apply to selected/i }))

    await waitFor(() => expect(onApplied).toHaveBeenCalled())
    const types = ["style_intro_background", "style_karaoke_background", "style_end_background"]
    expect(mockApi.getStyleUploadUrls).toHaveBeenCalledWith("a3274203", types.map((file_type) => ({
      filename: "xmas.jpg", content_type: "image/jpeg", file_type,
    })))
    expect(mockApi.uploadFileToSignedUrl).toHaveBeenCalledTimes(3)
    expect(mockApi.uploadFileToSignedUrl).toHaveBeenCalledWith("https://u/style_end_background", file, "image/jpeg")
    expect(mockApi.completeStyleUploads).toHaveBeenCalledWith("a3274203", types)
    expect(mockAdminApi.regenerateScreens).toHaveBeenCalledWith("a3274203")
  })

  it("skips screen regeneration when only the lyrics video background changes", async () => {
    const onApplied = jest.fn()
    render(<CustomBackgroundCard job={makeJob("in_review")} onApplied={onApplied} />)
    fireEvent.click(screen.getByRole("checkbox", { name: /title screen/i }))
    fireEvent.click(screen.getByRole("checkbox", { name: /end screen/i }))
    pickFile()
    fireEvent.click(screen.getByRole("button", { name: /apply to selected/i }))

    await waitFor(() => expect(onApplied).toHaveBeenCalled())
    expect(mockApi.completeStyleUploads).toHaveBeenCalledWith("a3274203", ["style_karaoke_background"])
    expect(mockAdminApi.regenerateScreens).not.toHaveBeenCalled()
  })

  it("does not regenerate before the screens exist", async () => {
    const onApplied = jest.fn()
    render(<CustomBackgroundCard job={makeJob("transcribing")} onApplied={onApplied} />)
    pickFile()
    fireEvent.click(screen.getByRole("button", { name: /apply to selected/i }))
    await waitFor(() => expect(onApplied).toHaveBeenCalled())
    expect(mockAdminApi.regenerateScreens).not.toHaveBeenCalled()
  })

  it("says the background was saved but screens didn't regenerate, and still refreshes the job", async () => {
    mockAdminApi.regenerateScreens.mockResolvedValue({ worker_triggered: false, error: "worker down" })
    const onApplied = jest.fn()
    render(<CustomBackgroundCard job={makeJob("awaiting_review")} onApplied={onApplied} />)
    pickFile()
    fireEvent.click(screen.getByRole("button", { name: /apply to selected/i }))
    await waitFor(() => expect(onApplied).toHaveBeenCalled())
    expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({
      title: "Background saved, screens not regenerated", variant: "destructive",
    }))
  })

  it("does not refresh or claim success when the upload itself fails", async () => {
    mockApi.completeStyleUploads.mockRejectedValue(new Error("upload broke"))
    const onApplied = jest.fn()
    render(<CustomBackgroundCard job={makeJob("awaiting_review")} onApplied={onApplied} />)
    pickFile()
    fireEvent.click(screen.getByRole("button", { name: /apply to selected/i }))
    await waitFor(() => expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({
      title: "Background not applied", description: "upload broke",
    })))
    expect(onApplied).not.toHaveBeenCalled()
    expect(mockAdminApi.regenerateScreens).not.toHaveBeenCalled()
  })

  it("has no upload control once the job is past review", () => {
    render(<CustomBackgroundCard job={makeJob("rendering_video")} onApplied={jest.fn()} />)
    expect(screen.queryByLabelText("Background image")).not.toBeInTheDocument()
    expect(screen.getByText(/this job is rendering video/i)).toBeInTheDocument()
  })
})

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"
import { JobThemeControl, themeOptionLabel } from "../job-theme-control"
import type { AdminThemeSummary, Job } from "@/lib/api"

const mockToast = jest.fn()
jest.mock("@/hooks/use-toast", () => ({ useToast: () => ({ toast: mockToast }) }))

const mockList = jest.fn()
const mockApply = jest.fn()
const mockRerender = jest.fn()
jest.mock("@/lib/api", () => ({
  adminThemesApi: {
    list: (...a: unknown[]) => mockList(...a),
    applyToJob: (...a: unknown[]) => mockApply(...a),
  },
  adminApi: { rerenderJob: (...a: unknown[]) => mockRerender(...a) },
}))

const THEMES: AdminThemeSummary[] = [
  { id: "nomad", name: "Nomad Karaoke", description: "", is_default: true, published: true },
  { id: "xmas", name: "Christmas", description: "", is_default: false, published: false },
  { id: "randy-vild", name: "Randy Vild", description: "", is_default: false, published: false, tenant_name: "Randy Vild" },
]

function job(status: string, theme_id = "nomad"): Job {
  return { job_id: "a3274203", status, theme_id, progress: 0, created_at: "", updated_at: "" } as Job
}

beforeEach(() => {
  jest.clearAllMocks()
  mockList.mockResolvedValue(THEMES)
})

it("labels unpublished and portal themes", () => {
  expect(THEMES.map(themeOptionLabel)).toEqual([
    "Nomad Karaoke", "Christmas (unpublished)", "Randy Vild (Randy Vild portal)",
  ])
})

it("lists every theme and applies the chosen one", async () => {
  const onApplied = jest.fn()
  mockApply.mockResolvedValue({ outcome: "regenerate_screens", message: "Title and end screens are being regenerated.",
    screens_regenerating: true, needs_rerender: false })
  render(<JobThemeControl job={job("awaiting_review")} onApplied={onApplied} />)
  const select = await screen.findByLabelText("Theme")
  await waitFor(() => expect(select).not.toBeDisabled())
  // The current theme can be reapplied (to pick up edits made since)
  expect(screen.getByTestId("apply-theme")).toHaveTextContent("Reapply")

  fireEvent.change(select, { target: { value: "xmas" } })
  expect(screen.getByTestId("apply-theme")).toHaveTextContent("Apply")
  await act(async () => { fireEvent.click(screen.getByTestId("apply-theme")) })
  expect(mockApply).toHaveBeenCalledWith("a3274203", "xmas")
  expect(onApplied).toHaveBeenCalled()
  expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({ title: "Theme applied" }))
  expect(screen.queryByText("Re-render with the new theme?")).toBeNull()
})

it("offers a re-render for a finished job, without emailing by default", async () => {
  mockApply.mockResolvedValue({ outcome: "needs_rerender", message: "Theme applied.", screens_regenerating: false,
    needs_rerender: true })
  mockRerender.mockResolvedValue({})
  const onApplied = jest.fn()
  render(<JobThemeControl job={job("complete")} onApplied={onApplied} />)
  const select = await screen.findByLabelText("Theme")
  await waitFor(() => expect(select).not.toBeDisabled())
  fireEvent.change(select, { target: { value: "xmas" } })
  await act(async () => { fireEvent.click(screen.getByTestId("apply-theme")) })
  expect(await screen.findByText("Re-render with the new theme?")).toBeInTheDocument()
  // The job isn't reloaded while the dialog is open (the reload unmounts this control)
  expect(onApplied).not.toHaveBeenCalled()
  await act(async () => { fireEvent.click(screen.getByTestId("confirm-theme-rerender")) })
  expect(mockRerender).toHaveBeenCalledWith("a3274203", false)
  expect(onApplied).toHaveBeenCalledTimes(1)
})

it("reapplies the current theme, and 'Not now' still reloads the job", async () => {
  const onApplied = jest.fn()
  mockApply.mockResolvedValue({ outcome: "needs_rerender", message: "Re-render the job to update its videos.",
    screens_regenerating: false, needs_rerender: true })
  render(<JobThemeControl job={job("complete", "xmas")} onApplied={onApplied} />)
  const select = await screen.findByLabelText("Theme")
  await waitFor(() => expect(select).not.toBeDisabled())
  await act(async () => { fireEvent.click(screen.getByTestId("apply-theme")) })
  expect(mockApply).toHaveBeenCalledWith("a3274203", "xmas")
  await screen.findByText("Re-render with the new theme?")
  fireEvent.click(screen.getByRole("button", { name: "Not now" }))
  expect(onApplied).toHaveBeenCalledTimes(1)
  expect(mockRerender).not.toHaveBeenCalled()
})

it("reports an apply failure", async () => {
  mockApply.mockRejectedValue(new Error("The theme can't be changed while the job is encoding."))
  render(<JobThemeControl job={job("encoding")} onApplied={jest.fn()} />)
  const select = await screen.findByLabelText("Theme")
  await waitFor(() => expect(select).not.toBeDisabled())
  fireEvent.change(select, { target: { value: "xmas" } })
  await act(async () => { fireEvent.click(screen.getByTestId("apply-theme")) })
  expect(mockToast).toHaveBeenCalledWith(expect.objectContaining({
    title: "Couldn't apply the theme", variant: "destructive",
  }))
})

it("keeps an unknown current theme selectable", async () => {
  render(<JobThemeControl job={job("complete", "old-theme")} onApplied={jest.fn()} />)
  const select = await screen.findByLabelText("Theme") as HTMLSelectElement
  await waitFor(() => expect(select).not.toBeDisabled())
  expect(select.value).toBe("old-theme")
  expect(screen.queryByTestId("apply-theme")).toBeNull() // nothing to reapply
})

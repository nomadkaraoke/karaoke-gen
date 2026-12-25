/**
 * @jest-environment jsdom
 *
 * A refund can leave the credit balance below zero. New videos are then refused
 * with a 402 (`error: "negative_credit_balance"`), and every place that can hit
 * it explains why and offers to buy credits.
 */
import React from "react"
import { fireEvent, render, screen, waitFor } from "@testing-library/react"
import { ApiError } from "@/lib/api-error"
import { negativeBalanceFromError } from "@/lib/credit-errors"
import { formatRefunds } from "@/lib/admin-refunds"
import { api } from "@/lib/api"
import { GuidedJobFlow } from "@/components/job/GuidedJobFlow"
import { JobActions } from "@/components/job/JobActions"
import { StalledDownloadNotice } from "@/components/job/StalledDownloadNotice"
import { BulkMode } from "@/components/job/bulk/BulkMode"
import { AudioSearchDialog } from "@/components/audio-search/AudioSearchDialog"

let mockUser: { email: string; role: string; credits: number }
jest.mock("@/lib/auth", () => ({
  useAuth: Object.assign(() => ({ user: mockUser, fetchUser: jest.fn() }), {
    getState: () => ({ user: mockUser }),
  }),
}))
jest.mock("@/lib/tenant", () => ({ useTenant: () => ({ features: {} }) }))
jest.mock("@/components/credits/BuyCreditsDialog", () => ({
  BuyCreditsDialog: ({ open }: { open: boolean }) => (open ? <div data-testid="buy-credits-dialog" /> : null),
}))

const refused = () =>
  new ApiError("refused", 402, { error: "negative_credit_balance", credits_available: -1, credits_required: 1 })

async function expectNoticeWithBuyButton() {
  const notice = await screen.findByTestId("negative-balance-notice")
  expect(notice).toHaveTextContent(/below zero \(-1\) because a purchase was refunded/)
  expect(notice).toHaveTextContent(/1 or more/)
  fireEvent.click(screen.getAllByRole("button", { name: "Buy Credits" })[0])
  expect(screen.getByTestId("buy-credits-dialog")).toBeInTheDocument()
}

beforeEach(() => {
  jest.restoreAllMocks()
  localStorage.clear()
  mockUser = { email: "u@example.com", role: "user", credits: 1 }
})

describe("negativeBalanceFromError", () => {
  it("reads the balance only from the negative-balance 402", () => {
    expect(negativeBalanceFromError(refused())).toBe(-1)
    expect(negativeBalanceFromError(new ApiError("x", 402, { error: "insufficient_credits", credits_available: 0 }))).toBeNull()
    expect(negativeBalanceFromError(new ApiError("x", 500, { error: "negative_credit_balance" }))).toBeNull()
    expect(negativeBalanceFromError(new Error("x"))).toBeNull()
  })
})

describe("create flow", () => {
  it("explains a negative balance up front and blocks the form", async () => {
    mockUser.credits = -1
    render(<GuidedJobFlow onJobCreated={jest.fn()} />)
    expect(screen.queryByText(/no credits remaining/i)).not.toBeInTheDocument()
    fireEvent.change(screen.getByTestId("guided-artist-input"), { target: { value: "A" } })
    fireEvent.change(screen.getByTestId("guided-title-input"), { target: { value: "T" } })
    expect(screen.getByRole("button", { name: /choose audio/i })).toBeDisabled()
    await expectNoticeWithBuyButton()
  })

  it("keeps the usual warning at exactly 0", () => {
    mockUser.credits = 0
    render(<GuidedJobFlow onJobCreated={jest.fn()} />)
    expect(screen.getByText(/no credits remaining/i)).toBeInTheDocument()
    expect(screen.queryByTestId("negative-balance-notice")).not.toBeInTheDocument()
  })

  it("does not warn an admin", () => {
    mockUser = { ...mockUser, role: "admin", credits: -1 }
    render(<GuidedJobFlow onJobCreated={jest.fn()} />)
    expect(screen.queryByTestId("negative-balance-notice")).not.toBeInTheDocument()
  })

  it("explains it in bulk mode", async () => {
    mockUser.credits = -1
    render(<BulkMode />)
    await expectNoticeWithBuyButton()
  })
})

describe("starting an existing job", () => {
  it("choosing audio", async () => {
    jest.spyOn(api, "getAudioSearchResults").mockResolvedValue({
      status: "success", job_id: "j1", total_results: 1, artist: "A", title: "T",
      results: [{ index: 0, title: "T", artist: "A", provider: "RED", is_lossless: true, seeders: 30, target_file: "T.flac", quality_data: {} }],
    } as any)
    jest.spyOn(api, "selectAudioResult").mockRejectedValue(refused())
    render(<AudioSearchDialog jobId="j1" open onClose={jest.fn()} onSelect={jest.fn()} />)
    fireEvent.click((await screen.findAllByRole("button", { name: /^select$/i }))[0])
    await expectNoticeWithBuyButton()
  })

  it("retrying a failed job", async () => {
    jest.spyOn(api, "retryJob").mockRejectedValue(refused())
    render(<JobActions job={{ job_id: "j1", status: "failed" } as any} onRefresh={jest.fn()} />)
    fireEvent.click(screen.getByRole("button", { name: /retry/i }))
    await expectNoticeWithBuyButton()
  })

  it("retrying a stalled download", async () => {
    jest.spyOn(api, "retryJob").mockRejectedValue(refused())
    render(<StalledDownloadNotice job={{ job_id: "j1", status: "failed" } as any} onRefresh={jest.fn()} onChooseAudio={jest.fn()} />)
    fireEvent.click(screen.getByRole("button", { name: /keep trying/i }))
    await waitFor(() => expect(api.retryJob).toHaveBeenCalled())
    await expectNoticeWithBuyButton()
  })
})

describe("formatRefunds (admin)", () => {
  it("shows purchases and credits refunded, or nothing", () => {
    expect(formatRefunds({ refund_count: 2, refunded_credits: 6 })).toBe("2 (6 credits)")
    expect(formatRefunds({ refund_count: 1, refunded_credits: 1 })).toBe("1 (1 credit)")
    expect(formatRefunds({ refund_count: 0 })).toBeNull()
  })
})

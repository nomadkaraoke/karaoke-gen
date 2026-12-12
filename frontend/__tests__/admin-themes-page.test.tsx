/**
 * @jest-environment jsdom
 *
 * Admin Themes page: lists every theme, publishes/unpublishes, creates a theme
 * (copy of another) and opens the editor on it. The editor dialog is stubbed.
 */
import React from "react"
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react"

const list = jest.fn()
const create = jest.fn()
const update = jest.fn()
const editorApi = jest.fn((id: string) => ({ id }))
const toast = jest.fn()

jest.mock("@/lib/api", () => ({
  adminThemesApi: {
    list: (...a: unknown[]) => list(...a),
    create: (...a: unknown[]) => create(...a),
    update: (...a: unknown[]) => update(...a),
    editorApi: (id: string) => editorApi(id),
  },
}))
jest.mock("@/hooks/use-toast", () => ({ useToast: () => ({ toast }) }))
jest.mock("@/components/tenant-theme/TenantThemeEditorDialog", () => ({
  TenantThemeEditorDialog: (props: { title: string; api: { id: string }; onClose: () => void }) => (
    <div data-testid="editor">
      {props.title} [{props.api.id}]
      <button onClick={props.onClose}>close editor</button>
    </div>
  ),
}))

import AdminThemesPage from "@/app/admin/themes/page"

const THEMES = [
  { id: "nomad", name: "Nomad Karaoke", description: "Gold", is_default: true, published: true, thumbnail_url: "https://t/n.png" },
  { id: "default", name: "Classic", description: "", is_default: false, published: false },
  { id: "randy-vild", name: "Randy Vild", description: "", is_default: false, published: false, tenant_name: "Randy Vild" },
]

beforeEach(() => {
  jest.clearAllMocks()
  list.mockResolvedValue(THEMES)
})

it("lists themes with who can use them", async () => {
  render(<AdminThemesPage />)
  expect(await screen.findByText("Nomad Karaoke")).toBeInTheDocument()
  expect(screen.getByText("Randy Vild portal only")).toBeInTheDocument()
  expect(screen.queryByTestId("publish-randy-vild")).toBeNull() // portal themes can't be published
  expect(screen.getByTestId("publish-nomad")).toBeDisabled() // the default stays published
  expect(screen.getByTestId("publish-default")).not.toBeDisabled()
})

it("publishes a theme", async () => {
  update.mockResolvedValue({ ...THEMES[1], published: true })
  render(<AdminThemesPage />)
  await screen.findByText("Classic")
  await act(async () => { fireEvent.click(screen.getByTestId("publish-default")) })
  expect(update).toHaveBeenCalledWith("default", { published: true })
  await waitFor(() => expect(screen.getByTestId("publish-default")).toHaveAttribute("data-state", "checked"))
})

it("creates a theme as a copy and opens the editor on it", async () => {
  create.mockResolvedValue({ theme_id: "christmas" })
  render(<AdminThemesPage />)
  await screen.findByText("Classic")
  fireEvent.click(screen.getByTestId("new-theme"))
  fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Christmas" } })
  expect(screen.getByLabelText("Copy from")).toHaveValue("nomad")
  await act(async () => { fireEvent.click(screen.getByTestId("create-theme")) })
  expect(create).toHaveBeenCalledWith({ name: "Christmas", description: "", source_theme_id: "nomad" })
  expect(await screen.findByTestId("editor")).toHaveTextContent("[christmas]")
})

it("duplicate pre-fills the copy and edit opens the editor", async () => {
  render(<AdminThemesPage />)
  await screen.findByText("Classic")
  fireEvent.click(screen.getByTestId("duplicate-randy-vild"))
  expect(screen.getByLabelText("Name")).toHaveValue("Randy Vild copy")
  expect(screen.getByLabelText("Copy from")).toHaveValue("randy-vild")
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }))

  fireEvent.click(screen.getByTestId("edit-default"))
  expect(screen.getByTestId("editor")).toHaveTextContent("Edit theme: Classic [default]")
  fireEvent.click(screen.getByText("close editor"))
  expect(screen.queryByTestId("editor")).toBeNull()
})

it("a list reload that started before a publish can't undo it", async () => {
  let resolveSlowList: (v: unknown) => void = () => {}
  render(<AdminThemesPage />)
  await screen.findByText("Classic")
  // A reload starts (slow), then a publish completes, then the stale reload lands.
  list.mockImplementationOnce(() => new Promise((r) => { resolveSlowList = r }))
  fireEvent.click(screen.getByLabelText("Reload themes"))
  update.mockResolvedValue({ ...THEMES[1], published: true })
  await act(async () => { fireEvent.click(screen.getByTestId("publish-default")) })
  // The fresh reload it triggers has the new state (and any new rows).
  list.mockResolvedValue([...THEMES.slice(0, 1), { ...THEMES[1], published: true }, THEMES[2],
    { id: "xmas", name: "Christmas", description: "", is_default: false, published: false }])
  await act(async () => { resolveSlowList(THEMES) })
  expect(screen.getByTestId("publish-default")).toHaveAttribute("data-state", "checked")
  expect(await screen.findByText("Christmas")).toBeInTheDocument()
})

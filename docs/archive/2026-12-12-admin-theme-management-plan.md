# Plan: admin theme management (create / edit / preview / publish / apply)

Handoff: workspace `docs/archive/2026-12-12-admin-theme-management-handoff.md` (Andrew's verbatim
request is the spec). Branch `feat/sess-20261212-1217-admin-theme-management`.

## Decisions (Andrew, 2026-12-12)

| Question | Decision |
|---|---|
| Tenant themes in admin | Listed in /admin/themes tagged with the tenant, editable there, applicable to any job by admin. Never publishable. |
| Customer colour overrides on an admin theme change | Dropped: the job gets exactly the chosen theme (overrides stay on the job record, unapplied). |
| Delete | No delete. Unpublish only. |
| Apply flow | Auto by status: before review = apply; awaiting/in review = apply + regenerate screens; complete = apply, then "Re-render now?" (existing admin re-render, notify option). |
| Vocal Star / Singa | Tenant themes, so unpublished too. |
| Public picker | **Only `nomad`** for now (Andrew: "the only theme available to general public users should be the nomad theme for now"). The registry's `default` ("Classic") becomes unpublished; it stays in the admin list. |

## Data model

`ThemeMetadata` (registry `themes/_metadata.json`) gains:
- `published: bool = False`
- `tenant_id: Optional[str] = None` (the portal that owns the theme; set = never publishable)
- `updated_at: Optional[datetime]`

Missing `published` in the stored registry is read as **false**, so the registry must be migrated
before deploy or the public picker goes empty. Migration (after deploy, via the admin PATCH
endpoint): `nomad` → `published: true`; `default` stays unpublished; `vocalstar`, `singa`,
`randy-vild` → `tenant_id` = same id. To avoid a deploy-order hazard, `ThemeService` treats a
registry with **no entry carrying `published`** (legacy) as "only the `is_default` theme is
published" (= `nomad`), so the deploy itself is safe and the migration just makes it explicit. Tenant creation (`tenant_admin_service._register_theme_metadata`) writes
`tenant_id` + `published: false` going forward.

## Backend

1. **`ThemeService`**: `list_themes(include_unpublished=False)`; `ThemeSummary` gains `published`,
   `tenant_id`, `updated_at` (admin list uses them). `is_published(theme_id)`.
   `register_theme / update_theme_metadata` (read-modify-write of the registry + cache invalidate).
2. **Refactor `tenant_theme_service`** so the work functions take a `theme_id`
   (`get_theme_for_editor_by_id`, `store_uploaded_asset(theme_id, ...)`,
   `prepare_preview_styles(theme_id, ...)`, `save_theme_style(theme_id, ...)`); the tenant wrappers
   keep their names/behaviour and call through with `_editable_theme_id(config)`.
   `save_theme_style` writes assets + style_params directly (not via `update_tenant`), bumps
   registry `updated_at`, and invalidates caches.
3. **Preview images on save**: after an admin save, render the title card with
   `render_theme_preview` and store `preview.png` + `preview_thumbnail.png` (best effort: a failed
   render logs a warning, doesn't fail the save) so pickers show the new look.
4. **Admin router `/api/admin/themes`** (`require_admin`), new file `backend/api/routes/admin_themes.py`:
   - `GET ""` → all themes (summaries incl. unpublished, tenant, updated_at)
   - `POST ""` `{name, description, source_theme_id="nomad"}` → slug id from name (unique,
     `[a-z0-9-]`), copy source `style_params.json` + `assets/` + youtube description, register
     unpublished, render preview
   - `GET /{id}` → editor payload (same shape as tenant `ThemeResponse` + metadata)
   - `PATCH /{id}` `{name?, description?, published?}` → refuses `published=true` for tenant themes
   - `POST /{id}/assets`, `POST /{id}/preview`, `PUT /{id}` (save) — same bodies as tenant routes.
     Shared request models / upload reading / preview semaphore move to a small helper module used
     by both routers.
   - Save on a tenant theme also runs the tenant follow-up (`refresh_inflight_jobs`), same as a
     portal save.
5. **Apply to job**: `POST /api/admin/jobs/{id}/theme` `{theme_id}` →
   `snapshot_theme_update(job, theme_id, keep_color_overrides=False)`; then by status:
   - awaiting/in review → regenerate screens (reuse the regenerate-screens logic, factored into a
     callable) ; response `screens_regenerating: true`
   - complete → response `needs_rerender: true` (UI asks, then calls existing `/rerender`)
   - other in-flight statuses before screens → snapshot only; past screen generation but not
     reviewable → mark `THEME_SCREENS_STALE_KEY` like `refresh_inflight_jobs` does.
   Drop `theme_id` from `EDITABLE_JOB_FIELDS` (it silently did nothing useful).
6. **Server-side guard at job creation**: `_require_theme_exists` also rejects an **unpublished**
   theme unless it is the request tenant's own theme (`locked_theme`/`theme_id`/tenant id) or the
   caller is admin. Default theme fallback is always allowed.

## Frontend

1. **Editor reuse**: `TenantThemeEditorDialog` takes an optional `api` prop (interface
   `ThemeEditorApi {get, uploadAsset, preview, save, outdatedJobs?, rerenderOutdated?}`) and a
   `title`; default = `tenantThemeApi` (portal behaviour unchanged). Admin passes
   `adminThemesApi.editorApi(themeId)`. Re-render-outdated UI only shows when the api provides it.
2. **`/admin/themes` page** + sidebar entry: table/grid of themes with thumbnail, name, id,
   Published / Unpublished / tenant label, updated date; actions: Edit (opens dialog), Duplicate,
   Publish/Unpublish switch (disabled for tenant themes), "New theme" (name + description + base
   theme select). Admin-only English UI (no translations).
3. **Admin job page**: THEME row becomes a `Select` of all themes (unpublished/tenant ones labelled)
   + Apply button → calls apply endpoint; toast on result; for complete jobs a confirm dialog
   "Re-render with the new theme?" with a "Email the customer when done" checkbox → `/rerender`.
4. **Customer `ThemeSelector`**: unchanged code; the public list now only has published themes.

## Tests

- Backend unit: registry parsing (legacy → published rule), list filtering, admin routes
  (auth, create/duplicate, slug collisions, publish refusal for tenant themes, save → preview
  image written, cache invalidation), apply endpoint per status (snapshot w/o colour overrides,
  regenerate triggered, needs_rerender), `theme_id` no longer PATCHable, job-creation guard
  (unpublished rejected for consumer, allowed for owning tenant and admin), tenant theme routes
  still green after refactor.
- Frontend Jest: dialog with injected api; admin themes page; job-page theme select/apply.
- Playwright (mocked API) for /admin/themes create → edit → publish, and job apply.
- Production E2E spec (`e2e/production/admin-themes.spec.ts`): admin lists themes, opens the editor
  on a theme and renders a preview (read-only: no saves in prod).
- Fix the 13 local `test_theme_preview_service.py` ffmpeg-escaping failures if cheap.

## Rollout

Version bump (minor). After deploy: run the registry migration (needs a GCS write: via the new
admin PATCH endpoint for each theme, which needs only the admin token), verify
`GET /api/themes` returns `nomad` only, then create the Christmas theme as the first
real use.

## As built (2026-12-12)

- No `tenant_id` field in the registry: a theme is a portal's own when a tenant config's effective
  theme id equals the tenant id (`admin_theme_service.tenant_theme_owners`), the same rule as the
  portal editor's `_editable_theme_id`.
- No separate migration: a registry with no `published` keys publishes only its `is_default`
  theme (= `nomad`); the first admin registry write (create / save / PATCH) stores explicit flags.
- Apply-to-job regenerates screens server-side (`_regenerate_screens_for`, factored out of
  `/regenerate-screens`) rather than the browser chaining calls.
- The local ffmpeg-escaping theory for the 13 failing `test_theme_preview_service.py` tests was
  wrong: Homebrew ffmpeg 9.x has no libass at all (documented in TESTING.md). The fake workers
  now set `audio_progress`/`lyrics_progress` `*_complete` like the real ones, so admin
  regenerate-screens works on the local stack.
- E2E: `frontend/e2e/local-stack/admin-themes.spec.ts` (create → edit → save → publish →
  unpublish → apply to a job in review) and a read-only production spec
  `frontend/e2e/production/admin-themes.spec.ts` (public list has no portal themes; admin list +
  editor preview, nothing saved).
- Review fixes: every registry write (`theme_service.update_registry`, also used by tenant
  create/delete) is a generation-checked read-modify-write that retries on a concurrent change and
  never writes after a failed read; a legacy registry's implied `published` flags are written out
  before any change. Applying a theme clears the job's `color_overrides` (kept in
  `state_data.dropped_color_overrides`) so later re-snapshots can't restore them. If screens can't
  be regenerated right away, `theme_screens_stale` is set so the render regenerates them.
  Failed/cancelled jobs just take the snapshot (a restart uses it). `translation-preview` is a
  reserved theme id.

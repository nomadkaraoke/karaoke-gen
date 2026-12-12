/**
 * Job Status Display Utilities
 *
 * Maps backend job statuses to user-friendly step-based progress indicators.
 * The 10-step system simplifies 28+ backend statuses for better user comprehension.
 */

import type { Job } from "./api";

/**
 * Returns true if a Cloud Run Job auto-retry is currently expected for this job.
 *
 * Backed by `state_data.cloud_run_retry_pending.expires_at` written by the
 * audio-download worker when it fails on a non-final task attempt. Used to
 * show "Retrying automatically..." instead of a Retry button so users don't
 * race the system by clicking Retry during the auto-retry window.
 */
export function isAutoRetryPending(job: Pick<Job, 'state_data'>): boolean {
  const pending = job.state_data?.cloud_run_retry_pending as
    | { expires_at?: string }
    | undefined;
  if (!pending?.expires_at) return false;
  const expiresAt = Date.parse(pending.expires_at);
  if (Number.isNaN(expiresAt)) return false;
  return expiresAt > Date.now();
}

/**
 * Returns true when a job is stuck waiting for GCE encoding-worker capacity.
 *
 * The canonical signal is the `render_pending_capacity` status (parked, auto-
 * retried every 5 min). During the retry cycle the status briefly flips to
 * `review_complete`/`rendering_video` while an attempt is in flight, so we also
 * treat those as "waiting" when the persistent `state_data.render_pending_capacity`
 * breadcrumb (attempt_count >= 1) is present. Scoped to the render step so the
 * lingering breadcrumb never shows the note after the render succeeds and the
 * job moves on to encoding/packaging/complete.
 */
export function isWaitingForEncodingCapacity(job: Pick<Job, 'status' | 'state_data'>): boolean {
  const status = job.status?.toLowerCase() || "";
  if (status === "render_pending_capacity") return true;
  if (status === "review_complete" || status === "rendering_video") {
    const meta = job.state_data?.render_pending_capacity as
      | { attempt_count?: number }
      | undefined;
    return !!meta && Number(meta.attempt_count ?? 0) >= 1;
  }
  return false;
}

/**
 * Returns true while a private -> public visibility change is re-rendering and
 * republishing the track. Backed by `state_data.visibility_change_in_progress`,
 * set synchronously when the change starts and cleared when the job completes.
 * The track's outputs (finals, distribution links) are deleted for the duration,
 * so download buttons must be suppressed and the user told to wait (~15-30 min).
 */
export function isVisibilityChangeInProgress(job: Pick<Job, 'state_data'>): boolean {
  return !!job.state_data?.visibility_change_in_progress;
}

/**
 * Returns true while a "Regenerate video" run (storage retention) is rebuilding
 * the track's archived files. Backed by `state_data.regenerate`, set when the
 * regenerate starts and cleared when the job completes again.
 */
export function isRegenerating(job: Pick<Job, 'state_data' | 'status'>): boolean {
  return !!job.state_data?.regenerate && job.status !== "complete";
}

/**
 * True when a finished track's big video files were archived by storage
 * retention (or are otherwise missing) and can be rebuilt with "Regenerate video".
 * The 720p video and CDG/TXT packages are always kept.
 */
export function canRegenerate(job: Job): boolean {
  if (job.status !== "complete") return false;
  if (job.outputs_deleted_at || job.finalise_only || job.prep_only) return false;
  if (job.state_data?.visibility_change_in_progress) return false;
  if (job.renders_purged_at) return true;
  const finals = job.file_urls?.finals;
  // Only offer it for tracks that were actually made (have a 720p or a package)
  // but are missing the 4K file.
  const madeOnce = !!(finals?.lossy_720p_mp4 || job.file_urls?.packages?.cdg_zip);
  return madeOnce && !finals?.lossy_4k_mp4;
}

export interface JobStep {
  step: number;
  total: number;
  /** Translation key(s) from the "jobStatus" namespace. May contain " + " for combined parallel status labels. */
  label: string;
  isBlocking: boolean;
  color: string;
}

/**
 * Status-to-step mapping configuration.
 *
 * Steps are organized as:
 * 1. Setup
 * 2. Audio Search (optional)
 * 3. Download
 * 4. Processing (Audio + Lyrics in parallel)
 * 5. Screen Generation
 * 6. Lyrics Review (BLOCKING)
 * 7. Video Rendering
 * 8. Instrumental Selection (BLOCKING)
 * 9. Final Encoding
 * 10. Distribution / Complete
 */
export const STATUS_CONFIG: Record<
  string,
  { step: number; label: string; isBlocking: boolean; color: string }
> = {
  // Step 1: Setup
  pending: { step: 1, label: "settingUp", isBlocking: false, color: "text-muted-foreground" },

  // Step 2: Audio Search (optional path)
  searching_audio: { step: 2, label: "searchingForAudio", isBlocking: false, color: "text-blue-400" },
  awaiting_audio_selection: { step: 2, label: "selectAudioSource", isBlocking: true, color: "text-amber-400" },

  // Step 3: Download
  downloading_audio: { step: 3, label: "downloadingAudio", isBlocking: false, color: "text-blue-400" },
  // Transient torrent-download issue (rare track / few seeders / tracker blip);
  // auto-retried for up to 24h by the recover-stuck cron. Not blocking — no user action.
  download_pending_retry: { step: 3, label: "findingAudioSources", isBlocking: false, color: "text-amber-400" },
  downloading: { step: 3, label: "downloading", isBlocking: false, color: "text-blue-400" },

  // Step 3.5: Audio Editing (optional, BLOCKING)
  awaiting_audio_edit: { step: 3, label: "editAudio", isBlocking: true, color: "text-amber-400" },
  in_audio_edit: { step: 3, label: "editingAudio", isBlocking: true, color: "text-blue-400" },
  audio_edit_complete: { step: 3, label: "audioEdited", isBlocking: false, color: "text-teal-400" },

  // Step 3.5: Duration Pricing Confirmation (BLOCKING - user must confirm cost before heavy work)
  awaiting_duration_confirm: { step: 3, label: "confirmDurationCost", isBlocking: true, color: "text-amber-400" },

  // Step 4: Parallel Processing (Audio + Lyrics)
  separating_stage1: { step: 4, label: "separatingAudio1", isBlocking: false, color: "text-purple-400" },
  separating_stage2: { step: 4, label: "separatingAudio2", isBlocking: false, color: "text-purple-400" },
  audio_complete: { step: 4, label: "audioReadyProcessingLyrics", isBlocking: false, color: "text-purple-400" },
  transcribing: { step: 4, label: "transcribingLyrics", isBlocking: false, color: "text-blue-400" },
  correcting: { step: 4, label: "correctingLyrics", isBlocking: false, color: "text-blue-400" },
  lyrics_complete: { step: 4, label: "lyricsReadyProcessingAudio", isBlocking: false, color: "text-teal-400" },

  // Step 5: Screen Generation
  generating_screens: { step: 5, label: "generatingScreens", isBlocking: false, color: "text-cyan-400" },
  applying_padding: { step: 5, label: "syncingCountdown", isBlocking: false, color: "text-cyan-400" },

  // Step 6: Review (BLOCKING - requires user action)
  awaiting_review: { step: 6, label: "reviewLyrics", isBlocking: true, color: "text-amber-400" },
  in_review: { step: 6, label: "inReview", isBlocking: true, color: "text-blue-400" },

  // Step 7: Video Rendering
  review_complete: { step: 7, label: "startingRender", isBlocking: false, color: "text-teal-400" },
  rendering_video: { step: 7, label: "renderingVideo", isBlocking: false, color: "text-indigo-400" },
  // Parked waiting for GCE encoding capacity (or re-parked after a mid-render
  // stall); auto-retried by the scheduler. Not blocking — no user action.
  render_pending_capacity: { step: 7, label: "waitingForCapacity", isBlocking: false, color: "text-amber-400" },

  // Step 8: Instrumental Selection (BLOCKING - requires user action)
  awaiting_instrumental_selection: { step: 8, label: "selectInstrumental", isBlocking: true, color: "text-amber-400" },

  // Step 9: Final Encoding
  instrumental_selected: { step: 9, label: "startingFinalEncode", isBlocking: false, color: "text-pink-400" },
  generating_video: { step: 9, label: "generatingFinalVideo", isBlocking: false, color: "text-violet-400" },
  encoding: { step: 9, label: "encodingVideo", isBlocking: false, color: "text-violet-400" },
  packaging: { step: 9, label: "packagingFiles", isBlocking: false, color: "text-violet-400" },

  // Step 10: Distribution / Complete
  uploading: { step: 10, label: "uploading", isBlocking: false, color: "text-green-400" },
  notifying: { step: 10, label: "sendingNotifications", isBlocking: false, color: "text-green-400" },
  complete: { step: 10, label: "complete", isBlocking: false, color: "text-green-400" },
  prep_complete: { step: 10, label: "prepComplete", isBlocking: false, color: "text-green-400" },

  // Terminal states (no step progression)
  failed: { step: 0, label: "failed", isBlocking: false, color: "text-red-400" },
  cancelled: { step: 0, label: "cancelled", isBlocking: false, color: "text-muted-foreground" },
};

const TOTAL_STEPS = 10;

/**
 * Check if parallel workers (audio/lyrics) are actively running.
 * This is indicated by state_data containing audio_progress or lyrics_progress.
 */
function isParallelProcessingActive(job: Job): boolean {
  if (!job.state_data) return false;

  const audioProgress = job.state_data.audio_progress as { stage?: string } | undefined;
  const lyricsProgress = job.state_data.lyrics_progress as { stage?: string } | undefined;

  // Workers are active if we have progress data with a stage
  return !!(audioProgress?.stage || lyricsProgress?.stage);
}

/**
 * Get the step information for a job based on its status.
 *
 * @param job - The job object with status and optional state_data
 * @returns Step information including step number, label, and display properties
 */
export function getJobStep(job: Job): JobStep {
  const status = job.status?.toLowerCase() || "pending";
  const config = STATUS_CONFIG[status];

  if (!config) {
    // Unknown status - show generic processing state
    return {
      step: 0,
      total: TOTAL_STEPS,
      label: status.replace(/_/g, " "),
      isBlocking: false,
      color: "text-muted-foreground",
    };
  }

  // Archived stems being re-separated before a regenerate / edit continues.
  if (status === "lyrics_complete" && job.state_data?.stems_restore?.status === "running") {
    return {
      step: 4,
      total: TOTAL_STEPS,
      label: "restoringStems",
      isBlocking: false,
      color: "text-purple-400",
    };
  }

  // Screens are done but the review is held until audio separation, the
  // auto-approval re-score, AI corrections and review waveforms are all ready
  // (backend/services/auto_approval/review_gate.py). No button until then.
  if (status === "generating_screens" && job.state_data?.auto_review_waiting_for_stems) {
    return {
      step: 5,
      total: TOTAL_STEPS,
      label: "preparingReview",
      isBlocking: false,
      color: "text-cyan-400",
    };
  }

  // Signed-URL upload jobs sit in "pending" until the browser finishes PUTting
  // the audio to GCS. "Setting up" implies we're working on it; we're not —
  // we're waiting on the submitting tab.
  if (status === "pending" && job.state_data?.awaiting_upload) {
    return {
      step: 1,
      total: TOTAL_STEPS,
      label: "waitingForUpload",
      isBlocking: false,
      color: "text-amber-400",
    };
  }

  // Upload-based jobs (tenant portals, or any job with a pre-supplied instrumental)
  // have nothing to download — the "download" stage is really just staging the user's
  // own uploaded files. Show a clear label instead of the misleading "Downloading".
  const isUploadedAudioJob = !!job.existing_instrumental_gcs_path;
  if (
    isUploadedAudioJob &&
    (status === "downloading" || status === "downloading_audio") &&
    !isParallelProcessingActive(job)
  ) {
    return {
      step: 3,
      total: TOTAL_STEPS,
      label: "preparingAudio",
      isBlocking: false,
      color: "text-blue-400",
    };
  }

  // Special case: "downloading" status but parallel workers are actually running.
  // The backend sets status to "downloading" when audio download completes and workers start,
  // but doesn't update to step 4 statuses until screens_worker runs.
  // Show step 4 with detailed progress to avoid appearing "stuck" at downloading.
  if (status === "downloading" && isParallelProcessingActive(job)) {
    const enhancedLabel = getParallelProcessingLabel(job, "processing");
    return {
      step: 4,
      total: TOTAL_STEPS,
      label: enhancedLabel,
      isBlocking: false,
      color: "text-purple-400", // Same as step 4 processing color
    };
  }

  // During parallel processing (step 4), check state_data for more detail
  if (config.step === 4 && job.state_data) {
    const enhancedLabel = getParallelProcessingLabel(job, config.label);
    return {
      step: config.step,
      total: TOTAL_STEPS,
      label: enhancedLabel,
      isBlocking: config.isBlocking,
      color: config.color,
    };
  }

  return {
    step: config.step,
    total: TOTAL_STEPS,
    label: config.label,
    isBlocking: config.isBlocking,
    color: config.color,
  };
}

/**
 * Get enhanced label for parallel processing stage.
 * Combines audio and lyrics progress when both are available.
 */
function getParallelProcessingLabel(job: Job, defaultLabel: string): string {
  const audioProgress = job.state_data?.audio_progress as
    | { stage?: string; message?: string }
    | undefined;
  const lyricsProgress = job.state_data?.lyrics_progress as
    | { stage?: string; message?: string }
    | undefined;

  // If we have both progress indicators, show combined status
  if (audioProgress && lyricsProgress) {
    const audioStage = audioProgress.stage || "";
    const lyricsStage = lyricsProgress.stage || "";

    const audioDone = audioStage === "audio_complete" || job.state_data?.audio_complete;
    const lyricsDone = lyricsStage === "lyrics_complete" || job.state_data?.lyrics_complete;

    if (audioDone && lyricsDone) {
      return "processingComplete";
    }

    // Show what's still running
    const parts: string[] = [];
    if (!audioDone) {
      parts.push(getShortAudioStatus(audioStage));
    }
    if (!lyricsDone) {
      parts.push(getShortLyricsStatus(lyricsStage));
    }

    if (parts.length > 0) {
      return parts.join(" + ");
    }
  }

  // Only one worker is reporting progress (e.g. tenant / existing-instrumental jobs
  // run lyrics only — no audio separation). Show that worker's specific status
  // rather than falling back to a generic label.
  if (audioProgress?.stage && !lyricsProgress?.stage) return getShortAudioStatus(audioProgress.stage);
  if (lyricsProgress?.stage && !audioProgress?.stage) return getShortLyricsStatus(lyricsProgress.stage);

  return defaultLabel;
}

function getShortAudioStatus(stage: string): string {
  switch (stage) {
    case "separating_stage1":
      return "audio1of2";
    case "separating_stage2":
      return "audio2of2";
    case "audio_complete":
      return "audioDone";
    default:
      return "audio";
  }
}

function getShortLyricsStatus(stage: string): string {
  switch (stage) {
    case "transcribing":
      return "transcribing";
    case "correcting":
      return "correcting";
    case "lyrics_complete":
      return "lyricsDone";
    default:
      return "lyrics";
  }
}

/**
 * Format a step indicator string like "[4/10] Processing..."
 *
 * @param step - Current step number (0 for terminal states)
 * @param total - Total number of steps
 * @param label - Human-readable label
 * @returns Formatted string
 */
export function formatStepIndicator(step: number, total: number, label: string): string {
  if (step === 0) {
    // Terminal states (failed, cancelled, etc.) don't show step numbers
    return label;
  }
  return `[${step}/${total}] ${label}`;
}

/**
 * Check if a job status requires user action.
 *
 * @param status - The job status string
 * @returns true if the status is a blocking state requiring user action
 */
export function isBlockingStatus(status: string): boolean {
  const config = STATUS_CONFIG[status?.toLowerCase()];
  return config?.isBlocking ?? false;
}

/**
 * Check if a blocking status should trigger a notification (chime + title flash).
 *
 * Excludes `awaiting_audio_selection` because the user is already engaged
 * with the inline audio picker during job creation — no chime needed.
 *
 * @param status - The job status string
 * @returns true if the status is blocking AND warrants a notification
 */
export function isNotifiableBlockingStatus(status: string): boolean {
  const normalized = status?.toLowerCase()
  if (normalized === 'awaiting_audio_selection') return false
  return isBlockingStatus(status)
}

/**
 * Get the progress percentage for a job (0-100).
 * This is based on step progression, not the backend progress field.
 *
 * @param job - The job object
 * @returns Progress percentage (0-100)
 */
export function getJobProgressPercent(job: Job): number {
  const { step, total } = getJobStep(job);
  if (step === 0 || total === 0) return 0;
  return Math.round((step / total) * 100);
}

/**
 * Sort jobs by creation date (newest first).
 */
export function sortJobsByDate(jobs: Job[]): Job[] {
  return [...jobs].sort((a, b) => {
    return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
  });
}

/** Fields the Recent Jobs list can be sorted by (dashboard "Sort by" control). */
export type JobSortField = 'created_at' | 'updated_at' | 'completed_at' | 'artist' | 'title';

export type SortDirection = 'asc' | 'desc';

/**
 * Statuses that represent a successful finish. Used as the "completed_at" sort
 * key — there's no dedicated completion timestamp, so `updated_at` is used as a
 * proxy for these statuses (jobs don't typically mutate again once finished).
 */
const COMPLETED_STATUSES = new Set(['complete', 'prep_complete']);

function jobSortDateValue(job: Job, field: JobSortField): number | null {
  if (field === 'completed_at') {
    if (!COMPLETED_STATUSES.has(job.status)) return null;
    const time = new Date(job.updated_at).getTime();
    return Number.isNaN(time) ? null : time;
  }
  const raw = field === 'created_at' ? job.created_at : job.updated_at;
  if (!raw) return null;
  const time = new Date(raw).getTime();
  return Number.isNaN(time) ? null : time;
}

/**
 * Sort jobs for display by the user-selected field/direction.
 *
 * Jobs missing a value for the chosen field (e.g. an in-progress job sorted by
 * "Completed date", or a job with no artist/title yet) are always pushed to
 * the end of the list, regardless of sort direction.
 *
 * @param locale - Locale to use for artist/title collation (defaults to the
 * runtime locale if omitted). Pass the dashboard's active `next-intl` locale
 * so sort order matches the displayed language rather than the browser's.
 */
export function sortJobs(jobs: Job[], field: JobSortField, direction: SortDirection, locale?: string): Job[] {
  const sign = direction === 'asc' ? 1 : -1;

  if (field === 'artist' || field === 'title') {
    return [...jobs].sort((a, b) => {
      const aValue = (a[field] || '').trim();
      const bValue = (b[field] || '').trim();
      if (!aValue && !bValue) return 0;
      if (!aValue) return 1;
      if (!bValue) return -1;
      return sign * aValue.localeCompare(bValue, locale, { sensitivity: 'base' });
    });
  }

  return [...jobs].sort((a, b) => {
    const aValue = jobSortDateValue(a, field);
    const bValue = jobSortDateValue(b, field);
    if (aValue === null && bValue === null) return 0;
    if (aValue === null) return 1;
    if (bValue === null) return -1;
    return sign * (aValue - bValue);
  });
}

/**
 * Whether a job should render as a standalone card on the main dashboard.
 *
 * `awaiting_audio_selection` used to be hidden wholesale because the old
 * guided flow left its own job at that status while the wizard owned it. The
 * guided flow now searches without creating a job (`searchStandalone`), so every
 * job at this status needs its card's audio-selection action: the viewer's own
 * jobs (e.g. after "Choose different audio"), made-for-you orders, and jobs
 * owned by other accounts (e.g. fiverrbot orders parked for a manual pick).
 *
 * `showOthersAwaitingAudio` is the admin toggle; when false, other accounts'
 * non-made-for-you jobs at this status are hidden. The viewer's own jobs and
 * made-for-you orders always stay visible.
 */
export function shouldShowJobOnDashboard(
  job: Pick<Job, 'status' | 'made_for_you' | 'user_email'>,
  options: { viewerEmail?: string | null; showOthersAwaitingAudio?: boolean } = {},
): boolean {
  if (job.status !== 'awaiting_audio_selection' || job.made_for_you) return true;
  const { viewerEmail, showOthersAwaitingAudio = true } = options;
  if (showOthersAwaitingAudio) return true;
  return Boolean(viewerEmail && job.user_email && job.user_email.toLowerCase() === viewerEmail.toLowerCase());
}


/**
 * Status filter values offered by the dashboard's status dropdown.
 * `awaiting_audio_selection` ("Needs audio") is what the made-for-you order
 * email deep-links to (`/app/?status=awaiting_audio_selection`).
 */
export const NEEDS_AUDIO_FILTER = 'awaiting_audio_selection';
export const DASHBOARD_STATUS_FILTERS = [
  'all',
  'active',
  NEEDS_AUDIO_FILTER,
  'failed',
  'complete',
  'cancelled',
  'awaiting_review',
  'processing',
] as const;

/** A saved or deep-linked filter the dropdown can't show falls back to "all". */
export function normalizeStatusFilter(value: string | null | undefined): string {
  return value && (DASHBOARD_STATUS_FILTERS as readonly string[]).includes(value) ? value : 'all';
}

/**
 * After a jobs load: once no job needs audio picking any more, move the
 * "Needs audio" filter on to "active". It waits for the queue to be empty,
 * so picking audio for several overnight orders in a row keeps the filter.
 * Returns the new filter, or null to keep the current one.
 */
export function statusFilterAfterLoad(
  filter: string,
  loadedJobs: Array<Pick<Job, 'status'>>,
  searchQuery: string,
  /** The server returned a full page, so more jobs needing audio may exist beyond it. */
  responseWasFull = false,
): string | null {
  if (filter !== NEEDS_AUDIO_FILTER || searchQuery || responseWasFull) return null;
  return loadedJobs.some((job) => job.status === NEEDS_AUDIO_FILTER) ? null : 'active';
}

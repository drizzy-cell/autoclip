import type { CoverDesign, CoverView } from '../../publish/coverApi'
import { captureBusinessEvent } from '../../analytics/posthog'
import { safeStudioProperties, telemetryId, type AttemptReceipt, type Properties } from '../../analytics/workflow'
import { observeStudioOperation, studioImportProperties, studioGoals, observeStudioWorkspace } from '../../analytics/studio'
import { workflow } from '../../analytics/observer'
import api from '../../services/api'
import type { ImportReadiness } from './importReadiness'
import { probeConfig } from './transcriptionRecovery'
import { AutoMotionBetaState, Draft, Workspace, RenderJob, Language, CandidateList, ImportOptions, Goal, AnalysisMode, AnalysisPreferences, SubtitleCue, FramingStatus, AutoFrameResult, PlatformStrategySummary, OutputVariant, PostCopy, HookPackage } from './types'
import { noteWorkspaceCompletion } from './noticeRuntime'
import { effectiveSubtitles } from './subtitleState'
import type { DurableImportQueue, DurableQueueBatch, DurableQueueItem, DurableQueueItemInput } from './batchImportQueue'
export type SourcePreview = { status: 'idle' | 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'; version?: string; error?: string; recommended?: boolean }
export type NleFormat = 'premiere_xml' | 'fcpxml' | 'edl' | 'jianying' | 'capcut'
export type NleDelivery = 'zip' | 'local_draft'
export type NleDestination = { detected: boolean; path: string }
export type NleDestinations = { desktop: boolean; jianying: NleDestination; capcut: NleDestination }
export type NleExportResult =
  | { delivery: 'zip'; format: NleFormat; artifact_id: string; filename: string; size_bytes: number; scene_count: number; cue_count: number }
  | { delivery: 'local_draft'; format: NleFormat; written_path: string; draft_name: string; scene_count: number; cue_count: number }
export function draftProperties(draft?: Partial<Draft>): Properties {
  const packaging = draft?.packaging
  return safeStudioProperties({ aspect: draft?.aspect, subtitle_enabled: draft ? effectiveSubtitles(draft) : undefined, title_style: draft?.title_style,
    layout: draft?.layout, has_crop_track: !!draft?.scenes?.some(s => s.crop_track?.length),
    has_manual_adjustment: !!draft?.scenes?.some(s => s.framing_adjusted),
    auto_frame_retained: (draft?.layout === 'crop' || draft?.layout === 'window') && !!draft?.scenes?.some(s => s.framing_source === 'auto' && !s.framing_adjusted && s.crop_track?.length),
    // Template packaging: enums and booleans only, never the title, captions, names or tags.
    template: packaging?.template, packaging_style: packaging ? packaging.style || (packaging.template === 'podcast_en' ? 'pop' : 'classic') : undefined,
    tags_enabled: packaging ? packaging.tags_enabled : undefined, packaging_fallback: packaging ? packaging.fallback : undefined,
  })
}
type RetryReceipt = { attempt?: AttemptReceipt | null }
/** One key per click: the same request re-sent returns the same receipt (backend idempotency). */
const retryKey = () => `r-${telemetryId()}`

export function exportCoverSlot(job: RenderJob) {
  return job.result && job.result.height > job.result.width ? 'douyin' : 'bilibili'
}

export function exportPoster(projectId: string, job: RenderJob, stamp = 0) {
  if (!job.cover_revision && !stamp) return undefined
  return `${api.defaults.baseURL}/publish/covers/${projectId}/clips/studio-${job.job_id}/file?platform=${exportCoverSlot(job)}&t=${stamp || job.cover_revision}`
}

export const studioApi = {
  preparePreview: (pid: string, automatic: boolean, signal: AbortSignal): Promise<SourcePreview> =>
    api.post(`/studio/${pid}/source-preview`, undefined, { params: { automatic }, signal, timeout: 10_000 }),
  previewStatus: (pid: string, signal?: AbortSignal): Promise<SourcePreview> =>
    api.get(`/studio/${pid}/source-preview`, { signal, timeout: 10_000 }),
  compatibleSource: (pid: string, version: string) => `${api.defaults.baseURL}/studio/${pid}/source-preview/video?v=${version}`,
  analysisPreferences: (): Promise<AnalysisPreferences> => api.get('/studio/analysis-preferences'),
  saveAnalysisPreferences: (body: AnalysisPreferences): Promise<AnalysisPreferences> => observeStudioOperation('studio_analysis_preferences', () => api.put('/studio/analysis-preferences', body), undefined, { analysis_mode: body.analysis_mode, allow_visual_screening: body.allow_visual_screening }),
  source: (pid: string) => `${api.defaults.baseURL}/studio/${pid}/source`,
  subtitles: (pid: string, draftId: string | undefined, width: number, height: number, style: Draft['subtitle_style'], signal: AbortSignal, lineLimit?: number | null): Promise<{ cues: SubtitleCue[]; line_limit: number }> =>
    api.get(`/studio/${pid}/subtitles`, { signal, params: { draft_id: draftId, width, height, style, line_limit: lineLimit } }),
  framingStatus: (): Promise<FramingStatus> => api.get('/studio/framing/status'),
  framingInstall: (): Promise<FramingStatus & { started: boolean }> => observeStudioOperation('studio_framing_install', () => api.post('/studio/framing/install'), (_result, props) => workflow.watch('framing-runtime', 'runtime', undefined, undefined, props, true)),
  packagingStatus: (): Promise<FramingStatus> => api.get('/studio/packaging/status'),
  packagingInstall: (): Promise<FramingStatus & { started?: boolean }> => api.post('/studio/packaging/install'),
  autoFrame: (pid: string, draft: Draft, trigger: 'auto' | 'manual' | 'portrait_preset' = 'manual'): Promise<AutoFrameResult> => observeStudioOperation('studio_auto_frame', () => api.post(`/studio/${pid}/auto-frame`, draft, { timeout: 120000 }), (result: AutoFrameResult, props) => {
    const framed = result.scenes.filter(s => s.crop_x !== null).length
    captureBusinessEvent('studio_auto_frame_finished', safeStudioProperties({ ...props, outcome: 'completed', framing_outcome: framed ? 'framed' : 'no_detection', framed_count: framed, scene_count: result.scenes.length, fit_count: result.scenes.reduce((n,s) => n + s.fit_shots, 0) }))
  }, { ...workflow.context(pid), trigger, ...draftProperties(draft) }),
  readiness: (): Promise<ImportReadiness> =>
    api.get<unknown, ImportReadiness>('/studio/readiness').then(res => {
      if (res?.hardware && typeof window !== 'undefined') {
        const win = window as unknown as { __AUTOCLIP_HARDWARE_TIER__?: ImportReadiness['hardware'] }
        win.__AUTOCLIP_HARDWARE_TIER__ = res.hardware
        if (typeof CustomEvent !== 'undefined') {
          window.dispatchEvent(new CustomEvent('autoclip:hardware-tier', { detail: res.hardware }))
        }
      }
      return res
    }),
  importQueue: (): Promise<DurableImportQueue> => api.get('/studio/import-queue'),
  createImportQueueBatch: (body: {
    batch_key: string
    name: string
    options: ImportOptions
    features?: Record<string, unknown>
    items: DurableQueueItemInput[]
    start_immediately: boolean
  }): Promise<DurableQueueBatch> => api.post('/studio/import-queue/batches', body, { timeout: 0 }),
  uploadImportQueueSource: async (
    itemId: string,
    video: File,
    subtitle: File | null,
    onProgress?: (ratio: number) => void,
  ): Promise<{ item: DurableQueueItem }> => {
    if (!globalThis.crypto?.subtle) {
      throw new Error('Secure hashing is unavailable in this browser')
    }
    const key = `autoclip:resumable-upload:${itemId}`
    // Hash every byte, in bounded chunks, before reusing a prior session. A
    // first/last-block sample can collide when two different videos share
    // metadata and matching edges; full chunk hashes make resume identity exact.
    const fingerprintChunkSize = 8 * 1024 * 1024
    const chunkHashes: string[] = []
    const chunkCount = Math.ceil(video.size / fingerprintChunkSize)
    for (let index = 0; index < chunkCount; index++) {
      const start = index * fingerprintChunkSize
      const bytes = await video.slice(start, Math.min(video.size, start + fingerprintChunkSize)).arrayBuffer()
      const digest = await globalThis.crypto.subtle.digest('SHA-256', bytes)
      chunkHashes.push(Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, '0')).join(''))
      onProgress?.(chunkCount ? 0.05 * ((index + 1) / chunkCount) : 0)
    }
    const fingerprintInput = new TextEncoder().encode(JSON.stringify({
      name: video.name, size: video.size, lastModified: video.lastModified,
      chunkSize: fingerprintChunkSize, chunkHashes,
    }))
    const fingerprintDigest = await globalThis.crypto.subtle.digest('SHA-256', fingerprintInput)
    const fingerprint = Array.from(new Uint8Array(fingerprintDigest), value => value.toString(16).padStart(2, '0')).join('')
    // Safari private browsing/storage restrictions disable cross-reload resume,
    // but must not prevent a valid upload from completing.
    let storage: Storage | undefined
    try { storage = globalThis.localStorage } catch { storage = undefined }
    const readSessionHint = () => {
      try {
        const saved = JSON.parse(storage?.getItem(key) || 'null') as { fingerprint?: string; uploadId?: string } | null
        return saved?.fingerprint === fingerprint && /^[a-f0-9]{32}$/.test(saved.uploadId || '') ? saved.uploadId! : ''
      } catch { return '' }
    }
    let uploadId = readSessionHint()
    const createSession = (existingUploadId = '') => api.post<unknown, {
      upload_id: string; chunk_size: number; received_chunks: number[]; chunk_count: number
    }>(`/studio/import-queue/items/${encodeURIComponent(itemId)}/uploads`, {
      size: video.size,
      extension: (video.name.match(/\.[^.]+$/)?.[0] || '').toLowerCase(),
      ...(existingUploadId ? { upload_id: existingUploadId } : {}),
    }, { timeout: 0 })
    let created: Awaited<ReturnType<typeof createSession>>
    try {
      created = await createSession(uploadId)
    } catch (error) {
      const response = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response
      const expired = response?.status === 409 && String(response.data?.detail || '').toLowerCase().includes('expired')
      if (!uploadId || !expired) throw error
      // The 24-hour server session may have expired while Safari was closed.
      // Discard only that stale hint and start a fresh session for this exact file.
      try { storage?.removeItem(key) } catch { /* Best-effort stale-hint cleanup. */ }
      created = await createSession()
    }
    uploadId = created.upload_id
    try { storage?.setItem(key, JSON.stringify({ fingerprint, uploadId })) } catch { /* Best-effort resume hint. */ }
    const sessionPath = `/studio/import-queue/items/${encodeURIComponent(itemId)}/uploads/${uploadId}`
    const session = await api.get<unknown, { chunk_size: number; received_chunks: number[]; chunk_count: number }>(sessionPath)
    const chunkSize = session.chunk_size
    if (!Number.isSafeInteger(chunkSize) || chunkSize <= 0 || chunkSize !== fingerprintChunkSize) {
      throw new Error('Server returned an unsupported upload chunk size')
    }
    const received = new Set(session.received_chunks)
    const totalChunks = Math.ceil(video.size / chunkSize)
    let completedBytes = 0
    for (let index = 0; index < totalChunks; index++) {
      const start = index * chunkSize
      const blob = video.slice(start, Math.min(video.size, start + chunkSize))
      if (received.has(index)) {
        completedBytes += blob.size
        onProgress?.(0.05 + 0.95 * Math.min(1, completedBytes / video.size))
        continue
      }
      const sha256 = chunkHashes[index]
      const end = start + blob.size - 1
      await api.put(`${sessionPath}/chunks`, blob, {
        headers: { 'Content-Type': 'application/octet-stream', 'Content-Range': `bytes ${start}-${end}/${video.size}`, 'X-Chunk-SHA256': sha256 },
        timeout: 0,
      })
      completedBytes += blob.size
      onProgress?.(0.05 + 0.95 * Math.min(1, completedBytes / video.size))
    }
    const result = await api.post<unknown, { item: DurableQueueItem }>(`${sessionPath}/finalize`, undefined, { timeout: 0 })
    // Keep the completed source receipt until subtitle upload succeeds. If the
    // subtitle request fails, selecting the same source again safely retries
    // finalize (idempotent) and then retries the subtitle instead of creating
    // a fresh upload session against an item that is no longer uploadable.
    if (subtitle) await studioApi.uploadImportQueueSubtitle(itemId, subtitle)
    try { storage?.removeItem(key) } catch { /* Best-effort cleanup. */ }
    onProgress?.(1)
    return result
  },
  uploadImportQueueSubtitle: (itemId: string, subtitle: File): Promise<{ item: DurableQueueItem }> => {
    const body = new FormData()
    body.append('subtitle', subtitle)
    return api.put(`/studio/import-queue/items/${encodeURIComponent(itemId)}/subtitle`, body, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 0,
    })
  },
  patchImportQueueItem: (itemId: string, body: { source_window?: 'review' | 'first' | 'full'; name?: string }): Promise<{ item: DurableQueueItem }> =>
    api.patch(`/studio/import-queue/items/${encodeURIComponent(itemId)}`, body),
  controlImportQueue: (action: 'start' | 'pause' | 'recover'): Promise<DurableImportQueue> =>
    api.post('/studio/import-queue/control', { action }),
  retryImportQueueItem: (itemId: string): Promise<{ item: DurableQueueItem }> =>
    api.post(`/studio/import-queue/items/${encodeURIComponent(itemId)}/retry`),
  deleteImportQueueItem: (itemId: string): Promise<{ deleted: string }> =>
    api.delete(`/studio/import-queue/items/${encodeURIComponent(itemId)}`),
  clearImportQueueTerminal: (): Promise<{ deleted: number }> =>
    api.delete('/studio/import-queue/terminal'),
  /** F4: info-only URL probe before download (10s). */
  inspectUrl: (body: { url: string; browser?: string; analysis_mode?: string }): Promise<{
    title?: string | null
    duration?: number | null
    thumbnail?: string | null
    has_manual_subtitle?: boolean
    has_auto_subtitle?: boolean
    has_audio?: boolean | null
    language?: string | null
    max_height?: number | null
    preview_route: 'platform_subtitle' | 'local_transcription' | 'visual'
    recommended_analysis?: 'subtitle' | 'visual'
    warn_visual_too_long?: boolean
  }> => api.post('/studio/inspect-url', body, { timeout: 10000 }),
  /* the install-recovery probe (probeConfig: one attempt, READINESS_TIMEOUT_MS, the round's
signal); every HTTP answer (even a 500) is seen. */
  readinessProbe: (signal: AbortSignal): Promise<ImportReadiness> => api.get('/studio/readiness', probeConfig(signal)),
  capabilities: (): Promise<{ visual_analysis: boolean; visual_model: string; languages?: string[]; output_languages?: import('./types').OutputLanguageSpec[] }> => api.get('/studio/capabilities'),
  platformStrategies: (): Promise<{ strategies: PlatformStrategySummary[] }> => api.get('/studio/platform-strategies'),
  retryOutputVariant: (pid: string, variantId: string): Promise<OutputVariant> =>
    // #419: the one retry command. The backend validates the parent and returns the attempt receipt;
    // retry_of / attempt_id come from it, never from local watches.
    observeStudioOperation('studio_variant_retry', () => api.post<unknown, RetryReceipt & { variant: OutputVariant }>(`/studio/${pid}/retry`, { scope: 'variant', variant_id: variantId, idempotency_key: retryKey() }), (result, props) => {
      const link = result.attempt?.retry_of ? { retry_of: result.attempt.retry_of } : {}
      workflow.watch('studio-variant', variantId, pid, undefined, { ...props, ...link }, true, result.variant.render_job_id || result.variant.render_attempt_id || result.variant.preparation_run_id)
      workflow.watchAttempt(pid, result.attempt, props)
    }, { ...workflow.context(pid), retry_kind: 'same' }).then(result => result.variant),
  retryFailedVariants: (pid: string): Promise<{ analysis_run_id?: string; variants?: OutputVariant[] }> =>
    observeStudioOperation('studio_variant_retry', () => api.post<unknown, RetryReceipt & { analysis_run_id?: string; variants?: OutputVariant[] }>(`/studio/${pid}/retry`, { scope: 'failed_variants', idempotency_key: retryKey() }), (result, props) => {
      const link = result.attempt?.retry_of ? { retry_of: result.attempt.retry_of } : {}
      for (const variant of result.variants || []) {
        workflow.watch('studio-variant', variant.id, pid, undefined, { ...props, ...link }, true, variant.render_job_id || variant.render_attempt_id || variant.preparation_run_id)
      }
      workflow.watchAttempt(pid, result.attempt, props)
    }, { ...workflow.context(pid), retry_kind: 'same' }),
  variantCover: (pid: string, variantId: string, stamp = 0) => `${api.defaults.baseURL}/studio/${pid}/output-variants/${variantId}/cover?t=${stamp}`,
  kitUrl: (path: string) => `${api.defaults.baseURL}${path}`,
  updateExportPost: (pid: string, jobId: string, post: PostCopy): Promise<PostCopy> => observeStudioOperation('studio_post_save', () => api.put(`/studio/${pid}/jobs/${jobId}/post`, post), undefined, workflow.context(pid)),
  variantKit: (pid: string, variantId: string) => `${api.defaults.baseURL}/studio/${pid}/output-variants/${variantId}/kit`,
  updateVariantPost: (pid: string, variantId: string, post: PostCopy): Promise<PostCopy> => observeStudioOperation('studio_post_save', () => api.put(`/studio/${pid}/output-variants/${variantId}/post`, post), undefined, workflow.context(pid)),
  regenerateVariantPost: (pid: string, variantId: string, body: { language?: string; target_languages?: string[]; ui_locale?: string }): Promise<PostCopy> => observeStudioOperation('studio_post_save', () => api.post(`/studio/${pid}/output-variants/${variantId}/post/regenerate`, body), undefined, workflow.context(pid)),
  variantCoverDesign: (pid: string, variantId: string): Promise<CoverView> => api.get(`/studio/${pid}/output-variants/${variantId}/cover/design`),
  redesignVariantCover: (pid: string, variantId: string, body?: { title?: string; design: CoverDesign; allow_reference_once?: boolean }): Promise<NonNullable<OutputVariant['cover_job']>> => observeStudioOperation('studio_cover_redesign', () => api.post(`/studio/${pid}/output-variants/${variantId}/cover/regenerate`, body), (job: NonNullable<OutputVariant['cover_job']>, props) => {
    workflow.watch('studio-cover', job.job_id, pid, undefined, props)
    for (const watch of workflow.list().filter(w => w.kind === 'studio-cover' && w.projectId === pid && w.id === job.job_id)) workflow.observeCoverJob(watch, job)
  }, workflow.context(pid)),
  variantCoverJob: async (pid: string, variantId: string): Promise<NonNullable<OutputVariant['cover_job']>> => {
    const generation = workflow.generation(), enabled = workflow.active(generation)
    const job = await api.get<unknown, NonNullable<OutputVariant['cover_job']>>(`/studio/${pid}/output-variants/${variantId}/cover/ai`)
    // Observe the result already polled by the UI before another redesign overwrites it.
    if (enabled && workflow.active(generation)) {
      for (const watch of workflow.list().filter(w => w.kind === 'studio-cover' && w.projectId === pid && w.id === job.job_id)) workflow.observeCoverJob(watch, job)
    }
    return job
  },
  produceOutputVariant: (pid: string, variantId: string, strategyId: string): Promise<OutputVariant> => observeStudioOperation('studio_variant_produce', () => api.post(`/studio/${pid}/output-variants/${variantId}/produce`), (variant: OutputVariant, props) => workflow.watch('studio-variant', variantId, pid, undefined, props, false, variant.render_job_id), { ...workflow.context(pid), strategy_id: strategyId }),
  triggerAutoMotion: (pid: string, variantId: string): Promise<{ variant_id: string; automotion_beta: AutoMotionBetaState }> =>
    api.post(`/studio/${pid}/output-variants/${variantId}/automotion`),
  switchAutoMotionVersion: (pid: string, variantId: string, version: 'original' | 'enhanced'): Promise<{ variant_id: string; automotion_beta: AutoMotionBetaState }> =>
    api.put(`/studio/${pid}/output-variants/${variantId}/automotion/version`, { version }),
  get: async (pid: string, signal?: AbortSignal): Promise<Workspace> => {
    const snapshot = await observeStudioWorkspace(pid, () => api.get(`/studio/${pid}`, { signal }) as Promise<Workspace>)
    noteWorkspaceCompletion(pid, snapshot)
    return snapshot
  },
  titleThumbnail: (style: string, version = 6) => `${api.defaults.baseURL}/studio/title-presets/${style}/thumbnail?v=${version}`,
  titlePreview: (pid: string, draft: Draft, signal?: AbortSignal, layer = 'artwork'): Promise<Blob> => api.post(`/studio/${pid}/title-preview?layer=${layer}`, draft, {responseType:'blob', signal}),
  candidates: (pid: string, signal?: AbortSignal): Promise<CandidateList> => api.get(`/studio/${pid}/candidates`, { signal }),
  import: (body: FormData): Promise<{ project_id: string; analysis_run_id?: string }> => {
    const props = studioImportProperties(body)
    return observeStudioOperation('studio_import', () => api.post('/studio/import', body, { headers: { 'Content-Type': 'multipart/form-data' }, timeout: 0 }), (result: { project_id: string; analysis_run_id?: string }, observed) => {
      workflow.rememberProject(result.project_id, props)
      workflow.watch('studio-screen', result.project_id, undefined, undefined, observed, false, result.analysis_run_id)
      // Automatic output has no confirmation step: watch the generation itself to its terminal state.
      if (body.get?.('auto_start') === 'true') workflow.watch('studio-generation', result.project_id, undefined, undefined, observed, false, result.analysis_run_id)
    }, props)
  },
  confirmPlan: (pid: string, planId: string, goals: Goal[], options: ImportOptions, analysisMode: AnalysisMode) => observeStudioOperation('studio_confirm', () => api.post<unknown, { analysis_run_id?: string }>(`/studio/${pid}/start`, {plan_id:planId, goals, analysis_mode:analysisMode, language:options.language, aspect:options.aspect, duration:options.duration}), (_result, props) => workflow.watch('studio-production', planId, pid, undefined, { ...props, ...workflow.context(pid), analysis_mode: analysisMode, ...studioGoals(goals) }, false, _result.analysis_run_id), { ...workflow.context(pid), analysis_mode: analysisMode, ...studioGoals(goals), aspect: options.aspect || 'auto' }),
  correctPlan: (pid: string, body: ImportOptions) => observeStudioOperation('studio_plan_update', () => api.put<unknown, { analysis_run_id?: string }>(`/studio/${pid}/plan`, body), (_result, props) => workflow.watch('studio-screen', pid, undefined, undefined, props, true, _result.analysis_run_id), {...workflow.context(pid), goal: body.goal, aspect: body.aspect || 'auto'}),
  /** Persist the first ETA so studio_generation_finished can carry eta_initial_min / eta_error_ratio. */
  reportEta: (pid: string, etaInitialMin: number) => api.put(`/studio/${pid}/eta`, { eta_initial_min: etaInitialMin }),
  analyze: (pid: string, automatic = false) => observeStudioOperation('studio_retry', () => api.post<unknown, { analysis_run_id?: string }>(`/studio/${pid}/analyze`), (_result, props) => {
    workflow.watch('studio-screen', pid, undefined, undefined, props, true, _result.analysis_run_id, undefined, false)
    if (automatic) workflow.watch('studio-generation', pid, undefined, undefined, props, false, _result.analysis_run_id)
  }, workflow.context(pid)),
  /** The failed-state 「重试」/「继续制作」 (#419): one backend retry command; the receipt carries retry_of. A manual
   * project's production receipt is bound immediately when the list resumes a confirmed plan,
   * or at the next confirmation when screening is required. */
  retry: (pid: string, opts?: { scope?: 'project'; retry_kind?: 'same' | 'switch_model' | 'after_install'; fresh?: boolean }) => observeStudioOperation('studio_retry', () => api.post<unknown, RetryReceipt & { analysis_run_id?: string }>(`/studio/${pid}/retry`, { scope: opts?.scope || 'analysis', idempotency_key: retryKey(), fresh: !!opts?.fresh }), (result, props) => {
    const link = result.attempt?.retry_of ? { retry_of: result.attempt.retry_of } : {}
    if (result.attempt?.kind === 'production' && result.attempt.run_id) {
      workflow.watchAttempt(pid, result.attempt, props)
      return
    }
    workflow.watch('studio-screen', pid, undefined, undefined, { ...props, ...link }, true, result.analysis_run_id, undefined, false)
    if (result.attempt?.kind === 'generation') workflow.watchAttempt(pid, result.attempt, props)
  }, { ...workflow.context(pid), retry_kind: opts?.retry_kind || 'same' }),
  /** P1-4: Fast transcript-reusing "more clips" rescreen that excludes existing draft ranges and prepends new candidates. */
  rescreen: (
    pid: string,
    opts: {
      exclude_ranges?: { start: number; end: number }[]
      angle_hint?: '' | 'sharper_hook' | 'golden_quote' | 'practical_takeaway' | 'different_topic' | 'shorter_punchy'
      direction?: string
      max_clips?: number
    } = {},
  ) => {
    const payload: Record<string, unknown> = {}
    if (opts.exclude_ranges?.length) payload.exclude_ranges = opts.exclude_ranges
    if (opts.angle_hint) payload.angle_hint = opts.angle_hint
    if (opts.direction?.trim()) payload.direction = opts.direction.trim()
    if (typeof opts.max_clips === 'number' && opts.max_clips > 0) payload.max_clips = opts.max_clips
    const telemetryProps = {
      ...workflow.context(pid),
      ...(opts.angle_hint ? { angle_hint: opts.angle_hint } : {}),
    }
    return observeStudioOperation(
      'studio_rescreen',
      () => api.post<unknown, { ok: boolean; run_id?: string; status: string; excluded_count?: number; reused_transcript?: boolean; rescreen_round?: number }>(`/studio/${pid}/rescreen`, payload),
      (result, props) => {
        workflow.watch(
          'studio-screen',
          pid,
          undefined,
          undefined,
          {
            ...props,
            ...(opts.angle_hint ? { angle_hint: opts.angle_hint } : {}),
            reused_transcript: result?.reused_transcript ?? true,
            ...(typeof result?.excluded_count === 'number' ? { excluded_count: result.excluded_count } : {}),
            ...(typeof result?.rescreen_round === 'number' ? { rescreen_round: result.rescreen_round } : {}),
          },
          true,
          result?.run_id,
          undefined,
          true,
        )
      },
      telemetryProps,
    )
  },
  create: (pid: string, clip_ids: string[], title: string, reuse_existing = false): Promise<Draft> => observeStudioOperation('studio_draft_create', () => api.post(`/studio/${pid}/drafts`, { clip_ids, title, reuse_existing }), undefined, {...workflow.context(pid), source_type: 'content_clip'}),
  eventDraft: (pid: string, id: string): Promise<Draft> => observeStudioOperation('studio_draft_create', () => api.post(`/studio/${pid}/events/${id}/draft`), undefined, {...workflow.context(pid), source_type: 'visual_event'}),
  save: (pid: string, draft: Draft): Promise<Draft> => observeStudioOperation('studio_draft_save', () => api.put(`/studio/${pid}/drafts/${draft.id}`, draft), undefined, { ...workflow.context(pid), ...draftProperties(draft) }),
  applyCaptionStyle: (
    pid: string,
    body: {
      source_draft_id?: string
      caption_appearance?: Draft['caption_appearance']
      subtitle_mode?: Draft['subtitle_mode']
      subtitles?: boolean
      strip_caption_punctuation?: boolean
      draft_ids?: string[]
    },
  ): Promise<{ updated_count: number; updated_draft_ids: string[]; drafts: Draft[] }> =>
    api.post(`/studio/${pid}/apply-caption-style`, body),
  duplicate: (pid: string, draft: Draft, title: string, language: Language, copySession?: string): Promise<Draft> =>
    observeStudioOperation('studio_draft_duplicate', () => api.post(`/studio/${pid}/drafts/${draft.id}/duplicate`,
      { draft, title, language, copy_session: copySession }), undefined, { ...workflow.context(pid), ...draftProperties(draft) }),
  rewrite: (pid: string, draft: Draft, instruction: string): Promise<Draft> => observeStudioOperation('studio_rewrite', () => api.post(`/studio/${pid}/rewrite`, { draft, instruction }, { timeout: 310000 }), undefined, { ...workflow.context(pid), ...draftProperties(draft) }),
  suggestRemix: (pid: string, draftId: string, request: ReturnType<typeof import('./editor/quoteRemix').quoteRequest>,
    signal: AbortSignal): Promise<{ order: number[]; reason: string }> =>
    api.post(`/studio/${pid}/drafts/${draftId}/quote-remix/suggest`, request, { signal, timeout: 120000 }),
  hookVariants: (pid: string, draft: Draft): Promise<HookPackage> => api.post(`/studio/${pid}/hook-variants`, draft, { timeout: 120000 }),
  trimSilences: (pid: string, draft: Draft): Promise<{ scenes: Draft['scenes']; removed_count: number; removed_sec: number; original_duration_sec: number; new_duration_sec: number }> => api.post(`/studio/${pid}/trim-silences`, draft, { timeout: 90000 }),
  nleDestinations: (): Promise<NleDestinations> => api.get('/studio/nle/destinations'),
  exportNle: (pid: string, draftId: string, body: { format: NleFormat; delivery: NleDelivery; revision?: number }): Promise<NleExportResult> =>
    api.post(`/studio/${pid}/drafts/${draftId}/export-nle`, body, { timeout: 60000 }),
  nleDownloadPath: (pid: string, artifactId: string) => `/studio/${encodeURIComponent(pid)}/nle/${encodeURIComponent(artifactId)}`,
  nleDownloadUrl: (pid: string, artifactId: string) => `${api.defaults.baseURL}/studio/${encodeURIComponent(pid)}/nle/${encodeURIComponent(artifactId)}`,
  export: (pid: string, draft: string, revision: number, settings?: Partial<Draft>, variantId?: string, opts?: { cleanSource?: boolean }): Promise<RenderJob> => observeStudioOperation('studio_export', () => api.post(`/studio/${pid}/drafts/${draft}/export`, { revision, ...(variantId ? { variant_id: variantId } : {}), ...(opts?.cleanSource ? { clean_source: true } : {}) }), (job: RenderJob, props) => workflow.watch('studio-export', job.job_id, pid, undefined, { ...props, ...workflow.context(pid, job.job_id) }), { ...workflow.context(pid), ...draftProperties(settings) }),
  cancel: (pid: string): Promise<{ cancelled: boolean; stopped_active: boolean }> => api.post(`/studio/${pid}/cancel`),
  thumbnail: (pid: string, draft: string, revision: number, job?: string) => `${api.defaults.baseURL}/studio/${pid}/drafts/${draft}/thumbnail?revision=${revision}${job ? `&job_id=${job}` : ''}`,
  frame: (pid: string, at: number) => `${api.defaults.baseURL}/studio/${pid}/frame?t=${Math.max(0, Math.round(at * 10) / 10)}`,
  video: (pid: string, jid: string, download = false) => `${api.defaults.baseURL}/studio/${pid}/exports/${jid}/video${download ? '?download=true' : ''}`,
  mediaAccessUrl: async (rawUrl: string): Promise<string> => {
    const target = new URL(rawUrl, window.location.origin)
    const response = await api.post<unknown, { url: string; expires_in: number }>('/studio/media-access-grants', {
      path: target.pathname,
      ttl_seconds: 300,
    })
    const granted = new URL(response.url, target.origin)
    // Preserve harmless route parameters such as the download disposition flag.
    for (const [key, value] of target.searchParams) {
      if (key !== 'media_grant') granted.searchParams.set(key, value)
    }
    return granted.toString()
  },
  /**
   * Open a browser download target while the click's user activation is still
   * live, then navigate it once the short-lived media grant has been fetched.
   * Safari may block a synthetic anchor click after an awaited network request.
   */
  downloadMedia: async (rawUrl: string): Promise<void> => {
    const targetWindow = window.open('about:blank', '_blank')
    if (!targetWindow) throw new Error('Allow pop-ups to download this file')
    try {
      const url = await studioApi.mediaAccessUrl(rawUrl)
      targetWindow.location.replace(url)
    } catch (error) {
      targetWindow.close()
      throw error
    }
  },
  cleanVideo: (pid: string, draftId: string, download = true) => `${api.defaults.baseURL}/studio/${encodeURIComponent(pid)}/drafts/${encodeURIComponent(draftId)}/clean-video${download ? '?download=true' : ''}`,
  draftSrt: (pid: string, draftId: string) => `${api.defaults.baseURL}/studio/${encodeURIComponent(pid)}/drafts/${encodeURIComponent(draftId)}/subtitles.srt`,
  startLocalPreview: (opts: {
    file: File
    subtitleFile?: File | null
    template_id?: string
    platform?: string
    aspect?: 'auto' | 'portrait' | 'landscape' | 'original'
    language?: string
    max_duration_sec?: number
  }): Promise<{
    project_id: string
    job_id: string
    template_id: string
    requested_template: string
    status: string
    fallback_used: boolean
    duration_sec: number
    subtitle_mode: 'provided' | 'local_asr' | 'none'
    aspect: 'portrait' | 'landscape' | 'original'
    title: string
  }> => {
    const body = new FormData()
    body.append('file', opts.file, opts.file.name || 'video.mp4')
    if (opts.subtitleFile) {
      body.append('subtitle_file', opts.subtitleFile, opts.subtitleFile.name || 'subtitles.srt')
    }
    body.append('template_id', opts.template_id || 'editorial')
    body.append('platform', opts.platform || 'xiaohongshu')
    body.append('aspect', opts.aspect || 'auto')
    body.append('language', opts.language || 'zh')
    body.append('max_duration_sec', String(opts.max_duration_sec ?? 30))
    return api.post('/studio/local-preview', body, {
      headers: { 'Content-Type': 'multipart/form-data' },
      timeout: 120000,
    })
  },
  recommendTemplate: (
    input: { url?: string; file?: File | null; locale?: string; aspect?: 'portrait' | 'landscape' },
    signal?: AbortSignal,
  ): Promise<unknown> => {
    const body = new FormData()
    if (input.url) body.append('url', input.url)
    if (input.file) body.append('header', input.file.slice(0, 1024 * 1024), 'clip.mp4')
    if (input.aspect) body.append('aspect', input.aspect)
    let savedLocale: string | null = null
    try {
      const stored = typeof localStorage !== 'undefined' ? localStorage.getItem('autoclip.language') : null
      if (stored && stored !== 'system') savedLocale = stored
    } catch { /* storage unavailable */ }
    const locale = input.locale || savedLocale || (typeof navigator !== 'undefined' ? navigator.language : '')
    if (locale) body.append('locale', locale)
    return api.post('/studio/template-recommend', body, {
      headers: { 'Content-Type': 'multipart/form-data' },
      signal,
      timeout: 2000,
    })
  },
}
export { errorText, errorCode } from './errorText'

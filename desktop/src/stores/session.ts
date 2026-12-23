import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/lib/api'
import type {
  ContextSnapshot,
  CreateRunPayload,
  LoopDirectiveEvent,
  LiveModelSnapshot,
  PendingInteraction,
  RunDetailResponse,
  RunListItem,
  TraceEvent,
} from '@/lib/types'
import { useAppStore } from './app'
import { useInspectorStore } from './inspector'
import { useProjectsStore } from './projects'

export const useSessionStore = defineStore('session', () => {
  const runs = ref<RunListItem[]>([])
  const activeRunId = ref<string | null>(null)
  const activeDetail = ref<RunDetailResponse | null>(null)
  const loopDirectives = ref<LoopDirectiveEvent[]>([])
  const searchQuery = ref('')
  const draftPrompt = ref('')
  const draftPinMessage = ref(false)
  const isSubmitting = ref(false)
  const errorBanner = ref<string | null>(null)

  let streamUnsubscribe: (() => void) | null = null
  let streamGeneration = 0
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null

  const activeRun = computed<RunListItem | null>(() => activeDetail.value?.run ?? null)

  const isRunning = computed(() => {
    const status = activeDetail.value?.run.status
    return status === 'running'
  })

  const isResumable = computed(() => {
    return Boolean(activeDetail.value?.run.resumable && !isRunning.value)
  })

  const pendingApproval = computed<PendingInteraction | null>(() => {
    return (
      activeDetail.value?.pending_interactions.find((p) => p.kind === 'approval') ?? null
    )
  })

  const pendingReconcile = computed<PendingInteraction | null>(() => {
    return (
      activeDetail.value?.pending_interactions.find((p) => p.kind === 'reconcile') ?? null
    )
  })

  function closeStream(): void {
    streamGeneration++
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer)
      reconnectTimer = null
    }
    if (streamUnsubscribe) {
      streamUnsubscribe()
      streamUnsubscribe = null
    }
  }

  async function fetchRuns(): Promise<void> {
    runs.value = await api.listRuns()
  }

  function upsertRunListItem(item: RunListItem): void {
    const idx = runs.value.findIndex((r) => r.run_id === item.run_id)
    if (idx === -1) {
      runs.value.unshift(item)
    } else {
      runs.value[idx] = { ...item }
    }
  }

  function startNewTask(): void {
    closeStream()
    activeRunId.value = null
    activeDetail.value = null
    loopDirectives.value = []
    errorBanner.value = null
    const app = useAppStore()
    app.setView('workspace')
    const inspector = useInspectorStore()
    inspector.selectedTraceEvent = null
    inspector.refreshWorkspaceFiles(app.currentWorkspace)
  }

  async function selectRun(runId: string): Promise<void> {
    closeStream()
    activeRunId.value = runId
    loopDirectives.value = []
    errorBanner.value = null
    const app = useAppStore()
    app.setView('workspace')

    const generation = streamGeneration
    const detail = await api.getRun(runId)
    if (activeRunId.value !== runId || generation !== streamGeneration) return
    activeDetail.value = detail
    const projectsStore = useProjectsStore()
    if (projectsStore.activeProjectId !== (detail.run.project_id ?? null)) {
      projectsStore.selectProject(detail.run.project_id ?? null, { preserveRunContext: true })
    }
    if (detail.run.workspace) {
      app.currentWorkspace = detail.run.workspace
    }
    if (detail.run.model) {
      app.currentModel = detail.run.model
    }
    app.harnessOptions = { ...detail.harness }
    upsertRunListItem(detail.run)

    const inspector = useInspectorStore()
    inspector.selectedTraceEvent = null
    inspector.refreshWorkspaceFiles(detail.run.workspace, runId)

    if (detail.run.status === 'running' || detail.pending_interactions.length > 0) {
      attachStream(runId)
    }
  }

  function attachStream(runId: string, retries = 0): void {
    closeStream()
    const generation = streamGeneration
    const inspector = useInspectorStore()
    const isCurrent = () => activeRunId.value === runId && streamGeneration === generation
    let ended = false

    async function reconcileStream(): Promise<void> {
      if (!isCurrent()) return
      try {
        const fresh = await api.getRun(runId)
        if (!isCurrent()) return
        activeDetail.value = fresh
        upsertRunListItem(fresh.run)
        inspector.refreshWorkspaceFiles(fresh.run.workspace, runId)
        if (!ended && (fresh.run.status === 'running' || fresh.pending_interactions.length)) {
          scheduleReconnect()
        } else if (!ended) {
          errorBanner.value = null
        }
      } catch (err) {
        if (isCurrent()) {
          errorBanner.value = (err as Error).message
          if (!ended) scheduleReconnect()
        }
      }
    }

    function scheduleReconnect(): void {
      if (!isCurrent() || reconnectTimer !== null) return
      if (retries >= 3) {
        errorBanner.value = 'Live connection lost. Reopen this conversation to reconnect.'
        return
      }
      reconnectTimer = setTimeout(() => {
        reconnectTimer = null
        if (isCurrent()) attachStream(runId, retries + 1)
      }, 400 * 2 ** retries)
    }

    streamUnsubscribe = api.streamRun(runId, {
      onEvent: (eventName, raw) => {
        if (!isCurrent()) return
        const data = raw as Record<string, unknown>

        if (eventName === 'snapshot') {
          const snap = data as unknown as RunDetailResponse
          activeDetail.value = snap
          errorBanner.value = null
          upsertRunListItem(snap.run)
          return
        }

        if (!activeDetail.value) return

        if (eventName === 'model.start' || eventName === 'model.delta') {
          const live = data as unknown as LiveModelSnapshot
          const current = activeDetail.value.live_model
          if (live.run_id !== runId) return
          if (eventName === 'model.start' || !current ||
              (live.attempt_id === current.attempt_id && live.revision >= current.revision)) {
            activeDetail.value.live_model = {
              ...live,
              messages: live.messages ?? (current?.attempt_id === live.attempt_id ? current.messages : undefined),
            }
          }
          return
        }

        if (eventName === 'model.reset') {
          if (activeDetail.value.live_model?.attempt_id === data.attempt_id) {
            activeDetail.value.live_model = null
          }
          return
        }

        if (eventName === 'trace') {
          const ev = data as unknown as TraceEvent
          if (ev.event === 'model.generate' || ev.event === 'run.end' || ev.event === 'run.start') {
            activeDetail.value.live_model = null
          }
          if (ev.event === 'run.start') {
            activeDetail.value.run.status = 'running'
            activeDetail.value.output = null
          }
          const existing = activeDetail.value.events
          const isDup =
            existing.length > 0 &&
            existing[existing.length - 1].timestamp === ev.timestamp &&
            existing[existing.length - 1].event === ev.event &&
            existing[existing.length - 1].step === ev.step &&
            existing[existing.length - 1].call_id === ev.call_id
          if (!isDup) {
            activeDetail.value.events = [...existing, ev]
            activeDetail.value.run.updated_at = ev.timestamp
          }
          if (ev.event === 'step.start') {
            activeDetail.value.run.steps = Math.max(activeDetail.value.run.steps, ev.step)
          } else if (ev.event === 'tool.call') {
            activeDetail.value.run.tool_calls_count += 1
          } else if (ev.event === 'run.end') {
            if (ev.status) activeDetail.value.run.status = ev.status
            if (ev.total_tokens !== undefined) activeDetail.value.run.total_tokens = ev.total_tokens
            if (ev.total_steps !== undefined) activeDetail.value.run.steps = ev.total_steps
            if (ev.tool_calls_count !== undefined)
              activeDetail.value.run.tool_calls_count = ev.tool_calls_count
            if (ev.output !== undefined) activeDetail.value.output = ev.output
          }
          upsertRunListItem(activeDetail.value.run)
          return
        }

        if (eventName === 'context.snapshot') {
          activeDetail.value.context = data as unknown as ContextSnapshot
          return
        }

        if (eventName === 'memory.injected') {
          activeDetail.value.context = {
            ...activeDetail.value.context,
            injected_memories: (data.items as Array<Record<string, unknown>>) || [],
          }
          return
        }

        if (eventName === 'skills.injected') {
          activeDetail.value.context = {
            ...activeDetail.value.context,
            injected_skills: (data.items as Array<Record<string, unknown>>) || [],
          }
          return
        }

        if (eventName === 'workspace.touched') {
          const touched = (data.touched_files as string[]) || []
          activeDetail.value.touched_files = touched
          inspector.refreshWorkspaceFiles(activeDetail.value.run.workspace, runId)
          return
        }

        if (eventName === 'loop.directive') {
          loopDirectives.value = [...loopDirectives.value, data as unknown as LoopDirectiveEvent]
          return
        }

        if (eventName === 'approval.request' || eventName === 'reconcile.request') {
          const item = data as unknown as PendingInteraction
          const list = activeDetail.value.pending_interactions.filter(
            (p) => p.request_id !== item.request_id,
          )
          activeDetail.value.pending_interactions = [...list, item]
          activeDetail.value.run.has_pending_interaction = true
          upsertRunListItem(activeDetail.value.run)
          return
        }

        if (eventName === 'approval.resolved' || eventName === 'reconcile.resolved') {
          const reqId = String(data.request_id || '')
          activeDetail.value.pending_interactions =
            activeDetail.value.pending_interactions.filter((p) => p.request_id !== reqId)
          activeDetail.value.run.has_pending_interaction =
            activeDetail.value.pending_interactions.length > 0
          upsertRunListItem(activeDetail.value.run)
          return
        }

        if (eventName === 'extension.warning') {
          errorBanner.value = String(data.message || 'An extension is unavailable.')
          return
        }

        if (eventName === 'run.error' || eventName === 'run.cancelled') {
          activeDetail.value.live_model = null
          if (typeof data.status === 'string') activeDetail.value.run.status = data.status
          if (typeof data.error === 'string') activeDetail.value.error = data.error
          upsertRunListItem(activeDetail.value.run)
          return
        }

        if (eventName === 'run.status' || eventName === 'stream.end') {
          activeDetail.value.live_model = null
          if (typeof data.status === 'string') {
            activeDetail.value.run.status = data.status
          }
          if (typeof data.resumable === 'boolean') {
            activeDetail.value.run.resumable = data.resumable
          }
          if (typeof data.error === 'string' && data.error) {
            activeDetail.value.error = data.error
          }
          upsertRunListItem(activeDetail.value.run)
          if (eventName === 'stream.end') {
            ended = true
            fetchRuns().catch(() => {})
            void reconcileStream()
          }
        }
      },
      onError: (err) => {
        if (!isCurrent() || ended) return
        errorBanner.value = err.message
        void reconcileStream()
      },
      onClose: () => {
        if (!ended && isCurrent()) void reconcileStream()
      },
    })
  }

  async function sendTask(taskText?: string): Promise<void> {
    const content = (taskText ?? draftPrompt.value).trim()
    if (!content || isSubmitting.value || isRunning.value) return

    const app = useAppStore()
    const projectsStore = useProjectsStore()
    isSubmitting.value = true
    closeStream()
    useInspectorStore().selectedTraceEvent = null
    errorBanner.value = null

    try {
      const payload: CreateRunPayload = {
        task: content,
        project_id: activeRunId.value ? undefined : projectsStore.activeProjectId,
        workspace: app.currentWorkspace || undefined,
        model: app.currentModel || undefined,
        harness: { ...app.harnessOptions },
        pin_message: draftPinMessage.value,
        pinned_constraints: draftPinMessage.value ? [content] : [],
        continue_run_id: activeRunId.value ?? undefined,
      }
      const detail = await api.createRun(payload)
      draftPrompt.value = ''
      draftPinMessage.value = false
      activeRunId.value = detail.run.run_id
      activeDetail.value = detail
      loopDirectives.value = []
      upsertRunListItem(detail.run)
      projectsStore.fetchProjects().catch(() => {})
      attachStream(detail.run.run_id)
    } catch (err) {
      errorBanner.value = (err as Error).message
    } finally {
      isSubmitting.value = false
    }
  }

  async function resumeRunById(runId: string): Promise<void> {
    const app = useAppStore()
    app.setView('workspace')
    closeStream()
    useInspectorStore().selectedTraceEvent = null
    errorBanner.value = null
    try {
      const detail = await api.resumeRun(runId)
      activeRunId.value = detail.run.run_id
      activeDetail.value = detail
      const projectsStore = useProjectsStore()
      if (projectsStore.activeProjectId !== (detail.run.project_id ?? null)) {
        projectsStore.selectProject(detail.run.project_id ?? null, { preserveRunContext: true })
      }
      app.currentWorkspace = detail.run.workspace
      app.currentModel = detail.run.model
      app.harnessOptions = { ...detail.harness }
      upsertRunListItem(detail.run)
      useInspectorStore().refreshWorkspaceFiles(detail.run.workspace, detail.run.run_id)
      attachStream(detail.run.run_id)
    } catch (err) {
      errorBanner.value = (err as Error).message
    }
  }

  async function resumeActiveRun(): Promise<void> {
    if (!activeRunId.value) return
    await resumeRunById(activeRunId.value)
  }

  async function stopActiveRun(): Promise<void> {
    if (!activeRunId.value) return
    await api.stopRun(activeRunId.value)
  }

  async function renameRun(runId: string, title: string): Promise<void> {
    const updated = await api.renameRun(runId, title)
    upsertRunListItem(updated)
    if (activeDetail.value && activeDetail.value.run.run_id === runId) {
      activeDetail.value.run = updated
    }
  }

  async function moveRunToProject(runId: string, projectId: string | null): Promise<void> {
    const updated = await api.updateRunProject(runId, projectId)
    upsertRunListItem(updated)
    const projectsStore = useProjectsStore()
    if (activeDetail.value && activeDetail.value.run.run_id === runId) {
      activeDetail.value.run = updated
      projectsStore.selectProject(updated.project_id ?? null, { preserveRunContext: true })
      useAppStore().currentWorkspace = updated.workspace
      useInspectorStore().refreshWorkspaceFiles(updated.workspace, runId)
    }
    await projectsStore.fetchProjects()
  }

  async function deleteRun(runId: string): Promise<void> {
    await api.deleteRun(runId)
    runs.value = runs.value.filter((r) => r.run_id !== runId)
    if (activeRunId.value === runId) {
      startNewTask()
    }
    const projectsStore = useProjectsStore()
    projectsStore.fetchProjects().catch(() => {})
  }

  async function submitDecision(
    requestId: string,
    kind: 'approval' | 'reconcile',
    decision: string,
  ): Promise<void> {
    if (!activeRunId.value) return
    await api.submitDecision(activeRunId.value, {
      request_id: requestId,
      kind,
      decision,
    })
    if (activeDetail.value) {
      activeDetail.value.pending_interactions =
        activeDetail.value.pending_interactions.filter((p) => p.request_id !== requestId)
      activeDetail.value.run.has_pending_interaction =
        activeDetail.value.pending_interactions.length > 0
    }
  }

  async function toggleConstraintPin(text: string, pin: boolean): Promise<void> {
    if (!activeRunId.value) return
    const updatedCtx = await api.updateConstraint(
      activeRunId.value,
      text,
      pin ? 'pin' : 'unpin',
    )
    if (activeDetail.value) {
      activeDetail.value.context = updatedCtx
    }
  }

  return {
    runs,
    activeRunId,
    activeDetail,
    activeRun,
    loopDirectives,
    searchQuery,
    draftPrompt,
    draftPinMessage,
    isSubmitting,
    errorBanner,
    isRunning,
    isResumable,
    pendingApproval,
    pendingReconcile,
    fetchRuns,
    selectRun,
    startNewTask,
    sendTask,
    resumeRunById,
    resumeActiveRun,
    stopActiveRun,
    renameRun,
    moveRunToProject,
    deleteRun,
    submitDecision,
    toggleConstraintPin,
    closeStream,
  }
})

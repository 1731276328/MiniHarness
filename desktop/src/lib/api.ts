/** Typed REST + SSE client for the local MiniHarness Python sidecar. */

import type {
  CheckpointActionsResponse,
  CheckpointListResponse,
  ConflictStrategy,
  ContextSnapshot,
  CreateRunPayload,
  FetchModelsResponse,
  ExtensionInventory, MCPConfig, MCPStatus, NetworkSettings, SkillPreview,
  GlobalTokenUsage,
  MemoryChainResponse,
  MemoryEntry,
  MemoryListResponse,
  MemoryType,
  ProjectCreatePayload,
  ProjectItem,
  ProjectUpdatePayload,
  RunDetailResponse,
  RunListItem,
  SettingsResponse,
  SettingsUpdatePayload,
  SkillCreatePayload,
  SkillDetailResponse,
  SkillListResponse,
  SkillRoutingStrategy,
  SkillUpdatePayload,
  WorkspaceFileContentResponse,
  WorkspaceFilesResponse,
} from './types'

export interface SSEHandlers {
  onEvent: (eventName: string, data: unknown) => void
  onError?: (err: Error) => void
  onClose?: () => void
}

export class DesktopApiClient {
  baseUrl = 'http://127.0.0.1:8765'
  token = ''

  configure(baseUrl: string, token: string): void {
    this.baseUrl = baseUrl.replace(/\/+$/, '')
    this.token = token
  }

  private headers(extra?: Record<string, string>): Record<string, string> {
    const h: Record<string, string> = {
      'Content-Type': 'application/json',
      ...extra,
    }
    if (this.token) {
      h['Authorization'] = `Bearer ${this.token}`
    }
    return h
  }

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const url = `${this.baseUrl}${path}`
    const resp = await fetch(url, {
      ...init,
      headers: this.headers(init?.headers as Record<string, string> | undefined),
    })
    if (!resp.ok) {
      let detail = `${resp.status} ${resp.statusText}`
      try {
        const body = await resp.json()
        if (body && typeof body.detail === 'string') {
          detail = body.detail
        } else if (body && Array.isArray(body.detail)) {
          detail = body.detail.map((entry: { msg?: string }) => entry.msg || 'Invalid input').join('; ')
        }
      } catch {
        // ignore JSON parse failure
      }
      throw new Error(detail)
    }
    return (await resp.json()) as T
  }

  async health(): Promise<{ status: string; service: string; auth_required: boolean }> {
    const resp = await fetch(`${this.baseUrl}/api/health`)
    if (!resp.ok) throw new Error(`Health check failed (${resp.status})`)
    return resp.json()
  }

  // Settings
  getSettings(): Promise<SettingsResponse> {
    return this.request<SettingsResponse>('/api/settings')
  }

  updateSettings(payload: SettingsUpdatePayload): Promise<SettingsResponse> {
    return this.request<SettingsResponse>('/api/settings', {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  }

  fetchModels(payload?: {
    base_url?: string
    api_key?: string
    save?: boolean
  }): Promise<FetchModelsResponse> {
    return this.request<FetchModelsResponse>('/api/settings/models/fetch', {
      method: 'POST',
      body: JSON.stringify(payload ?? {}),
    })
  }

  // Extension market and MCP host
  listExtensions(): Promise<ExtensionInventory> {
    return this.request('/api/extensions')
  }
  updateNetwork(payload: NetworkSettings): Promise<NetworkSettings> {
    return this.request('/api/extensions/network', { method: 'PUT', body: JSON.stringify(payload) })
  }
  saveMCP(payload: MCPConfig): Promise<MCPConfig> {
    return this.request('/api/extensions/mcp/' + encodeURIComponent(payload.id), { method: 'PUT', body: JSON.stringify(payload) })
  }
  importMCP(payload: unknown): Promise<{ imported: string[] }> {
    return this.request('/api/extensions/mcp/import', { method: 'POST', body: JSON.stringify(payload) })
  }
  testMCP(id: string): Promise<MCPStatus> {
    return this.request('/api/extensions/mcp/' + encodeURIComponent(id) + '/test', { method: 'POST' })
  }
  deleteMCP(id: string): Promise<{ deleted: boolean }> {
    return this.request('/api/extensions/mcp/' + encodeURIComponent(id), { method: 'DELETE' })
  }
  previewSkill(url: string): Promise<SkillPreview> {
    return this.request('/api/extensions/skills/preview', { method: 'POST', body: JSON.stringify({ url }) })
  }
  installSkill(preview_id: string, sha256: string): Promise<{name: string; enabled: boolean}> {
    return this.request('/api/extensions/skills/install', { method: 'POST', body: JSON.stringify({ preview_id, sha256 }) })
  }

  // Projects
  listProjects(): Promise<ProjectItem[]> {
    return this.request<ProjectItem[]>('/api/projects')
  }

  createProject(payload: ProjectCreatePayload): Promise<ProjectItem> {
    return this.request<ProjectItem>('/api/projects', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  updateProject(projectId: string, payload: ProjectUpdatePayload): Promise<ProjectItem> {
    return this.request<ProjectItem>(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  }

  deleteProject(projectId: string): Promise<{ deleted: boolean }> {
    return this.request<{ deleted: boolean }>(`/api/projects/${encodeURIComponent(projectId)}`, {
      method: 'DELETE',
    })
  }

  // Runs
  listRuns(projectId?: string | null): Promise<RunListItem[]> {
    const qs = projectId ? `?project_id=${encodeURIComponent(projectId)}` : ''
    return this.request<RunListItem[]>(`/api/runs${qs}`)
  }

  getGlobalTokenUsage(): Promise<GlobalTokenUsage> {
    return this.request<GlobalTokenUsage>('/api/runs/usage')
  }

  createRun(payload: CreateRunPayload): Promise<RunDetailResponse> {
    return this.request<RunDetailResponse>('/api/runs', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  getRun(runId: string): Promise<RunDetailResponse> {
    return this.request<RunDetailResponse>(`/api/runs/${encodeURIComponent(runId)}`)
  }

  renameRun(runId: string, title: string): Promise<RunListItem> {
    return this.request<RunListItem>(`/api/runs/${encodeURIComponent(runId)}`, {
      method: 'PATCH',
      body: JSON.stringify({ title }),
    })
  }

  updateRunProject(runId: string, projectId: string | null): Promise<RunListItem> {
    return this.request<RunListItem>(`/api/runs/${encodeURIComponent(runId)}`, {
      method: 'PATCH',
      body: JSON.stringify(
        projectId ? { project_id: projectId } : { clear_project: true },
      ),
    })
  }

  deleteRun(runId: string): Promise<{ deleted: boolean }> {
    return this.request<{ deleted: boolean }>(`/api/runs/${encodeURIComponent(runId)}`, {
      method: 'DELETE',
    })
  }

  resumeRun(runId: string): Promise<RunDetailResponse> {
    return this.request<RunDetailResponse>(`/api/runs/${encodeURIComponent(runId)}/resume`, {
      method: 'POST',
    })
  }

  stopRun(runId: string): Promise<{ stopped: boolean }> {
    return this.request<{ stopped: boolean }>(`/api/runs/${encodeURIComponent(runId)}/stop`, {
      method: 'POST',
    })
  }

  submitDecision(
    runId: string,
    payload: { request_id: string; kind: 'approval' | 'reconcile'; decision: string },
  ): Promise<{ status: string; request_id: string; kind: string; decision: string }> {
    return this.request(`/api/runs/${encodeURIComponent(runId)}/decision`, {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  updateConstraint(
    runId: string,
    constraint: string,
    action: 'pin' | 'unpin',
  ): Promise<ContextSnapshot> {
    return this.request<ContextSnapshot>(`/api/runs/${encodeURIComponent(runId)}/constraints`, {
      method: 'POST',
      body: JSON.stringify({ constraint, action }),
    })
  }

  /** Stream run events via Fetch ReadableStream with Authorization Bearer header. */
  streamRun(runId: string, handlers: SSEHandlers): () => void {
    const controller = new AbortController()
    const url = `${this.baseUrl}/api/runs/${encodeURIComponent(runId)}/stream`

    ;(async () => {
      try {
        const resp = await fetch(url, {
          method: 'GET',
          headers: this.headers({ Accept: 'text/event-stream' }),
          signal: controller.signal,
        })
        if (!resp.ok || !resp.body) {
          throw new Error(`Stream connection failed (${resp.status})`)
        }
        const reader = resp.body.getReader()
        const decoder = new TextDecoder()
        let buffer = ''

        while (true) {
          const { done, value } = await reader.read()
          if (done) break
          buffer += decoder.decode(value, { stream: true })

          let idx: number
          while ((idx = buffer.indexOf('\n\n')) !== -1) {
            const rawFrame = buffer.slice(0, idx)
            buffer = buffer.slice(idx + 2)
            this.dispatchSseFrame(rawFrame, handlers.onEvent)
          }
        }
        handlers.onClose?.()
      } catch (err) {
        if ((err as Error).name !== 'AbortError') {
          handlers.onError?.(err as Error)
        }
      }
    })()

    return () => controller.abort()
  }

  private dispatchSseFrame(rawFrame: string, onEvent: (name: string, data: unknown) => void): void {
    const lines = rawFrame.split('\n')
    let eventName = 'message'
    const dataLines: string[] = []
    for (const line of lines) {
      if (!line || line.startsWith(':')) continue
      if (line.startsWith('event:')) {
        eventName = line.slice(6).trim()
      } else if (line.startsWith('data:')) {
        dataLines.push(line.slice(5).trim())
      }
    }
    if (!dataLines.length) return
    try {
      const parsed = JSON.parse(dataLines.join('\n'))
      onEvent(eventName, parsed)
    } catch {
      // ignore malformed keepalive chunk
    }
  }

  // Workspace
  listWorkspaceFiles(workspace?: string, runId?: string): Promise<WorkspaceFilesResponse> {
    const qs = new URLSearchParams()
    if (workspace) qs.set('workspace', workspace)
    if (runId) qs.set('run_id', runId)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return this.request<WorkspaceFilesResponse>(`/api/workspace/files${suffix}`)
  }

  readWorkspaceFile(path: string, workspace?: string): Promise<WorkspaceFileContentResponse> {
    const qs = new URLSearchParams({ path })
    if (workspace) qs.set('workspace', workspace)
    return this.request<WorkspaceFileContentResponse>(`/api/workspace/file?${qs.toString()}`)
  }

  // Memory
  listMemory(params?: {
    q?: string
    memory_type?: MemoryType | ''
    scope?: string
    include_inactive?: boolean
  }): Promise<MemoryListResponse> {
    const qs = new URLSearchParams()
    if (params?.q) qs.set('q', params.q)
    if (params?.memory_type) qs.set('memory_type', params.memory_type)
    if (params?.scope) qs.set('scope', params.scope)
    if (params?.include_inactive) qs.set('include_inactive', 'true')
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return this.request<MemoryListResponse>(`/api/memory${suffix}`)
  }

  getMemoryChain(memoryId: string): Promise<MemoryChainResponse> {
    return this.request<MemoryChainResponse>(`/api/memory/${encodeURIComponent(memoryId)}/chain`)
  }

  createMemory(payload: {
    content: string
    memory_type: MemoryType
    key?: string | null
    confidence?: number
    scope?: string
    mutable?: boolean
    conflict_strategy?: ConflictStrategy
  }): Promise<{ accepted: boolean; memory_id: string | null; reason: string; superseded_ids: string[] }> {
    return this.request('/api/memory', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  updateMemory(
    memoryId: string,
    payload: { content?: string; confidence?: number },
  ): Promise<MemoryEntry> {
    return this.request<MemoryEntry>(`/api/memory/${encodeURIComponent(memoryId)}`, {
      method: 'PATCH',
      body: JSON.stringify(payload),
    })
  }

  deleteMemory(memoryId: string): Promise<{ deleted: boolean }> {
    return this.request<{ deleted: boolean }>(`/api/memory/${encodeURIComponent(memoryId)}`, {
      method: 'DELETE',
    })
  }

  // Skills
  listSkills(params?: { q?: string; strategy?: SkillRoutingStrategy }): Promise<SkillListResponse> {
    const qs = new URLSearchParams()
    if (params?.q) qs.set('q', params.q)
    if (params?.strategy) qs.set('strategy', params.strategy)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return this.request<SkillListResponse>(`/api/skills${suffix}`)
  }

  getSkillDetail(skillName: string): Promise<SkillDetailResponse> {
    return this.request<SkillDetailResponse>(`/api/skills/${encodeURIComponent(skillName)}`)
  }

  toggleSkill(skillName: string, enabled: boolean): Promise<{ name: string; enabled: boolean }> {
    return this.request(`/api/skills/${encodeURIComponent(skillName)}`, {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    })
  }

  createSkill(payload: SkillCreatePayload): Promise<SkillDetailResponse> {
    return this.request<SkillDetailResponse>('/api/skills', {
      method: 'POST',
      body: JSON.stringify(payload),
    })
  }

  updateSkill(skillName: string, payload: SkillUpdatePayload): Promise<SkillDetailResponse> {
    return this.request<SkillDetailResponse>(`/api/skills/${encodeURIComponent(skillName)}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    })
  }

  deleteSkill(skillName: string): Promise<{ deleted: boolean }> {
    return this.request<{ deleted: boolean }>(`/api/skills/${encodeURIComponent(skillName)}`, {
      method: 'DELETE',
    })
  }

  refreshSkills(): Promise<SkillListResponse> {
    return this.request<SkillListResponse>('/api/skills/refresh', { method: 'POST' })
  }

  // Checkpoints & WAL
  listCheckpoints(): Promise<CheckpointListResponse> {
    return this.request<CheckpointListResponse>('/api/checkpoints')
  }

  getCheckpointActions(runId: string): Promise<CheckpointActionsResponse> {
    return this.request<CheckpointActionsResponse>(
      `/api/checkpoints/${encodeURIComponent(runId)}/actions`,
    )
  }
}

export const api = new DesktopApiClient()

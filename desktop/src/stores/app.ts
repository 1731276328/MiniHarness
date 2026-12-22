import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/lib/api'
import { getBackendConnection, pickWorkspaceDir, restartBackend } from '@/lib/tauri'
import type { HarnessOptions, SettingsResponse, SettingsUpdatePayload } from '@/lib/types'

export type NavView = 'workspace' | 'memory' | 'skills' | 'checkpoints'
export type AppearanceMode = 'system' | 'light' | 'dark'

const DEFAULT_HARNESS: HarnessOptions = {
  context_strategy: 'structured',
  context_window: 32000,
  preserve_constraints: true,
  memory_enabled: true,
  memory_strategy: 'retrieve_and_rerank',
  memory_top_k: 5,
  skills_enabled: true,
  skill_strategy: 'hybrid',
  skill_top_k: 3,
  sandbox_mode: 'auto',
  reliable_mode: true,
  max_steps: 15,
  max_run_tokens: null,
}

export const useAppStore = defineStore('app', () => {
  const activeView = ref<NavView>('workspace')
  const sidebarCollapsed = ref(false)
  const inspectorOpen = ref(false)
  const settingsOpen = ref(false)

  const backendConnected = ref(false)
  const backendError = ref<string | null>(null)
  const backendUrl = ref('')

  const settings = ref<SettingsResponse | null>(null)
  const currentWorkspace = ref('')
  const currentModel = ref('gpt-4o-mini')
  const harnessOptions = ref<HarnessOptions>({ ...DEFAULT_HARNESS })
  const appearance = ref<AppearanceMode>('system')

  function applyAppearance(mode: AppearanceMode): void {
    appearance.value = mode
    const root = document.documentElement
    root.classList.remove('light', 'dark')
    if (mode === 'light') root.classList.add('light')
    if (mode === 'dark') root.classList.add('dark')
    try {
      localStorage.setItem('miniharness.appearance', mode)
    } catch {
      // ignore storage errors
    }
  }

  async function bootstrap(): Promise<boolean> {
    try {
      const saved = localStorage.getItem('miniharness.appearance') as AppearanceMode | null
      if (saved === 'light' || saved === 'dark' || saved === 'system') {
        applyAppearance(saved)
      }
    } catch {
      // ignore
    }

    try {
      const conn = await getBackendConnection()
      backendUrl.value = conn.base_url
      api.configure(conn.base_url, conn.token)
      if (!conn.ready && conn.error) {
        backendConnected.value = false
        backendError.value = conn.error
        return false
      }
      await api.health()
      backendConnected.value = true
      backendError.value = null
      await loadSettings()
      return true
    } catch (err) {
      backendConnected.value = false
      backendError.value = (err as Error).message || 'Cannot connect to MiniHarness backend.'
      return false
    }
  }

  async function reconnectBackend(): Promise<boolean> {
    try {
      const conn = await restartBackend()
      backendUrl.value = conn.base_url
      api.configure(conn.base_url, conn.token)
      await api.health()
      backendConnected.value = true
      backendError.value = null
      await loadSettings()
      return true
    } catch (err) {
      backendConnected.value = false
      backendError.value = (err as Error).message
      return false
    }
  }

  async function loadSettings(): Promise<void> {
    const s = await api.getSettings()
    settings.value = s
    if (!currentWorkspace.value) {
      currentWorkspace.value = s.default_workspace
    }
    currentModel.value = s.model
    harnessOptions.value = { ...s.harness }
  }

  async function saveSettings(payload: SettingsUpdatePayload): Promise<SettingsResponse> {
    const updated = await api.updateSettings(payload)
    settings.value = updated
    currentModel.value = updated.model
    if (payload.default_workspace) {
      currentWorkspace.value = updated.default_workspace
    }
    harnessOptions.value = { ...updated.harness }
    return updated
  }

  async function chooseWorkspace(): Promise<string | null> {
    const picked = await pickWorkspaceDir(currentWorkspace.value || settings.value?.default_workspace)
    if (picked) {
      currentWorkspace.value = picked
    }
    return picked
  }

  function setView(view: NavView): void {
    activeView.value = view
  }

  function toggleSidebar(): void {
    sidebarCollapsed.value = !sidebarCollapsed.value
  }

  function toggleInspector(force?: boolean): void {
    inspectorOpen.value = typeof force === 'boolean' ? force : !inspectorOpen.value
  }

  function openSettings(open = true): void {
    settingsOpen.value = open
  }

  return {
    activeView,
    sidebarCollapsed,
    inspectorOpen,
    settingsOpen,
    backendConnected,
    backendError,
    backendUrl,
    settings,
    currentWorkspace,
    currentModel,
    harnessOptions,
    appearance,
    applyAppearance,
    bootstrap,
    reconnectBackend,
    loadSettings,
    saveSettings,
    chooseWorkspace,
    setView,
    toggleSidebar,
    toggleInspector,
    openSettings,
  }
})

import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/lib/api'
import type {
  TraceEvent,
  WorkspaceFileContentResponse,
  WorkspaceFileEntry,
} from '@/lib/types'
import { useAppStore } from './app'

export type WorkspaceInspectorTab = 'context' | 'trace' | 'files'

export const useInspectorStore = defineStore('inspector', () => {
  const activeTab = ref<WorkspaceInspectorTab>('context')
  const selectedTraceEvent = ref<TraceEvent | null>(null)

  const workspaceRoot = ref('')
  const workspaceFiles = ref<WorkspaceFileEntry[]>([])
  const loadingFiles = ref(false)
  const selectedFilePath = ref<string | null>(null)
  const filePreview = ref<WorkspaceFileContentResponse | null>(null)
  const loadingPreview = ref(false)
  const previewError = ref<string | null>(null)

  function openTab(tab: WorkspaceInspectorTab): void {
    activeTab.value = tab
    const app = useAppStore()
    app.toggleInspector(true)
  }

  function inspectTraceEvent(event: TraceEvent): void {
    selectedTraceEvent.value = event
    openTab('trace')
  }

  async function refreshWorkspaceFiles(workspace?: string, runId?: string): Promise<void> {
    loadingFiles.value = true
    try {
      const resp = await api.listWorkspaceFiles(workspace, runId)
      workspaceRoot.value = resp.workspace
      workspaceFiles.value = resp.files
    } catch {
      workspaceFiles.value = []
    } finally {
      loadingFiles.value = false
    }
  }

  async function openWorkspaceFile(relPath: string, workspace?: string): Promise<void> {
    selectedFilePath.value = relPath
    openTab('files')
    loadingPreview.value = true
    previewError.value = null
    try {
      const app = useAppStore()
      filePreview.value = await api.readWorkspaceFile(relPath, workspace || app.currentWorkspace)
    } catch (err) {
      filePreview.value = null
      previewError.value = (err as Error).message
    } finally {
      loadingPreview.value = false
    }
  }

  return {
    activeTab,
    selectedTraceEvent,
    workspaceRoot,
    workspaceFiles,
    loadingFiles,
    selectedFilePath,
    filePreview,
    loadingPreview,
    previewError,
    openTab,
    inspectTraceEvent,
    refreshWorkspaceFiles,
    openWorkspaceFile,
  }
})

import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { api } from '@/lib/api'
import type {
  ProjectColor,
  ProjectCreatePayload,
  ProjectItem,
  ProjectUpdatePayload,
} from '@/lib/types'
import { useAppStore } from './app'
import { useInspectorStore } from './inspector'

export const PROJECT_COLOR_CSS: Record<ProjectColor, string> = {
  blue: 'var(--accent-blue)',
  purple: 'var(--accent-purple)',
  green: 'var(--accent-green)',
  orange: 'var(--accent-orange)',
  teal: 'var(--accent-teal)',
  red: 'var(--accent-red)',
}

export const useProjectsStore = defineStore('projects', () => {
  const projects = ref<ProjectItem[]>([])
  const activeProjectId = ref<string | null>(null)
  const loading = ref(false)
  const dialogOpen = ref(false)
  const editingProject = ref<ProjectItem | null>(null)

  const activeProject = computed<ProjectItem | null>(() => {
    if (!activeProjectId.value) return null
    return projects.value.find((p) => p.project_id === activeProjectId.value) ?? null
  })

  function projectById(projectId: string | null | undefined): ProjectItem | null {
    if (!projectId) return null
    return projects.value.find((p) => p.project_id === projectId) ?? null
  }

  async function fetchProjects(): Promise<void> {
    loading.value = true
    try {
      projects.value = await api.listProjects()
      if (
        activeProjectId.value &&
        !projects.value.some((p) => p.project_id === activeProjectId.value)
      ) {
        activeProjectId.value = null
      }
    } finally {
      loading.value = false
    }
  }

  function selectProject(projectId: string | null, opts?: { switchToWorkspace?: boolean; preserveRunContext?: boolean }): void {
    activeProjectId.value = projectById(projectId)?.project_id ?? null
    const app = useAppStore()
    // Opening a historical conversation selects its parent folder, but its
    // own workspace/model/settings are authoritative, not project's defaults.
    if (opts?.preserveRunContext) {
      if (opts.switchToWorkspace) app.setView('workspace')
      return
    }
    const inspector = useInspectorStore()

    const proj = projectById(projectId)
    if (proj) {
      app.currentWorkspace = proj.workspace
      if (proj.default_model) {
        app.currentModel = proj.default_model
      }
      if (proj.default_harness) {
        app.harnessOptions = { ...proj.default_harness }
      }
      inspector.refreshWorkspaceFiles(proj.workspace)
    } else if (app.settings?.default_workspace) {
      app.currentWorkspace = app.settings.default_workspace
      inspector.refreshWorkspaceFiles(app.settings.default_workspace)
    }

    if (opts?.switchToWorkspace) {
      app.setView('workspace')
    }
  }

  function openCreateDialog(): void {
    editingProject.value = null
    dialogOpen.value = true
  }

  function openEditDialog(project: ProjectItem): void {
    editingProject.value = project
    dialogOpen.value = true
  }

  async function createProject(payload: ProjectCreatePayload): Promise<ProjectItem> {
    const created = await api.createProject(payload)
    projects.value = [created, ...projects.value]
    selectProject(created.project_id, { switchToWorkspace: true })
    return created
  }

  async function updateProject(
    projectId: string,
    payload: ProjectUpdatePayload,
  ): Promise<ProjectItem> {
    const updated = await api.updateProject(projectId, payload)
    const idx = projects.value.findIndex((p) => p.project_id === projectId)
    if (idx !== -1) {
      projects.value[idx] = updated
    }
    if (activeProjectId.value === projectId) {
      const app = useAppStore()
      app.currentWorkspace = updated.workspace
      if (updated.default_model) {
        app.currentModel = updated.default_model
      }
    }
    return updated
  }

  async function deleteProject(projectId: string): Promise<void> {
    await api.deleteProject(projectId)
    projects.value = projects.value.filter((p) => p.project_id !== projectId)
    if (activeProjectId.value === projectId) {
      selectProject(null)
    }
  }

  return {
    projects,
    activeProjectId,
    activeProject,
    loading,
    dialogOpen,
    editingProject,
    projectById,
    fetchProjects,
    selectProject,
    openCreateDialog,
    openEditDialog,
    createProject,
    updateProject,
    deleteProject,
  }
})

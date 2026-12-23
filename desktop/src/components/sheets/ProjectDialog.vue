<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { FolderOpen } from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { PROJECT_COLOR_CSS, useProjectsStore } from '@/stores/projects'
import { useSessionStore } from '@/stores/session'
import { pickWorkspaceDir } from '@/lib/tauri'
import type { ProjectColor } from '@/lib/types'
import UiDialog from '@/components/ui/UiDialog.vue'
import UiButton from '@/components/ui/UiButton.vue'

const app = useAppStore()
const projectsStore = useProjectsStore()
const session = useSessionStore()

const submitting = ref(false)
const formError = ref<string | null>(null)

const COLORS: ProjectColor[] = ['blue', 'purple', 'green', 'orange', 'teal', 'red']

const form = reactive({
  name: '',
  workspace: '',
  description: '',
  instructions: '',
  color: 'blue' as ProjectColor,
  default_model: '',
})

watch(
  () => projectsStore.dialogOpen,
  (open) => {
    if (!open) return
    formError.value = null
    const editing = projectsStore.editingProject
    if (editing) {
      form.name = editing.name
      form.workspace = editing.workspace
      form.description = editing.description
      form.instructions = editing.instructions
      form.color = editing.color
      form.default_model = editing.default_model || ''
    } else {
      form.name = ''
      form.workspace = app.currentWorkspace || app.settings?.default_workspace || ''
      form.description = ''
      form.instructions = ''
      form.color = 'blue'
      form.default_model = ''
    }
  },
)

async function chooseFolder(): Promise<void> {
  const picked = await pickWorkspaceDir(form.workspace || app.currentWorkspace)
  if (!picked) return
  form.workspace = picked
  if (!form.name.trim()) {
    const base = picked.replace(/\/+$/, '').split('/').pop()
    if (base) form.name = base
  }
}

async function handleSubmit(): Promise<void> {
  formError.value = null
  if (!form.name.trim()) {
    formError.value = 'Project name is required.'
    return
  }
  if (!form.workspace.trim()) {
    formError.value = 'Workspace directory is required.'
    return
  }

  submitting.value = true
  try {
    const editing = projectsStore.editingProject
    if (editing) {
      await projectsStore.updateProject(editing.project_id, {
        name: form.name.trim(),
        workspace: form.workspace.trim(),
        description: form.description.trim(),
        instructions: form.instructions.trim(),
        color: form.color,
        default_model: form.default_model.trim() || undefined,
        clear_default_model: !form.default_model.trim(),
      })
    } else {
      await projectsStore.createProject({
        name: form.name.trim(),
        workspace: form.workspace.trim(),
      })
      session.startNewTask()
    }
    projectsStore.dialogOpen = false
  } catch (err) {
    formError.value = (err as Error).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <UiDialog
    :open="projectsStore.dialogOpen"
    :title="projectsStore.editingProject ? 'Edit Project' : 'New Project'"
    :description="projectsStore.editingProject ? 'Manage this project and its defaults.' : 'Choose a name and a local folder.'"
    :max-width-class="projectsStore.editingProject ? 'max-w-[520px]' : 'max-w-[420px]'"
    @update:open="projectsStore.dialogOpen = $event"
  >
    <div class="p-5 space-y-3.5 text-[12.5px]">
      <div class="space-y-1.5">
        <label for="project-name" class="text-[12px] font-medium text-[var(--text-secondary)]">Name</label>
        <input
          id="project-name"
          v-model="form.name"
          type="text"
          placeholder="Project name"
          class="w-full h-9 rounded-[8px] bg-[var(--bg-subtle)]/70 px-3 text-[13px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
        />
      </div>

      <!-- Workspace Directory -->
      <div class="space-y-1">
        <label for="project-location" class="text-[12px] font-medium text-[var(--text-secondary)]">Location</label>
        <div class="flex gap-2">
          <input
            id="project-location"
            v-model="form.workspace"
            type="text"
            placeholder="/path/to/your/project"
            class="min-w-0 flex-1 h-9 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
          <UiButton variant="secondary" size="md" @click="chooseFolder">
            <FolderOpen class="h-3.5 w-3.5" />
            Choose…
          </UiButton>
        </div>
      </div>

      <details v-if="projectsStore.editingProject" class="rounded-[9px] border border-[var(--border-hairline)] px-3 py-2">
        <summary class="cursor-pointer text-[12px] font-medium text-[var(--text-secondary)]">Advanced settings</summary>
        <div class="mt-3 space-y-3">
          <div class="flex items-center gap-2">
            <span class="text-[11.5px] text-[var(--text-secondary)]">Color</span>
            <button v-for="c in COLORS" :key="c" type="button"
              class="h-5 w-5 rounded-full cursor-pointer"
              :class="form.color === c ? 'ring-2 ring-offset-2 ring-[var(--text-secondary)]' : 'opacity-70 hover:opacity-100'"
              :style="{ backgroundColor: PROJECT_COLOR_CSS[c] }"
              :aria-label="c" :aria-pressed="form.color === c" @click="form.color = c" />
          </div>
          <!-- Description -->
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Description (optional)
            </label>
            <input
              v-model="form.description"
              type="text"
              placeholder="Short summary of this project…"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
            />
          </div>

          <!-- Project Instructions -->
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Project Instructions (injected into Agent system prompt for all tasks in this project)
            </label>
            <textarea
              v-model="form.instructions"
              rows="4"
              placeholder="Coding conventions, key paths, rules, or domain guidelines for this project…"
              class="w-full rounded-[8px] bg-[var(--bg-subtle)]/70 p-2.5 font-mono-code text-[11.5px] leading-relaxed hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
            />
          </div>

          <!-- Optional Default Model -->
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Default Model Override (optional)
            </label>
            <select
              v-model="form.default_model"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none"
            >
              <option value="">Use global default ({{ app.settings?.model || app.currentModel }})</option>
              <option v-for="m in app.settings?.available_models ?? []" :key="m" :value="m">
                {{ m }}
              </option>
            </select>
          </div>

        </div>
      </details>

      <div v-if="formError" class="text-[11.5px] text-[var(--accent-red)]">{{ formError }}</div>

      <div class="flex items-center justify-end gap-2 pt-2 hairline-t">
        <UiButton variant="ghost" size="md" @click="projectsStore.dialogOpen = false">
          Cancel
        </UiButton>
        <UiButton variant="primary" size="md" :disabled="submitting" @click="handleSubmit">
          {{
            submitting
              ? 'Saving…'
              : projectsStore.editingProject
                ? 'Save Project'
                : 'Create Project'
          }}
        </UiButton>
      </div>
    </div>
  </UiDialog>
</template>

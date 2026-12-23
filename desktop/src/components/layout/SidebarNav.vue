<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  ArrowUpRight, Brain, ChevronDown, ChevronRight, Folder, FolderOpen,
  History, MoreHorizontal, Pencil, Plus, Search, Settings, Store, Package, Trash2,
} from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { PROJECT_COLOR_CSS, useProjectsStore } from '@/stores/projects'
import { useMemoryStore } from '@/stores/memory'
import { useSkillsStore } from '@/stores/skills'
import { useCheckpointStore } from '@/stores/checkpoint'
import { revealInFinder } from '@/lib/tauri'
import { buildConversationTree } from '@/lib/conversationTree'
import type { ProjectItem } from '@/lib/types'
import UiPopover from '@/components/ui/UiPopover.vue'
import BrandMark from '@/components/ui/BrandMark.vue'
import ConversationRow from './ConversationRow.vue'
import GlobalUsage from './GlobalUsage.vue'

const app = useAppStore()
const session = useSessionStore()
const projectsStore = useProjectsStore()
const memoryStore = useMemoryStore()
const skillsStore = useSkillsStore()
const checkpointStore = useCheckpointStore()

const projectMenuId = ref<string | null>(null)
const collapsed = ref(new Set<string>())
const searching = computed(() => !!session.searchQuery.trim())
const tree = computed(() => buildConversationTree(projectsStore.projects, session.runs, session.searchQuery))
const memoryCount = computed(() => memoryStore.total)
const skillsCount = computed(() => skillsStore.skills.length)
const checkpointsCount = computed(() => checkpointStore.checkpoints.length)

function expandProject(projectId: string): void {
  const next = new Set(collapsed.value)
  next.delete(projectId)
  collapsed.value = next
}

watch(() => projectsStore.activeProjectId, (id) => { if (id) expandProject(id) })

function isExpanded(projectId: string): boolean {
  return searching.value || !collapsed.value.has(projectId)
}

function toggleProject(projectId: string): void {
  const next = new Set(collapsed.value)
  if (next.has(projectId)) next.delete(projectId)
  else next.add(projectId)
  collapsed.value = next
}

function handleSelectProject(projectId: string | null): void {
  projectMenuId.value = null
  if (projectId) expandProject(projectId)
  projectsStore.selectProject(projectId, { switchToWorkspace: true })
  session.startNewTask()
}

function handleEditProject(project: ProjectItem): void {
  projectMenuId.value = null
  projectsStore.openEditDialog(project)
}

async function handleRevealProject(project: ProjectItem): Promise<void> {
  projectMenuId.value = null
  await revealInFinder(project.workspace)
}

async function handleDeleteProject(project: ProjectItem): Promise<void> {
  projectMenuId.value = null
  if (!window.confirm(`Delete project "${project.name}"? Your files and conversations will be kept.`)) return
  const selectedRun = session.activeRun?.project_id === project.project_id ? session.activeRunId : null
  try {
    await projectsStore.deleteProject(project.project_id)
    await session.fetchRuns()
    if (selectedRun) await session.selectRun(selectedRun)
  } catch (err) { session.errorBanner = (err as Error).message }
}

function openHarnessSection(view: 'memory' | 'skills' | 'checkpoints'): void {
  app.setView(view)
  if (view === 'memory') memoryStore.fetchMemories()
  if (view === 'skills') skillsStore.fetchSkills()
  if (view === 'checkpoints') checkpointStore.fetchCheckpoints()
}
</script>

<template>
  <aside
    class="mh-sidebar w-[236px] shrink-0 h-full flex flex-col select-none"
  >
    <!-- macOS window controls remain unobstructed -->
    <div data-tauri-drag-region class="h-[40px] shrink-0" />
    <div data-tauri-drag-region class="flex shrink-0 items-center gap-2.5 px-3 pb-3 pt-1">
      <div data-tauri-drag-region class="mh-brand-mark">
        <BrandMark :size="21" />
      </div>
      <div data-tauri-drag-region class="min-w-0">
        <div data-tauri-drag-region class="text-[15px] leading-tight font-semibold tracking-[-0.03em]">MiniHarness</div>
        <div data-tauri-drag-region class="text-[10.5px] text-[var(--text-tertiary)]">Local workspace</div>
      </div>
    </div>

    <!-- 1. New Task + Search -->
    <div data-tauri-drag-region="false" class="px-3 pb-2.5 space-y-2">
      <button
        type="button"
        class="mh-new-task w-full h-9 rounded-[8px] text-[13px] font-medium flex items-center justify-between px-2.5 transition-colors cursor-pointer"
        @click="session.startNewTask()"
      >
        <span class="flex items-center gap-1.5 truncate">
          <Plus class="h-3.5 w-3.5 shrink-0" />
          <span class="truncate">
            {{
              projectsStore.activeProject
                ? `New in ${projectsStore.activeProject.name}`
                : 'New Task'
            }}
          </span>
        </span>
        <kbd class="text-[10.5px] text-[var(--text-tertiary)] font-sans shrink-0">⌘N</kbd>
      </button>

      <div class="relative">
        <Search
          class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-[var(--text-tertiary)]"
        />
        <input
          v-model="session.searchQuery"
          type="text"
          placeholder="Search conversations…"
          class="w-full h-8 rounded-[9px] hairline-all bg-[var(--bg-subtle)] pl-7 pr-2.5 text-[12px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35 transition-shadow"
        />
      </div>
    </div>

    <!-- 4. HARNESS Control Plane Navigation -->
    <div class="px-2 pb-3 space-y-0.5 shrink-0">
      <div class="px-2 pb-1 mh-section-label font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
        Harness
      </div>

      <button
        type="button"
        class="mh-nav-row w-full flex items-center justify-between rounded-[9px] px-2.5 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="
          app.activeView === 'memory'
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
            : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
        "
        :aria-current="app.activeView === 'memory' ? 'page' : undefined"
        @click="openHarnessSection('memory')"
      >
        <span class="flex items-center gap-2">
          <Brain class="h-3.5 w-3.5 text-[var(--accent-purple)]" />
          Memory
        </span>
        <span class="tabular-nums text-[11px] text-[var(--text-tertiary)]">
          {{ memoryCount }}
        </span>
      </button>

      <button
        type="button"
        class="mh-nav-row w-full flex items-center justify-between rounded-[9px] px-2.5 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="
          app.activeView === 'skills'
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
            : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
        "
        :aria-current="app.activeView === 'skills' ? 'page' : undefined"
        @click="openHarnessSection('skills')"
      >
        <span class="flex items-center gap-2">
          <Package class="h-4 w-4 text-[var(--text-secondary)]" />
          Skills
        </span>
        <span class="tabular-nums text-[11px] text-[var(--text-tertiary)]">
          {{ skillsCount }}
        </span>
      </button>

      <button type="button"
        class="mh-nav-row w-full flex items-center gap-2 rounded-[9px] px-2.5 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="app.activeView === 'extensions' ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium' : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'"
        :aria-current="app.activeView === 'extensions' ? 'page' : undefined"
        @click="app.setView('extensions')">
        <Store class="h-4 w-4 text-[var(--text-secondary)]" /> Extensions
      </button>

      <button
        type="button"
        class="mh-nav-row w-full flex items-center justify-between rounded-[9px] px-2.5 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="
          app.activeView === 'checkpoints'
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
            : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
        "
        :aria-current="app.activeView === 'checkpoints' ? 'page' : undefined"
        @click="openHarnessSection('checkpoints')"
      >
        <span class="flex items-center gap-2">
          <History class="h-4 w-4 text-[var(--text-secondary)]" />
          Checkpoints
        </span>
        <span class="tabular-nums text-[11px] text-[var(--text-tertiary)]">
          {{ checkpointsCount }}
        </span>
      </button>
    </div>


    <!-- Project folders and independent conversations share one navigation tree. -->
    <div class="flex-1 min-h-0 overflow-y-auto px-2 py-1 space-y-2.5">
      <section class="space-y-0.5">
        <div class="mh-tree-heading">
          <span>Projects</span>
          <button type="button" class="mh-tree-action" title="New project" aria-label="New project"
            @click="projectsStore.openCreateDialog()"><Plus class="h-4 w-4" /></button>
        </div>

        <div v-for="folder in tree.folders" :key="folder.project.project_id" class="space-y-0.5">
          <div class="mh-project-folder group" :class="{ 'is-active': app.activeView === 'workspace' && projectsStore.activeProjectId === folder.project.project_id && !session.activeRunId, 'menu-open': projectMenuId === folder.project.project_id }">
            <button type="button" class="mh-folder-toggle" :aria-expanded="isExpanded(folder.project.project_id)"
              :aria-label="`${isExpanded(folder.project.project_id) ? 'Collapse' : 'Expand'} ${folder.project.name}`"
              @click="toggleProject(folder.project.project_id)">
              <ChevronDown v-if="isExpanded(folder.project.project_id)" class="h-3.5 w-3.5" />
              <ChevronRight v-else class="h-3.5 w-3.5" />
            </button>
            <button type="button" class="mh-folder-select" :title="folder.project.workspace"
              :aria-current="projectsStore.activeProjectId === folder.project.project_id && app.activeView === 'workspace' && !session.activeRunId ? 'page' : undefined"
              @click="handleSelectProject(folder.project.project_id)"
              @contextmenu.prevent="projectMenuId = folder.project.project_id">
              <component :is="isExpanded(folder.project.project_id) ? FolderOpen : Folder" class="h-4 w-4 shrink-0" :stroke-width="1.65"
                :style="{ color: PROJECT_COLOR_CSS[folder.project.color] }" />
              <span class="truncate flex-1 text-left">{{ folder.project.name }}</span>
            </button>
            <span class="mh-folder-count">{{ folder.count }}</span>
            <div class="mh-folder-actions">
              <button type="button" class="mh-tree-action" title="New conversation in project" aria-label="New conversation in project"
                @click="handleSelectProject(folder.project.project_id)"><Plus class="h-3.5 w-3.5" /></button>
              <UiPopover :open="projectMenuId === folder.project.project_id" side="right" align="start" :side-offset="5"
                content-class="w-[165px] p-1.5 rounded-[9px]"
                @update:open="projectMenuId = $event ? folder.project.project_id : null">
                <template #trigger>
                  <button type="button" class="mh-tree-action" title="Project options" aria-label="Project options"><MoreHorizontal class="h-4 w-4" /></button>
                </template>
                <button class="mh-tree-menu-item" @click="handleEditProject(folder.project)"><Pencil class="h-3.5 w-3.5" /> Edit project</button>
                <button class="mh-tree-menu-item" @click="handleRevealProject(folder.project)"><ArrowUpRight class="h-3.5 w-3.5" /> Reveal in Finder</button>
                <button class="mh-tree-menu-item text-[var(--accent-red)]" @click="handleDeleteProject(folder.project)"><Trash2 class="h-3.5 w-3.5" /> Delete project</button>
              </UiPopover>
            </div>
          </div>
          <div v-if="isExpanded(folder.project.project_id)" class="mh-folder-children">
            <ConversationRow v-for="item in folder.children" :key="item.run_id" :item="item" />
            <div v-if="!folder.children.length" class="mh-tree-empty">{{ searching ? 'No matches' : 'No conversations' }}</div>
          </div>
        </div>
        <button v-if="!projectsStore.projects.length && !searching" type="button"
          class="mh-tree-empty flex items-center gap-1.5 cursor-pointer hover:text-[var(--text-primary)]"
          @click="projectsStore.openCreateDialog()"><Folder class="h-3.5 w-3.5" /> Create a project</button>
      </section>

      <section class="space-y-0.5">
        <div class="mh-tree-heading">
          <span>Conversations</span>
          <button type="button" class="mh-tree-action" title="New conversation outside projects" aria-label="New independent conversation"
            @click="handleSelectProject(null)"><Plus class="h-4 w-4" /></button>
        </div>
        <ConversationRow v-for="item in tree.standalone" :key="item.run_id" :item="item" />
        <div v-if="!tree.standalone.length" class="mh-tree-empty">{{ searching ? 'No matches' : 'No independent conversations' }}</div>
      </section>
    </div>

    <GlobalUsage />
    <!-- 5. Bottom: Settings & Local Python Connection Indicator -->
    <div class="px-3 py-2.5 hairline-t flex items-center justify-between gap-2">
      <button
        type="button"
        class="flex items-center gap-1.5 rounded-[7px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
        title="Settings (⌘,)"
        @click="app.openSettings(true)"
      >
        <Settings class="h-3.5 w-3.5" />
        <span>Settings</span>
      </button>

      <button
        type="button"
        class="flex items-center gap-1.5 rounded-full px-2 py-0.5 text-[11px] text-[var(--text-tertiary)] hover:bg-[var(--bg-subtle)] transition-colors cursor-pointer"
        :title="
          app.backendConnected
            ? `Connected to Python Harness (${app.backendUrl})`
            : app.backendError || 'Disconnected — click to reconnect'
        "
        @click="!app.backendConnected && app.reconnectBackend()"
      >
        <span
          class="h-1.5 w-1.5 rounded-full"
          :style="{
            backgroundColor: app.backendConnected
              ? 'var(--accent-green)'
              : 'var(--accent-red)',
          }"
        />
        <span>{{ app.backendConnected ? 'Harness' : 'Offline' }}</span>
      </button>
    </div>
  </aside>
</template>

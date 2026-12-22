<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  Brain,
  History,
  MoreHorizontal,
  Pencil,
  Play,
  Plus,
  Search,
  Settings,
  Sparkles,
  Trash2,
} from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { useMemoryStore } from '@/stores/memory'
import { useSkillsStore } from '@/stores/skills'
import { useCheckpointStore } from '@/stores/checkpoint'
import type { RunListItem } from '@/lib/types'

const app = useAppStore()
const session = useSessionStore()
const memoryStore = useMemoryStore()
const skillsStore = useSkillsStore()
const checkpointStore = useCheckpointStore()

const contextMenuRunId = ref<string | null>(null)
const renamingRunId = ref<string | null>(null)
const renameDraft = ref('')

const memoryCount = computed(() => memoryStore.total)
const skillsCount = computed(() => skillsStore.skills.length)
const checkpointsCount = computed(() => checkpointStore.checkpoints.length)

function statusDotClass(item: RunListItem): string {
  if (item.has_pending_interaction || item.status === 'paused_reconciliation') {
    return 'bg-[var(--accent-orange)] pulse-dot'
  }
  if (item.status === 'running') {
    return 'bg-[var(--accent-blue)] pulse-dot'
  }
  if (item.status === 'completed') {
    return 'bg-[var(--accent-green)]'
  }
  if (item.status === 'failed' || item.status === 'aborted_loop') {
    return 'bg-[var(--accent-red)]'
  }
  if (item.status === 'budget_exceeded' || item.status === 'max_steps_exceeded') {
    return 'bg-[var(--accent-orange)]'
  }
  return 'bg-[var(--text-tertiary)]'
}

function openRunMenu(runId: string, ev: MouseEvent): void {
  ev.preventDefault()
  ev.stopPropagation()
  contextMenuRunId.value = contextMenuRunId.value === runId ? null : runId
}

function beginRename(item: RunListItem): void {
  contextMenuRunId.value = null
  renamingRunId.value = item.run_id
  renameDraft.value = item.title
}

async function commitRename(runId: string): Promise<void> {
  const title = renameDraft.value.trim()
  renamingRunId.value = null
  if (title) {
    await session.renameRun(runId, title)
  }
}

async function handleDelete(runId: string): Promise<void> {
  contextMenuRunId.value = null
  await session.deleteRun(runId)
  await checkpointStore.fetchCheckpoints()
}

async function handleResume(runId: string): Promise<void> {
  contextMenuRunId.value = null
  await session.resumeRunById(runId)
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
    class="w-[236px] shrink-0 h-full sidebar-vibrancy hairline-r flex flex-col select-none"
    @click="contextMenuRunId = null"
  >
    <!-- macOS Traffic Lights Safe Zone + Drag Region -->
    <div data-tauri-drag-region class="h-[52px] shrink-0 flex items-center justify-end px-3">
      <span
        data-tauri-drag-region
        class="text-[11px] font-semibold tracking-wide text-[var(--text-tertiary)] uppercase"
      >
        MiniHarness
      </span>
    </div>

    <!-- 1. New Task + Search -->
    <div class="px-3 pb-2.5 space-y-2">
      <button
        type="button"
        class="w-full h-8 rounded-[8px] bg-[var(--accent-blue)] text-white text-[12.5px] font-medium flex items-center justify-between px-2.5 hover:brightness-105 active:brightness-95 transition-all cursor-pointer shadow-xs"
        @click="session.startNewTask()"
      >
        <span class="flex items-center gap-1.5">
          <Plus class="h-3.5 w-3.5" />
          New Task
        </span>
        <kbd class="text-[10.5px] opacity-75 font-sans">⌘N</kbd>
      </button>

      <div class="relative">
        <Search
          class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-[var(--text-tertiary)]"
        />
        <input
          v-model="session.searchQuery"
          type="text"
          placeholder="Search tasks…"
          class="w-full h-7 rounded-[7px] bg-[var(--bg-subtle)] pl-7 pr-2.5 text-[12px] text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35 transition-shadow"
        />
      </div>
    </div>

    <!-- 2. Recent Tasks -->
    <div class="flex-1 overflow-y-auto px-2 py-1 space-y-3">
      <div v-if="session.groupedRuns.length === 0" class="px-2 py-6 text-center">
        <p class="text-[11.5px] text-[var(--text-tertiary)]">No tasks yet</p>
      </div>

      <div v-for="group in session.groupedRuns" :key="group.label" class="space-y-0.5">
        <div class="px-2 py-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
          {{ group.label }}
        </div>

        <div
          v-for="item in group.items"
          :key="item.run_id"
          class="group relative"
        >
          <div
            v-if="renamingRunId === item.run_id"
            class="px-1.5 py-1"
            @click.stop
          >
            <input
              v-model="renameDraft"
              type="text"
              autofocus
              class="w-full h-6 rounded-[6px] bg-[var(--bg-card)] px-2 text-[12px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/40"
              @keydown.enter="commitRename(item.run_id)"
              @keydown.escape="renamingRunId = null"
              @blur="commitRename(item.run_id)"
            />
          </div>

          <button
            v-else
            type="button"
            class="w-full flex items-center gap-2 rounded-[8px] px-2 py-1.5 text-left transition-colors cursor-pointer"
            :class="
              app.activeView === 'workspace' && session.activeRunId === item.run_id
                ? 'bg-[var(--bg-selected)] text-[var(--text-primary)] font-medium'
                : 'text-[var(--text-primary)]/90 hover:bg-[var(--bg-subtle)]'
            "
            @click="session.selectRun(item.run_id)"
            @contextmenu="openRunMenu(item.run_id, $event)"
          >
            <span
              class="h-2 w-2 shrink-0 rounded-full"
              :class="statusDotClass(item)"
              :title="item.status"
            />
            <span class="flex-1 truncate text-[12.5px]">{{ item.title }}</span>
            <span
              class="opacity-0 group-hover:opacity-100 h-5 w-5 inline-flex items-center justify-center rounded-[5px] hover:bg-[var(--bg-subtle-hover)] text-[var(--text-secondary)]"
              @click="openRunMenu(item.run_id, $event)"
            >
              <MoreHorizontal class="h-3.5 w-3.5" />
            </span>
          </button>

          <!-- Context menu popover -->
          <div
            v-if="contextMenuRunId === item.run_id"
            class="absolute right-1 top-8 z-40 w-[144px] rounded-[9px] glass-surface p-1 text-[12px]"
            style="box-shadow: var(--shadow-popover)"
            @click.stop
          >
            <button
              v-if="item.resumable"
              type="button"
              class="w-full flex items-center gap-2 rounded-[6px] px-2 py-1.5 text-left hover:bg-[var(--bg-subtle)] cursor-pointer text-[var(--accent-blue)]"
              @click="handleResume(item.run_id)"
            >
              <Play class="h-3.5 w-3.5" />
              Resume
            </button>
            <button
              type="button"
              class="w-full flex items-center gap-2 rounded-[6px] px-2 py-1.5 text-left hover:bg-[var(--bg-subtle)] cursor-pointer"
              @click="beginRename(item)"
            >
              <Pencil class="h-3.5 w-3.5 text-[var(--text-secondary)]" />
              Rename
            </button>
            <button
              type="button"
              class="w-full flex items-center gap-2 rounded-[6px] px-2 py-1.5 text-left hover:bg-[var(--accent-red-soft)] text-[var(--accent-red)] cursor-pointer"
              @click="handleDelete(item.run_id)"
            >
              <Trash2 class="h-3.5 w-3.5" />
              Delete
            </button>
          </div>
        </div>
      </div>
    </div>

    <!-- 3. HARNESS Control Plane Navigation -->
    <div class="px-2 py-2.5 hairline-t space-y-0.5">
      <div class="px-2 pb-1 text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
        Harness
      </div>

      <button
        type="button"
        class="w-full flex items-center justify-between rounded-[8px] px-2 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="
          app.activeView === 'memory'
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
            : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
        "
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
        class="w-full flex items-center justify-between rounded-[8px] px-2 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="
          app.activeView === 'skills'
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
            : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
        "
        @click="openHarnessSection('skills')"
      >
        <span class="flex items-center gap-2">
          <Sparkles class="h-3.5 w-3.5 text-[var(--accent-purple)]" />
          Skills
        </span>
        <span class="tabular-nums text-[11px] text-[var(--text-tertiary)]">
          {{ skillsCount }}
        </span>
      </button>

      <button
        type="button"
        class="w-full flex items-center justify-between rounded-[8px] px-2 py-1.5 text-[12.5px] transition-colors cursor-pointer"
        :class="
          app.activeView === 'checkpoints'
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
            : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
        "
        @click="openHarnessSection('checkpoints')"
      >
        <span class="flex items-center gap-2">
          <History class="h-3.5 w-3.5 text-[var(--accent-orange)]" />
          Checkpoints
        </span>
        <span class="tabular-nums text-[11px] text-[var(--text-tertiary)]">
          {{ checkpointsCount }}
        </span>
      </button>
    </div>

    <!-- 4. Bottom: Settings & Local Python Connection Indicator -->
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

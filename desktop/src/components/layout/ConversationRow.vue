<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { MessageSquare, MoreHorizontal, Pencil, Play, Trash2, FolderInput } from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { PROJECT_COLOR_CSS, useProjectsStore } from '@/stores/projects'
import { useCheckpointStore } from '@/stores/checkpoint'
import { isImeKeyboardEvent } from '@/lib/ime'
import type { RunListItem } from '@/lib/types'
import UiPopover from '@/components/ui/UiPopover.vue'

const props = defineProps<{ item: RunListItem }>()
const app = useAppStore()
const session = useSessionStore()
const projects = useProjectsStore()
const checkpoints = useCheckpointStore()
const menuOpen = ref(false)
const renaming = ref(false)
const renameDraft = ref('')
const renameInput = ref<HTMLInputElement | null>(null)
const active = computed(() => app.activeView === 'workspace' && session.activeRunId === props.item.run_id)
const status = computed(() => {
  if (props.item.has_pending_interaction) return { label: 'Waiting', tone: 'var(--accent-orange)' }
  if (props.item.status === 'running') return { label: 'Running', tone: 'var(--accent-blue)' }
  if (props.item.status === 'completed') return null
  if (props.item.status === 'failed' || props.item.status === 'aborted_loop') {
    return { label: 'Failed', tone: 'var(--accent-red)' }
  }
  return { label: props.item.status.replaceAll('_', ' '), tone: 'var(--text-tertiary)' }
})

function formatDetailTime(value: string): string {
  const date = new Date(value)
  return Number.isNaN(date.getTime())
    ? '—'
    : date.toLocaleString(undefined, { dateStyle: 'short', timeStyle: 'short' })
}

async function select(): Promise<void> {
  try { await session.selectRun(props.item.run_id) }
  catch (err) { session.errorBanner = (err as Error).message }
}

async function beginRename(): Promise<void> {
  menuOpen.value = false
  renameDraft.value = props.item.title
  renaming.value = true
  await nextTick()
  renameInput.value?.focus()
  renameInput.value?.select()
}

async function commitRename(): Promise<void> {
  if (!renaming.value) return
  const value = renameDraft.value.trim()
  renaming.value = false
  if (value && value !== props.item.title) {
    try { await session.renameRun(props.item.run_id, value) }
    catch (err) { session.errorBanner = (err as Error).message }
  }
}

function renameKey(event: KeyboardEvent): void {
  if (isImeKeyboardEvent(event)) return
  if (event.key === 'Enter') { event.preventDefault(); void commitRename() }
  else if (event.key === 'Escape') { event.preventDefault(); renaming.value = false }
}

async function action(kind: 'resume' | 'move' | 'delete', projectId: string | null = null): Promise<void> {
  menuOpen.value = false
  try {
    if (kind === 'resume') await session.resumeRunById(props.item.run_id)
    else if (kind === 'move') await session.moveRunToProject(props.item.run_id, projectId)
    else {
      await session.deleteRun(props.item.run_id)
      await checkpoints.fetchCheckpoints()
    }
  } catch (err) { session.errorBanner = (err as Error).message }
}
</script>

<template>
  <div class="mh-conversation-row group" :class="{ 'is-active': active }">
    <div v-if="renaming" class="min-w-0 flex-1 px-1.5 py-0.5">
      <input ref="renameInput" v-model="renameDraft" type="text" aria-label="Conversation title"
        class="w-full h-6 rounded-[6px] bg-[var(--bg-card)] px-2 text-[12px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/40"
        @keydown="renameKey" @blur="commitRename" />
    </div>
    <template v-else>
      <button type="button" class="mh-conversation-select" :aria-current="active ? 'page' : undefined"
        :title="item.title" @click="select" @contextmenu.prevent="menuOpen = true">
        <MessageSquare class="h-3.5 w-3.5 shrink-0 mh-conversation-icon" :stroke-width="1.65" />
        <span class="flex-1 min-w-0 truncate text-[12px] leading-[1.4] mh-conversation-title">{{ item.title }}</span>
        <span
          v-if="status"
          class="h-1.5 w-1.5 shrink-0 rounded-full"
          :class="{ 'pulse-dot': item.status === 'running' }"
          :style="{ backgroundColor: status.tone }"
          :title="status.label"
          :aria-label="status.label"
          role="img"
        />
      </button>
      <UiPopover v-model:open="menuOpen" align="start" side="right" :side-offset="5" content-class="w-[226px] p-1.5 rounded-[9px]">
        <template #trigger>
          <button type="button" class="mh-conversation-menu" title="Conversation details and options" aria-label="Conversation details and options"
            :class="{ 'is-open': menuOpen }"><MoreHorizontal class="h-4 w-4" /></button>
        </template>
        <div class="px-2 py-1.5 space-y-1 border-b border-[var(--border-hairline)] mb-1">
          <div class="text-[11px] font-medium text-[var(--text-secondary)] mb-1">Details</div>
          <div class="flex items-center justify-between gap-2 text-[10.5px]">
            <span class="text-[var(--text-tertiary)]">Created</span>
            <time :datetime="item.created_at" class="tabular-nums text-right">{{ formatDetailTime(item.created_at) }}</time>
          </div>
          <div class="flex items-center justify-between gap-2 text-[10.5px]">
            <span class="text-[var(--text-tertiary)]">Updated</span>
            <time :datetime="item.updated_at" class="tabular-nums text-right">{{ formatDetailTime(item.updated_at) }}</time>
          </div>
          <div class="flex items-center justify-between gap-2 text-[10.5px]">
            <span class="text-[var(--text-tertiary)]">Status</span>
            <span :style="{ color: status?.tone }">{{ status?.label ?? 'Completed' }}</span>
          </div>
        </div>
        <button v-if="item.resumable" class="mh-tree-menu-item text-[var(--accent-blue)]" @click="action('resume')"><Play class="h-3.5 w-3.5" /> Resume</button>
        <button class="mh-tree-menu-item" @click="beginRename"><Pencil class="h-3.5 w-3.5" /> Rename</button>
        <div v-if="projects.projects.length || item.project_id" class="hairline-t my-1 pt-1">
          <div class="px-2 py-1 text-[10.5px] font-medium text-[var(--text-tertiary)] flex items-center gap-1.5"><FolderInput class="h-3 w-3" /> Move to project</div>
          <button v-if="item.project_id" class="mh-tree-menu-item" @click="action('move')">Outside projects</button>
          <button v-for="project in projects.projects.filter(p => p.project_id !== item.project_id)" :key="project.project_id"
            class="mh-tree-menu-item" @click="action('move', project.project_id)">
            <span class="h-2 w-2 rounded-sm shrink-0" :style="{ backgroundColor: PROJECT_COLOR_CSS[project.color] }" />
            <span class="truncate">{{ project.name }}</span>
          </button>
        </div>
        <div class="hairline-t pt-1 mt-1">
          <button class="mh-tree-menu-item text-[var(--accent-red)]" @click="action('delete')"><Trash2 class="h-3.5 w-3.5" /> Delete</button>
        </div>
      </UiPopover>
    </template>
  </div>
</template>

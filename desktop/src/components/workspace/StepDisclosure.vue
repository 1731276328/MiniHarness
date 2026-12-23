<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  AlertTriangle,
  Brain,
  Calculator,
  ChevronDown,
  ChevronRight,
  FileEdit,
  FileSearch,
  FileText,
  FolderOpen,
  History,
  Minimize2,
  Repeat,
  Sparkles,
  Terminal,
  Wrench,
} from 'lucide-vue-next'
import { Motion } from 'motion-v'
import type { LoopDirectiveEvent, TraceEvent } from '@/lib/types'
import { APPLE_SPRING, formatDurationMs, formatTokens } from '@/lib/utils'
import UiBadge from '@/components/ui/UiBadge.vue'

export interface StepToolRow {
  callId: string
  step: number
  tool: string
  argsSummary: string
  status: 'running' | 'success' | 'error'
  durationMs?: number
  sandboxLabel?: string
  event: TraceEvent
}

export interface StepItem {
  kind: 'model' | 'tool' | 'compaction' | 'loop' | 'error'
  id: string
  modelEvent?: TraceEvent
  toolRow?: StepToolRow
  compactionEvent?: TraceEvent
  loopEvent?: LoopDirectiveEvent
  errorEvent?: TraceEvent
}

const props = defineProps<{
  items: StepItem[]
  stepsCount: number
  toolsCount: number
  totalDurationMs: number
  totalTokens: number
  isRunning: boolean
}>()

const emit = defineEmits<{
  'inspect-event': [event: TraceEvent]
  'inspect-context': []
}>()

const expanded = ref(props.isRunning)

watch(
  () => props.isRunning,
  (running, prev) => {
    if (running) {
      expanded.value = true
    } else if (prev && !running) {
      expanded.value = false
    }
  },
)

const summaryText = computed(() => {
  const parts: string[] = []
  parts.push(`${props.stepsCount} ${props.stepsCount === 1 ? 'step' : 'steps'}`)
  if (props.toolsCount > 0) {
    parts.push(`${props.toolsCount} ${props.toolsCount === 1 ? 'tool' : 'tools'}`)
  }
  if (props.totalDurationMs > 0) {
    parts.push(formatDurationMs(props.totalDurationMs))
  }
  if (props.totalTokens > 0) {
    parts.push(`${formatTokens(props.totalTokens)} tokens`)
  }
  return parts.join(' · ')
})

function toolIcon(name: string) {
  switch (name) {
    case 'read_file':
      return FileText
    case 'write_file':
      return FileEdit
    case 'list_files':
      return FolderOpen
    case 'search_files':
      return FileSearch
    case 'run_python':
    case 'run_shell':
      return Terminal
    case 'calculate':
      return Calculator
    case 'save_memory':
    case 'search_memory':
      return Brain
    case 'discover_skills':
    case 'load_skill':
      return Sparkles
    case 'retrieve_history':
      return History
    default:
      return Wrench
  }
}

function sandboxBadgeTone(label?: string): 'teal' | 'blue' | 'neutral' {
  if (label === 'Docker') return 'blue'
  if (label === 'Seatbelt') return 'teal'
  return 'neutral'
}
</script>

<template>
  <div class="mh-step-panel" :class="{ 'is-running': isRunning }">
    <!-- Collapsible Summary Header -->
    <button
      type="button"
      class="w-full px-3.5 py-3 flex items-center justify-between gap-2 text-left hover:bg-[var(--bg-card-hover)] transition-colors cursor-pointer"
      @click="expanded = !expanded"
    >
      <div class="flex items-center gap-2 min-w-0">
        <ChevronDown v-if="expanded" class="h-3.5 w-3.5 text-[var(--text-tertiary)] shrink-0" />
        <ChevronRight v-else class="h-3.5 w-3.5 text-[var(--text-tertiary)] shrink-0" />
        <span
          v-if="isRunning"
          class="h-2 w-2 rounded-full bg-[var(--accent-blue)] pulse-dot shrink-0"
        />
        <span class="text-[12px] font-medium text-[var(--text-secondary)]">
          {{ isRunning ? 'Executing Agent Loop…' : 'Execution Trajectory' }}
        </span>
      </div>
      <span class="tabular-nums text-[11.5px] text-[var(--text-tertiary)] min-w-0 text-right">
        {{ summaryText }}
      </span>
    </button>

    <!-- Expanded Items -->
    <Motion
      v-if="expanded"
      :initial="{ opacity: 0, y: -4 }"
      :animate="{ opacity: 1, y: 0 }"
      :transition="APPLE_SPRING"
      class="hairline-t divide-y divide-[var(--border-hairline)]"
    >
      <div v-if="items.length === 0" class="px-3.5 py-2.5 text-[11.5px] text-[var(--text-tertiary)]">
        Waiting for model response…
      </div>

      <template v-for="item in items" :key="item.id">
        <button
          v-if="item.kind === 'model' && item.modelEvent"
          type="button"
          class="w-full px-3 py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--bg-subtle)]/70 transition-colors cursor-pointer"
          @click="emit('inspect-event', item.modelEvent)"
        >
          <span class="flex items-center gap-2 min-w-0 text-[11.5px]">
            <Sparkles class="h-3.5 w-3.5 shrink-0 text-[var(--accent-purple)]" />
            <span class="font-medium shrink-0">Model response</span>
            <span class="truncate text-[var(--text-secondary)]">{{ item.modelEvent.model }}</span>
          </span>
          <span class="flex items-center gap-2 shrink-0 text-[11px] text-[var(--text-tertiary)]">
            {{ item.modelEvent.finish_reason || 'Completed' }}
            {{ formatDurationMs(item.modelEvent.duration_ms) }}
          </span>
        </button>

        <!-- Tool Call Row -->
        <button
          v-else-if="item.kind === 'tool' && item.toolRow"
          type="button"
          class="w-full px-3 py-2 flex items-center justify-between gap-2 text-left hover:bg-[var(--bg-subtle)]/70 transition-colors cursor-pointer"
          @click="emit('inspect-event', item.toolRow.event)"
        >
          <div class="flex items-center gap-2 min-w-0">
            <component
              :is="toolIcon(item.toolRow.tool)"
              class="h-3.5 w-3.5 shrink-0 text-[var(--accent-teal)]"
            />
            <span class="font-mono-code font-medium text-[11.5px] shrink-0">
              {{ item.toolRow.tool }}
            </span>
            <span
              v-if="item.toolRow.argsSummary"
              class="truncate font-mono-code text-[11px] text-[var(--text-secondary)]"
            >
              {{ item.toolRow.argsSummary }}
            </span>
          </div>

          <div class="flex items-center gap-2 shrink-0">
            <UiBadge
              v-if="item.toolRow.sandboxLabel"
              :tone="sandboxBadgeTone(item.toolRow.sandboxLabel)"
            >
              {{ item.toolRow.sandboxLabel }}
            </UiBadge>
            <span class="tabular-nums font-mono-code text-[11px] text-[var(--text-tertiary)]">
              {{ formatDurationMs(item.toolRow.durationMs) }}
            </span>
            <span
              class="h-2 w-2 rounded-full"
              :class="
                item.toolRow.status === 'running'
                  ? 'bg-[var(--accent-blue)] pulse-dot'
                  : item.toolRow.status === 'success'
                    ? 'bg-[var(--accent-green)]'
                    : 'bg-[var(--accent-red)]'
              "
            />
          </div>
        </button>

        <!-- Context Compaction Divider Bar -->
        <button
          v-else-if="item.kind === 'compaction' && item.compactionEvent"
          type="button"
          class="w-full px-3 py-2 flex items-center justify-between gap-2 text-left cursor-pointer transition-colors"
          style="background-color: var(--accent-orange-soft); color: var(--accent-orange)"
          @click="emit('inspect-context')"
        >
          <span class="flex items-center gap-1.5 text-[11.5px] font-medium">
            <Minimize2 class="h-3.5 w-3.5 shrink-0" />
            Context Compacted · {{ item.compactionEvent.status || 'structured' }}
          </span>
          <span class="tabular-nums font-mono-code text-[11px]">
            {{ formatTokens(Number(item.compactionEvent.metadata?.tokens_before ?? 0)) }} →
            {{ formatTokens(Number(item.compactionEvent.metadata?.tokens_after ?? 0)) }} tokens
          </span>
        </button>

        <!-- Loop Detector Intervention Banner -->
        <div
          v-else-if="item.kind === 'loop' && item.loopEvent"
          class="px-3 py-2 flex items-start gap-2 text-[11.5px]"
          style="background-color: var(--accent-orange-soft); color: var(--accent-orange)"
        >
          <Repeat class="h-3.5 w-3.5 shrink-0 mt-0.5" />
          <div class="min-w-0">
            <span class="font-medium">Loop Detector redirected plan: </span>
            <span class="text-[var(--text-primary)]">{{ item.loopEvent.directive }}</span>
          </div>
        </div>

        <!-- Runtime Error Row -->
        <button
          v-else-if="item.kind === 'error' && item.errorEvent"
          type="button"
          class="w-full px-3 py-2 flex items-center justify-between gap-2 text-left cursor-pointer"
          style="background-color: var(--accent-red-soft); color: var(--accent-red)"
          @click="emit('inspect-event', item.errorEvent)"
        >
          <span class="flex items-center gap-1.5 text-[11.5px] font-medium truncate">
            <AlertTriangle class="h-3.5 w-3.5 shrink-0" />
            {{ item.errorEvent.error_type || 'Error' }}: {{ item.errorEvent.error }}
          </span>
        </button>
      </template>
    </Motion>
  </div>
</template>

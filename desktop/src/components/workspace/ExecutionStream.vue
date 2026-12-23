<script setup lang="ts">
import { computed } from 'vue'
import { Lock, Sparkles, Unlock } from 'lucide-vue-next'
import type { LoopDirectiveEvent, RunDetailResponse, TraceEvent } from '@/lib/types'
import { useInspectorStore } from '@/stores/inspector'
import { useSessionStore } from '@/stores/session'
import MarkdownRenderer from '@/components/ui/MarkdownRenderer.vue'
import BrandMark from '@/components/ui/BrandMark.vue'
import StepDisclosure, { type StepItem } from './StepDisclosure.vue'

const props = defineProps<{
  detail: RunDetailResponse
  loopDirectives: LoopDirectiveEvent[]
}>()

const session = useSessionStore()
const inspector = useInspectorStore()

interface TurnBlock {
  id: string
  userTask: string
  stepsCount: number
  toolsCount: number
  totalDurationMs: number
  totalTokens: number
  stepItems: StepItem[]
  finalOutput: string | null
  liveContent?: string
  isRunning: boolean
}

function summarizeArgs(args?: Record<string, unknown>): string {
  if (!args) return ''
  const preferredKeys = ['path', 'command', 'query', 'skill_name', 'expression', 'evidence_id', 'key']
  for (const key of preferredKeys) {
    if (args[key] !== undefined && args[key] !== null) {
      const val = String(args[key]).replace(/\s+/g, ' ').trim()
      return val.length > 64 ? `${val.slice(0, 64)}…` : val
    }
  }
  if (typeof args.code === 'string') {
    const first = args.code.trim().split('\n')[0]
    return first.length > 56 ? `${first.slice(0, 56)}…` : first
  }
  const json = JSON.stringify(args)
  return json.length > 64 ? `${json.slice(0, 64)}…` : json
}

function sandboxLabelForTool(tool: string, result?: string, backend?: string): string | undefined {
  if (tool !== 'run_python' && tool !== 'run_shell') return undefined
  if (result) {
    if (result.includes('[backend=docker')) return 'Docker'
    if (result.includes('[backend=macos_sandbox')) return 'Seatbelt'
    if (result.includes('[backend=subprocess')) return 'Local'
  }
  if (backend === 'docker') return 'Docker'
  if (backend === 'macos_sandbox') return 'Seatbelt'
  return 'Local'
}

const turns = computed<TurnBlock[]>(() => {
  const events = props.detail.events
  if (!events.length) {
    return [
      {
        id: 'turn-0',
        userTask: props.detail.run.task,
        stepsCount: props.detail.run.steps,
        toolsCount: props.detail.run.tool_calls_count,
        totalDurationMs: 0,
        totalTokens: props.detail.run.total_tokens,
        stepItems: [],
        finalOutput: props.detail.output,
        liveContent: props.detail.live_model?.content,
        isRunning: props.detail.run.status === 'running',
      },
    ]
  }

  const result: TurnBlock[] = []
  let current: TurnBlock | null = null
  const toolIndexByCallId = new Map<string, number>()

  for (let i = 0; i < events.length; i++) {
    const ev = events[i]
    if (ev.event === 'run.start') {
      if (current) result.push(current)
      toolIndexByCallId.clear()
      current = {
        id: `turn-${result.length}`,
        userTask: ev.task || props.detail.run.task,
        stepsCount: 0,
        toolsCount: 0,
        totalDurationMs: 0,
        totalTokens: 0,
        stepItems: [],
        finalOutput: null,
        isRunning: false,
      }
      continue
    }

    if (!current) {
      current = {
        id: `turn-${result.length}`,
        userTask: props.detail.run.task,
        stepsCount: 0,
        toolsCount: 0,
        totalDurationMs: 0,
        totalTokens: 0,
        stepItems: [],
        finalOutput: null,
        isRunning: false,
      }
    }

    if (ev.event === 'step.start') {
      current.stepsCount = Math.max(current.stepsCount, ev.step)
    } else if (ev.event === 'model.generate') {
      current.stepsCount = Math.max(current.stepsCount, ev.step)
      current.totalTokens += ev.total_tokens ?? 0
      current.totalDurationMs += ev.duration_ms ?? 0
      current.stepItems.push({
        kind: 'model',
        id: `model-${ev.step}-${i}`,
        modelEvent: ev,
      })
      if (!ev.tool_calls?.length && ev.content) {
        current.finalOutput = ev.content
      }
    } else if (ev.event === 'tool.call') {
      const callId = ev.call_id || `tc-${i}`
      current.toolsCount += 1
      const itemIdx = current.stepItems.length
      toolIndexByCallId.set(callId, itemIdx)
      current.stepItems.push({
        kind: 'tool',
        id: `tool-${callId}-${i}`,
        toolRow: {
          callId,
          step: ev.step,
          tool: ev.tool || 'tool',
          argsSummary: summarizeArgs(ev.arguments),
          status: 'running',
          sandboxLabel: sandboxLabelForTool(ev.tool || '', undefined, props.detail.sandbox_backend),
          event: ev,
        },
      })
    } else if (ev.event === 'tool.execute') {
      const callId = ev.call_id || `te-${i}`
      const existingIdx = toolIndexByCallId.get(callId)
      const row = {
        callId,
        step: ev.step,
        tool: ev.tool || 'tool',
        argsSummary: summarizeArgs(ev.arguments),
        status: (ev.status === 'success' ? 'success' : 'error') as 'success' | 'error',
        durationMs: ev.duration_ms,
        sandboxLabel: sandboxLabelForTool(ev.tool || '', ev.result, props.detail.sandbox_backend),
        event: ev,
      }
      current.totalDurationMs += ev.duration_ms ?? 0
      if (existingIdx !== undefined && current.stepItems[existingIdx]) {
        current.stepItems[existingIdx] = {
          kind: 'tool',
          id: current.stepItems[existingIdx].id,
          toolRow: row,
        }
      } else {
        current.toolsCount += 1
        current.stepItems.push({
          kind: 'tool',
          id: `tool-exec-${callId}-${i}`,
          toolRow: row,
        })
      }
    } else if (ev.event === 'context.modify') {
      current.stepItems.push({
        kind: 'compaction',
        id: `cmp-${ev.step}-${i}`,
        compactionEvent: ev,
      })
    } else if (ev.event === 'error') {
      current.stepItems.push({
        kind: 'error',
        id: `err-${ev.step}-${i}`,
        errorEvent: ev,
      })
    } else if (ev.event === 'run.end') {
      if (ev.output) current.finalOutput = ev.output
      if (ev.duration_ms) current.totalDurationMs = ev.duration_ms
      if (ev.total_tokens) current.totalTokens = ev.total_tokens
      if (ev.total_steps) current.stepsCount = Math.max(current.stepsCount, ev.total_steps)
    }
  }

  if (current) {
    // Append live loop directives to the latest turn
    for (let j = 0; j < props.loopDirectives.length; j++) {
      const ld = props.loopDirectives[j]
      current.stepItems.push({
        kind: 'loop',
        id: `loop-${ld.step}-${j}`,
        loopEvent: ld,
      })
    }
    current.isRunning = props.detail.run.status === 'running'
    if (current.isRunning && props.detail.live_model) {
      current.liveContent = props.detail.live_model.content
    }
    result.push(current)
  }

  return result
})

const memoryCount = computed(() => props.detail.context.injected_memories?.length ?? 0)
const skillNames = computed(() =>
  (props.detail.context.injected_skills ?? [])
    .map((s) => String(s.name || ''))
    .filter(Boolean),
)

const knownWorkspaceFiles = computed(() => {
  const fromTree = inspector.workspaceFiles.filter((f) => !f.is_dir).map((f) => f.path)
  return Array.from(new Set([...props.detail.touched_files, ...fromTree]))
})

function isPinned(text: string): boolean {
  const cleaned = text.trim().replace(/\s+/g, ' ')
  return (props.detail.context.pinned_constraints ?? []).some(
    (c) => c.trim().replace(/\s+/g, ' ') === cleaned,
  )
}

function handleInspectEvent(ev: TraceEvent): void {
  inspector.inspectTraceEvent(ev)
}
</script>

<template>
  <div class="mx-auto w-full max-w-[830px] px-6 py-7 space-y-8">
    <!-- Memory & Skill Injection Pill (only shown when active in this run) -->
    <div v-if="memoryCount > 0 || skillNames.length > 0" class="flex justify-start">
      <button
        type="button"
        class="inline-flex items-center gap-1.5 rounded-full px-3 py-1 text-[11.5px] font-medium transition-opacity hover:opacity-85 cursor-pointer"
        style="background-color: var(--accent-purple-soft); color: var(--accent-purple)"
        @click="inspector.openTab('context')"
      >
        <Sparkles class="h-3 w-3 shrink-0" />
        <span>
          <template v-if="memoryCount > 0">
            {{ memoryCount }} {{ memoryCount === 1 ? 'Memory' : 'Memories' }}
          </template>
          <template v-if="memoryCount > 0 && skillNames.length > 0"> · </template>
          <template v-if="skillNames.length > 0">
            {{ skillNames.length }} {{ skillNames.length === 1 ? 'Skill' : 'Skills' }}
            ({{ skillNames.join(', ') }})
          </template>
        </span>
      </button>
    </div>

    <div v-for="turn in turns" :key="turn.id" class="space-y-3.5">
      <!-- User Message Card with Non-Compressible Constraint Lock -->
      <div class="group flex justify-end">
        <div
          class="mh-user-message relative max-w-[85%] px-4 py-3 text-[14px] leading-relaxed"
        >
          <div class="whitespace-pre-wrap break-words">{{ turn.userTask }}</div>

          <div class="mt-2 flex items-center justify-end gap-2">
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded-[6px] px-2 py-0.5 text-[11px] transition-all cursor-pointer"
              :class="
                isPinned(turn.userTask)
                  ? 'bg-[var(--accent-orange-soft)] text-[var(--accent-orange)] font-medium opacity-100'
                  : 'opacity-0 group-hover:opacity-100 bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              "
              :title="
                isPinned(turn.userTask)
                  ? 'Pinned as non-compressible constraint (click to unlock)'
                  : 'Pin as non-compressible constraint during compaction'
              "
              @click="session.toggleConstraintPin(turn.userTask, !isPinned(turn.userTask))"
            >
              <Lock v-if="isPinned(turn.userTask)" class="h-3 w-3" />
              <Unlock v-else class="h-3 w-3" />
              <span>{{ isPinned(turn.userTask) ? 'Pinned Constraint' : 'Pin Constraint' }}</span>
            </button>
          </div>
        </div>
      </div>

      <div class="flex items-center gap-2 text-[12px] font-medium text-[var(--text-secondary)]">
        <div class="mh-brand-mark !w-7 !h-7 !rounded-[8px]"><BrandMark :size="19" /></div>
        <span>MiniHarness</span>
      </div>

      <!-- Collapsible Agent Execution Steps -->
      <StepDisclosure
        v-if="turn.stepItems.length > 0 || turn.isRunning"
        :items="turn.stepItems"
        :steps-count="turn.stepsCount"
        :tools-count="turn.toolsCount"
        :total-duration-ms="turn.totalDurationMs"
        :total-tokens="turn.totalTokens"
        :is-running="turn.isRunning"
        @inspect-event="handleInspectEvent"
        @inspect-context="inspector.openTab('context')"
      />

      <!-- Final Assistant Answer -->
      <div
        v-if="turn.finalOutput || turn.liveContent"
        class="mh-answer px-5 py-4"
      >
        <MarkdownRenderer
          :content="turn.liveContent || turn.finalOutput || ''"
          :known-files="knownWorkspaceFiles"
          @open-file="(path) => inspector.openWorkspaceFile(path)"
        />
        <span v-if="turn.liveContent" class="inline-block w-1.5 h-3.5 rounded-sm bg-[var(--accent-blue)] animate-pulse" aria-label="Generating"></span>
      </div>
    </div>

    <!-- Run Error Notice -->
    <div
      v-if="detail.error && detail.run.status !== 'completed'"
      class="rounded-[10px] px-3.5 py-2.5 text-[12px] hairline-all"
      style="background-color: var(--accent-red-soft); color: var(--accent-red)"
    >
      {{ detail.error }}
    </div>
  </div>
</template>

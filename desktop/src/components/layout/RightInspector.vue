<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  ArrowUpRight,
  ChevronDown,
  ChevronRight,
  Code2,
  FileCode,
  FileText,
  Folder,
  GitCommitHorizontal,
  Lock,
  Play,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  X,
} from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { useInspectorStore, type WorkspaceInspectorTab } from '@/stores/inspector'
import { useMemoryStore } from '@/stores/memory'
import { useSkillsStore } from '@/stores/skills'
import { useCheckpointStore } from '@/stores/checkpoint'
import { revealInFinder } from '@/lib/tauri'
import { formatBytes, formatDurationMs, formatPercent, formatTokens } from '@/lib/utils'
import UiSegmentedControl from '@/components/ui/UiSegmentedControl.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import UiButton from '@/components/ui/UiButton.vue'
import MarkdownRenderer from '@/components/ui/MarkdownRenderer.vue'
import ContextBudgetBar from '@/components/workspace/ContextBudgetBar.vue'

const app = useAppStore()
const session = useSessionStore()
const inspector = useInspectorStore()
const memoryStore = useMemoryStore()
const skillsStore = useSkillsStore()
const checkpointStore = useCheckpointStore()

const showRawMessages = ref(true)
const traceScroll = ref<HTMLElement | null>(null)
const expandedScript = ref<string | null>(null)

const tabOptions: Array<{ value: WorkspaceInspectorTab; label: string }> = [
  { value: 'context', label: 'Context' },
  { value: 'trace', label: 'Trace' },
  { value: 'files', label: 'Files' },
]

const contextSnap = computed(() => session.activeDetail?.context ?? null)
const budgetReport = computed(() => contextSnap.value?.budget_report ?? null)
const cacheReport = computed(() => contextSnap.value?.cache_report ?? null)
const structuredState = computed(() => contextSnap.value?.structured_state ?? null)

const traceEvents = computed(() => session.activeDetail?.events ?? [])
const liveModel = computed(() =>
  inspector.selectedTraceEvent ? null : session.activeDetail?.live_model ?? null,
)
const inspectedEvent = computed(() => {
  if (inspector.selectedTraceEvent) return inspector.selectedTraceEvent
  const list = traceEvents.value
  for (let i = list.length - 1; i >= 0; i--) {
    const event = list[i].event
    if (event === 'run.end' || event === 'model.generate' || event === 'tool.execute' ||
        event === 'tool.call' || event === 'error' || event === 'run.start') {
      return list[i]
    }
  }
  return list[list.length - 1] ?? null
})
const requestModelEvent = computed(() => {
  const event = inspectedEvent.value
  if (event?.event === 'model.generate') return event
  if (event?.event !== 'run.end') return null
  const list = traceEvents.value
  const endIndex = list.lastIndexOf(event)
  for (let i = endIndex - 1; i >= 0; i--) {
    if (list[i].event === 'run.start') break
    if (list[i].event === 'model.generate') return list[i]
  }
  return null
})

const requestMessages = computed<Array<Record<string, unknown>>>(() => {
  if (liveModel.value) {
    return [
      ...(liveModel.value.messages ?? []),
      { role: 'assistant', content: liveModel.value.content, live_response: true },
    ]
  }
  const model = requestModelEvent.value
  if (!model) return inspectedEvent.value?.messages ?? []
  // Display-only append: never mutate request messages or the persisted TraceEvent.
  return [
    ...(model.messages ?? []),
    { role: 'assistant', content: model.content ?? '', tool_calls: model.tool_calls, generated_response: true },
  ]
})

// Keep the appended assistant message visible in Follow latest mode. Respect
// manual scrolling through earlier request messages during a live generation.
watch(
  () => ({
    tab: inspector.activeTab,
    expanded: showRawMessages.value,
    selected: inspector.selectedTraceEvent,
    attempt: liveModel.value?.attempt_id,
    revision: liveModel.value?.revision,
    completed: requestModelEvent.value?.timestamp,
  }),
  async (current, previous) => {
    if (current.tab !== 'trace' || !current.expanded || current.selected) return
    const el = traceScroll.value
    const nearBottom = !el || el.scrollHeight - el.scrollTop - el.clientHeight < 100
    const changedAttempt = current.attempt !== previous?.attempt || current.completed !== previous?.completed
    if (!nearBottom && !changedAttempt && current.tab === previous?.tab &&
        current.expanded === previous?.expanded && !previous?.selected) return
    await nextTick()
    if (traceScroll.value) traceScroll.value.scrollTop = traceScroll.value.scrollHeight
  },
)

function formatJson(obj: unknown): string {
  try {
    return JSON.stringify(obj, null, 2)
  } catch {
    return String(obj)
  }
}

function idempotencyTone(cls: string): 'green' | 'teal' | 'orange' {
  if (cls === 'read_only') return 'green'
  if (cls === 'idempotent_write') return 'teal'
  return 'orange'
}

function walStatusTone(status: string): 'green' | 'orange' | 'purple' {
  if (status === 'committed') return 'green'
  if (status === 'in_flight') return 'orange'
  return 'purple'
}

async function handleReveal(path: string | null | undefined): Promise<void> {
  if (!path) return
  await revealInFinder(path)
}
</script>

<template>
  <aside class="mh-inspector w-[340px] shrink-0 h-full flex flex-col">
    <!-- WORKSPACE MODE: Segmented Inspector (Context | Trace | Files) -->
    <template v-if="app.activeView === 'workspace'">
      <div class="mh-inspector-header p-3 hairline-b shrink-0">
        <div class="mb-3 flex items-center justify-between">
          <span class="flex items-center gap-1.5 font-semibold text-[13px]"><Code2 class="h-4 w-4 text-[var(--accent-blue)]" /> Run Inspector</span>
        <button
          type="button"
          class="h-6 w-6 shrink-0 rounded-[6px] inline-flex items-center justify-center text-[var(--text-tertiary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] cursor-pointer"
          title="Close Inspector (⌥⌘I)"
          @click="app.toggleInspector(false)"
        >
          <X class="h-3.5 w-3.5" />
        </button>
        </div>
        <UiSegmentedControl v-model="inspector.activeTab" :options="tabOptions" full-width />
      </div>

      <!-- TAB 1: CONTEXT -->
      <div
        v-if="inspector.activeTab === 'context'"
        class="flex-1 overflow-y-auto p-3.5 space-y-4"
      >
        <ContextBudgetBar
          :report="budgetReport"
          :context-window="contextSnap?.context_window ?? app.harnessOptions.context_window"
          :trigger-ratio="contextSnap?.compaction_trigger_ratio ?? 0.85"
        />

        <!-- Prompt Cache Telemetry -->
        <div class="rounded-[10px] bg-[var(--bg-subtle)]/65 p-3 space-y-2 hairline-all">
          <div class="flex items-center justify-between">
            <span class="text-[12px] font-medium">Prompt Cache</span>
            <UiBadge
              :tone="
                cacheReport && (cacheReport.observed_cache_hit_rate ?? 0) > 0
                  ? 'green'
                  : 'neutral'
              "
              shape="pill"
            >
              <span class="tabular-nums">
                {{ formatPercent(cacheReport?.observed_cache_hit_rate) }} hit
              </span>
            </UiBadge>
          </div>
          <div class="grid grid-cols-2 gap-2 text-[11.5px]">
            <div class="rounded-[7px] bg-[var(--bg-card)] p-2 hairline-all">
              <div class="text-[10.5px] text-[var(--text-tertiary)]">Cached / Input</div>
              <div class="tabular-nums font-mono-code font-medium mt-0.5">
                {{ formatTokens(cacheReport?.total_cached_tokens ?? 0) }} /
                {{ formatTokens(cacheReport?.total_input_tokens ?? 0) }}
              </div>
            </div>
            <div class="rounded-[7px] bg-[var(--bg-card)] p-2 hairline-all">
              <div class="text-[10.5px] text-[var(--text-tertiary)]">Prefix Stability</div>
              <div class="tabular-nums font-mono-code font-medium mt-0.5">
                {{ formatPercent(cacheReport?.prefix_stability_rate ?? 1) }}
              </div>
            </div>
          </div>
          <div
            v-if="cacheReport?.break_reasons?.length"
            class="text-[11px] text-[var(--accent-orange)]"
          >
            Breaks: {{ cacheReport.break_reasons.join(', ') }}
          </div>
        </div>

        <!-- Injected Memories & Skills -->
        <div
          v-if="
            (contextSnap?.injected_memories?.length ?? 0) > 0 ||
            (contextSnap?.injected_skills?.length ?? 0) > 0
          "
          class="space-y-2"
        >
          <div class="text-[11.5px] font-semibold text-[var(--text-secondary)]">
            Active Context Injections
          </div>
          <div
            v-if="contextSnap?.injected_memories?.length"
            class="rounded-[10px] p-2.5 space-y-1.5 hairline-all"
            style="background-color: var(--accent-purple-soft)"
          >
            <div class="text-[11px] font-medium" style="color: var(--accent-purple)">
              Memories ({{ contextSnap.injected_memories.length }})
            </div>
            <div
              v-for="(m, idx) in contextSnap.injected_memories"
              :key="idx"
              class="text-[11.5px] text-[var(--text-primary)] leading-snug"
            >
              • {{ m.content }}
            </div>
          </div>
          <div
            v-if="contextSnap?.injected_skills?.length"
            class="rounded-[10px] p-2.5 space-y-1.5 hairline-all"
            style="background-color: var(--accent-purple-soft)"
          >
            <div class="text-[11px] font-medium" style="color: var(--accent-purple)">
              Discovered Skills — Tier-1 ({{ contextSnap.injected_skills.length }})
            </div>
            <div
              v-for="(sk, idx) in contextSnap.injected_skills"
              :key="idx"
              class="text-[11.5px]"
            >
              <span class="font-mono-code font-medium">{{ sk.name }}</span>
              <span class="text-[var(--text-secondary)]"> — {{ sk.description }}</span>
            </div>
          </div>
        </div>

        <!-- Pinned Non-Compressible Constraints -->
        <div class="space-y-2">
          <div class="flex items-center justify-between">
            <span class="text-[11.5px] font-semibold text-[var(--text-secondary)] flex items-center gap-1.5">
              <Lock class="h-3 w-3" />
              Pinned Constraints
            </span>
            <span class="tabular-nums text-[11px] text-[var(--text-tertiary)]">
              {{ contextSnap?.pinned_constraints?.length ?? 0 }}
            </span>
          </div>

          <div
            v-if="!contextSnap?.pinned_constraints?.length"
            class="rounded-[8px] bg-[var(--bg-subtle)]/50 px-3 py-2.5 text-[11.5px] text-[var(--text-tertiary)]"
          >
            Hover any user message and click the lock icon to protect critical constraints from compaction.
          </div>

          <div v-else class="space-y-1.5">
            <div
              v-for="c in contextSnap.pinned_constraints"
              :key="c"
              class="group flex items-start justify-between gap-2 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 py-2 text-[11.5px] hairline-all"
            >
              <span class="leading-snug">{{ c }}</span>
              <button
                type="button"
                class="opacity-50 group-hover:opacity-100 text-[var(--text-tertiary)] hover:text-[var(--accent-red)] cursor-pointer shrink-0"
                title="Unpin constraint"
                @click="session.toggleConstraintPin(c, false)"
              >
                <X class="h-3 w-3" />
              </button>
            </div>
          </div>
        </div>

        <!-- Latest Structured Compaction Snapshot -->
        <div v-if="structuredState" class="space-y-2">
          <div class="flex items-center justify-between">
            <span class="text-[11.5px] font-semibold text-[var(--text-secondary)]">
              Structured Task State
            </span>
            <UiBadge tone="orange" shape="pill">
              {{ contextSnap?.compaction_count ?? 1 }}× compacted
            </UiBadge>
          </div>
          <div class="rounded-[10px] bg-[var(--bg-subtle)]/65 p-3 space-y-2.5 text-[11.5px] hairline-all">
            <div v-if="structuredState.goal">
              <div class="text-[10.5px] uppercase tracking-wider text-[var(--text-tertiary)]">Goal</div>
              <div class="mt-0.5 font-medium">{{ structuredState.goal }}</div>
            </div>
            <div v-if="structuredState.completed_steps.length">
              <div class="text-[10.5px] uppercase tracking-wider text-[var(--text-tertiary)]">Completed Steps</div>
              <ul class="mt-0.5 space-y-0.5 list-disc pl-4 text-[var(--text-secondary)]">
                <li v-for="(s, i) in structuredState.completed_steps" :key="i">{{ s }}</li>
              </ul>
            </div>
            <div v-if="structuredState.pending_steps.length">
              <div class="text-[10.5px] uppercase tracking-wider text-[var(--text-tertiary)]">Pending Steps</div>
              <ul class="mt-0.5 space-y-0.5 list-disc pl-4 text-[var(--text-secondary)]">
                <li v-for="(s, i) in structuredState.pending_steps" :key="i">{{ s }}</li>
              </ul>
            </div>
            <div v-if="structuredState.artifacts.length">
              <div class="text-[10.5px] uppercase tracking-wider text-[var(--text-tertiary)]">Artifacts</div>
              <div class="mt-1 flex flex-wrap gap-1">
                <UiBadge v-for="art in structuredState.artifacts" :key="art" tone="teal">
                  <span class="font-mono-code">{{ art }}</span>
                </UiBadge>
              </div>
            </div>
            <div v-if="structuredState.evidence_refs.length">
              <div class="text-[10.5px] uppercase tracking-wider text-[var(--text-tertiary)]">Evidence Refs</div>
              <div class="mt-1 flex flex-wrap gap-1">
                <UiBadge v-for="refId in structuredState.evidence_refs" :key="refId" tone="neutral">
                  <span class="font-mono-code">{{ refId }}</span>
                </UiBadge>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- TAB 2: TRACE -->
      <div
        v-else-if="inspector.activeTab === 'trace'"
        ref="traceScroll"
        class="flex-1 overflow-y-auto p-3.5 space-y-3"
      >
        <div class="flex items-center justify-between gap-2">
          <span class="text-[11px] text-[var(--text-tertiary)]">
            {{ inspector.selectedTraceEvent ? 'Historical event' : 'Following latest' }}
          </span>
          <button
            v-if="inspector.selectedTraceEvent"
            type="button"
            class="rounded-[6px] px-2 py-1 text-[11px] font-medium text-[var(--accent-blue)] hover:bg-[var(--bg-subtle)] cursor-pointer"
            @click="inspector.selectedTraceEvent = null"
          >Follow latest</button>
        </div>
        <div v-if="liveModel" class="space-y-2">
          <div class="flex items-center gap-2 text-[12px] font-medium">
            <span class="h-2 w-2 rounded-full bg-[var(--accent-blue)] animate-pulse"></span>
            Generating · step {{ liveModel.step }}
          </div>

        </div>
        <div v-else-if="!inspectedEvent" class="py-12 text-center text-[12px] text-[var(--text-tertiary)]">
          Click any tool call or step in the execution stream to inspect its full TraceEvent.
        </div>

        <template v-else>
          <!-- Event selector pills -->
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-1.5 min-w-0">
              <UiBadge
                :tone="
                  inspectedEvent.status === 'error'
                    ? 'red'
                    : inspectedEvent.event === 'context.modify'
                      ? 'orange'
                      : inspectedEvent.event === 'tool.execute'
                        ? 'teal'
                        : 'blue'
                "
              >
                {{ inspectedEvent.event }}
              </UiBadge>
              <span class="tabular-nums font-mono-code text-[11px] text-[var(--text-secondary)]">
                step {{ inspectedEvent.step }}
              </span>
            </div>
            <span class="tabular-nums font-mono-code text-[11px] text-[var(--text-tertiary)]">
              {{ formatDurationMs(inspectedEvent.duration_ms) }}
            </span>
          </div>

          <!-- Metadata Grid -->
          <div class="grid grid-cols-2 gap-2 text-[11.5px]">
            <div v-if="inspectedEvent.tool" class="rounded-[8px] bg-[var(--bg-subtle)]/70 p-2 hairline-all">
              <div class="text-[10.5px] text-[var(--text-tertiary)]">Tool</div>
              <div class="font-mono-code font-medium truncate">{{ inspectedEvent.tool }}</div>
            </div>
            <div v-if="inspectedEvent.model" class="rounded-[8px] bg-[var(--bg-subtle)]/70 p-2 hairline-all">
              <div class="text-[10.5px] text-[var(--text-tertiary)]">Model</div>
              <div class="font-mono-code font-medium truncate">{{ inspectedEvent.model }}</div>
            </div>
            <div
              v-if="inspectedEvent.input_tokens !== undefined"
              class="rounded-[8px] bg-[var(--bg-subtle)]/70 p-2 hairline-all"
            >
              <div class="text-[10.5px] text-[var(--text-tertiary)]">Input / Output</div>
              <div class="tabular-nums font-mono-code font-medium">
                {{ formatTokens(inspectedEvent.input_tokens) }} /
                {{ formatTokens(inspectedEvent.output_tokens ?? 0) }}
              </div>
            </div>
            <div
              v-if="inspectedEvent.cached_tokens !== undefined"
              class="rounded-[8px] bg-[var(--bg-subtle)]/70 p-2 hairline-all"
            >
              <div class="text-[10.5px] text-[var(--text-tertiary)]">Cached Tokens</div>
              <div class="tabular-nums font-mono-code font-medium text-[var(--accent-green)]">
                {{ formatTokens(inspectedEvent.cached_tokens) }}
              </div>
            </div>
          </div>

          <div v-if="inspectedEvent.finish_reason" class="text-[11px] text-[var(--text-secondary)]">
            Finish: {{ inspectedEvent.finish_reason }}
            <span v-if="inspectedEvent.metadata?.usage_estimated"> · estimated token usage</span>
          </div>
          <!-- Only show a separate final output if it differs from the appended assistant message. -->
          <div v-if="inspectedEvent.output != null && inspectedEvent.output !== requestModelEvent?.content" class="space-y-1">
            <div class="text-[11px] font-semibold text-[var(--text-secondary)]">Final Output</div>
            <pre class="rounded-[8px] bg-[var(--bg-code)] p-2.5 font-mono-code text-[11px] whitespace-pre-wrap break-words hairline-all m-0">{{ inspectedEvent.output }}</pre>
          </div>

          <!-- Error Alert -->
          <div
            v-if="inspectedEvent.error"
            class="rounded-[8px] p-2.5 text-[11.5px] space-y-1"
            style="background-color: var(--accent-red-soft); color: var(--accent-red)"
          >
            <div class="font-semibold">
              {{ inspectedEvent.error_type || 'Execution Error' }}
            </div>
            <pre class="whitespace-pre-wrap break-words font-mono-code text-[11px] m-0">{{ inspectedEvent.error }}</pre>
          </div>

          <!-- Arguments JSON -->
          <div v-if="inspectedEvent.arguments" class="space-y-1">
            <div class="text-[11px] font-semibold text-[var(--text-secondary)]">Arguments</div>
            <pre class="rounded-[8px] bg-[var(--bg-code)] p-2.5 font-mono-code text-[11px] overflow-x-auto hairline-all m-0">{{ formatJson(inspectedEvent.arguments) }}</pre>
          </div>

          <!-- Tool Output / Stdout & Stderr -->
          <div v-if="inspectedEvent.result" class="space-y-1">
            <div class="text-[11px] font-semibold text-[var(--text-secondary)]">Sandbox Output</div>
            <pre class="rounded-[8px] bg-[var(--bg-code)] p-2.5 font-mono-code text-[11px] max-h-[260px] overflow-auto whitespace-pre-wrap break-words hairline-all m-0">{{ inspectedEvent.result }}</pre>
          </div>

          <!-- Context Modify Metadata -->
          <div v-if="inspectedEvent.metadata" class="space-y-1">
            <div class="text-[11px] font-semibold text-[var(--text-secondary)]">Metadata</div>
            <pre class="rounded-[8px] bg-[var(--bg-code)] p-2.5 font-mono-code text-[11px] max-h-[220px] overflow-auto hairline-all m-0">{{ formatJson(inspectedEvent.metadata) }}</pre>
          </div>

        </template>

        <!-- Request messages, followed by the response of this exact model attempt. -->
        <div v-if="requestMessages.length" class="space-y-1.5">
          <button
            type="button"
            class="flex items-center gap-1 text-[11.5px] font-semibold text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
            @click="showRawMessages = !showRawMessages"
          >
            <ChevronDown v-if="showRawMessages" class="h-3.5 w-3.5" />
            <ChevronRight v-else class="h-3.5 w-3.5" />
            Request Messages ({{ requestMessages.length }})
          </button>
          <div v-if="showRawMessages" class="space-y-1.5">
            <div
              v-for="(msg, mIdx) in requestMessages"
              :key="mIdx"
              class="rounded-[8px] bg-[var(--bg-subtle)]/60 p-2 text-[11px] hairline-all space-y-1"
            >
              <div class="flex items-center justify-between gap-1">
                <UiBadge :tone="msg.generated_response || msg.live_response ? 'blue' : 'neutral'">
                  {{ String(msg.role || 'msg') }}
                </UiBadge>
                <UiBadge v-if="msg.live_response" tone="blue">Generating</UiBadge>
                <span v-else-if="msg.generated_response" class="text-[10px] text-[var(--text-tertiary)]">Latest response</span>
                <UiBadge
                  v-else-if="(msg.metadata as Record<string, unknown> | undefined)?.context_zone"
                  tone="purple"
                >{{ String((msg.metadata as Record<string, unknown>).context_zone) }}</UiBadge>
              </div>
              <pre
                v-if="msg.content || msg.live_response"
                class="whitespace-pre-wrap break-words font-mono-code text-[10.5px] overflow-auto m-0 text-[var(--text-secondary)]"
                :class="msg.generated_response || msg.live_response ? '' : 'max-h-[120px]'"
              >{{ String(msg.content || 'Waiting for model output…') }}</pre>
              <pre v-if="msg.tool_calls && Array.isArray(msg.tool_calls) && msg.tool_calls.length" class="whitespace-pre-wrap break-words font-mono-code text-[10.5px] overflow-auto m-0 text-[var(--text-secondary)]">{{ formatJson(msg.tool_calls) }}</pre>
            </div>
          </div>
        </div>
      </div>

      <!-- TAB 3: FILES -->
      <div
        v-else
        class="flex-1 overflow-hidden flex flex-col"
      >
        <div class="px-3 py-2 hairline-b flex items-center justify-between gap-2 shrink-0">
          <span class="font-mono-code text-[11px] text-[var(--text-secondary)] truncate" :title="inspector.workspaceRoot">
            {{ inspector.workspaceRoot || app.currentWorkspace }}
          </span>
          <div class="flex items-center gap-1 shrink-0">
            <button
              type="button"
              class="h-6 w-6 rounded-[6px] inline-flex items-center justify-center text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] cursor-pointer"
              title="Refresh files"
              @click="inspector.refreshWorkspaceFiles(app.currentWorkspace, session.activeRunId ?? undefined)"
            >
              <RefreshCw class="h-3 w-3" :class="inspector.loadingFiles ? 'animate-spin' : ''" />
            </button>
            <button
              type="button"
              class="h-6 w-6 rounded-[6px] inline-flex items-center justify-center text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] cursor-pointer"
              title="Reveal in Finder"
              @click="handleReveal(inspector.workspaceRoot || app.currentWorkspace)"
            >
              <ArrowUpRight class="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <!-- File Tree -->
        <div
          class="overflow-y-auto p-2 space-y-0.5"
          :class="inspector.filePreview || inspector.previewError ? 'max-h-[42%] hairline-b' : 'flex-1'"
        >
          <div
            v-if="inspector.workspaceFiles.length === 0"
            class="py-8 text-center text-[12px] text-[var(--text-tertiary)]"
          >
            Empty workspace
          </div>

          <button
            v-for="entry in inspector.workspaceFiles"
            :key="entry.path"
            type="button"
            class="w-full flex items-center justify-between gap-1.5 rounded-[7px] py-1 pr-2 text-left text-[12px] transition-colors cursor-pointer"
            :style="{ paddingLeft: `${8 + entry.depth * 12}px` }"
            :class="
              inspector.selectedFilePath === entry.path
                ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
                : 'hover:bg-[var(--bg-subtle)] text-[var(--text-primary)]'
            "
            @click="!entry.is_dir && inspector.openWorkspaceFile(entry.path)"
          >
            <span class="flex items-center gap-1.5 min-w-0">
              <Folder v-if="entry.is_dir" class="h-3.5 w-3.5 shrink-0 text-[var(--accent-blue)]/80" />
              <FileCode v-else class="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
              <span class="truncate">{{ entry.name }}</span>
            </span>
            <span class="flex items-center gap-1.5 shrink-0">
              <UiBadge v-if="entry.touched" tone="blue" shape="pill">edited</UiBadge>
              <span v-if="!entry.is_dir" class="tabular-nums text-[10.5px] text-[var(--text-tertiary)]">
                {{ formatBytes(entry.size) }}
              </span>
            </span>
          </button>
        </div>

        <!-- Inline File Preview -->
        <div
          v-if="inspector.filePreview || inspector.previewError || inspector.loadingPreview"
          class="flex-1 min-h-0 flex flex-col bg-[var(--bg-code)]/55"
        >
          <div class="px-3 py-1.5 hairline-b flex items-center justify-between gap-2 bg-[var(--bg-card)]">
            <span class="font-mono-code text-[11px] truncate font-medium">
              {{ inspector.selectedFilePath }}
            </span>
            <button
              v-if="inspector.filePreview"
              type="button"
              class="inline-flex items-center gap-1 text-[11px] text-[var(--accent-blue)] hover:underline cursor-pointer shrink-0"
              @click="handleReveal(inspector.filePreview.absolute_path)"
            >
              Finder
              <ArrowUpRight class="h-3 w-3" />
            </button>
          </div>
          <div class="flex-1 overflow-auto p-3">
            <div v-if="inspector.loadingPreview" class="text-[12px] text-[var(--text-tertiary)]">
              Loading preview…
            </div>
            <div v-else-if="inspector.previewError" class="text-[12px] text-[var(--accent-red)]">
              {{ inspector.previewError }}
            </div>
            <div v-else-if="inspector.filePreview?.binary" class="text-[12px] text-[var(--text-tertiary)]">
              Binary file ({{ formatBytes(inspector.filePreview.size) }}) — preview unavailable.
            </div>
            <pre
              v-else-if="inspector.filePreview"
              class="m-0 font-mono-code text-[11px] leading-[1.55] whitespace-pre-wrap break-words text-[var(--text-primary)]"
            >{{ inspector.filePreview.content }}</pre>
          </div>
        </div>
      </div>
    </template>

    <!-- MEMORY MODE: Conflict Replacement Chain Inspector -->
    <template v-else-if="app.activeView === 'memory'">
      <div class="px-3.5 py-2.5 hairline-b flex items-center justify-between">
        <span class="text-[12.5px] font-semibold flex items-center gap-1.5">
          <GitCommitHorizontal class="h-3.5 w-3.5 text-[var(--accent-purple)]" />
          Conflict Chain
        </span>
        <button
          type="button"
          class="h-6 w-6 rounded-[6px] inline-flex items-center justify-center text-[var(--text-tertiary)] hover:bg-[var(--bg-subtle)] cursor-pointer"
          @click="app.toggleInspector(false)"
        >
          <X class="h-3.5 w-3.5" />
        </button>
      </div>
      <div class="flex-1 overflow-y-auto p-3.5 space-y-3">
        <div
          v-if="!memoryStore.selectedMemoryId"
          class="py-12 text-center text-[12px] text-[var(--text-tertiary)]"
        >
          Select a memory entry to inspect its supersede & conflict history.
        </div>
        <div v-else-if="memoryStore.loadingChain" class="text-[12px] text-[var(--text-tertiary)]">
          Loading chain…
        </div>
        <div v-else class="space-y-2.5">
          <div
            v-for="item in memoryStore.selectedChain"
            :key="item.id"
            class="rounded-[10px] p-3 hairline-all space-y-1.5"
            :class="item.active ? 'bg-[var(--bg-card)]' : 'bg-[var(--bg-subtle)]/50 opacity-75'"
          >
            <div class="flex items-center justify-between gap-1.5">
              <span class="font-mono-code text-[10.5px] text-[var(--text-tertiary)]">{{ item.id }}</span>
              <UiBadge :tone="item.active ? 'green' : 'orange'" shape="pill">
                {{ item.active ? 'Active' : 'Superseded' }}
              </UiBadge>
            </div>
            <p class="text-[12px] leading-relaxed m-0">{{ item.content }}</p>
            <div class="flex flex-wrap items-center gap-1.5 text-[10.5px] text-[var(--text-tertiary)] tabular-nums">
              <span>conf {{ item.confidence.toFixed(2) }}</span>
              <span>·</span>
              <span>{{ item.scope }}</span>
              <span v-if="item.superseded_by">· → {{ item.superseded_by }}</span>
            </div>
          </div>
        </div>
      </div>
    </template>

    <!-- SKILLS MODE: Tier-2 Lazy Loaded SKILL.md + Scripts Inspector -->
    <template v-else-if="app.activeView === 'skills'">
      <div class="px-3.5 py-2.5 hairline-b flex items-center justify-between gap-2">
        <span class="text-[12.5px] font-semibold truncate flex items-center gap-1.5">
          <FileText class="h-3.5 w-3.5 text-[var(--accent-purple)]" />
          {{ skillsStore.selectedDetail?.metadata.name || 'Skill Inspector' }}
        </span>
        <div class="flex items-center gap-1">
          <button
            v-if="skillsStore.selectedDetail?.metadata.skill_path"
            type="button"
            class="h-6 px-2 rounded-[6px] text-[11px] text-[var(--accent-blue)] hover:bg-[var(--bg-subtle)] inline-flex items-center gap-1 cursor-pointer"
            @click="handleReveal(skillsStore.selectedDetail.metadata.skill_path)"
          >
            Finder
            <ArrowUpRight class="h-3 w-3" />
          </button>
          <button
            type="button"
            class="h-6 w-6 rounded-[6px] inline-flex items-center justify-center text-[var(--text-tertiary)] hover:bg-[var(--bg-subtle)] cursor-pointer"
            @click="app.toggleInspector(false)"
          >
            <X class="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
      <div class="flex-1 overflow-y-auto p-3.5 space-y-4">
        <div
          v-if="!skillsStore.selectedSkillName"
          class="py-12 text-center text-[12px] text-[var(--text-tertiary)]"
        >
          Click any skill card to lazy-load its Tier-2 SKILL.md instructions and scripts.
        </div>
        <div v-else-if="skillsStore.loadingDetail" class="text-[12px] text-[var(--text-tertiary)]">
          Loading Tier-2 SKILL.md…
        </div>
        <template v-else-if="skillsStore.selectedDetail">
          <div class="flex flex-wrap gap-1.5">
            <UiBadge tone="purple">{{ skillsStore.selectedDetail.metadata.domain }}</UiBadge>
            <UiBadge
              v-for="t in skillsStore.selectedDetail.metadata.required_tools"
              :key="t"
              tone="teal"
            >
              <span class="font-mono-code">{{ t }}</span>
            </UiBadge>
          </div>

          <MarkdownRenderer :content="skillsStore.selectedDetail.instructions" />

          <div v-if="skillsStore.selectedDetail.scripts.length" class="space-y-2 pt-2 hairline-t">
            <div class="text-[11.5px] font-semibold text-[var(--text-secondary)] flex items-center gap-1.5">
              <Code2 class="h-3.5 w-3.5" />
              Scripts ({{ skillsStore.selectedDetail.scripts.length }})
            </div>
            <div
              v-for="sc in skillsStore.selectedDetail.scripts"
              :key="sc.relative_path"
              class="rounded-[8px] hairline-all overflow-hidden bg-[var(--bg-code)]"
            >
              <button
                type="button"
                class="w-full px-2.5 py-1.5 flex items-center justify-between text-left text-[11.5px] font-mono-code bg-[var(--bg-subtle)]/50 cursor-pointer"
                @click="
                  expandedScript =
                    expandedScript === sc.relative_path ? null : sc.relative_path
                "
              >
                <span class="truncate">{{ sc.relative_path }}</span>
                <ChevronDown
                  v-if="expandedScript === sc.relative_path"
                  class="h-3.5 w-3.5 shrink-0"
                />
                <ChevronRight v-else class="h-3.5 w-3.5 shrink-0" />
              </button>
              <pre
                v-if="expandedScript === sc.relative_path"
                class="m-0 p-2.5 font-mono-code text-[10.5px] overflow-x-auto max-h-[260px]"
              >{{ sc.content }}</pre>
            </div>
          </div>
        </template>
      </div>
    </template>

    <!-- CHECKPOINTS MODE: WAL action_journal Inspector -->
    <template v-else-if="app.activeView === 'checkpoints'">
      <div class="px-3.5 py-2.5 hairline-b flex items-center justify-between gap-2">
        <span class="text-[12.5px] font-semibold truncate">
          WAL Action Journal
        </span>
        <button
          type="button"
          class="h-6 w-6 rounded-[6px] inline-flex items-center justify-center text-[var(--text-tertiary)] hover:bg-[var(--bg-subtle)] cursor-pointer"
          @click="app.toggleInspector(false)"
        >
          <X class="h-3.5 w-3.5" />
        </button>
      </div>
      <div class="flex-1 overflow-y-auto p-3.5 space-y-3">
        <div
          v-if="!checkpointStore.selectedRunId"
          class="py-12 text-center text-[12px] text-[var(--text-tertiary)]"
        >
          Select a checkpoint to inspect its Write-Ahead Log action journal.
        </div>
        <div v-else-if="checkpointStore.loadingActions" class="text-[12px] text-[var(--text-tertiary)]">
          Loading WAL journal…
        </div>
        <template v-else>
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono-code text-[11.5px] font-medium">
              {{ checkpointStore.selectedRunId }}
            </span>
            <UiButton
              v-if="checkpointStore.selectedStatus !== 'completed'"
              variant="primary"
              size="xs"
              @click="session.resumeRunById(checkpointStore.selectedRunId!)"
            >
              <Play class="h-3 w-3" />
              Resume
            </UiButton>
          </div>

          <div
            v-if="checkpointStore.selectedActions.length === 0"
            class="rounded-[8px] bg-[var(--bg-subtle)]/50 p-3 text-[11.5px] text-[var(--text-tertiary)]"
          >
            No tool actions recorded in action_journal for this run.
          </div>

          <div
            v-for="act in checkpointStore.selectedActions"
            :key="act.action_key"
            class="rounded-[10px] p-2.5 hairline-all bg-[var(--bg-subtle)]/45 space-y-1.5"
          >
            <div class="flex items-center justify-between gap-1.5">
              <span class="font-mono-code font-medium text-[11.5px] flex items-center gap-1">
                <ShieldAlert
                  v-if="act.status === 'in_flight'"
                  class="h-3.5 w-3.5 text-[var(--accent-orange)]"
                />
                <ShieldCheck
                  v-else
                  class="h-3.5 w-3.5 text-[var(--accent-green)]"
                />
                {{ act.tool_name }}
              </span>
              <span class="tabular-nums font-mono-code text-[10.5px] text-[var(--text-tertiary)]">
                step {{ act.step }}
              </span>
            </div>

            <div class="flex flex-wrap items-center gap-1.5">
              <UiBadge :tone="idempotencyTone(act.idempotency_class)">
                {{ act.idempotency_class }}
              </UiBadge>
              <UiBadge :tone="walStatusTone(act.status)" shape="pill">
                {{ act.status }}
              </UiBadge>
            </div>

            <pre class="m-0 rounded-[6px] bg-[var(--bg-code)] p-2 font-mono-code text-[10.5px] overflow-x-auto max-h-[90px]">{{ formatJson(act.arguments) }}</pre>
            <div v-if="act.note" class="text-[11px] text-[var(--text-secondary)]">
              {{ act.note }}
            </div>
          </div>
        </template>
      </div>
    </template>
  </aside>
</template>

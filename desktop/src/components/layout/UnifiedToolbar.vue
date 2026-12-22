<script setup lang="ts">
import { computed, ref } from 'vue'
import {
  ChevronDown,
  ExternalLink,
  FolderOpen,
  KeyRound,
  PanelLeft,
  PanelRight,
  RefreshCw,
  Search,
  Sparkles,
} from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { useInspectorStore } from '@/stores/inspector'
import { revealInFinder } from '@/lib/tauri'
import { formatPercent, formatTokens, shortenPath } from '@/lib/utils'
import UiPopover from '@/components/ui/UiPopover.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import ContextBudgetBar from '@/components/workspace/ContextBudgetBar.vue'

const app = useAppStore()
const session = useSessionStore()
const inspector = useInspectorStore()

const modelPopoverOpen = ref(false)
const contextPopoverOpen = ref(false)
const modelFilter = ref('')

const budgetReport = computed(() => session.activeDetail?.context.budget_report ?? null)
const cacheReport = computed(() => session.activeDetail?.context.cache_report ?? null)
const contextWindow = computed(
  () => session.activeDetail?.context.context_window ?? app.harnessOptions.context_window,
)
const triggerRatio = computed(
  () => session.activeDetail?.context.compaction_trigger_ratio ?? 0.85,
)

const contextPercent = computed(() => {
  const rep = budgetReport.value
  if (!rep || !rep.max_input_tokens) return 0
  return Math.min(100, Math.round((rep.total_input_tokens / rep.max_input_tokens) * 100))
})

const isNearCompaction = computed(
  () => contextPercent.value >= Math.round(triggerRatio.value * 100) - 5,
)

const filteredModels = computed(() => {
  const all = app.settings?.available_models ?? [app.currentModel]
  const q = modelFilter.value.trim().toLowerCase()
  if (!q) return all
  return all.filter((m) => m.toLowerCase().includes(q))
})

const canUseCustomModel = computed(() => {
  const q = modelFilter.value.trim()
  if (!q) return false
  const all = app.settings?.available_models ?? []
  return !all.some((m) => m.toLowerCase() === q.toLowerCase())
})

// SVG Ring circumference for r=7
const RING_C = 2 * Math.PI * 7
const ringDashoffset = computed(() => RING_C * (1 - contextPercent.value / 100))

const viewTitle = computed(() => {
  switch (app.activeView) {
    case 'memory':
      return 'Memory'
    case 'skills':
      return 'Skills'
    case 'checkpoints':
      return 'Checkpoints'
    default:
      return session.activeRun?.title || 'Task Workspace'
  }
})

async function handlePickWorkspace(): Promise<void> {
  const picked = await app.chooseWorkspace()
  if (picked) {
    inspector.refreshWorkspaceFiles(picked, session.activeRunId ?? undefined)
  }
}

async function handleRevealWorkspace(ev: MouseEvent): Promise<void> {
  ev.preventDefault()
  if (app.currentWorkspace) {
    await revealInFinder(app.currentWorkspace)
  }
}

async function selectModel(model: string): Promise<void> {
  await app.selectModel(model)
  modelFilter.value = ''
  modelPopoverOpen.value = false
}

async function handleQuickFetchModels(): Promise<void> {
  await app.fetchRemoteModels({ save: true })
}
</script>

<template>
  <header
    data-tauri-drag-region
    class="h-[52px] shrink-0 hairline-b flex items-center justify-between gap-2 px-3 select-none bg-[var(--bg-canvas)]/90 backdrop-blur-md"
    :class="app.sidebarCollapsed ? 'pl-[84px]' : ''"
  >
    <!-- Left controls: sidebar toggle + workspace capsule -->
    <div class="flex items-center gap-2 min-w-0">
      <button
        type="button"
        class="h-7 w-7 rounded-[7px] inline-flex items-center justify-center text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
        title="Toggle Sidebar"
        @click="app.toggleSidebar()"
      >
        <PanelLeft class="h-4 w-4" />
      </button>

      <!-- Workspace Path Capsule -->
      <button
        v-if="app.activeView === 'workspace'"
        type="button"
        class="group flex items-center gap-1.5 h-7 max-w-[230px] rounded-full bg-[var(--bg-subtle)] hover:bg-[var(--bg-subtle-hover)] px-2.5 text-[12px] text-[var(--text-primary)] transition-colors cursor-pointer"
        :title="`${app.currentWorkspace || 'Select workspace'} (Click to switch · Right-click to Reveal in Finder)`"
        @click="handlePickWorkspace"
        @contextmenu="handleRevealWorkspace"
      >
        <FolderOpen class="h-3.5 w-3.5 shrink-0 text-[var(--accent-blue)]" />
        <span class="truncate font-mono-code text-[11.5px]">
          {{ shortenPath(app.currentWorkspace) }}
        </span>
      </button>

      <h1
        v-else
        class="text-[14px] font-semibold tracking-[-0.01em] text-[var(--text-primary)] truncate"
      >
        {{ viewTitle }}
      </h1>
    </div>

    <!-- Center drag area (subtle active task title in workspace view) -->
    <div
      v-if="app.activeView === 'workspace' && session.activeRun"
      data-tauri-drag-region
      class="hidden md:flex items-center gap-2 min-w-0 max-w-[320px]"
    >
      <span class="truncate text-[12.5px] font-medium text-[var(--text-secondary)]">
        {{ session.activeRun.title }}
      </span>
      <UiBadge v-if="session.isRunning" tone="blue" shape="pill">
        <span class="h-1.5 w-1.5 rounded-full bg-[var(--accent-blue)] pulse-dot" />
        Running
      </UiBadge>
    </div>

    <!-- Right controls: API Quick Button + Model Switcher + Context Ring + Inspector Toggle -->
    <div class="flex items-center gap-1.5 shrink-0">
      <!-- Quick API & Key Settings Pill -->
      <button
        type="button"
        class="relative flex items-center gap-1.5 h-7 rounded-[7px] px-2 text-[11.5px] font-medium transition-colors cursor-pointer"
        :class="
          app.settings && !app.settings.has_api_key
            ? 'bg-[var(--accent-orange-soft)] text-[var(--accent-orange)] hover:brightness-95'
            : 'bg-[var(--bg-subtle)] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle-hover)] hover:text-[var(--text-primary)]'
        "
        title="Configure Custom API Endpoint & API Key (⌘,)"
        @click="app.openSettings(true)"
      >
        <KeyRound class="h-3.5 w-3.5" />
        <span class="hidden sm:inline">
          {{ app.settings && !app.settings.has_api_key ? 'Set API Key' : 'API' }}
        </span>
      </button>

      <!-- Model Switcher with Auto-Fetch & Custom Model Input -->
      <UiPopover v-model:open="modelPopoverOpen" align="end" content-class="w-[290px] p-2">
        <template #trigger>
          <button
            type="button"
            class="flex items-center gap-1.5 h-7 rounded-[7px] px-2.5 text-[12px] font-medium text-[var(--text-primary)] bg-[var(--bg-subtle)] hover:bg-[var(--bg-subtle-hover)] transition-colors cursor-pointer"
          >
            <Sparkles class="h-3.5 w-3.5 text-[var(--accent-blue)]" />
            <span class="max-w-[155px] truncate font-mono-code text-[11.5px]">
              {{ app.currentModel }}
            </span>
            <ChevronDown class="h-3 w-3 text-[var(--text-tertiary)]" />
          </button>
        </template>

        <div class="space-y-2">
          <!-- Header + Auto-Fetch button -->
          <div class="flex items-center justify-between px-1">
            <span class="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Models
            </span>
            <button
              type="button"
              :disabled="app.fetchingModels"
              class="inline-flex items-center gap-1 rounded-[5px] px-1.5 py-0.5 text-[11px] font-medium text-[var(--accent-blue)] hover:bg-[var(--bg-subtle)] disabled:opacity-50 cursor-pointer"
              title="Query {base_url}/models automatically"
              @click="handleQuickFetchModels"
            >
              <RefreshCw class="h-3 w-3" :class="app.fetchingModels ? 'animate-spin' : ''" />
              <span>{{ app.fetchingModels ? 'Fetching…' : 'Auto Fetch' }}</span>
            </button>
          </div>

          <!-- Filter or type custom model -->
          <div class="relative">
            <Search
              class="pointer-events-none absolute left-2 top-1/2 -translate-y-1/2 h-3 w-3 text-[var(--text-tertiary)]"
            />
            <input
              v-model="modelFilter"
              type="text"
              placeholder="Search or enter custom model…"
              class="w-full h-7 rounded-[7px] bg-[var(--bg-subtle)] pl-6 pr-2 text-[11.5px] font-mono-code text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
              @keydown.enter.prevent="
                modelFilter.trim() && selectModel(modelFilter.trim())
              "
            />
          </div>

          <!-- Fetch status feedback -->
          <div
            v-if="app.modelsFetchStatus"
            class="px-1.5 py-1 rounded-[6px] text-[11px] leading-snug"
            :style="{
              backgroundColor: app.modelsFetchOk
                ? 'var(--accent-green-soft)'
                : 'var(--accent-orange-soft)',
              color: app.modelsFetchOk ? 'var(--accent-green)' : 'var(--accent-orange)',
            }"
          >
            {{ app.modelsFetchStatus }}
          </div>

          <!-- Custom Model Action -->
          <button
            v-if="canUseCustomModel"
            type="button"
            class="w-full flex items-center justify-between rounded-[6px] px-2 py-1.5 text-left text-[11.5px] bg-[var(--accent-blue-soft)] text-[var(--accent-blue)] font-medium cursor-pointer"
            @click="selectModel(modelFilter.trim())"
          >
            <span class="truncate font-mono-code">Use "{{ modelFilter.trim() }}"</span>
            <span class="text-[10.5px]">↵</span>
          </button>

          <!-- Model List -->
          <div class="max-h-[220px] overflow-y-auto space-y-0.5">
            <button
              v-for="m in filteredModels"
              :key="m"
              type="button"
              class="w-full flex items-center justify-between rounded-[6px] px-2 py-1.5 text-left text-[12px] transition-colors cursor-pointer"
              :class="
                m === app.currentModel
                  ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
                  : 'text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]'
              "
              @click="selectModel(m)"
            >
              <span class="truncate font-mono-code text-[11.5px]">{{ m }}</span>
              <span v-if="m === app.currentModel" class="text-[11px] shrink-0">✓</span>
            </button>
          </div>

          <div class="hairline-t pt-1.5">
            <button
              type="button"
              class="w-full flex items-center justify-between rounded-[6px] px-2 py-1.5 text-[11.5px] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] cursor-pointer"
              @click="
                () => {
                  modelPopoverOpen = false
                  app.openSettings(true)
                }
              "
            >
              <span>API Base URL & Key Settings…</span>
              <ExternalLink class="h-3 w-3" />
            </button>
          </div>
        </div>
      </UiPopover>

      <!-- Context Ring Micro-Gauge -->
      <UiPopover v-model:open="contextPopoverOpen" align="end" content-class="w-[310px] p-3.5">
        <template #trigger>
          <button
            type="button"
            class="flex items-center gap-1.5 h-7 rounded-[7px] px-2 text-[12px] font-medium tabular-nums bg-[var(--bg-subtle)] hover:bg-[var(--bg-subtle-hover)] transition-colors cursor-pointer"
            :style="{
              color: isNearCompaction ? 'var(--accent-orange)' : 'var(--text-primary)',
            }"
            title="Context window usage & Prompt Cache"
          >
            <svg width="18" height="18" viewBox="0 0 18 18" class="-rotate-90 shrink-0">
              <circle
                cx="9"
                cy="9"
                r="7"
                fill="none"
                stroke="currentColor"
                stroke-opacity="0.16"
                stroke-width="2"
              />
              <circle
                cx="9"
                cy="9"
                r="7"
                fill="none"
                :stroke="isNearCompaction ? 'var(--accent-orange)' : 'var(--accent-blue)'"
                stroke-width="2"
                stroke-linecap="round"
                :stroke-dasharray="RING_C"
                :stroke-dashoffset="ringDashoffset"
                class="transition-all duration-300"
              />
            </svg>
            <span class="text-[11.5px]">{{ contextPercent }}%</span>
          </button>
        </template>

        <div class="space-y-3">
          <ContextBudgetBar
            :report="budgetReport"
            :context-window="contextWindow"
            :trigger-ratio="triggerRatio"
            compact
          />

          <div class="hairline-t pt-2.5 flex items-center justify-between text-[11.5px]">
            <div class="space-y-0.5">
              <div class="text-[var(--text-secondary)]">Prompt Cache Hit Rate</div>
              <div class="text-[11px] text-[var(--text-tertiary)]">
                Prefix stability:
                <span class="tabular-nums font-medium text-[var(--text-primary)]">
                  {{ formatPercent(cacheReport?.prefix_stability_rate ?? 1) }}
                </span>
              </div>
            </div>
            <div class="text-right">
              <div
                class="tabular-nums text-[13px] font-semibold"
                style="color: var(--accent-green)"
              >
                {{ formatPercent(cacheReport?.observed_cache_hit_rate) }}
              </div>
              <div class="tabular-nums text-[10.5px] text-[var(--text-tertiary)]">
                {{ formatTokens(cacheReport?.total_cached_tokens ?? 0) }} cached
              </div>
            </div>
          </div>

          <button
            type="button"
            class="w-full h-7 rounded-[7px] bg-[var(--bg-subtle)] hover:bg-[var(--bg-subtle-hover)] text-[11.5px] font-medium text-[var(--accent-blue)] cursor-pointer transition-colors"
            @click="
              () => {
                contextPopoverOpen = false
                inspector.openTab('context')
              }
            "
          >
            Open Context Inspector (⌥⌘I)
          </button>
        </div>
      </UiPopover>

      <!-- Inspector Toggle -->
      <button
        type="button"
        class="h-7 w-7 rounded-[7px] inline-flex items-center justify-center transition-colors cursor-pointer"
        :class="
          app.inspectorOpen
            ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)]'
            : 'text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)]'
        "
        title="Toggle Inspector (⌥⌘I)"
        @click="app.toggleInspector()"
      >
        <PanelRight class="h-4 w-4" />
      </button>
    </div>
  </header>
</template>

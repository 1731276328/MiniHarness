<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { ChartNoAxesCombined, ChevronUp, RefreshCw } from 'lucide-vue-next'
import { api } from '@/lib/api'
import type { GlobalTokenUsage } from '@/lib/types'
import { formatTokens } from '@/lib/utils'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import UiPopover from '@/components/ui/UiPopover.vue'

const app = useAppStore()
const session = useSessionStore()
const usage = ref<GlobalTokenUsage | null>(null)
const open = ref(false)
const refreshing = ref(false)
const stale = ref(false)
let timer: ReturnType<typeof setInterval> | null = null

const approximate = computed(() => !!usage.value &&
  (usage.value.estimated_calls > 0 || usage.value.fallback_runs > 0 || usage.value.incomplete_runs > 0))
const parts = computed(() => {
  const data = usage.value
  if (!data?.total_tokens) return []
  return [
    { key: 'input', label: 'Input', value: data.input_tokens, color: 'var(--accent-blue)' },
    { key: 'output', label: 'Output', value: data.output_tokens, color: 'var(--accent-purple)' },
    { key: 'unknown', label: 'Unclassified', value: data.unclassified_tokens, color: 'var(--text-tertiary)' },
  ].filter(part => part.value > 0)
})

async function refresh(): Promise<void> {
  if (!app.backendConnected || refreshing.value) return
  refreshing.value = true
  try {
    usage.value = await api.getGlobalTokenUsage()
    stale.value = false
  } catch {
    stale.value = true
  } finally {
    refreshing.value = false
  }
}

watch(() => app.backendConnected, (connected) => { if (connected) void refresh(); else stale.value = true }, { immediate: true })
watch(() => session.activeDetail?.events.at(-1)?.event, (event) => { if (event === 'model.generate' || event === 'run.end') void refresh() })
watch(() => session.runs.length, () => { void refresh() })
onMounted(() => {
  timer = setInterval(() => {
    void refresh()
    if (app.backendConnected && session.runs.some(run => run.status === 'running' && run.run_id !== session.activeRunId)) {
      void session.fetchRuns().catch(() => {})
    }
  }, 5000)
})
onUnmounted(() => { if (timer !== null) clearInterval(timer) })
</script>

<template>
  <div class="mx-2.5 mb-2 shrink-0">
    <UiPopover v-model:open="open" side="top" align="start" :side-offset="4" content-class="w-[208px] p-2.5 rounded-[9px]">
      <template #trigger>
        <button type="button" class="w-full flex items-center gap-2.5 rounded-[9px] border border-[var(--border-hairline)] bg-[var(--bg-card)] px-2.5 py-2.5 text-left cursor-pointer hover:bg-[var(--bg-card-hover)]"
          :title="usage ? `Total tokens: ${usage.total_tokens.toLocaleString()} across retained conversations` : 'Global token usage'"
          @click="refresh">
          <div class="h-7 w-7 shrink-0 rounded-[7px] bg-[var(--accent-blue-soft)] text-[var(--accent-blue)] flex items-center justify-center">
            <ChartNoAxesCombined class="h-4 w-4" :stroke-width="1.7" />
          </div>
          <span class="flex-1 min-w-0">
            <span class="block text-[10.5px] text-[var(--text-secondary)] leading-tight">Total tokens</span>
            <span class="block mt-0.5 tabular-nums text-[15px] font-semibold tracking-tight leading-tight">
              {{ usage ? `${approximate ? '≈ ' : ''}${formatTokens(usage.total_tokens)}` : '—' }}
            </span>
          </span>
          <ChevronUp class="h-3.5 w-3.5 shrink-0 text-[var(--text-tertiary)]" />
        </button>
      </template>
      <div class="flex justify-between items-center gap-1">
        <div class="text-[11.5px] leading-tight font-semibold">Global token usage</div>
        <button class="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-[5px] text-[var(--text-tertiary)] hover:bg-[var(--bg-subtle-hover)] cursor-pointer" title="Refresh usage" aria-label="Refresh usage" @click="refresh" :disabled="refreshing">
          <RefreshCw class="h-3 w-3" :class="{ 'animate-spin': refreshing }" />
        </button>
      </div>
      <template v-if="usage">
        <div class="mt-0.5 flex items-baseline justify-between gap-1.5 flex-wrap">
          <span class="text-[18px] leading-tight font-semibold tracking-tight tabular-nums">{{ approximate ? '≈ ' : '' }}{{ usage.total_tokens.toLocaleString() }}</span>
          <span class="text-[10px] leading-tight text-[var(--text-tertiary)]" title="Retained conversation history">{{ usage.conversation_count }} chats</span>
        </div>
        <div v-if="parts.length" class="flex h-1 rounded-full overflow-hidden gap-px mt-2">
          <span v-for="part in parts" :key="part.key" :style="{ width: `${part.value / usage.total_tokens * 100}%`, background: part.color }" />
        </div>
        <div class="space-y-[3px] mt-2 text-[11px] leading-snug">
          <div class="flex justify-between gap-2"><span class="text-[var(--text-secondary)]">Input</span><span class="tabular-nums">{{ usage.input_tokens.toLocaleString() }}</span></div>
          <div class="flex justify-between gap-2"><span class="text-[var(--text-secondary)]">Output</span><span class="tabular-nums">{{ usage.output_tokens.toLocaleString() }}</span></div>
          <div class="flex justify-between gap-2"><span class="text-[var(--text-tertiary)]" title="Cached tokens are included in Input">Cached (included)</span><span class="tabular-nums">{{ usage.cached_tokens.toLocaleString() }}</span></div>
          <div v-if="usage.unclassified_tokens" class="flex justify-between gap-2"><span class="text-[var(--text-secondary)]">Unclassified</span><span class="tabular-nums">{{ usage.unclassified_tokens.toLocaleString() }}</span></div>
        </div>
        <div v-if="approximate" class="hairline-t mt-2 pt-1 text-[10px] leading-tight text-[var(--text-tertiary)]">Some usage is estimated or from incomplete historical records.</div>
        <div v-if="stale || !app.backendConnected" class="mt-1 text-[10px] leading-tight text-[var(--accent-orange)]">Showing last available values.</div>
      </template>
      <div v-else class="py-1.5 text-[11px] text-[var(--text-tertiary)]">{{ refreshing ? 'Loading usage…' : 'Usage unavailable' }}</div>
    </UiPopover>
  </div>
</template>

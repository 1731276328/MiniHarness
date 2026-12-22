<script setup lang="ts">
import { computed } from 'vue'
import type { BudgetReport } from '@/lib/types'
import { formatTokens } from '@/lib/utils'

const props = withDefaults(
  defineProps<{
    report: BudgetReport | null
    contextWindow: number
    triggerRatio?: number
    compact?: boolean
  }>(),
  {
    triggerRatio: 0.85,
    compact: false,
  },
)

interface ZoneSegment {
  key: string
  label: string
  tokens: number
  color: string
  pct: number
}

const totalWindow = computed(() => {
  if (!props.report) return Math.max(1, props.contextWindow)
  return Math.max(
    1,
    props.report.max_input_tokens + props.report.output_reserve_tokens,
  )
})

const zones = computed<ZoneSegment[]>(() => {
  const r = props.report
  const win = totalWindow.value
  const items = [
    { key: 'system', label: 'System', tokens: r?.system_tokens ?? 0, color: 'var(--accent-blue)' },
    { key: 'tools', label: 'Tools', tokens: r?.tools_tokens ?? 0, color: 'var(--accent-teal)' },
    {
      key: 'mem_skills',
      label: 'Memory & Skills',
      tokens: r?.memory_and_skills_tokens ?? 0,
      color: 'var(--accent-purple)',
    },
    { key: 'history', label: 'History', tokens: r?.history_tokens ?? 0, color: 'var(--accent-orange)' },
    {
      key: 'current',
      label: 'Current Input',
      tokens: r?.current_input_tokens ?? 0,
      color: 'var(--accent-green)',
    },
    {
      key: 'reserve',
      label: 'Output Reserve',
      tokens: r?.output_reserve_tokens ?? 0,
      color: 'var(--border-strong)',
    },
  ]
  return items.map((item) => ({
    ...item,
    pct: Math.min(100, (item.tokens / win) * 100),
  }))
})

const triggerPercent = computed(() => {
  const r = props.report
  if (!r) return props.triggerRatio * 100
  const maxInputRatio = r.max_input_tokens / totalWindow.value
  return Math.min(96, maxInputRatio * props.triggerRatio * 100)
})

const usedRatio = computed(() => {
  const r = props.report
  if (!r || !r.max_input_tokens) return 0
  return Math.min(1, r.total_input_tokens / r.max_input_tokens)
})
</script>

<template>
  <div class="space-y-2.5">
    <!-- Header summary -->
    <div class="flex items-baseline justify-between text-[11.5px]">
      <span class="font-medium text-[var(--text-primary)]">6-Zone Context Budget</span>
      <span class="tabular-nums text-[var(--text-secondary)]">
        {{ formatTokens(report?.total_input_tokens ?? 0) }} /
        {{ formatTokens(report?.max_input_tokens ?? contextWindow) }}
        <span
          class="ml-1 font-medium"
          :style="{
            color:
              usedRatio >= triggerRatio
                ? 'var(--accent-orange)'
                : 'var(--text-secondary)',
          }"
        >
          ({{ Math.round(usedRatio * 100) }}%)
        </span>
      </span>
    </div>

    <!-- Stacked SVG/CSS bar + 85% compaction trigger marker -->
    <div class="relative pt-1 pb-0.5">
      <div
        class="flex h-[9px] w-full overflow-hidden rounded-full bg-[var(--bg-subtle)]"
        role="img"
        aria-label="Six-zone context token budget bar"
      >
        <div
          v-for="z in zones"
          :key="z.key"
          class="h-full transition-all duration-300"
          :style="{
            width: `${z.pct}%`,
            backgroundColor: z.color,
            opacity: z.key === 'reserve' ? 0.45 : 0.9,
          }"
          :title="`${z.label}: ${formatTokens(z.tokens)} tokens`"
        />
      </div>

      <!-- 85% compaction threshold hairline -->
      <div
        class="pointer-events-none absolute top-0 bottom-0 flex flex-col items-center"
        :style="{ left: `${triggerPercent}%` }"
        :title="`Compaction trigger (${Math.round(triggerRatio * 100)}%)`"
      >
        <div class="h-[13px] w-[1.5px] rounded-full bg-[var(--accent-orange)]" />
      </div>
    </div>

    <!-- Legend rows -->
    <div
      class="grid gap-x-3 gap-y-1.5 text-[11.5px]"
      :class="compact ? 'grid-cols-2' : 'grid-cols-2'"
    >
      <div
        v-for="z in zones"
        :key="z.key"
        class="flex items-center justify-between gap-1.5 min-w-0"
      >
        <div class="flex items-center gap-1.5 min-w-0">
          <span
            class="h-2 w-2 shrink-0 rounded-full"
            :style="{
              backgroundColor: z.color,
              opacity: z.key === 'reserve' ? 0.55 : 1,
            }"
          />
          <span class="truncate text-[var(--text-secondary)]">{{ z.label }}</span>
        </div>
        <span class="tabular-nums font-mono-code text-[11px] text-[var(--text-primary)]">
          {{ formatTokens(z.tokens) }}
        </span>
      </div>
    </div>
  </div>
</template>

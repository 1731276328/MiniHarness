<script setup lang="ts">
import { onMounted, watch } from 'vue'
import { ArrowUpRight, Code2, RefreshCw, Search, Sparkles } from 'lucide-vue-next'
import { useSkillsStore } from '@/stores/skills'
import { revealInFinder } from '@/lib/tauri'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import UiSwitch from '@/components/ui/UiSwitch.vue'

const store = useSkillsStore()

let timer: ReturnType<typeof setTimeout> | null = null
watch(
  () => store.searchQuery,
  () => {
    if (timer) clearTimeout(timer)
    timer = setTimeout(() => store.fetchSkills(), 180)
  },
)

onMounted(() => {
  store.fetchSkills()
})
</script>

<template>
  <div class="h-full flex flex-col overflow-hidden">
    <!-- Controls Header -->
    <div class="px-6 py-4 hairline-b flex flex-wrap items-center justify-between gap-3 shrink-0">
      <div class="relative flex-1 max-w-[340px]">
        <Search
          class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-[var(--text-tertiary)]"
        />
        <input
          v-model="store.searchQuery"
          type="text"
          placeholder="Search Tier-1 skill metadata…"
          class="w-full h-8 rounded-[8px] bg-[var(--bg-card)] pl-8 pr-3 text-[12.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
        />
      </div>

      <div class="flex items-center gap-2">
        <UiButton variant="secondary" size="sm" @click="store.refreshCatalog()">
          <RefreshCw class="h-3.5 w-3.5" :class="store.loading ? 'animate-spin' : ''" />
          Refresh
        </UiButton>
        <UiButton
          variant="secondary"
          size="sm"
          @click="store.skillsDir && revealInFinder(store.skillsDir)"
        >
          Open in Finder
          <ArrowUpRight class="h-3.5 w-3.5" />
        </UiButton>
      </div>
    </div>

    <!-- Tier-1 Skill Cards Grid -->
    <div class="flex-1 overflow-y-auto px-6 py-5">
      <div
        v-if="!store.loading && store.skills.length === 0"
        class="py-16 text-center space-y-2"
      >
        <Sparkles class="mx-auto h-8 w-8 text-[var(--text-tertiary)]" />
        <p class="text-[13px] font-medium text-[var(--text-secondary)]">No skills found</p>
        <p class="text-[12px] text-[var(--text-tertiary)] font-mono-code">
          {{ store.skillsDir }}
        </p>
      </div>

      <div v-else class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div
          v-for="item in store.skills"
          :key="item.metadata.name"
          class="rounded-[10px] bg-[var(--bg-card)] p-4 hairline-all transition-all cursor-pointer space-y-2.5"
          :class="[
            store.selectedSkillName === item.metadata.name
              ? 'ring-2 ring-[var(--accent-purple)]/45'
              : 'hover:bg-[var(--bg-card-hover)]',
            !item.enabled ? 'opacity-60' : '',
          ]"
          style="box-shadow: var(--shadow-card)"
          @click="store.selectSkill(item.metadata.name)"
        >
          <div class="flex items-start justify-between gap-2">
            <div class="min-w-0">
              <div class="flex items-center gap-2">
                <span class="font-mono-code text-[13px] font-semibold truncate">
                  {{ item.metadata.name }}
                </span>
                <UiBadge tone="purple">{{ item.metadata.domain }}</UiBadge>
                <UiBadge v-if="item.score !== null" tone="green" shape="pill">
                  <span class="tabular-nums">{{ item.score.toFixed(2) }}</span>
                </UiBadge>
              </div>
            </div>

            <div @click.stop>
              <UiSwitch
                :model-value="item.enabled"
                @update:model-value="store.toggleSkill(item.metadata.name, $event)"
              />
            </div>
          </div>

          <p class="m-0 text-[12.5px] leading-relaxed text-[var(--text-secondary)] line-clamp-2">
            {{ item.metadata.description }}
          </p>

          <div class="flex flex-wrap items-center justify-between gap-2 pt-1">
            <div class="flex flex-wrap items-center gap-1">
              <UiBadge
                v-for="t in item.metadata.required_tools"
                :key="t"
                tone="teal"
              >
                <span class="font-mono-code">{{ t }}</span>
              </UiBadge>
            </div>
            <span class="inline-flex items-center gap-1 text-[11px] text-[var(--text-tertiary)] tabular-nums">
              <Code2 class="h-3 w-3" />
              {{ item.metadata.scripts.length }}
              {{ item.metadata.scripts.length === 1 ? 'script' : 'scripts' }}
            </span>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

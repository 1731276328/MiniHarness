<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronDown, ExternalLink, RefreshCw, Search, Sparkles } from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { isImeKeyboardEvent } from '@/lib/ime'
import UiPopover from '@/components/ui/UiPopover.vue'

const app = useAppStore()
const modelPopoverOpen = ref(false)
const modelFilter = ref('')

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

async function selectModel(model: string): Promise<void> {
  await app.selectModel(model)
  modelFilter.value = ''
  modelPopoverOpen.value = false
}

async function handleQuickFetchModels(): Promise<void> {
  await app.fetchRemoteModels({ save: true })
}

function handleModelKeydown(ev: KeyboardEvent): void {
  if (ev.key !== 'Enter' || isImeKeyboardEvent(ev)) return
  ev.preventDefault()
  if (modelFilter.value.trim()) void selectModel(modelFilter.value.trim())
}
</script>

<template>
  <div class="mh-model-controls flex items-center gap-1 min-w-0">
      <!-- Model Switcher with Auto-Fetch & Custom Model Input -->
      <UiPopover v-model:open="modelPopoverOpen" side="top" align="end" content-class="w-[290px] p-2">
        <template #trigger>
          <button
            type="button"
            class="mh-composer-tool mh-model-trigger min-w-0 flex items-center gap-1.5 rounded-[8px] px-2 text-[12px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-subtle-hover)] transition-colors cursor-pointer"
            :title="`Select model · ${app.currentModel}`"
            :aria-label="`Select model, current model: ${app.currentModel}`"
          >
            <Sparkles class="h-3.5 w-3.5 shrink-0 text-[var(--accent-blue)]" />
            <span class="mh-model-name min-w-0 max-w-[155px] truncate text-[12px]">
              {{ app.currentModel }}
            </span>
            <ChevronDown class="h-3 w-3 shrink-0 text-[var(--text-tertiary)]" />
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
              @keydown="handleModelKeydown"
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
  </div>
</template>

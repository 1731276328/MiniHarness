<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'
import { FolderOpen, KeyRound, ShieldCheck, Sparkles, Terminal } from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { shortenPath } from '@/lib/utils'
import ExecutionStream from '@/components/workspace/ExecutionStream.vue'
import FloatingComposer from '@/components/workspace/FloatingComposer.vue'

const app = useAppStore()
const session = useSessionStore()
const scrollContainer = ref<HTMLElement | null>(null)

watch(
  () => [session.activeDetail?.events.length, session.activeDetail?.output],
  async () => {
    await nextTick()
    if (scrollContainer.value) {
      scrollContainer.value.scrollTop = scrollContainer.value.scrollHeight
    }
  },
)

const starterPrompts = [
  'Inspect the current workspace files and summarize its structure.',
  'Analyze any CSV data in the workspace and report key statistics.',
  'Review Python files in the workspace for potential bugs and write a concise checklist.',
]

function useStarter(prompt: string): void {
  session.draftPrompt = prompt
  session.sendTask(prompt)
}
</script>

<template>
  <div class="h-full flex flex-col overflow-hidden">
    <!-- Scrollable Execution Canvas -->
    <div ref="scrollContainer" class="flex-1 min-h-0 overflow-y-auto">
      <div
        v-if="session.errorBanner"
        class="mx-auto max-w-[780px] px-6 pt-4"
      >
        <div
          class="rounded-[10px] px-3.5 py-2.5 text-[12px] hairline-all"
          style="background-color: var(--accent-red-soft); color: var(--accent-red)"
        >
          {{ session.errorBanner }}
        </div>
      </div>

      <!-- Empty / New Task State -->
      <div
        v-if="!session.activeDetail"
        class="h-full flex flex-col items-center justify-center px-6 py-10"
      >
        <div class="w-full max-w-[600px] space-y-6 text-center">
          <div class="space-y-1.5">
            <div
              class="mx-auto h-11 w-11 rounded-[12px] bg-[var(--bg-card)] hairline-all flex items-center justify-center"
              style="box-shadow: var(--shadow-card)"
            >
              <Sparkles class="h-5 w-5 text-[var(--accent-blue)]" />
            </div>
            <h2 class="text-[18px] font-semibold tracking-[-0.02em] pt-2">
              MiniHarness Workbench
            </h2>
            <p class="text-[12.5px] text-[var(--text-secondary)]">
              Quiet foreground, transparent Agent Harness underneath.
            </p>
          </div>

          <!-- Compact Capability Strip -->
          <div class="flex flex-wrap items-center justify-center gap-2 text-[11.5px] text-[var(--text-secondary)]">
            <span class="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-card)] px-3 py-1 hairline-all">
              <FolderOpen class="h-3.5 w-3.5 text-[var(--accent-blue)]" />
              <span class="font-mono-code text-[11px]">{{ shortenPath(app.currentWorkspace) }}</span>
            </span>
            <span class="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-card)] px-3 py-1 hairline-all">
              <Terminal class="h-3.5 w-3.5 text-[var(--accent-teal)]" />
              <span>{{ app.settings?.detected_sandbox_backend || app.harnessOptions.sandbox_mode }}</span>
            </span>
            <span class="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-card)] px-3 py-1 hairline-all">
              <ShieldCheck class="h-3.5 w-3.5 text-[var(--accent-green)]" />
              <span>WAL Checkpoints · {{ app.harnessOptions.context_strategy }}</span>
            </span>
          </div>

          <!-- Inline API Key Configuration Nudge when unconfigured -->
          <div v-if="app.settings && !app.settings.has_api_key" class="flex justify-center">
            <button
              type="button"
              class="inline-flex items-center gap-2 rounded-full px-3.5 py-1.5 text-[12px] font-medium transition-opacity hover:opacity-90 cursor-pointer"
              style="background-color: var(--accent-orange-soft); color: var(--accent-orange)"
              @click="app.openSettings(true)"
            >
              <KeyRound class="h-3.5 w-3.5" />
              <span>Configure API Endpoint, Key & Fetch Models →</span>
            </button>
          </div>

          <!-- Subtle Starter Suggestions -->
          <div class="grid gap-2 text-left pt-2">
            <button
              v-for="p in starterPrompts"
              :key="p"
              type="button"
              class="rounded-[10px] bg-[var(--bg-card)] hover:bg-[var(--bg-card-hover)] px-3.5 py-2.5 text-[12.5px] text-[var(--text-primary)] hairline-all transition-colors cursor-pointer"
              style="box-shadow: var(--shadow-card)"
              @click="useStarter(p)"
            >
              {{ p }}
            </button>
          </div>
        </div>
      </div>

      <!-- Active / Replayed Run Stream -->
      <ExecutionStream
        v-else
        :detail="session.activeDetail"
        :loop-directives="session.loopDirectives"
      />
    </div>

    <!-- Bottom Floating Composer -->
    <FloatingComposer />
  </div>
</template>

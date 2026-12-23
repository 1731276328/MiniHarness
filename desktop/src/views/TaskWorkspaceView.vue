<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import {
  ArrowUpRight,
  Brain,
  ChartNoAxesCombined,
  Code2,
  FolderKanban,
  FolderOpen,
  KeyRound,
  Pencil,
} from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { PROJECT_COLOR_CSS, useProjectsStore } from '@/stores/projects'
import { revealInFinder } from '@/lib/tauri'
import { formatRelativeTime, formatTokens } from '@/lib/utils'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import ExecutionStream from '@/components/workspace/ExecutionStream.vue'
import FloatingComposer from '@/components/workspace/FloatingComposer.vue'

const app = useAppStore()
const session = useSessionStore()
const projectsStore = useProjectsStore()
const scrollContainer = ref<HTMLElement | null>(null)

const activeProject = computed(() => projectsStore.activeProject)
const projectRuns = computed(() => {
  if (!activeProject.value) return []
  return session.runs
    .filter((r) => r.project_id === activeProject.value!.project_id)
    .slice(0, 6)
})

watch(
  () => [session.activeDetail?.events.length, session.activeDetail?.output,
    session.activeDetail?.live_model?.attempt_id, session.activeDetail?.live_model?.revision],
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

const starterCards = [
  { title: 'Explore workspace', icon: FolderOpen },
  { title: 'Analyze data', icon: ChartNoAxesCombined },
  { title: 'Review code', icon: Code2 },
]

function useStarter(prompt: string): void {
  session.draftPrompt = prompt
  session.sendTask(prompt)
}
</script>

<template>
  <div class="mh-workspace flex flex-col" :class="{ 'is-empty': !session.activeDetail && !activeProject }">
    <!-- Scrollable Execution Canvas -->
    <div ref="scrollContainer" class="mh-workspace-scroll flex-1 min-h-0 overflow-y-auto">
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

      <!-- PROJECT HOME STATE (when a Project is selected and no active run is open) -->
      <div
        v-if="!session.activeDetail && activeProject"
        class="mx-auto w-full max-w-[830px] px-6 py-8 space-y-5 mh-project-home"
      >
        <div
          class="mh-project-card rounded-[16px] bg-[var(--bg-card)] p-6 hairline-all space-y-4"
          style="box-shadow: var(--shadow-card)"
        >
          <div class="flex items-start justify-between gap-3">
            <div class="flex items-start gap-3 min-w-0">
              <div
                class="h-9 w-9 shrink-0 rounded-[9px] flex items-center justify-center"
                :style="{
                  backgroundColor: `color-mix(in srgb, ${PROJECT_COLOR_CSS[activeProject.color]} 14%, transparent)`,
                  color: PROJECT_COLOR_CSS[activeProject.color],
                }"
              >
                <FolderKanban class="h-4.5 w-4.5" />
              </div>
              <div class="min-w-0">
                <h2 class="text-[22px] font-semibold tracking-[-0.03em] truncate">
                  {{ activeProject.name }}
                </h2>
                <p
                  v-if="activeProject.description"
                  class="mt-0.5 text-[12.5px] text-[var(--text-secondary)]"
                >
                  {{ activeProject.description }}
                </p>
              </div>
            </div>

            <div class="flex items-center gap-1.5 shrink-0">
              <UiButton
                variant="secondary"
                size="xs"
                @click="revealInFinder(activeProject.workspace)"
              >
                Finder
                <ArrowUpRight class="h-3 w-3" />
              </UiButton>
              <UiButton
                variant="secondary"
                size="xs"
                @click="projectsStore.openEditDialog(activeProject)"
              >
                <Pencil class="h-3 w-3" />
                Edit
              </UiButton>
            </div>
          </div>

          <div class="flex flex-wrap items-center gap-2 text-[11.5px] text-[var(--text-secondary)]">
            <span class="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-subtle)] px-2.5 py-1 font-mono-code text-[11px]">
              <FolderOpen class="h-3 w-3 text-[var(--accent-blue)]" />
              {{ activeProject.workspace }}
            </span>
            <UiBadge tone="purple" shape="pill">
              <Brain class="h-3 w-3" />
              Memory scope: {{ activeProject.memory_scope }}
            </UiBadge>
            <UiBadge v-if="activeProject.default_model" tone="blue" shape="pill">
              <span class="font-mono-code">{{ activeProject.default_model }}</span>
            </UiBadge>
          </div>

          <div
            v-if="activeProject.instructions"
            class="rounded-[8px] bg-[var(--bg-subtle)]/65 p-3 space-y-1 hairline-all"
          >
            <div class="text-[10.5px] font-semibold uppercase tracking-wider text-[var(--text-tertiary)]">
              Project Instructions
            </div>
            <pre class="m-0 whitespace-pre-wrap font-mono-code text-[11.5px] text-[var(--text-secondary)] max-h-[110px] overflow-y-auto">{{ activeProject.instructions }}</pre>
          </div>
        </div>

        <!-- Inline API Key Nudge when unconfigured -->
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

        <!-- Recent Tasks in this Project -->
        <div v-if="projectRuns.length > 0" class="space-y-2">
          <div class="text-[11.5px] font-semibold text-[var(--text-secondary)]">
            Recent Tasks in {{ activeProject.name }}
          </div>
          <div class="space-y-1.5">
            <button
              v-for="r in projectRuns"
              :key="r.run_id"
              type="button"
              class="w-full rounded-[10px] bg-[var(--bg-card)] hover:bg-[var(--bg-card-hover)] px-3.5 py-2.5 flex items-center justify-between gap-3 text-left hairline-all transition-colors cursor-pointer"
              style="box-shadow: var(--shadow-card)"
              @click="session.selectRun(r.run_id)"
            >
              <div class="min-w-0">
                <div class="text-[12.5px] font-medium truncate">{{ r.title }}</div>
                <div class="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                  {{ r.status }} · {{ r.steps }} steps · {{ formatTokens(r.total_tokens) }} tokens ·
                  {{ formatRelativeTime(r.updated_at) }}
                </div>
              </div>
              <span class="font-mono-code text-[11px] text-[var(--text-tertiary)] shrink-0">
                {{ r.model }}
              </span>
            </button>
          </div>
        </div>

        <!-- Starter Prompts if project has no tasks yet -->
        <div v-else class="space-y-2">
          <div class="text-[11.5px] font-semibold text-[var(--text-secondary)]">
            Start your first task in {{ activeProject.name }}
          </div>
          <div class="grid gap-2">
            <button
              v-for="p in starterPrompts"
              :key="p"
              type="button"
              class="rounded-[10px] bg-[var(--bg-card)] hover:bg-[var(--bg-card-hover)] px-3.5 py-2.5 text-left text-[12.5px] text-[var(--text-primary)] hairline-all transition-colors cursor-pointer"
              style="box-shadow: var(--shadow-card)"
              @click="useStarter(p)"
            >
              {{ p }}
            </button>
          </div>
        </div>
      </div>

      <!-- GENERAL EMPTY / NEW TASK STATE -->
      <div
        v-else-if="!session.activeDetail"
        class="min-h-full flex flex-col items-center justify-center"
      >
        <div class="mh-welcome">
          <h2>What are we working on?</h2>
          <p v-if="app.settings && !app.settings.has_api_key" class="mt-3 text-[12px] text-[var(--text-secondary)]">
            <button type="button" class="text-[var(--accent-blue)] hover:underline cursor-pointer" @click="app.openSettings(true)">
              Configure your model to get started
            </button>
          </p>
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
    <div v-if="!session.activeDetail && !activeProject" class="mh-starters shrink-0">
      <button v-for="(p, i) in starterCards" :key="p.title" type="button"
        class="mh-starter" :title="starterPrompts[i]"
        :disabled="!app.backendConnected || session.isSubmitting || session.isRunning"
        @click="useStarter(starterPrompts[i])">
        <component :is="p.icon" class="h-3.5 w-3.5 shrink-0" />
        {{ p.title }}
      </button>
    </div>
  </div>
</template>

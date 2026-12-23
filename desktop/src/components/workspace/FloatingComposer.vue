<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from 'vue'
import {
  ArrowUp,
  FolderOpen,
  Lock,
  Play,
  SlidersHorizontal,
  Square,
  Unlock,
} from 'lucide-vue-next'
import { Motion } from 'motion-v'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { createComposerInput } from '@/lib/composerInput'
import { APPLE_SPRING, shortenPath } from '@/lib/utils'
import UiPopover from '@/components/ui/UiPopover.vue'
import UiSwitch from '@/components/ui/UiSwitch.vue'
import UiButton from '@/components/ui/UiButton.vue'
import ModelControls from './ModelControls.vue'

const app = useAppStore()
const session = useSessionStore()
const harnessPopoverOpen = ref(false)
const textareaRef = ref<HTMLTextAreaElement | null>(null)

const composerInput = createComposerInput({
  element: () => textareaRef.value,
  readDraft: () => session.draftPrompt,
  writeDraft: (value) => { session.draftPrompt = value },
  resize: (element) => {
    element.style.height = 'auto'
    element.style.height = `${Math.min(element.scrollHeight, 180)}px`
  },
})

onMounted(composerInput.syncExternalDraft)
onBeforeUnmount(composerInput.dispose)
watch(() => session.draftPrompt, composerInput.syncExternalDraft, { flush: 'post' })

function handleKeydown(ev: KeyboardEvent): void {
  // Leave candidate confirmation and Shift+Enter entirely to the native editor.
  if (!composerInput.isSendKey(ev)) return
  ev.preventDefault()
  if (ev.repeat) return
  handleSend()
}

function handleSend(): void {
  if (session.isRunning || session.isSubmitting || !app.backendConnected) return
  const text = composerInput.submitText()
  if (text?.trim()) session.sendTask(text)
}

function handleMaxTokensInput(ev: Event): void {
  const raw = (ev.target as HTMLInputElement).value.trim()
  if (!raw) {
    app.harnessOptions.max_run_tokens = null
    return
  }
  const n = Number(raw)
  if (Number.isFinite(n) && n > 0) {
    app.harnessOptions.max_run_tokens = Math.round(n)
  }
}
</script>

<template>
  <div class="mh-composer-wrap mx-auto w-full max-w-[790px] px-6 pb-4 pt-2 shrink-0 space-y-2">
    <!-- Checkpoint Resume Banner -->
    <Motion
      v-if="session.isResumable"
      :initial="{ opacity: 0, y: 6 }"
      :animate="{ opacity: 1, y: 0 }"
      :transition="APPLE_SPRING"
      class="flex items-center justify-between gap-3 rounded-[10px] px-3.5 py-2 text-[12px] hairline-all"
      style="background-color: var(--accent-orange-soft); color: var(--accent-orange)"
    >
      <span class="truncate font-medium">
        Run paused ({{ session.activeRun?.status }}) — durable checkpoint available at step
        <span class="tabular-nums">{{ session.activeRun?.steps ?? 0 }}</span>
      </span>
      <UiButton variant="primary" size="xs" @click="session.resumeActiveRun()">
        <Play class="h-3 w-3" />
        Resume from Checkpoint ⌘R
      </UiButton>
    </Motion>

    <!-- Floating Glass Composer Card (14px radius) -->
    <div
      class="mh-composer px-3.5 pt-3.5 pb-2.5"
    >
      <textarea
        ref="textareaRef"
        rows="2"
        inputmode="text"
        :disabled="session.isRunning"
        :placeholder="
          session.activeRunId
            ? 'Send a follow-up instruction…'
            : 'Describe a task…'
        "
        class="w-full resize-none bg-transparent text-[13px] leading-relaxed text-[var(--text-primary)] placeholder:text-[var(--text-tertiary)] outline-none disabled:opacity-60"
        @keydown="handleKeydown"
        @input="composerInput.onInput"
        @compositionstart="composerInput.onCompositionStart"
        @compositionend="composerInput.onCompositionEnd"
        @blur="composerInput.onBlur"
      />

      <!-- Bottom Subtle Control Bar -->
      <div class="mt-2 flex flex-wrap items-center justify-between gap-1.5">
        <div class="mh-composer-controls flex flex-wrap items-center gap-1.5 min-w-0">
          <!-- Workspace indicator -->
          <button
            type="button"
            class="mh-composer-tool flex items-center gap-1 rounded-[8px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] transition-colors cursor-pointer max-w-[190px]"
            :title="app.currentWorkspace"
            @click="app.chooseWorkspace()"
          >
            <FolderOpen class="h-3 w-3 shrink-0" />
            <span class="mh-workspace-path truncate font-mono-code text-[11px]">
              {{ shortenPath(app.currentWorkspace) }}
            </span>
          </button>

          <!-- Pin Constraint Lock -->
          <button
            type="button"
            class="mh-composer-tool flex items-center gap-1 rounded-[8px] px-2 py-1 text-[12px] transition-colors cursor-pointer"
            :class="
              session.draftPinMessage
                ? 'bg-[var(--accent-orange-soft)] text-[var(--accent-orange)] font-medium'
                : 'text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)]'
            "
            title="Mark this message as a non-compressible constraint"
            @click="session.draftPinMessage = !session.draftPinMessage"
          >
            <Lock v-if="session.draftPinMessage" class="h-3 w-3" />
            <Unlock v-else class="h-3 w-3" />
            <span>{{ session.draftPinMessage ? 'Pinned' : 'Pin' }}</span>
          </button>

          <!-- Harness Configuration Popover -->
          <UiPopover
            v-model:open="harnessPopoverOpen"
            side="top"
            align="start"
            content-class="w-[320px] p-3.5"
          >
            <template #trigger>
              <button
                type="button"
                class="mh-composer-tool flex items-center gap-1.5 rounded-[8px] px-2 py-1 text-[12px] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
              >
                <SlidersHorizontal class="h-3 w-3" />
                <span>Harness</span>
                <span class="mh-harness-strategy text-[10.5px] text-[var(--text-tertiary)] font-mono-code">
                  {{ app.harnessOptions.context_strategy }}
                </span>
              </button>
            </template>

            <div class="space-y-3 text-[12px]">
              <div class="flex items-center justify-between">
                <span class="font-semibold text-[12.5px]">Harness Runtime Controls</span>
                <span class="text-[11px] text-[var(--text-tertiary)]">Per-run</span>
              </div>

              <!-- Context Compaction -->
              <div class="space-y-1.5">
                <label class="block text-[11px] font-medium text-[var(--text-secondary)]">
                  Context Compaction Strategy
                </label>
                <select
                  v-model="app.harnessOptions.context_strategy"
                  class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 text-[12px] hairline-all outline-none"
                >
                  <option value="none">none (no compaction)</option>
                  <option value="sliding_window">sliding_window</option>
                  <option value="summarization">summarization</option>
                  <option value="structured">structured (recommended)</option>
                  <option value="selective_retrieval">selective_retrieval</option>
                </select>
              </div>

              <div class="grid grid-cols-2 gap-2">
                <div class="space-y-1">
                  <label class="block text-[11px] text-[var(--text-secondary)]">
                    Context Window
                  </label>
                  <input
                    v-model.number="app.harnessOptions.context_window"
                    type="number"
                    min="1024"
                    step="1024"
                    class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 tabular-nums font-mono-code text-[11.5px] hairline-all outline-none"
                  />
                </div>
                <div class="space-y-1">
                  <label class="block text-[11px] text-[var(--text-secondary)]">
                    Token Cap (Run)
                  </label>
                  <input
                    :value="app.harnessOptions.max_run_tokens ?? ''"
                    type="number"
                    min="500"
                    step="1000"
                    placeholder="Unlimited"
                    class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 tabular-nums font-mono-code text-[11.5px] hairline-all outline-none"
                    @input="handleMaxTokensInput"
                  />
                </div>
              </div>

              <!-- Long-Term Memory -->
              <div class="hairline-t pt-2.5 space-y-1.5">
                <div class="flex items-center justify-between">
                  <span class="text-[11.5px] font-medium">Long-Term Memory (FTS5)</span>
                  <UiSwitch v-model="app.harnessOptions.memory_enabled" />
                </div>
                <select
                  v-if="app.harnessOptions.memory_enabled"
                  v-model="app.harnessOptions.memory_strategy"
                  class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 text-[12px] hairline-all outline-none"
                >
                  <option value="retrieve_and_rerank">retrieve_and_rerank</option>
                  <option value="threshold_filter">threshold_filter</option>
                  <option value="top_k_keyword">top_k_keyword</option>
                  <option value="inject_all">inject_all</option>
                  <option value="none">none</option>
                </select>
              </div>

              <!-- Progressive Skills -->
              <div class="hairline-t pt-2.5 space-y-1.5">
                <div class="flex items-center justify-between">
                  <span class="text-[11.5px] font-medium">Progressive Skills</span>
                  <UiSwitch v-model="app.harnessOptions.skills_enabled" />
                </div>
                <select
                  v-if="app.harnessOptions.skills_enabled"
                  v-model="app.harnessOptions.skill_strategy"
                  class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 text-[12px] hairline-all outline-none"
                >
                  <option value="hybrid">hybrid</option>
                  <option value="hierarchical">hierarchical</option>
                  <option value="keyword">keyword</option>
                  <option value="vector">vector</option>
                  <option value="inject_all">inject_all</option>
                </select>
              </div>

              <!-- Sandbox & Reliability -->
              <div class="hairline-t pt-2.5 space-y-2">
                <div class="grid grid-cols-2 gap-2">
                  <div class="space-y-1">
                    <label class="block text-[11px] text-[var(--text-secondary)]">Sandbox</label>
                    <select
                      v-model="app.harnessOptions.sandbox_mode"
                      class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 text-[12px] hairline-all outline-none"
                    >
                      <option value="auto">Auto</option>
                      <option value="docker">Docker</option>
                      <option value="macos_sandbox">macOS Seatbelt</option>
                      <option value="subprocess">Local Subprocess</option>
                    </select>
                  </div>
                  <div class="space-y-1">
                    <label class="block text-[11px] text-[var(--text-secondary)]">Max Steps</label>
                    <input
                      v-model.number="app.harnessOptions.max_steps"
                      type="number"
                      min="1"
                      max="200"
                      class="w-full h-7 rounded-[7px] bg-[var(--bg-card)] px-2 tabular-nums font-mono-code text-[11.5px] hairline-all outline-none"
                    />
                  </div>
                </div>

                <div class="flex items-center justify-between">
                  <span class="text-[11.5px] text-[var(--text-secondary)]">
                    Preserve Pinned Constraints
                  </span>
                  <UiSwitch v-model="app.harnessOptions.preserve_constraints" />
                </div>
                <div class="flex items-center justify-between">
                  <span class="text-[11.5px] text-[var(--text-secondary)]">
                    Loop Detection & Retry Recovery
                  </span>
                  <UiSwitch v-model="app.harnessOptions.reliable_mode" />
                </div>
              </div>
            </div>
          </UiPopover>
        </div>

        <div class="flex min-w-0 shrink-0 items-center gap-2 ml-auto">
          <ModelControls />
        <!-- Send / Stop Button -->
        <button
          v-if="session.isRunning"
          type="button"
          class="shrink-0 h-8 px-2.5 rounded-[9px] inline-flex items-center gap-1.5 text-[12px] font-medium text-white cursor-pointer transition-all hover:brightness-105"
          style="background-color: var(--accent-red)"
          title="Stop execution (Esc)"
          @click="session.stopActiveRun()"
        >
          <Square class="h-3 w-3 fill-current" />
          <span>Stop</span>
        </button>

        <button
          v-else
          type="button"
          :disabled="!session.draftPrompt.trim() || session.isSubmitting || !app.backendConnected"
          class="mh-primary mh-send shrink-0 inline-flex items-center justify-center text-white disabled:opacity-35 transition-all cursor-pointer"
          title="Send task (Enter)"
          @click="handleSend"
        >
          <ArrowUp class="h-4 w-4" />
        </button>
        </div>
      </div>
    </div>
  </div>
</template>

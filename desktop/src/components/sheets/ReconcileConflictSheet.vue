<script setup lang="ts">
import { computed, ref } from 'vue'
import { AlertTriangle } from 'lucide-vue-next'
import { useSessionStore } from '@/stores/session'
import type { ActionJournalRecord } from '@/lib/types'
import UiDialog from '@/components/ui/UiDialog.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'

const session = useSessionStore()
const submitting = ref(false)

const pending = computed(() => session.pendingReconcile)
const record = computed<ActionJournalRecord | null>(() => {
  return (pending.value?.payload.record as ActionJournalRecord | undefined) ?? null
})

const formattedArgs = computed(() => {
  try {
    return JSON.stringify(record.value?.arguments ?? {}, null, 2)
  } catch {
    return '{}'
  }
})

async function decide(decision: 'skip_already_applied' | 'replay' | 'abort'): Promise<void> {
  if (!pending.value || submitting.value) return
  submitting.value = true
  try {
    await session.submitDecision(pending.value.request_id, 'reconcile', decision)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <UiDialog
    :open="Boolean(pending && record)"
    title="Crash Recovery — WAL Reconciliation"
    description="An in-flight non-idempotent tool action was detected in action_journal during Agent.resume()."
    :dismissible="false"
  >
    <div v-if="record" class="p-5 space-y-4">
      <div
        class="rounded-[10px] p-3 flex items-start gap-2.5 text-[12px]"
        style="background-color: var(--accent-orange-soft); color: var(--accent-orange)"
      >
        <AlertTriangle class="h-4 w-4 shrink-0 mt-0.5" />
        <div class="text-[var(--text-primary)] leading-snug">
          MiniHarness stopped before committing the result of
          <span class="font-mono-code font-semibold">{{ record.tool_name }}</span>.
          Verify whether its external side effect was already applied before choosing how to resume.
        </div>
      </div>

      <div class="grid grid-cols-2 gap-2 text-[11.5px]">
        <div class="rounded-[8px] bg-[var(--bg-subtle)]/70 p-2.5 hairline-all">
          <div class="text-[10.5px] text-[var(--text-tertiary)]">Action Key</div>
          <div class="font-mono-code text-[11px] truncate mt-0.5">{{ record.action_key }}</div>
        </div>
        <div class="rounded-[8px] bg-[var(--bg-subtle)]/70 p-2.5 hairline-all">
          <div class="text-[10.5px] text-[var(--text-tertiary)]">Classification</div>
          <div class="mt-1 flex items-center gap-1.5">
            <UiBadge tone="orange">{{ record.idempotency_class }}</UiBadge>
            <UiBadge tone="orange" shape="pill">{{ record.status }}</UiBadge>
          </div>
        </div>
      </div>

      <div class="space-y-1">
        <div class="text-[11px] font-semibold text-[var(--text-secondary)]">
          Recorded Arguments (Step {{ record.step }})
        </div>
        <pre class="m-0 rounded-[8px] bg-[var(--bg-code)] p-3 font-mono-code text-[11.5px] max-h-[190px] overflow-auto hairline-all">{{ formattedArgs }}</pre>
      </div>

      <div class="flex flex-wrap items-center justify-end gap-2 pt-2 hairline-t">
        <UiButton
          variant="destructiveSoft"
          size="md"
          :disabled="submitting"
          @click="decide('abort')"
        >
          Abort
        </UiButton>
        <UiButton
          variant="secondary"
          size="md"
          :disabled="submitting"
          @click="decide('replay')"
        >
          Replay Action
        </UiButton>
        <UiButton
          variant="primary"
          size="md"
          :disabled="submitting"
          @click="decide('skip_already_applied')"
        >
          Already Applied (Skip)
        </UiButton>
      </div>
    </div>
  </UiDialog>
</template>

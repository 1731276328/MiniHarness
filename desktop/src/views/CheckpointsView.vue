<script setup lang="ts">
import { onMounted } from 'vue'
import { History, Play, RefreshCw, ShieldAlert } from 'lucide-vue-next'
import { useCheckpointStore } from '@/stores/checkpoint'
import { useSessionStore } from '@/stores/session'
import { formatRelativeTime, formatTokens } from '@/lib/utils'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'

const store = useCheckpointStore()
const session = useSessionStore()

onMounted(() => {
  store.fetchCheckpoints()
})

function statusTone(status: string): 'green' | 'blue' | 'orange' | 'red' | 'neutral' {
  if (status === 'completed') return 'green'
  if (status === 'running') return 'blue'
  if (
    status === 'paused_reconciliation' ||
    status === 'budget_exceeded' ||
    status === 'max_steps_exceeded'
  ) {
    return 'orange'
  }
  if (status === 'failed' || status === 'aborted_loop') return 'red'
  return 'neutral'
}

async function handleResume(runId: string, ev: Event): Promise<void> {
  ev.stopPropagation()
  await session.resumeRunById(runId)
}
</script>

<template>
  <div class="mh-library-view h-full flex flex-col overflow-hidden">
    <!-- Controls Header -->
    <div class="mh-library-controls px-6 py-4 hairline-b flex items-center justify-between gap-3 shrink-0">
      <div>
        <div class="text-[13px] font-semibold">Checkpoints & WAL Recovery Center</div>
        <div class="text-[11.5px] text-[var(--text-secondary)]">
          Click any run to inspect its SQLite Write-Ahead Log action_journal in the right Inspector.
        </div>
      </div>
      <UiButton variant="secondary" size="sm" @click="store.fetchCheckpoints()">
        <RefreshCw class="h-3.5 w-3.5" :class="store.loading ? 'animate-spin' : ''" />
        Refresh
      </UiButton>
    </div>

    <!-- Checkpoint List -->
    <div class="flex-1 overflow-y-auto px-6 py-4 space-y-2.5">
      <div
        v-if="!store.loading && store.checkpoints.length === 0"
        class="py-16 text-center space-y-2"
      >
        <History class="mx-auto h-8 w-8 text-[var(--text-tertiary)]" />
        <p class="text-[13px] font-medium text-[var(--text-secondary)]">No checkpoints recorded</p>
        <p class="text-[12px] text-[var(--text-tertiary)]">
          Every Agent step persists a transactional checkpoint to SQLite for crash-safe resumption.
        </p>
      </div>

      <div
        v-for="cp in store.checkpoints"
        :key="cp.run_id"
        class="rounded-[10px] bg-[var(--bg-card)] px-4 py-3 hairline-all transition-all cursor-pointer"
        :class="
          store.selectedRunId === cp.run_id
            ? 'ring-2 ring-[var(--accent-orange)]/45'
            : 'hover:bg-[var(--bg-card-hover)]'
        "
        style="box-shadow: var(--shadow-card)"
        @click="store.selectCheckpoint(cp.run_id)"
      >
        <div class="flex items-center justify-between gap-3">
          <div class="min-w-0 flex-1 space-y-1">
            <div class="flex flex-wrap items-center gap-2">
              <span class="font-mono-code text-[12px] font-semibold">{{ cp.run_id }}</span>
              <UiBadge :tone="statusTone(cp.status)" shape="pill">
                {{ cp.status }}
              </UiBadge>
              <UiBadge v-if="cp.in_flight_count > 0" tone="orange" shape="pill">
                <ShieldAlert class="h-3 w-3" />
                <span class="tabular-nums">{{ cp.in_flight_count }} in_flight</span>
              </UiBadge>
            </div>

            <div class="truncate text-[12.5px] text-[var(--text-primary)]">
              {{ cp.task }}
            </div>

            <div class="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-tertiary)] tabular-nums">
              <span>step {{ cp.step }}</span>
              <span>·</span>
              <span>{{ cp.actions_count }} WAL actions</span>
              <span>·</span>
              <span>{{ formatTokens(cp.total_tokens) }} tokens</span>
              <span>·</span>
              <span>{{ formatRelativeTime(cp.updated_at) }}</span>
            </div>
          </div>

          <div class="flex items-center gap-2 shrink-0">
            <UiButton
              v-if="cp.resumable"
              variant="primary"
              size="sm"
              @click="handleResume(cp.run_id, $event)"
            >
              <Play class="h-3 w-3" />
              Resume
            </UiButton>
            <UiButton
              v-else
              variant="secondary"
              size="sm"
              @click.stop="session.selectRun(cp.run_id)"
            >
              Open
            </UiButton>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

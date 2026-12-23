<script setup lang="ts">
import { computed, ref } from 'vue'
import { ShieldAlert, Terminal } from 'lucide-vue-next'
import { useSessionStore } from '@/stores/session'
import UiDialog from '@/components/ui/UiDialog.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'

const session = useSessionStore()
const submitting = ref(false)

const pending = computed(() => session.pendingApproval)
const toolName = computed(() => String(pending.value?.payload.tool_name || 'tool'))
const sandboxBackend = computed(() => String(pending.value?.payload.sandbox_backend || 'subprocess'))
const workspace = computed(() => String(pending.value?.payload.workspace || ''))
const formattedArgs = computed(() => {
  try {
    return JSON.stringify(pending.value?.payload.arguments ?? {}, null, 2)
  } catch {
    return '{}'
  }
})

function sandboxLabel(backend: string): string {
  if (backend === 'mcp') return 'External MCP Server'
  if (backend === 'network') return 'Public Network Gateway'
  if (backend === 'docker') return 'Docker Isolated'
  if (backend === 'macos_sandbox') return 'macOS Seatbelt'
  return 'Local Subprocess'
}

async function decide(decision: 'deny' | 'allow_once' | 'allow_workspace'): Promise<void> {
  if (!pending.value || submitting.value) return
  submitting.value = true
  try {
    await session.submitDecision(pending.value.request_id, 'approval', decision)
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <UiDialog
    :open="Boolean(pending)"
    title="Tool Authorization Required"
    description="ToolPermissionPolicy paused execution before running this tool."
    :dismissible="false"
  >
    <div v-if="pending" class="p-5 space-y-4">
      <div class="flex items-center justify-between gap-2">
        <div class="flex items-center gap-2">
          <div
            class="h-8 w-8 rounded-[8px] flex items-center justify-center"
            style="background-color: var(--accent-orange-soft); color: var(--accent-orange)"
          >
            <ShieldAlert class="h-4 w-4" />
          </div>
          <div>
            <div class="font-mono-code text-[13px] font-semibold">{{ toolName }}</div>
            <div class="text-[11px] text-[var(--text-secondary)] truncate max-w-[260px]">
              {{ workspace }}
            </div>
          </div>
        </div>
        <UiBadge tone="teal" shape="pill">
          <Terminal class="h-3 w-3" />
          {{ sandboxLabel(sandboxBackend) }}
        </UiBadge>
      </div>

      <p v-if="sandboxBackend === 'mcp' || sandboxBackend === 'network'" class="text-[12px] text-[var(--text-secondary)]">These arguments may be sent to an external service. Review them before authorizing.</p>
      <div class="space-y-1">
        <div class="text-[11px] font-semibold text-[var(--text-secondary)]">
          Exact Arguments
        </div>
        <pre class="m-0 rounded-[8px] bg-[var(--bg-code)] p-3 font-mono-code text-[11.5px] max-h-[220px] overflow-auto hairline-all">{{ formattedArgs }}</pre>
      </div>

      <div class="flex items-center justify-end gap-2 pt-2 hairline-t">
        <UiButton
          variant="destructiveSoft"
          size="md"
          :disabled="submitting"
          @click="decide('deny')"
        >
          Deny
        </UiButton>
        <UiButton
          variant="secondary"
          size="md"
          :disabled="submitting"
          @click="decide('allow_once')"
        >
          Allow Once
        </UiButton>
        <UiButton
          v-if="sandboxBackend !== 'mcp' && sandboxBackend !== 'network'"
          variant="primary"
          size="md"
          :disabled="submitting"
          @click="decide('allow_workspace')"
        >
          Allow in Workspace
        </UiButton>
      </div>
    </div>
  </UiDialog>
</template>

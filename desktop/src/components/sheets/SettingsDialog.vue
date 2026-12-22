<script setup lang="ts">
import { reactive, ref, watch } from 'vue'
import { FolderOpen, KeyRound, Shield } from 'lucide-vue-next'
import { useAppStore, type AppearanceMode } from '@/stores/app'
import { pickWorkspaceDir } from '@/lib/tauri'
import type {
  CompactionStrategyType,
  MemoryRetrievalStrategy,
  SandboxMode,
  SkillRoutingStrategy,
} from '@/lib/types'
import UiDialog from '@/components/ui/UiDialog.vue'
import UiButton from '@/components/ui/UiButton.vue'
import UiSwitch from '@/components/ui/UiSwitch.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import UiSegmentedControl from '@/components/ui/UiSegmentedControl.vue'

const app = useAppStore()
const activeSection = ref<'model' | 'harness' | 'security'>('model')
const saving = ref(false)
const saveMessage = ref<string | null>(null)
const saveError = ref<string | null>(null)

const form = reactive({
  base_url: 'https://api.openai.com/v1',
  model: 'gpt-4o-mini',
  modelsText: '',
  api_key: '',
  temperature: 0,
  timeout_seconds: 60,
  default_workspace: '',
  sandbox_mode: 'auto' as SandboxMode,
  docker_image: 'python:3.12-slim',
  context_strategy: 'structured' as CompactionStrategyType,
  context_window: 32000,
  preserve_constraints: true,
  memory_enabled: true,
  memory_strategy: 'retrieve_and_rerank' as MemoryRetrievalStrategy,
  skills_enabled: true,
  skill_strategy: 'hybrid' as SkillRoutingStrategy,
  reliable_mode: true,
  max_steps: 15,
  max_run_tokens: '' as string,
  denied_tools: [] as string[],
  approval_required_tools: [] as string[],
})

watch(
  () => app.settingsOpen,
  (open) => {
    if (!open || !app.settings) return
    saveMessage.value = null
    saveError.value = null
    const s = app.settings
    form.base_url = s.base_url
    form.model = s.model
    form.modelsText = s.available_models.join(', ')
    form.api_key = ''
    form.temperature = s.temperature
    form.timeout_seconds = s.timeout_seconds
    form.default_workspace = s.default_workspace
    form.sandbox_mode = s.sandbox_mode
    form.docker_image = s.docker_image
    form.context_strategy = s.harness.context_strategy
    form.context_window = s.harness.context_window
    form.preserve_constraints = s.harness.preserve_constraints
    form.memory_enabled = s.harness.memory_enabled
    form.memory_strategy = s.harness.memory_strategy
    form.skills_enabled = s.harness.skills_enabled
    form.skill_strategy = s.harness.skill_strategy
    form.reliable_mode = s.harness.reliable_mode
    form.max_steps = s.harness.max_steps
    form.max_run_tokens = s.harness.max_run_tokens ? String(s.harness.max_run_tokens) : ''
    form.denied_tools = [...s.denied_tools]
    form.approval_required_tools = [...s.approval_required_tools]
  },
)

function toolPolicyState(tool: string): 'allow' | 'approval' | 'deny' {
  if (form.denied_tools.includes(tool)) return 'deny'
  if (form.approval_required_tools.includes(tool)) return 'approval'
  return 'allow'
}

function setToolPolicy(tool: string, mode: 'allow' | 'approval' | 'deny'): void {
  form.denied_tools = form.denied_tools.filter((t) => t !== tool)
  form.approval_required_tools = form.approval_required_tools.filter((t) => t !== tool)
  if (mode === 'deny') form.denied_tools.push(tool)
  if (mode === 'approval') form.approval_required_tools.push(tool)
}

async function browseDefaultWorkspace(): Promise<void> {
  const picked = await pickWorkspaceDir(form.default_workspace)
  if (picked) form.default_workspace = picked
}

async function handleSave(): Promise<void> {
  saving.value = true
  saveMessage.value = null
  saveError.value = null
  try {
    const models = form.modelsText
      .split(',')
      .map((m) => m.trim())
      .filter(Boolean)
    const maxRunTokens = form.max_run_tokens.trim()
      ? Math.max(500, Math.round(Number(form.max_run_tokens)))
      : null

    await app.saveSettings({
      base_url: form.base_url,
      model: form.model,
      available_models: models.length ? models : undefined,
      api_key: form.api_key.trim() ? form.api_key.trim() : undefined,
      temperature: form.temperature,
      timeout_seconds: form.timeout_seconds,
      default_workspace: form.default_workspace,
      sandbox_mode: form.sandbox_mode,
      docker_image: form.docker_image,
      harness: {
        ...app.harnessOptions,
        context_strategy: form.context_strategy,
        context_window: form.context_window,
        preserve_constraints: form.preserve_constraints,
        memory_enabled: form.memory_enabled,
        memory_strategy: form.memory_strategy,
        skills_enabled: form.skills_enabled,
        skill_strategy: form.skill_strategy,
        sandbox_mode: form.sandbox_mode,
        reliable_mode: form.reliable_mode,
        max_steps: form.max_steps,
        max_run_tokens: maxRunTokens,
      },
      denied_tools: form.denied_tools,
      approval_required_tools: form.approval_required_tools,
    })
    form.api_key = ''
    saveMessage.value = 'Settings saved'
    setTimeout(() => {
      app.openSettings(false)
    }, 350)
  } catch (err) {
    saveError.value = (err as Error).message
  } finally {
    saving.value = false
  }
}

const sectionOptions = [
  { value: 'model' as const, label: 'Model & Workspace' },
  { value: 'harness' as const, label: 'Harness Defaults' },
  { value: 'security' as const, label: 'Tool Permissions' },
]

const appearanceOptions: Array<{ value: AppearanceMode; label: string }> = [
  { value: 'system', label: 'System' },
  { value: 'light', label: 'Light' },
  { value: 'dark', label: 'Dark' },
]
</script>

<template>
  <UiDialog
    :open="app.settingsOpen"
    title="Settings"
    description="Configure LLM endpoint, default WorkspaceGuard directory, Sandbox isolation, and ToolPermissionPolicy."
    max-width-class="max-w-[600px]"
    @update:open="app.openSettings($event)"
  >
    <div class="p-5 space-y-4">
      <UiSegmentedControl v-model="activeSection" :options="sectionOptions" full-width />

      <!-- SECTION 1: MODEL & WORKSPACE -->
      <div v-if="activeSection === 'model'" class="space-y-3.5 text-[12.5px]">
        <div class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">API Base URL</label>
            <input
              v-model="form.base_url"
              type="text"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
            />
          </div>
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Default Model</label>
            <input
              v-model="form.model"
              type="text"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
            />
          </div>
        </div>

        <div class="space-y-1">
          <div class="flex items-center justify-between">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)] flex items-center gap-1">
              <KeyRound class="h-3 w-3" />
              API Key
            </label>
            <span v-if="app.settings?.has_api_key" class="font-mono-code text-[11px] text-[var(--accent-green)]">
              Configured ({{ app.settings.api_key_masked }})
            </span>
            <span v-else class="text-[11px] text-[var(--accent-orange)]">Not set</span>
          </div>
          <input
            v-model="form.api_key"
            type="password"
            autocomplete="off"
            placeholder="Leave blank to keep existing API key"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <div class="space-y-1">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
            Model Switcher List (comma-separated)
          </label>
          <input
            v-model="form.modelsText"
            type="text"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <div class="space-y-1">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
            Default Workspace Directory
          </label>
          <div class="flex gap-2">
            <input
              v-model="form.default_workspace"
              type="text"
              class="flex-1 h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none"
            />
            <UiButton variant="secondary" size="md" @click="browseDefaultWorkspace">
              <FolderOpen class="h-3.5 w-3.5" />
              Choose…
            </UiButton>
          </div>
        </div>

        <div class="grid grid-cols-2 gap-3 pt-1 hairline-t">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Default Sandbox
            </label>
            <select
              v-model="form.sandbox_mode"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none"
            >
              <option value="auto">Auto (Docker → Seatbelt → Local)</option>
              <option value="docker">Docker</option>
              <option value="macos_sandbox">macOS Seatbelt</option>
              <option value="subprocess">Local Subprocess</option>
            </select>
            <div class="text-[11px] text-[var(--text-tertiary)]">
              Detected active backend:
              <span class="font-mono-code">{{ app.settings?.detected_sandbox_backend }}</span>
            </div>
          </div>

          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Appearance</label>
            <UiSegmentedControl
              :model-value="app.appearance"
              :options="appearanceOptions"
              full-width
              @update:model-value="app.applyAppearance($event)"
            />
          </div>
        </div>
      </div>

      <!-- SECTION 2: HARNESS DEFAULTS -->
      <div v-else-if="activeSection === 'harness'" class="space-y-3 text-[12.5px]">
        <div class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Context Compaction
            </label>
            <select
              v-model="form.context_strategy"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none"
            >
              <option value="none">none</option>
              <option value="sliding_window">sliding_window</option>
              <option value="summarization">summarization</option>
              <option value="structured">structured</option>
              <option value="selective_retrieval">selective_retrieval</option>
            </select>
          </div>
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Context Window (Tokens)
            </label>
            <input
              v-model.number="form.context_window"
              type="number"
              min="1024"
              step="1024"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 tabular-nums font-mono-code text-[11.5px] hairline-all outline-none"
            />
          </div>
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Memory Strategy
            </label>
            <select
              v-model="form.memory_strategy"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none"
            >
              <option value="retrieve_and_rerank">retrieve_and_rerank</option>
              <option value="threshold_filter">threshold_filter</option>
              <option value="top_k_keyword">top_k_keyword</option>
              <option value="inject_all">inject_all</option>
              <option value="none">none</option>
            </select>
          </div>
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Skill Routing Strategy
            </label>
            <select
              v-model="form.skill_strategy"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none"
            >
              <option value="hybrid">hybrid</option>
              <option value="hierarchical">hierarchical</option>
              <option value="keyword">keyword</option>
              <option value="vector">vector</option>
              <option value="inject_all">inject_all</option>
            </select>
          </div>
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Max Steps</label>
            <input
              v-model.number="form.max_steps"
              type="number"
              min="1"
              max="200"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 tabular-nums font-mono-code text-[11.5px] hairline-all outline-none"
            />
          </div>
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Per-Run Token Budget Cap
            </label>
            <input
              v-model="form.max_run_tokens"
              type="number"
              min="500"
              placeholder="Unlimited"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 tabular-nums font-mono-code text-[11.5px] hairline-all outline-none"
            />
          </div>
        </div>

        <div class="space-y-2 pt-2 hairline-t">
          <div class="flex items-center justify-between">
            <span>Lock non-compressible constraints during compaction</span>
            <UiSwitch v-model="form.preserve_constraints" />
          </div>
          <div class="flex items-center justify-between">
            <span>Enable SQLite+FTS5 Long-Term Memory</span>
            <UiSwitch v-model="form.memory_enabled" />
          </div>
          <div class="flex items-center justify-between">
            <span>Enable Progressive Skill Discovery</span>
            <UiSwitch v-model="form.skills_enabled" />
          </div>
          <div class="flex items-center justify-between">
            <span>Enable ExecutionLoopDetector & Retry Recovery</span>
            <UiSwitch v-model="form.reliable_mode" />
          </div>
        </div>
      </div>

      <!-- SECTION 3: TOOL PERMISSIONS -->
      <div v-else class="space-y-2.5">
        <div class="flex items-center justify-between text-[11.5px] text-[var(--text-secondary)]">
          <span class="flex items-center gap-1.5">
            <Shield class="h-3.5 w-3.5" />
            ToolPermissionPolicy (Allow / Ask / Deny)
          </span>
          <UiBadge tone="neutral">Live applied</UiBadge>
        </div>

        <div class="max-h-[280px] overflow-y-auto rounded-[10px] hairline-all divide-y divide-[var(--border-hairline)]">
          <div
            v-for="tool in app.settings?.available_tools ?? []"
            :key="tool"
            class="px-3 py-2 flex items-center justify-between gap-2 bg-[var(--bg-card)]"
          >
            <span class="font-mono-code text-[12px]">{{ tool }}</span>
            <div class="inline-flex rounded-[7px] bg-[var(--bg-subtle)] p-[2px] text-[11px]">
              <button
                type="button"
                class="px-2 py-0.5 rounded-[5px] cursor-pointer transition-colors"
                :class="
                  toolPolicyState(tool) === 'allow'
                    ? 'bg-[var(--bg-card)] text-[var(--accent-green)] font-medium shadow-2xs'
                    : 'text-[var(--text-secondary)]'
                "
                @click="setToolPolicy(tool, 'allow')"
              >
                Allow
              </button>
              <button
                type="button"
                class="px-2 py-0.5 rounded-[5px] cursor-pointer transition-colors"
                :class="
                  toolPolicyState(tool) === 'approval'
                    ? 'bg-[var(--bg-card)] text-[var(--accent-orange)] font-medium shadow-2xs'
                    : 'text-[var(--text-secondary)]'
                "
                @click="setToolPolicy(tool, 'approval')"
              >
                Ask
              </button>
              <button
                type="button"
                class="px-2 py-0.5 rounded-[5px] cursor-pointer transition-colors"
                :class="
                  toolPolicyState(tool) === 'deny'
                    ? 'bg-[var(--bg-card)] text-[var(--accent-red)] font-medium shadow-2xs'
                    : 'text-[var(--text-secondary)]'
                "
                @click="setToolPolicy(tool, 'deny')"
              >
                Deny
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Footer -->
      <div class="flex items-center justify-between gap-3 pt-3 hairline-t">
        <div class="text-[11.5px]">
          <span v-if="saveError" class="text-[var(--accent-red)]">{{ saveError }}</span>
          <span v-else-if="saveMessage" class="text-[var(--accent-green)]">{{ saveMessage }}</span>
        </div>
        <div class="flex items-center gap-2">
          <UiButton variant="ghost" size="md" @click="app.openSettings(false)">
            Cancel
          </UiButton>
          <UiButton variant="primary" size="md" :disabled="saving" @click="handleSave">
            {{ saving ? 'Saving…' : 'Save Changes' }}
          </UiButton>
        </div>
      </div>
    </div>
  </UiDialog>
</template>

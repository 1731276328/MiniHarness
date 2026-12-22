<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue'
import {
  Check,
  Eye,
  EyeOff,
  FolderOpen,
  KeyRound,
  RefreshCw,
  Shield,
  Sparkles,
} from 'lucide-vue-next'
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

const showApiKey = ref(false)
const clearApiKeyRequested = ref(false)
const fetchedModels = ref<string[]>([])
const fetchStatus = ref<string | null>(null)
const fetchOk = ref<boolean | null>(null)
const isFetching = ref(false)
const modelSearch = ref('')

const PROVIDER_PRESETS = [
  { label: 'OpenAI', url: 'https://api.openai.com/v1' },
  { label: 'DeepSeek', url: 'https://api.deepseek.com/v1' },
  { label: 'Qwen / DashScope', url: 'https://dashscope.aliyuncs.com/compatible-mode/v1' },
  { label: 'OpenRouter', url: 'https://openrouter.ai/api/v1' },
  { label: 'Ollama (Local)', url: 'http://127.0.0.1:11434/v1' },
]

const form = reactive({
  base_url: 'https://api.openai.com/v1',
  model: 'gpt-4o-mini',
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
    activeSection.value = 'model'
    saveMessage.value = null
    saveError.value = null
    fetchStatus.value = null
    fetchOk.value = null
    showApiKey.value = false
    clearApiKeyRequested.value = false
    modelSearch.value = ''

    const s = app.settings
    form.base_url = s.base_url
    form.model = s.model
    form.api_key = ''
    fetchedModels.value = [...s.available_models]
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

const filteredFetchedModels = computed(() => {
  const q = modelSearch.value.trim().toLowerCase()
  const base = fetchedModels.value
  if (!q) return base
  return base.filter((m) => m.toLowerCase().includes(q))
})

function applyPreset(url: string): void {
  form.base_url = url
  fetchStatus.value = null
  fetchOk.value = null
}

async function handleFetchModels(): Promise<void> {
  if (isFetching.value) return
  isFetching.value = true
  fetchStatus.value = null
  fetchOk.value = null
  try {
    const resp = await app.fetchRemoteModels({
      base_url: form.base_url.trim(),
      api_key: form.api_key.trim() || undefined,
      save: false,
    })
    fetchOk.value = resp.ok
    fetchStatus.value = resp.message
    if (resp.ok && resp.models.length > 0) {
      fetchedModels.value = resp.models
      if (!form.model.trim() || !resp.models.includes(form.model.trim())) {
        form.model = resp.models[0]
      }
    }
  } finally {
    isFetching.value = false
  }
}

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
    const modelsList = Array.from(
      new Set(
        [form.model.trim(), ...fetchedModels.value].filter((m) => m.length > 0),
      ),
    )
    const maxRunTokens = form.max_run_tokens.trim()
      ? Math.max(500, Math.round(Number(form.max_run_tokens)))
      : null

    await app.saveSettings({
      base_url: form.base_url,
      model: form.model.trim(),
      available_models: modelsList.length ? modelsList : undefined,
      api_key: !clearApiKeyRequested.value && form.api_key.trim() ? form.api_key.trim() : undefined,
      clear_api_key: clearApiKeyRequested.value,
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

    // If user entered a new API key or changed base_url without fetching yet, auto-fetch models in background
    if ((form.api_key.trim() || form.base_url !== app.settings?.base_url) && !fetchOk.value) {
      app.fetchRemoteModels({ save: true }).catch(() => {})
    }

    form.api_key = ''
    clearApiKeyRequested.value = false
    saveMessage.value = 'Settings saved'
    setTimeout(() => {
      app.openSettings(false)
    }, 300)
  } catch (err) {
    saveError.value = (err as Error).message
  } finally {
    saving.value = false
  }
}

const sectionOptions = [
  { value: 'model' as const, label: 'API & Models' },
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
    description="Configure custom OpenAI-compatible API endpoint, API Key, model auto-discovery, and Harness policies."
    max-width-class="max-w-[640px]"
    @update:open="app.openSettings($event)"
  >
    <div class="p-5 space-y-4">
      <UiSegmentedControl v-model="activeSection" :options="sectionOptions" full-width />

      <!-- SECTION 1: API & MODELS -->
      <div v-if="activeSection === 'model'" class="space-y-3.5 text-[12.5px] max-h-[65vh] overflow-y-auto pr-0.5">
        <!-- Quick Provider Presets -->
        <div class="space-y-1.5">
          <div class="text-[11px] font-medium text-[var(--text-secondary)]">
            Provider Presets (OpenAI-Compatible)
          </div>
          <div class="flex flex-wrap gap-1.5">
            <button
              v-for="preset in PROVIDER_PRESETS"
              :key="preset.label"
              type="button"
              class="rounded-full px-2.5 py-1 text-[11px] font-medium transition-colors cursor-pointer hairline-all"
              :class="
                form.base_url.trim().replace(/\/+$/, '') === preset.url
                  ? 'bg-[var(--accent-blue-soft)] text-[var(--accent-blue)]'
                  : 'bg-[var(--bg-subtle)]/70 text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              "
              @click="applyPreset(preset.url)"
            >
              {{ preset.label }}
            </button>
          </div>
        </div>

        <!-- Custom API Base URL -->
        <div class="space-y-1">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
            API Base URL
          </label>
          <input
            v-model="form.base_url"
            type="text"
            placeholder="https://api.openai.com/v1"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <!-- Custom API Key with show/hide & clear -->
        <div class="space-y-1">
          <div class="flex items-center justify-between gap-2">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)] flex items-center gap-1">
              <KeyRound class="h-3 w-3" />
              API Key
            </label>
            <div class="flex items-center gap-2 text-[11px]">
              <span
                v-if="app.settings?.has_api_key && !clearApiKeyRequested"
                class="font-mono-code text-[var(--accent-green)]"
              >
                Saved ({{ app.settings.api_key_masked }})
              </span>
              <span v-else-if="clearApiKeyRequested" class="text-[var(--accent-orange)]">
                Will clear on save
              </span>
              <span v-else class="text-[var(--accent-orange)]">Not configured</span>
              <button
                v-if="app.settings?.has_api_key && !clearApiKeyRequested"
                type="button"
                class="text-[var(--accent-red)] hover:underline cursor-pointer"
                @click="clearApiKeyRequested = true"
              >
                Clear
              </button>
            </div>
          </div>
          <div class="relative flex items-center">
            <input
              v-model="form.api_key"
              :type="showApiKey ? 'text' : 'password'"
              autocomplete="off"
              :placeholder="
                app.settings?.has_api_key && !clearApiKeyRequested
                  ? 'Enter a new API key to replace the saved key…'
                  : 'sk-… (leave empty for keyless local endpoints like Ollama)'
              "
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 pl-2.5 pr-9 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
              @input="clearApiKeyRequested = false"
            />
            <button
              type="button"
              class="absolute right-2 h-6 w-6 rounded-[5px] inline-flex items-center justify-center text-[var(--text-tertiary)] hover:text-[var(--text-primary)] cursor-pointer"
              :title="showApiKey ? 'Hide API Key' : 'Show API Key'"
              @click="showApiKey = !showApiKey"
            >
              <EyeOff v-if="showApiKey" class="h-3.5 w-3.5" />
              <Eye v-else class="h-3.5 w-3.5" />
            </button>
          </div>
        </div>

        <!-- Model Selection + Auto Fetch Models -->
        <div class="rounded-[10px] bg-[var(--bg-subtle)]/55 p-3 space-y-2.5 hairline-all">
          <div class="flex items-center justify-between gap-2">
            <label class="text-[11.5px] font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
              <Sparkles class="h-3.5 w-3.5 text-[var(--accent-blue)]" />
              Active Model
            </label>
            <UiButton
              variant="secondary"
              size="xs"
              :disabled="isFetching || !form.base_url.trim()"
              @click="handleFetchModels"
            >
              <RefreshCw class="h-3 w-3" :class="isFetching ? 'animate-spin' : ''" />
              {{ isFetching ? 'Fetching /models…' : 'Auto-Fetch Models' }}
            </UiButton>
          </div>

          <!-- Selected / Custom Model Input -->
          <input
            v-model="form.model"
            type="text"
            placeholder="Pick from list below or type any model ID…"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-card)] px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />

          <!-- Fetch Result Feedback -->
          <div
            v-if="fetchStatus"
            class="rounded-[7px] px-2.5 py-1.5 text-[11.5px]"
            :style="{
              backgroundColor: fetchOk
                ? 'var(--accent-green-soft)'
                : 'var(--accent-orange-soft)',
              color: fetchOk ? 'var(--accent-green)' : 'var(--accent-orange)',
            }"
          >
            {{ fetchStatus }}
          </div>

          <!-- Interactive Searchable Model Picker -->
          <div v-if="fetchedModels.length > 0" class="space-y-1.5">
            <div class="flex items-center justify-between gap-2">
              <span class="text-[11px] text-[var(--text-tertiary)] tabular-nums">
                Available Models ({{ fetchedModels.length }})
              </span>
              <input
                v-if="fetchedModels.length > 6"
                v-model="modelSearch"
                type="text"
                placeholder="Filter models…"
                class="h-6 w-[170px] rounded-[6px] bg-[var(--bg-card)] px-2 text-[11px] hairline-all outline-none"
              />
            </div>

            <div class="max-h-[130px] overflow-y-auto rounded-[8px] bg-[var(--bg-card)] hairline-all divide-y divide-[var(--border-hairline)]">
              <button
                v-for="m in filteredFetchedModels"
                :key="m"
                type="button"
                class="w-full px-2.5 py-1.5 flex items-center justify-between text-left text-[11.5px] font-mono-code transition-colors cursor-pointer"
                :class="
                  form.model === m
                    ? 'bg-[var(--bg-selected)] text-[var(--accent-blue)] font-medium'
                    : 'hover:bg-[var(--bg-subtle)] text-[var(--text-primary)]'
                "
                @click="form.model = m"
              >
                <span class="truncate">{{ m }}</span>
                <Check v-if="form.model === m" class="h-3.5 w-3.5 shrink-0" />
              </button>
            </div>
          </div>
        </div>

        <!-- Default Workspace & Sandbox / Appearance -->
        <div class="space-y-1 pt-1 hairline-t">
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

        <div class="grid grid-cols-2 gap-3">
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
              Detected:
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

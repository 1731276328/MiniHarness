<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import {
  ArrowUpRight,
  Code2,
  BookOpen,
  ChartNoAxesCombined,
  Package,
  Pencil,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  Upload,
} from 'lucide-vue-next'
import { useAppStore } from '@/stores/app'
import { useSkillsStore } from '@/stores/skills'
import { revealInFinder } from '@/lib/tauri'
import type { SkillListItem } from '@/lib/types'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import UiSwitch from '@/components/ui/UiSwitch.vue'
import UiDialog from '@/components/ui/UiDialog.vue'
import UiSegmentedControl from '@/components/ui/UiSegmentedControl.vue'
import MarkdownRenderer from '@/components/ui/MarkdownRenderer.vue'

const app = useAppStore()
const store = useSkillsStore()

const editorOpen = ref(false)
const editingName = ref<string | null>(null)
const mdTab = ref<'write' | 'preview'>('write')
const submitting = ref(false)
const formError = ref<string | null>(null)
const fileInputRef = ref<HTMLInputElement | null>(null)

const filter = ref<'all' | 'enabled' | 'disabled'>('all')
const filteredSkills = computed(() =>
  store.skills.filter(item => filter.value === 'all' || item.enabled === (filter.value === 'enabled')),
)
const filterOptions = [
  { value: 'all' as const, label: 'All' },
  { value: 'enabled' as const, label: 'Enabled' },
  { value: 'disabled' as const, label: 'Disabled' },
]
const skillVisual = (item: SkillListItem) => {
  const text = `${item.metadata.name} ${item.metadata.domain}`.toLowerCase()
  if (/code|coding|program|review/.test(text)) return { icon: Code2, tone: 'blue' }
  if (/data|csv|visual|chart/.test(text)) return { icon: ChartNoAxesCombined, tone: 'teal' }
  if (/research|summary/.test(text)) return { icon: BookOpen, tone: 'purple' }
  return { icon: Package, tone: 'blue' }
}
function skillTitle(name: string): string {
  return name.replace(/[-_]+/g, ' ').replace(/\b(csv|api|sql|mcp|cli)\b/gi, w => w.toUpperCase()).replace(/\b\w/g, c => c.toUpperCase())
}


const DEFAULT_MD_TEMPLATE = `# Workflow

1. Inspect relevant workspace files first before making changes.
2. Execute targeted verification steps and summarize results clearly.

## Guidelines
- Keep outputs structured and concise.
- Report any assumptions or caveats explicitly.`

const form = reactive({
  name: '',
  domain: 'general',
  description: '',
  useCasesText: '',
  requiredTools: ['read_file'] as string[],
  instructions: DEFAULT_MD_TEMPLATE,
})

const mdTabOptions = [
  { value: 'write' as const, label: 'Write SKILL.md' },
  { value: 'preview' as const, label: 'Preview' },
]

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
onUnmounted(() => { if (timer) clearTimeout(timer) })

const selectableTools = () =>
  app.settings?.available_tools ?? [
    'list_files',
    'read_file',
    'write_file',
    'search_files',
    'run_python',
    'run_shell',
    'calculate',
  ]

function toggleRequiredTool(tool: string): void {
  if (form.requiredTools.includes(tool)) {
    form.requiredTools = form.requiredTools.filter((t) => t !== tool)
  } else {
    form.requiredTools = [...form.requiredTools, tool]
  }
}

function openCreate(): void {
  editingName.value = null
  mdTab.value = 'write'
  formError.value = null
  form.name = ''
  form.domain = 'general'
  form.description = ''
  form.useCasesText = ''
  form.requiredTools = ['read_file']
  form.instructions = DEFAULT_MD_TEMPLATE
  editorOpen.value = true
}

async function openEdit(item: SkillListItem, ev: Event): Promise<void> {
  ev.stopPropagation()
  formError.value = null
  mdTab.value = 'write'
  await store.selectSkill(item.metadata.name)
  const detail = store.selectedDetail
  if (!detail) return
  editingName.value = detail.metadata.name
  form.name = detail.metadata.name
  form.domain = detail.metadata.domain
  form.description = detail.metadata.description
  form.useCasesText = detail.metadata.use_cases.join(', ')
  form.requiredTools = [...detail.metadata.required_tools]
  form.instructions = detail.instructions
  editorOpen.value = true
}

async function handleDelete(item: SkillListItem, ev: Event): Promise<void> {
  ev.stopPropagation()
  const confirmed = window.confirm(`Delete skill "${item.metadata.name}" and its SKILL.md folder?`)
  if (!confirmed) return
  try {
    await store.deleteSkill(item.metadata.name)
  } catch (err) {
    store.error = (err as Error).message
  }
}

function triggerImportMd(): void {
  fileInputRef.value?.click()
}

async function handleImportFile(ev: Event): Promise<void> {
  const input = ev.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file) return

  const raw = await file.text()
  const lines = raw.split(/\r?\n/)
  if (lines[0]?.trim() === '---') {
    const endIdx = lines.slice(1).findIndex((l) => l.trim() === '---')
    if (endIdx !== -1) {
      const fmLines = lines.slice(1, endIdx + 1)
      const body = lines.slice(endIdx + 2).join('\n').trim()
      const fm: Record<string, string> = {}
      for (const line of fmLines) {
        const idx = line.indexOf(':')
        if (idx > 0) {
          fm[line.slice(0, idx).trim().toLowerCase()] = line.slice(idx + 1).trim()
        }
      }
      if (!editingName.value && fm.name) form.name = fm.name
      if (fm.description) form.description = fm.description
      if (fm.domain) form.domain = fm.domain
      if (fm.use_cases) {
        form.useCasesText = fm.use_cases.replace(/^\[|\]$/g, '').trim()
      }
      if (fm.required_tools) {
        form.requiredTools = fm.required_tools
          .replace(/^\[|\]$/g, '')
          .split(',')
          .map((t) => t.trim().replace(/^['"]|['"]$/g, ''))
          .filter(Boolean)
      }
      if (body) form.instructions = body
      return
    }
  }

  // Plain markdown file without frontmatter
  if (!editingName.value && !form.name.trim()) {
    form.name = file.name.replace(/\.(md|markdown|txt)$/i, '').replace(/[^a-zA-Z0-9._-]/g, '-')
  }
  form.instructions = raw.trim()
}

async function submitSkill(): Promise<void> {
  formError.value = null
  const useCases = form.useCasesText
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)

  if (!editingName.value && !form.name.trim()) {
    formError.value = 'Skill name is required.'
    return
  }
  if (!form.description.trim()) {
    formError.value = 'Description is required for Tier-1 discovery.'
    return
  }
  if (!form.instructions.trim()) {
    formError.value = 'SKILL.md Markdown instructions cannot be empty.'
    return
  }

  submitting.value = true
  try {
    if (editingName.value) {
      await store.updateSkill(editingName.value, {
        description: form.description.trim(),
        domain: form.domain.trim() || 'general',
        use_cases: useCases,
        required_tools: form.requiredTools,
        instructions: form.instructions.trim(),
      })
    } else {
      await store.createSkill({
        name: form.name.trim(),
        description: form.description.trim(),
        domain: form.domain.trim() || 'general',
        use_cases: useCases,
        required_tools: form.requiredTools,
        instructions: form.instructions.trim(),
      })
    }
    editorOpen.value = false
  } catch (err) {
    formError.value = (err as Error).message
  } finally {
    submitting.value = false
  }
}
</script>

<template>
  <div class="mh-library-view h-full flex flex-col overflow-hidden">
    <div class="mh-library-controls px-6 pt-6 pb-4 shrink-0">
      <div class="flex flex-wrap items-center justify-between gap-3 mb-5">
        <div>
          <h2 class="text-[24px] leading-tight font-semibold tracking-[-0.025em]">Skill library</h2>
        </div>
        <div class="flex items-center gap-2">
          <UiButton variant="ghost" size="icon" title="Refresh skill library" @click="store.refreshCatalog()">
            <RefreshCw class="h-4 w-4" :class="store.loading ? 'animate-spin' : ''" />
          </UiButton>
          <UiButton variant="secondary" size="sm" title="Open skill directory" @click="store.skillsDir && revealInFinder(store.skillsDir)">
            Open folder <ArrowUpRight class="h-3.5 w-3.5" />
          </UiButton>
          <UiButton variant="primary" size="md" @click="openCreate">
            <Plus class="h-4 w-4" /> Add skill
          </UiButton>
        </div>
      </div>
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex items-center gap-1 rounded-[8px] bg-[var(--bg-subtle)] p-1">
          <button v-for="option in filterOptions" :key="option.value" type="button"
            :aria-pressed="filter === option.value"
            class="rounded-[6px] px-3 py-1.5 text-[12px] font-medium transition-colors cursor-pointer"
            :class="filter === option.value ? 'bg-[var(--bg-card)] text-[var(--text-primary)] shadow-xs' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'"
            @click="filter = option.value">{{ option.label }}</button>
        </div>
        <div class="relative flex-1 max-w-[300px] min-w-[150px]">
          <Search class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-4 w-4 text-[var(--text-tertiary)]" />
          <input v-model="store.searchQuery" type="text" placeholder="Search skills…"
            class="w-full h-9 rounded-[8px] bg-[var(--bg-card)] pl-8 pr-3 text-[13px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/20" />
        </div>
      </div>
    </div>

    <div class="flex-1 overflow-y-auto px-6 pb-6">
      <div v-if="store.error" class="rounded-[8px] px-3.5 py-2.5 text-[12px] mb-3" style="background-color: var(--accent-red-soft); color: var(--accent-red)">{{ store.error }}</div>
      <div v-if="!store.loading && filteredSkills.length === 0" class="py-16 text-center space-y-2">
        <Package class="mx-auto h-7 w-7 text-[var(--text-tertiary)]" />
        <p class="text-[13px] font-medium text-[var(--text-secondary)]">No skills found</p>
      </div>
      <div v-else>
        <div class="mb-3 flex items-center justify-between gap-2">
          <h3 class="text-[13px] font-medium text-[var(--text-secondary)]">Installed skills</h3>
          <span class="text-[12px] tabular-nums text-[var(--text-tertiary)]">{{ filteredSkills.length }}</span>
        </div>
        <div class="mh-skill-grid">
          <div v-for="item in filteredSkills" :key="item.metadata.name"
            class="mh-skill-card group flex flex-col gap-3 p-4 cursor-pointer"
            :class="{ 'is-selected': store.selectedSkillName === item.metadata.name }"
            @click="store.selectSkill(item.metadata.name)">
            <div class="flex items-center gap-3">
              <div class="h-10 w-10 shrink-0 rounded-[10px] grid place-items-center"
                :style="{ background: `var(--accent-${skillVisual(item).tone}-soft)`, color: `var(--accent-${skillVisual(item).tone})` }">
                <component :is="skillVisual(item).icon" class="h-5 w-5" :stroke-width="1.8" />
              </div>
              <div class="min-w-0 flex-1">
                <button type="button" class="block w-full text-left text-[14px] font-semibold truncate cursor-pointer hover:underline"
                  :title="item.metadata.name" @click.stop="store.selectSkill(item.metadata.name)">{{ skillTitle(item.metadata.name) }}</button>
                <div class="text-[11.5px] truncate text-[var(--text-tertiary)]">{{ item.metadata.domain }} · Skill</div>
              </div>
              <div class="shrink-0" @click.stop>
                <UiSwitch :model-value="item.enabled" @update:model-value="store.toggleSkill(item.metadata.name, $event)" />
              </div>
            </div>
            <p class="m-0 min-h-[38px] text-[12.5px] leading-relaxed text-[var(--text-secondary)] line-clamp-2" :title="item.metadata.description">{{ item.metadata.description }}</p>
            <div v-if="item.metadata.required_tools.length" class="flex flex-wrap gap-1">
              <UiBadge v-for="t in item.metadata.required_tools" :key="t" tone="teal"><span class="font-mono-code">{{ t }}</span></UiBadge>
            </div>
            <div class="mt-auto flex items-center justify-between gap-2 pt-2 hairline-t">
              <div class="flex items-center flex-wrap gap-1.5 text-[11px] text-[var(--text-tertiary)] min-w-0">
                <span class="h-1.5 w-1.5 rounded-full shrink-0" :class="item.enabled ? 'bg-[var(--accent-green)]' : 'bg-[var(--text-tertiary)]'" />
                <span>{{ item.enabled ? 'Enabled' : 'Disabled' }}</span>
                <span>·</span>
                <span>{{ item.metadata.scripts.length }} {{ item.metadata.scripts.length === 1 ? 'script' : 'scripts' }}</span>
                <span v-if="item.score !== null">· {{ item.score.toFixed(2) }}</span>
              </div>
              <div class="flex items-center gap-1 shrink-0" @click.stop>
                <button type="button" class="h-7 w-7 grid place-items-center rounded-[6px] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] cursor-pointer" title="Edit SKILL.md" @click="openEdit(item, $event)"><Pencil class="h-3.5 w-3.5" /></button>
                <button type="button" class="h-7 w-7 grid place-items-center rounded-[6px] text-[var(--text-tertiary)] hover:bg-[var(--accent-red-soft)] hover:text-[var(--accent-red)] cursor-pointer" title="Delete skill" @click="handleDelete(item, $event)"><Trash2 class="h-3.5 w-3.5" /></button>
              </div>
            </div>

          </div>
        </div>
      </div>
    </div>

    <!-- Add / Edit Skill Markdown Dialog -->
    <UiDialog
      :open="editorOpen"
      :title="editingName ? `Edit Skill · ${editingName}` : 'Add New Skill (SKILL.md)'"
      description="Creates a progressive Tier-1/Tier-2 SKILL.md folder inside skills/ and indexes it immediately."
      max-width-class="max-w-[660px]"
      @update:open="editorOpen = $event"
    >
      <div class="p-5 space-y-3.5 text-[12.5px] max-h-[76vh] overflow-y-auto">
        <input
          ref="fileInputRef"
          type="file"
          accept=".md,.markdown,.txt"
          class="hidden"
          @change="handleImportFile"
        />

        <!-- Name & Domain -->
        <div class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Skill Name (folder slug)
            </label>
            <input
              v-model="form.name"
              type="text"
              :disabled="Boolean(editingName)"
              placeholder="e.g. sql-query-audit"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35 disabled:opacity-55"
            />
          </div>
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Domain</label>
            <input
              v-model="form.domain"
              type="text"
              placeholder="data / coding / research / general"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
            />
          </div>
        </div>

        <!-- Description -->
        <div class="space-y-1">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
            Tier-1 Description (indexed for skill discovery)
          </label>
          <input
            v-model="form.description"
            type="text"
            placeholder="Concise summary of when the Agent should discover and load this skill…"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <!-- Use cases -->
        <div class="space-y-1">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
            Use Cases (comma-separated, optional)
          </label>
          <input
            v-model="form.useCasesText"
            type="text"
            placeholder="audit SQL migrations, explain query plans, optimize indexes"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <!-- Required Tools pills -->
        <div class="space-y-1.5">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
            Required Tools
          </label>
          <div class="flex flex-wrap gap-1.5">
            <button
              v-for="tool in selectableTools()"
              :key="tool"
              type="button"
              class="rounded-full px-2.5 py-0.5 font-mono-code text-[11px] transition-colors cursor-pointer hairline-all"
              :class="
                form.requiredTools.includes(tool)
                  ? 'bg-[var(--accent-teal-soft)] text-[var(--accent-teal)] font-medium'
                  : 'bg-[var(--bg-subtle)]/60 text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              "
              @click="toggleRequiredTool(tool)"
            >
              {{ tool }}
            </button>
          </div>
        </div>

        <!-- SKILL.md Markdown Editor / Preview -->
        <div class="space-y-2 pt-1">
          <div class="flex items-center justify-between gap-2">
            <UiSegmentedControl v-model="mdTab" :options="mdTabOptions" />
            <UiButton variant="secondary" size="xs" @click="triggerImportMd">
              <Upload class="h-3 w-3" />
              Import .md File
            </UiButton>
          </div>

          <textarea
            v-if="mdTab === 'write'"
            v-model="form.instructions"
            rows="10"
            placeholder="Write Tier-2 SKILL.md Markdown instructions here…"
            class="w-full rounded-[8px] bg-[var(--bg-code)] p-3 font-mono-code text-[11.5px] leading-relaxed hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />

          <div
            v-else
            class="min-h-[200px] max-h-[260px] overflow-y-auto rounded-[8px] bg-[var(--bg-card)] p-3.5 hairline-all"
          >
            <MarkdownRenderer :content="form.instructions" />
          </div>
        </div>

        <div v-if="formError" class="text-[11.5px] text-[var(--accent-red)]">{{ formError }}</div>

        <div class="flex items-center justify-end gap-2 pt-2 hairline-t">
          <UiButton variant="ghost" size="md" @click="editorOpen = false">Cancel</UiButton>
          <UiButton variant="primary" size="md" :disabled="submitting" @click="submitSkill">
            {{ submitting ? 'Saving…' : editingName ? 'Save SKILL.md' : 'Create Skill' }}
          </UiButton>
        </div>
      </div>
    </UiDialog>
  </div>
</template>

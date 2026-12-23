<script setup lang="ts">
import { onMounted, reactive, ref, watch } from 'vue'
import { Brain, Lock, Pencil, Plus, Search, Trash2 } from 'lucide-vue-next'
import { useMemoryStore } from '@/stores/memory'
import { useProjectsStore } from '@/stores/projects'
import type { ConflictStrategy, MemoryEntry, MemoryType } from '@/lib/types'
import { formatRelativeTime } from '@/lib/utils'
import UiButton from '@/components/ui/UiButton.vue'
import UiBadge from '@/components/ui/UiBadge.vue'
import UiDialog from '@/components/ui/UiDialog.vue'
import UiSwitch from '@/components/ui/UiSwitch.vue'
import UiSegmentedControl from '@/components/ui/UiSegmentedControl.vue'

const store = useMemoryStore()
const projectsStore = useProjectsStore()

const editorOpen = ref(false)
const editingId = ref<string | null>(null)
const formError = ref<string | null>(null)
const submitting = ref(false)

const form = reactive({
  content: '',
  memory_type: 'semantic' as MemoryType,
  key: '',
  confidence: 0.85,
  scope: 'global',
  mutable: true,
  conflict_strategy: 'newest_wins' as ConflictStrategy,
})

const typeOptions = [
  { value: '' as const, label: 'All' },
  { value: 'semantic' as const, label: 'Semantic' },
  { value: 'episodic' as const, label: 'Episodic' },
  { value: 'procedural' as const, label: 'Procedural' },
]

let searchTimer: ReturnType<typeof setTimeout> | null = null

watch(
  () => [store.searchQuery, store.filterType, store.filterScope, store.includeInactive],
  () => {
    if (searchTimer) clearTimeout(searchTimer)
    searchTimer = setTimeout(() => {
      store.fetchMemories()
    }, 180)
  },
)

onMounted(() => {
  store.fetchMemories()
})

function openCreate(): void {
  editingId.value = null
  form.content = ''
  form.memory_type = 'semantic'
  form.key = ''
  form.confidence = 0.85
  form.scope = projectsStore.activeProject?.memory_scope || 'global'
  form.mutable = true
  form.conflict_strategy = 'newest_wins'
  formError.value = null
  editorOpen.value = true
}

function openEdit(entry: MemoryEntry, ev: Event): void {
  ev.stopPropagation()
  editingId.value = entry.id
  form.content = entry.content
  form.memory_type = entry.memory_type
  form.key = entry.key || ''
  form.confidence = entry.confidence
  form.scope = entry.scope
  form.mutable = entry.mutable
  formError.value = null
  editorOpen.value = true
}

async function submitForm(): Promise<void> {
  if (!form.content.trim()) return
  submitting.value = true
  formError.value = null
  try {
    if (editingId.value) {
      await store.updateMemory(editingId.value, {
        content: form.content.trim(),
        confidence: form.confidence,
      })
    } else {
      await store.addMemory({
        content: form.content.trim(),
        memory_type: form.memory_type,
        key: form.key.trim() || null,
        confidence: form.confidence,
        scope: form.scope.trim() || 'global',
        mutable: form.mutable,
        conflict_strategy: form.conflict_strategy,
      })
    }
    editorOpen.value = false
  } catch (err) {
    formError.value = (err as Error).message
  } finally {
    submitting.value = false
  }
}

async function handleDelete(entry: MemoryEntry, ev: Event): Promise<void> {
  ev.stopPropagation()
  try {
    await store.removeMemory(entry.id)
  } catch (err) {
    store.error = (err as Error).message
  }
}

function typeTone(t: MemoryType): 'purple' | 'blue' | 'teal' | 'neutral' {
  if (t === 'semantic') return 'purple'
  if (t === 'episodic') return 'blue'
  if (t === 'procedural') return 'teal'
  return 'neutral'
}
</script>

<template>
  <div class="mh-library-view h-full flex flex-col overflow-hidden">
    <!-- Controls Header -->
    <div class="mh-library-controls px-6 py-4 hairline-b flex flex-wrap items-center justify-between gap-3 shrink-0">
      <div class="flex flex-wrap items-center gap-2.5 flex-1 min-w-[260px]">
        <div class="relative flex-1 max-w-[320px]">
          <Search
            class="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 h-3.5 w-3.5 text-[var(--text-tertiary)]"
          />
          <input
            v-model="store.searchQuery"
            type="text"
            placeholder="FTS5 bilingual search (English / 中文)…"
            class="w-full h-8 rounded-[8px] bg-[var(--bg-card)] pl-8 pr-3 text-[12.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <UiSegmentedControl v-model="store.filterType" :options="typeOptions" />

        <button
          v-if="projectsStore.activeProject"
          type="button"
          class="h-7 rounded-[7px] px-2.5 text-[11.5px] font-medium transition-colors cursor-pointer hairline-all"
          :class="
            store.filterScope === projectsStore.activeProject.memory_scope
              ? 'bg-[var(--accent-purple-soft)] text-[var(--accent-purple)]'
              : 'bg-[var(--bg-card)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
          "
          @click="
            store.filterScope =
              store.filterScope === projectsStore.activeProject!.memory_scope
                ? ''
                : projectsStore.activeProject!.memory_scope
          "
        >
          {{
            store.filterScope === projectsStore.activeProject.memory_scope
              ? `Scope: ${projectsStore.activeProject.name}`
              : `Filter: ${projectsStore.activeProject.name}`
          }}
        </button>
      </div>

      <div class="flex items-center gap-3">
        <label class="flex items-center gap-1.5 text-[11.5px] text-[var(--text-secondary)] cursor-pointer">
          <UiSwitch v-model="store.includeInactive" />
          <span>Show superseded</span>
        </label>
        <UiButton variant="primary" size="md" @click="openCreate">
          <Plus class="h-3.5 w-3.5" />
          Add Memory
        </UiButton>
      </div>
    </div>

    <!-- Memory List -->
    <div class="flex-1 overflow-y-auto px-6 py-4 space-y-2.5">
      <div
        v-if="store.error"
        class="rounded-[10px] px-3.5 py-2.5 text-[12px]"
        style="background-color: var(--accent-red-soft); color: var(--accent-red)"
      >
        {{ store.error }}
      </div>

      <div
        v-if="!store.loading && store.items.length === 0"
        class="py-16 text-center space-y-2"
      >
        <Brain class="mx-auto h-8 w-8 text-[var(--text-tertiary)]" />
        <p class="text-[13px] font-medium text-[var(--text-secondary)]">No memories found</p>
        <p class="text-[12px] text-[var(--text-tertiary)]">
          SQLite + FTS5 long-term memories created by you or the Agent will appear here.
        </p>
      </div>

      <div
        v-for="item in store.items"
        :key="item.entry.id"
        class="group rounded-[10px] bg-[var(--bg-card)] px-4 py-3 hairline-all transition-colors cursor-pointer"
        :class="[
          store.selectedMemoryId === item.entry.id
            ? 'ring-2 ring-[var(--accent-blue)]/40'
            : 'hover:bg-[var(--bg-card-hover)]',
          !item.entry.active ? 'opacity-65' : '',
        ]"
        style="box-shadow: var(--shadow-card)"
        @click="store.selectMemory(item.entry.id)"
      >
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0 flex-1 space-y-1.5">
            <div class="flex flex-wrap items-center gap-1.5">
              <UiBadge :tone="typeTone(item.entry.memory_type)">
                {{ item.entry.memory_type }}
              </UiBadge>
              <UiBadge v-if="item.entry.key" tone="neutral">
                <span class="font-mono-code">{{ item.entry.key }}</span>
              </UiBadge>
              <UiBadge v-if="item.relevance_score !== null" tone="green" shape="pill">
                <span class="tabular-nums">BM25 {{ item.relevance_score.toFixed(3) }}</span>
              </UiBadge>
              <UiBadge v-if="!item.entry.active" tone="orange" shape="pill">
                superseded
              </UiBadge>
              <span
                v-if="!item.entry.mutable"
                class="inline-flex items-center gap-1 text-[11px] text-[var(--accent-orange)]"
                title="Immutable memory"
              >
                <Lock class="h-3 w-3" />
                Locked
              </span>
            </div>

            <p class="m-0 text-[13px] leading-relaxed text-[var(--text-primary)]">
              {{ item.entry.content }}
            </p>

            <div class="flex flex-wrap items-center gap-2 text-[11px] text-[var(--text-tertiary)] tabular-nums">
              <span>conf {{ item.entry.confidence.toFixed(2) }}</span>
              <span>·</span>
              <span>scope: {{ item.entry.scope }}</span>
              <span>·</span>
              <span>hits: {{ item.entry.access_count }}</span>
              <span>·</span>
              <span>{{ formatRelativeTime(item.entry.created_at) }}</span>
            </div>
          </div>

          <div
            v-if="item.entry.mutable"
            class="flex items-center gap-1 opacity-0 group-hover:opacity-100 transition-opacity shrink-0"
          >
            <UiButton variant="ghost" size="icon" title="Edit" @click="openEdit(item.entry, $event)">
              <Pencil class="h-3.5 w-3.5" />
            </UiButton>
            <UiButton
              variant="ghost"
              size="icon"
              title="Delete"
              class="hover:text-[var(--accent-red)]"
              @click="handleDelete(item.entry, $event)"
            >
              <Trash2 class="h-3.5 w-3.5" />
            </UiButton>
          </div>
        </div>
      </div>
    </div>

    <!-- Create / Edit Memory Dialog -->
    <UiDialog
      :open="editorOpen"
      :title="editingId ? 'Edit Memory' : 'Add Long-Term Memory'"
      description="Persisted in SQLite + FTS5 with automatic bilingual indexing and key-based conflict resolution."
      @update:open="editorOpen = $event"
    >
      <div class="p-5 space-y-3.5 text-[12.5px]">
        <div class="space-y-1">
          <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Content</label>
          <textarea
            v-model="form.content"
            rows="3"
            placeholder="Concise fact, preference, or verified procedure (min 6 chars)…"
            class="w-full rounded-[8px] bg-[var(--bg-subtle)]/70 p-2.5 text-[12.5px] hairline-all outline-none focus:ring-2 focus:ring-[var(--accent-blue)]/35"
          />
        </div>

        <div v-if="!editingId" class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Type</label>
            <select
              v-model="form.memory_type"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 text-[12px] hairline-all outline-none"
            >
              <option value="semantic">semantic</option>
              <option value="episodic">episodic</option>
              <option value="procedural">procedural</option>
            </select>
          </div>
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Conflict Key (optional)
            </label>
            <input
              v-model="form.key"
              type="text"
              placeholder="e.g. user.output_unit"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none"
            />
          </div>
        </div>

        <div class="grid grid-cols-2 gap-3">
          <div class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">
              Confidence ({{ form.confidence.toFixed(2) }})
            </label>
            <input
              v-model.number="form.confidence"
              type="range"
              min="0.5"
              max="1"
              step="0.01"
              class="w-full accent-[var(--accent-blue)]"
            />
          </div>
          <div v-if="!editingId" class="space-y-1">
            <label class="text-[11.5px] font-medium text-[var(--text-secondary)]">Scope</label>
            <input
              v-model="form.scope"
              type="text"
              class="w-full h-8 rounded-[8px] bg-[var(--bg-subtle)]/70 px-2.5 font-mono-code text-[11.5px] hairline-all outline-none"
            />
          </div>
        </div>

        <div v-if="!editingId" class="flex items-center justify-between pt-1">
          <span class="text-[12px] text-[var(--text-secondary)]">Allow future edits / overwrite (mutable)</span>
          <UiSwitch v-model="form.mutable" />
        </div>

        <div v-if="formError" class="text-[11.5px] text-[var(--accent-red)]">{{ formError }}</div>

        <div class="flex items-center justify-end gap-2 pt-2 hairline-t">
          <UiButton variant="ghost" size="md" @click="editorOpen = false">Cancel</UiButton>
          <UiButton variant="primary" size="md" :disabled="submitting" @click="submitForm">
            {{ editingId ? 'Save' : 'Add Memory' }}
          </UiButton>
        </div>
      </div>
    </UiDialog>
  </div>
</template>

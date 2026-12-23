import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/lib/api'
import type {
  ConflictStrategy,
  MemoryEntry,
  MemoryItemResponse,
  MemoryType,
} from '@/lib/types'
import { useAppStore } from './app'

export const useMemoryStore = defineStore('memory', () => {
  const items = ref<MemoryItemResponse[]>([])
  const total = ref(0)
  const loading = ref(false)
  const searchQuery = ref('')
  const filterType = ref<MemoryType | ''>('')
  const filterScope = ref<string>('')
  const includeInactive = ref(false)

  const selectedMemoryId = ref<string | null>(null)
  const selectedChain = ref<MemoryEntry[]>([])
  const loadingChain = ref(false)
  const error = ref<string | null>(null)

  async function fetchMemories(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const resp = await api.listMemory({
        q: searchQuery.value.trim() || undefined,
        memory_type: filterType.value || undefined,
        scope: filterScope.value.trim() || undefined,
        include_inactive: includeInactive.value,
      })
      items.value = resp.items
      total.value = resp.total
    } catch (err) {
      error.value = (err as Error).message
    } finally {
      loading.value = false
    }
  }

  async function selectMemory(memoryId: string): Promise<void> {
    selectedMemoryId.value = memoryId
    const app = useAppStore()
    app.toggleInspector(true)
    loadingChain.value = true
    try {
      const resp = await api.getMemoryChain(memoryId)
      selectedChain.value = resp.chain
    } catch {
      selectedChain.value = []
    } finally {
      loadingChain.value = false
    }
  }

  async function addMemory(payload: {
    content: string
    memory_type: MemoryType
    key?: string | null
    confidence?: number
    scope?: string
    mutable?: boolean
    conflict_strategy?: ConflictStrategy
  }): Promise<void> {
    await api.createMemory(payload)
    await fetchMemories()
  }

  async function updateMemory(
    memoryId: string,
    payload: { content?: string; confidence?: number },
  ): Promise<void> {
    await api.updateMemory(memoryId, payload)
    await fetchMemories()
    if (selectedMemoryId.value === memoryId) {
      await selectMemory(memoryId)
    }
  }

  async function removeMemory(memoryId: string): Promise<void> {
    await api.deleteMemory(memoryId)
    if (selectedMemoryId.value === memoryId) {
      selectedMemoryId.value = null
      selectedChain.value = []
    }
    await fetchMemories()
  }

  return {
    items,
    total,
    loading,
    searchQuery,
    filterType,
    filterScope,
    includeInactive,
    selectedMemoryId,
    selectedChain,
    loadingChain,
    error,
    fetchMemories,
    selectMemory,
    addMemory,
    updateMemory,
    removeMemory,
  }
})

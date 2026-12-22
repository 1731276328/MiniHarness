import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/lib/api'
import type { ActionJournalRecord, CheckpointListItem } from '@/lib/types'
import { useAppStore } from './app'

export const useCheckpointStore = defineStore('checkpoint', () => {
  const checkpoints = ref<CheckpointListItem[]>([])
  const loading = ref(false)
  const selectedRunId = ref<string | null>(null)
  const selectedActions = ref<ActionJournalRecord[]>([])
  const selectedStatus = ref<string>('')
  const loadingActions = ref(false)
  const error = ref<string | null>(null)

  async function fetchCheckpoints(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const resp = await api.listCheckpoints()
      checkpoints.value = resp.checkpoints
    } catch (err) {
      error.value = (err as Error).message
    } finally {
      loading.value = false
    }
  }

  async function selectCheckpoint(runId: string): Promise<void> {
    selectedRunId.value = runId
    const app = useAppStore()
    app.toggleInspector(true)
    loadingActions.value = true
    try {
      const resp = await api.getCheckpointActions(runId)
      selectedActions.value = resp.actions
      selectedStatus.value = resp.status
    } catch (err) {
      error.value = (err as Error).message
      selectedActions.value = []
    } finally {
      loadingActions.value = false
    }
  }

  return {
    checkpoints,
    loading,
    selectedRunId,
    selectedActions,
    selectedStatus,
    loadingActions,
    error,
    fetchCheckpoints,
    selectCheckpoint,
  }
})

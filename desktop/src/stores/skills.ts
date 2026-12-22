import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/lib/api'
import type {
  SkillCreatePayload,
  SkillDetailResponse,
  SkillListItem,
  SkillUpdatePayload,
} from '@/lib/types'
import { useAppStore } from './app'

export const useSkillsStore = defineStore('skills', () => {
  const skillsDir = ref('')
  const skills = ref<SkillListItem[]>([])
  const loading = ref(false)
  const searchQuery = ref('')

  const selectedSkillName = ref<string | null>(null)
  const selectedDetail = ref<SkillDetailResponse | null>(null)
  const loadingDetail = ref(false)
  const error = ref<string | null>(null)

  async function fetchSkills(): Promise<void> {
    loading.value = true
    error.value = null
    try {
      const resp = await api.listSkills({
        q: searchQuery.value.trim() || undefined,
      })
      skillsDir.value = resp.skills_dir
      skills.value = resp.skills
    } catch (err) {
      error.value = (err as Error).message
    } finally {
      loading.value = false
    }
  }

  async function refreshCatalog(): Promise<void> {
    loading.value = true
    try {
      const resp = await api.refreshSkills()
      skillsDir.value = resp.skills_dir
      skills.value = resp.skills
      if (selectedSkillName.value) {
        await selectSkill(selectedSkillName.value)
      }
    } finally {
      loading.value = false
    }
  }

  async function selectSkill(name: string): Promise<void> {
    selectedSkillName.value = name
    const app = useAppStore()
    app.toggleInspector(true)
    loadingDetail.value = true
    try {
      selectedDetail.value = await api.getSkillDetail(name)
    } catch (err) {
      error.value = (err as Error).message
      selectedDetail.value = null
    } finally {
      loadingDetail.value = false
    }
  }

  async function toggleSkill(name: string, enabled: boolean): Promise<void> {
    await api.toggleSkill(name, enabled)
    const item = skills.value.find((s) => s.metadata.name === name)
    if (item) item.enabled = enabled
    if (selectedDetail.value && selectedDetail.value.metadata.name === name) {
      selectedDetail.value.enabled = enabled
    }
  }

  async function createSkill(payload: SkillCreatePayload): Promise<SkillDetailResponse> {
    const created = await api.createSkill(payload)
    await fetchSkills()
    selectedSkillName.value = created.metadata.name
    selectedDetail.value = created
    const app = useAppStore()
    app.toggleInspector(true)
    return created
  }

  async function updateSkill(name: string, payload: SkillUpdatePayload): Promise<SkillDetailResponse> {
    const updated = await api.updateSkill(name, payload)
    await fetchSkills()
    selectedSkillName.value = updated.metadata.name
    selectedDetail.value = updated
    return updated
  }

  async function deleteSkill(name: string): Promise<void> {
    await api.deleteSkill(name)
    if (selectedSkillName.value === name) {
      selectedSkillName.value = null
      selectedDetail.value = null
    }
    await fetchSkills()
  }

  return {
    skillsDir,
    skills,
    loading,
    searchQuery,
    selectedSkillName,
    selectedDetail,
    loadingDetail,
    error,
    fetchSkills,
    refreshCatalog,
    selectSkill,
    toggleSkill,
    createSkill,
    updateSkill,
    deleteSkill,
  }
})

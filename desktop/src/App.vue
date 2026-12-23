<script setup lang="ts">
import { onMounted } from 'vue'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { useProjectsStore } from '@/stores/projects'
import { useInspectorStore } from '@/stores/inspector'
import { useMemoryStore } from '@/stores/memory'
import { useSkillsStore } from '@/stores/skills'
import { useCheckpointStore } from '@/stores/checkpoint'
import AppShell from '@/components/layout/AppShell.vue'
import TaskWorkspaceView from '@/views/TaskWorkspaceView.vue'
import MemoryView from '@/views/MemoryView.vue'
import SkillsView from '@/views/SkillsView.vue'
import ExtensionsView from '@/views/ExtensionsView.vue'
import CheckpointsView from '@/views/CheckpointsView.vue'
import ToolApprovalSheet from '@/components/sheets/ToolApprovalSheet.vue'
import ReconcileConflictSheet from '@/components/sheets/ReconcileConflictSheet.vue'
import SettingsDialog from '@/components/sheets/SettingsDialog.vue'
import ProjectDialog from '@/components/sheets/ProjectDialog.vue'

const app = useAppStore()
const session = useSessionStore()
const projectsStore = useProjectsStore()
const inspector = useInspectorStore()
const memoryStore = useMemoryStore()
const skillsStore = useSkillsStore()
const checkpointStore = useCheckpointStore()

onMounted(async () => {
  const ok = await app.bootstrap()
  if (ok) {
    await Promise.allSettled([
      projectsStore.fetchProjects(),
      session.fetchRuns(),
      memoryStore.fetchMemories(),
      skillsStore.fetchSkills(),
      checkpointStore.fetchCheckpoints(),
      inspector.refreshWorkspaceFiles(app.currentWorkspace),
    ])
  }
})
</script>

<template>
  <AppShell>
    <TaskWorkspaceView v-if="app.activeView === 'workspace'" />
    <MemoryView v-else-if="app.activeView === 'memory'" />
    <SkillsView v-else-if="app.activeView === 'skills'" />
    <CheckpointsView v-else-if="app.activeView === 'checkpoints'" />
    <ExtensionsView v-else-if="app.activeView === 'extensions'" />
  </AppShell>

  <!-- Native Modal Sheets, Project Dialog & Settings (⌘,) -->
  <ToolApprovalSheet />
  <ReconcileConflictSheet />
  <SettingsDialog />
  <ProjectDialog />
</template>

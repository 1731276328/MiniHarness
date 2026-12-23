<script setup lang="ts">
import { onMounted, onUnmounted } from 'vue'
import { AnimatePresence, Motion } from 'motion-v'
import { useAppStore } from '@/stores/app'
import { useSessionStore } from '@/stores/session'
import { useInspectorStore } from '@/stores/inspector'
import { isImeKeyboardEvent } from '@/lib/ime'
import { APPLE_SPRING } from '@/lib/utils'
import SidebarNav from './SidebarNav.vue'
import UnifiedToolbar from './UnifiedToolbar.vue'
import RightInspector from './RightInspector.vue'

const app = useAppStore()
const session = useSessionStore()
const inspector = useInspectorStore()

function handleKeydown(ev: KeyboardEvent): void {
  if (ev.defaultPrevented || isImeKeyboardEvent(ev)) return
  const meta = ev.metaKey || ev.ctrlKey
  const key = ev.key.toLowerCase()

  // ⌘, -> Settings
  if (meta && !ev.altKey && ev.key === ',') {
    ev.preventDefault()
    app.openSettings(!app.settingsOpen)
    return
  }

  // ⌥⌘I -> Toggle Right Inspector
  if (meta && ev.altKey && key === 'i') {
    ev.preventDefault()
    app.toggleInspector()
    return
  }

  // ⌘N -> New Task
  if (meta && !ev.altKey && !ev.shiftKey && key === 'n') {
    ev.preventDefault()
    session.startNewTask()
    return
  }

  // ⌘O -> Choose Workspace Directory
  if (meta && !ev.altKey && !ev.shiftKey && key === 'o') {
    ev.preventDefault()
    app.chooseWorkspace().then((picked) => {
      if (picked) {
        inspector.refreshWorkspaceFiles(picked, session.activeRunId ?? undefined)
      }
    })
    return
  }

  // ⌘R -> Resume from Checkpoint (when resumable)
  if (meta && !ev.altKey && !ev.shiftKey && key === 'r' && session.isResumable) {
    ev.preventDefault()
    session.resumeActiveRun()
    return
  }

  // Esc -> Stop active run (only when settings dialog isn't open)
  if (ev.key === 'Escape' && session.isRunning && !app.settingsOpen) {
    ev.preventDefault()
    session.stopActiveRun()
  }
}

onMounted(() => {
  window.addEventListener('keydown', handleKeydown)
})

onUnmounted(() => {
  window.removeEventListener('keydown', handleKeydown)
})
</script>

<template>
  <div class="mh-shell h-screen w-screen overflow-hidden flex text-[var(--text-primary)]">
    <!-- Left Navigation Sidebar (236px, collapsible) -->
    <AnimatePresence :initial="false">
      <Motion
        v-if="!app.sidebarCollapsed"
        key="sidebar"
        :initial="{ width: 0, opacity: 0 }"
        :animate="{ width: 236, opacity: 1 }"
        :exit="{ width: 0, opacity: 0 }"
        :transition="APPLE_SPRING"
        class="h-full shrink-0 overflow-hidden"
      >
        <SidebarNav />
      </Motion>
    </AnimatePresence>

    <!-- Center Column: Unified Toolbar + Primary Canvas + Right Inspector -->
    <div class="flex-1 min-w-0 h-full flex flex-col">
      <UnifiedToolbar />

      <!-- Offline Backend Recovery Banner -->
      <div
        v-if="!app.backendConnected && app.backendError"
        class="px-4 py-2 text-[12px] flex items-center justify-between gap-3 hairline-b"
        style="background-color: var(--accent-red-soft); color: var(--accent-red)"
      >
        <span class="truncate">
          Python Harness backend disconnected: {{ app.backendError }}
        </span>
        <button
          type="button"
          class="shrink-0 rounded-[6px] px-2.5 py-1 text-[11.5px] font-medium mh-danger text-white cursor-pointer"
          @click="app.reconnectBackend()"
        >
          Reconnect
        </button>
      </div>

      <div class="flex-1 min-h-0 flex overflow-hidden gap-2 px-2 pb-2">
        <!-- Center Primary Canvas -->
        <main class="mh-main flex-1 min-w-0 h-full overflow-hidden flex flex-col">
          <slot />
        </main>

        <!-- Right Collapsible Inspector (340px, ⌥⌘I) -->
        <AnimatePresence :initial="false">
          <Motion
            v-if="app.inspectorOpen"
            key="inspector"
            :initial="{ width: 0, opacity: 0 }"
            :animate="{ width: 340, opacity: 1 }"
            :exit="{ width: 0, opacity: 0 }"
            :transition="APPLE_SPRING"
            class="h-full shrink-0 overflow-hidden"
          >
            <RightInspector />
          </Motion>
        </AnimatePresence>
      </div>
    </div>
  </div>
</template>

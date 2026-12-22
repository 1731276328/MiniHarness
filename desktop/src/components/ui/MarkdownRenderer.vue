<script setup lang="ts">
import { computed, ref } from 'vue'
import { marked } from 'marked'
import { Check, Copy, FileText } from 'lucide-vue-next'

const props = withDefaults(
  defineProps<{
    content: string
    knownFiles?: string[]
  }>(),
  {
    knownFiles: () => [],
  },
)

const emit = defineEmits<{
  'open-file': [path: string]
}>()

const copiedIndex = ref<number | null>(null)

interface Segment {
  kind: 'markdown' | 'code'
  text: string
  lang?: string
}

const segments = computed<Segment[]>(() => {
  const result: Segment[] = []
  const fenceRe = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g
  let lastIndex = 0
  let match: RegExpExecArray | null

  while ((match = fenceRe.exec(props.content)) !== null) {
    if (match.index > lastIndex) {
      result.push({ kind: 'markdown', text: props.content.slice(lastIndex, match.index) })
    }
    result.push({
      kind: 'code',
      lang: match[1] || 'text',
      text: match[2].replace(/\n$/, ''),
    })
    lastIndex = fenceRe.lastIndex
  }
  if (lastIndex < props.content.length) {
    result.push({ kind: 'markdown', text: props.content.slice(lastIndex) })
  }
  return result
})

const referencedFiles = computed<string[]>(() => {
  if (!props.content) return []
  const found = new Set<string>()
  for (const f of props.knownFiles) {
    if (f && props.content.includes(f)) {
      found.add(f)
    }
  }
  const regex = /(?:^|[\s`('"])((?:[\w.-]+\/)*[\w.-]+\.(?:py|ts|js|vue|rs|md|csv|json|jsonl|txt|yaml|yml|toml|sql|sh))(?=[\s`)'",.:;!?]|$)/g
  let m: RegExpExecArray | null
  while ((m = regex.exec(props.content)) !== null) {
    const candidate = m[1]
    if (props.knownFiles.length === 0 || props.knownFiles.includes(candidate)) {
      found.add(candidate)
    }
  }
  return Array.from(found)
})

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
}

function renderMarkdown(md: string): string {
  // Escape raw HTML tags to prevent injection while keeping Markdown syntax intact
  const sanitized = md.replace(/<(\/?[a-zA-Z][^>]*)>/g, (full) => escapeHtml(full))
  return marked.parse(sanitized, { async: false, breaks: true, gfm: true }) as string
}

async function copyCode(text: string, idx: number): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    copiedIndex.value = idx
    setTimeout(() => {
      if (copiedIndex.value === idx) copiedIndex.value = null
    }, 1500)
  } catch {
    // ignore clipboard errors
  }
}
</script>

<template>
  <div class="space-y-2">
    <template v-for="(seg, idx) in segments" :key="idx">
      <div
        v-if="seg.kind === 'markdown'"
        class="mh-prose"
        v-html="renderMarkdown(seg.text)"
      />
      <div
        v-else
        class="group relative overflow-hidden rounded-[8px] bg-[var(--bg-code)] hairline-all"
      >
        <div class="flex items-center justify-between px-3 py-1.5 hairline-b bg-[var(--bg-subtle)]/50">
          <span class="font-mono-code text-[11px] text-[var(--text-tertiary)]">
            {{ seg.lang }}
          </span>
          <button
            type="button"
            class="inline-flex items-center gap-1 rounded-[5px] px-1.5 py-0.5 text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-subtle)] hover:text-[var(--text-primary)] cursor-pointer"
            @click="copyCode(seg.text, idx)"
          >
            <Check v-if="copiedIndex === idx" class="h-3 w-3 text-[var(--accent-green)]" />
            <Copy v-else class="h-3 w-3" />
            <span>{{ copiedIndex === idx ? 'Copied' : 'Copy' }}</span>
          </button>
        </div>
        <pre class="m-0 overflow-x-auto p-3 font-mono-code text-[11.5px] leading-[1.55] text-[var(--text-primary)]"><code>{{ seg.text }}</code></pre>
      </div>
    </template>

    <!-- Referenced Workspace File Chips -->
    <div v-if="referencedFiles.length > 0" class="flex flex-wrap items-center gap-1.5 pt-1.5">
      <button
        v-for="filePath in referencedFiles"
        :key="filePath"
        type="button"
        class="inline-flex items-center gap-1.5 rounded-full bg-[var(--bg-subtle)] px-2.5 py-1 text-[11.5px] font-mono-code text-[var(--text-primary)] hover:bg-[var(--accent-blue-soft)] hover:text-[var(--accent-blue)] transition-colors cursor-pointer"
        @click="emit('open-file', filePath)"
      >
        <FileText class="h-3 w-3 shrink-0 opacity-75" />
        <span>{{ filePath }}</span>
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import {
  DialogContent,
  DialogDescription,
  DialogOverlay,
  DialogPortal,
  DialogRoot,
  DialogTitle,
} from 'reka-ui'
import { Motion } from 'motion-v'
import { APPLE_SPRING, cn } from '@/lib/utils'

withDefaults(
  defineProps<{
    open: boolean
    title: string
    description?: string
    maxWidthClass?: string
    dismissible?: boolean
  }>(),
  {
    description: '',
    maxWidthClass: 'max-w-[520px]',
    dismissible: true,
  },
)

const emit = defineEmits<{
  'update:open': [value: boolean]
}>()
</script>

<template>
  <DialogRoot :open="open" @update:open="(v) => dismissible && emit('update:open', v)">
    <DialogPortal>
      <DialogOverlay
        class="fixed inset-0 z-50 bg-black/28 backdrop-blur-[3px] transition-opacity"
      />
      <DialogContent
        :class="
          cn(
            'fixed left-1/2 top-1/2 z-50 w-[92vw] -translate-x-1/2 -translate-y-1/2 outline-none',
            maxWidthClass,
          )
        "
        @interact-outside="(e) => !dismissible && e.preventDefault()"
        @escape-key-down="(e) => !dismissible && e.preventDefault()"
      >
        <Motion
          :initial="{ opacity: 0, scale: 0.96, y: 8 }"
          :animate="{ opacity: 1, scale: 1, y: 0 }"
          :transition="APPLE_SPRING"
          class="overflow-hidden rounded-[12px] bg-[var(--bg-card)] text-[var(--text-primary)]"
          style="box-shadow: var(--shadow-sheet)"
        >
          <div class="hairline-b px-5 py-3.5">
            <DialogTitle class="text-[15px] font-semibold tracking-[-0.01em]">
              {{ title }}
            </DialogTitle>
            <DialogDescription
              v-if="description"
              class="mt-0.5 text-[12px] text-[var(--text-secondary)]"
            >
              {{ description }}
            </DialogDescription>
          </div>
          <slot />
        </Motion>
      </DialogContent>
    </DialogPortal>
  </DialogRoot>
</template>

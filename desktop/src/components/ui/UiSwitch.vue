<script setup lang="ts">
import { SwitchRoot, SwitchThumb } from 'reka-ui'

defineProps<{
  modelValue: boolean
  disabled?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
}>()
</script>

<template>
  <SwitchRoot
    :model-value="modelValue"
    :disabled="disabled"
    class="relative inline-flex h-[18px] w-[32px] shrink-0 cursor-pointer items-center rounded-full transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-blue)]/40 disabled:cursor-not-allowed disabled:opacity-45"
    :style="{
      backgroundColor: modelValue ? 'var(--accent-green)' : 'var(--border-strong)',
    }"
    @update:model-value="emit('update:modelValue', $event)"
  >
    <SwitchThumb
      class="pointer-events-none block h-[14px] w-[14px] rounded-full bg-white shadow-xs transition-transform duration-150"
      :class="modelValue ? 'translate-x-[16px]' : 'translate-x-[2px]'"
    />
  </SwitchRoot>
</template>

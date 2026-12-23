<script setup lang="ts" generic="T extends string">
export interface SegmentedOption<V extends string = string> {
  value: V
  label: string
  badge?: number
}

defineProps<{
  modelValue: T
  options: SegmentedOption<T>[]
  fullWidth?: boolean
}>()

const emit = defineEmits<{
  'update:modelValue': [value: T]
}>()
</script>

<template>
  <div
    class="mh-segmented inline-flex items-center rounded-[10px] bg-[var(--bg-subtle)] p-[3px]"
    :class="fullWidth ? 'w-full' : ''"
    role="tablist"
  >
    <button
      v-for="opt in options"
      :key="opt.value"
      type="button"
      role="tab"
      :aria-selected="modelValue === opt.value"
      class="relative flex items-center justify-center gap-1 rounded-[6px] px-2.5 py-1 text-[12px] font-medium transition-all duration-150 cursor-pointer select-none"
      :class="[
        fullWidth ? 'flex-1' : '',
        modelValue === opt.value
          ? 'bg-[var(--bg-card)] text-[var(--text-primary)] shadow-xs'
          : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]',
      ]"
      @click="emit('update:modelValue', opt.value)"
    >
      <span>{{ opt.label }}</span>
      <span
        v-if="opt.badge !== undefined && opt.badge > 0"
        class="tabular-nums rounded-full bg-[var(--bg-subtle)] px-1.5 text-[10px] text-[var(--text-secondary)]"
      >
        {{ opt.badge }}
      </span>
    </button>
  </div>
</template>

<script setup lang="ts">
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '@/lib/utils'

const badgeVariants = cva(
  'inline-flex items-center gap-1 font-medium leading-none select-none whitespace-nowrap',
  {
    variants: {
      tone: {
        neutral: 'bg-[var(--bg-subtle)] text-[var(--text-secondary)]',
        blue: 'bg-[var(--accent-blue-soft)] text-[var(--accent-blue)]',
        green: 'bg-[var(--accent-green-soft)] text-[var(--accent-green)]',
        orange: 'bg-[var(--accent-orange-soft)] text-[var(--accent-orange)]',
        red: 'bg-[var(--accent-red-soft)] text-[var(--accent-red)]',
        purple: 'bg-[var(--accent-purple-soft)] text-[var(--accent-purple)]',
        teal: 'bg-[var(--accent-teal-soft)] text-[var(--accent-teal)]',
      },
      shape: {
        pill: 'rounded-full px-2 py-0.5 text-[11px]',
        tag: 'rounded-[6px] px-1.5 py-0.5 text-[11px]',
      },
    },
    defaultVariants: {
      tone: 'neutral',
      shape: 'tag',
    },
  },
)

type BadgeVariants = VariantProps<typeof badgeVariants>

withDefaults(
  defineProps<{
    tone?: BadgeVariants['tone']
    shape?: BadgeVariants['shape']
    class?: string
  }>(),
  {
    tone: 'neutral',
    shape: 'tag',
    class: '',
  },
)
</script>

<template>
  <span :class="cn(badgeVariants({ tone, shape }), $props.class)">
    <slot />
  </span>
</template>

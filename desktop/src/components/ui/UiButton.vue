<script setup lang="ts">
import { cva, type VariantProps } from 'class-variance-authority'
import { cn } from '@/lib/utils'

const buttonVariants = cva(
  'inline-flex items-center justify-center gap-1.5 whitespace-nowrap font-medium transition-colors duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-blue)]/40 disabled:pointer-events-none disabled:opacity-45 select-none cursor-pointer',
  {
    variants: {
      variant: {
        primary:
          'bg-[var(--accent-blue)] text-white hover:brightness-105 active:brightness-95 shadow-xs',
        secondary:
          'bg-[var(--bg-card)] text-[var(--text-primary)] hairline-all hover:bg-[var(--bg-card-hover)] shadow-2xs',
        subtle:
          'bg-[var(--bg-subtle)] text-[var(--text-primary)] hover:bg-[var(--bg-subtle-hover)]',
        ghost:
          'text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-subtle)]',
        destructive:
          'bg-[var(--accent-red)] text-white hover:brightness-105 active:brightness-95',
        destructiveSoft:
          'bg-[var(--accent-red-soft)] text-[var(--accent-red)] hover:brightness-95',
      },
      size: {
        xs: 'h-6 px-2 text-[11.5px] rounded-[6px]',
        sm: 'h-7 px-2.5 text-[12px] rounded-[7px]',
        md: 'h-8 px-3 text-[13px] rounded-[8px]',
        icon: 'h-7 w-7 rounded-[7px] p-0',
      },
    },
    defaultVariants: {
      variant: 'secondary',
      size: 'sm',
    },
  },
)

type ButtonVariants = VariantProps<typeof buttonVariants>

withDefaults(
  defineProps<{
    variant?: ButtonVariants['variant']
    size?: ButtonVariants['size']
    type?: 'button' | 'submit' | 'reset'
    disabled?: boolean
    class?: string
  }>(),
  {
    variant: 'secondary',
    size: 'sm',
    type: 'button',
    disabled: false,
    class: '',
  },
)
</script>

<template>
  <button
    :type="type"
    :disabled="disabled"
    :class="cn(buttonVariants({ variant, size }), $props.class)"
  >
    <slot />
  </button>
</template>

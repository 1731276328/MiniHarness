<script setup lang="ts">
withDefaults(
  defineProps<{
    size?: number
  }>(),
  {
    size: 20,
  },
)
</script>

<template>
  <svg
    :width="size"
    :height="size"
    viewBox="0 0 32 32"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    aria-hidden="true"
  >
    <!-- Sculpted M/H Monogram Pillars -->
    <rect x="5.5" y="5.5" width="6.2" height="21" rx="1.7" fill="currentColor" />
    <rect x="20.3" y="5.5" width="6.2" height="21" rx="1.7" fill="currentColor" />
    <!-- Upper M Chevron -->
    <path
      d="M10.4 7.4L16 13.3L21.6 7.4"
      stroke="currentColor"
      stroke-width="3"
      stroke-linecap="round"
      stroke-linejoin="round"
    />
    <!-- Lower H Crossbar -->
    <rect x="11" y="20.1" width="10" height="2.9" rx="0.8" fill="currentColor" />

    <!-- Electric Cobalt Harness Conduit Loop -->
    <rect
      x="7.6"
      y="13.5"
      width="16.8"
      height="5.2"
      rx="2.6"
      fill="var(--bg-card)"
      fill-opacity="0.88"
    />
    <rect
      x="7.6"
      y="13.5"
      width="16.8"
      height="5.2"
      rx="2.6"
      stroke="var(--accent-blue)"
      stroke-width="1.8"
    />
    <circle cx="10.2" cy="16.1" r="1.25" fill="var(--accent-blue)" />
    <circle cx="21.8" cy="16.1" r="1.25" fill="var(--accent-blue)" />

    <!-- Vermilion Status Dot -->
    <circle cx="24.2" cy="8.1" r="1.35" fill="var(--send)" />
  </svg>
</template>

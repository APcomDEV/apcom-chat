<script setup lang="ts">
/*
 * The APCOM mark: a navy rounded square with a white "A" and a red accent dot. Colours come from config/brand.ts, so the mark is the
 * same in the dashboard and in the widget iframe (which has no design tokens).
 * Only the hairline ring follows the theme: it keeps the ink tile's edge visible
 * on dark surfaces.
 */
import { computed } from 'vue'
import { BRAND_COLORS } from '../../config/brand' // relative: the widget build has no @ alias

const props = withDefaults(defineProps<{ size?: number }>(), { size: 32 })

// Small renders use the favicon geometry (bigger dots) so the mark stays legible.
const SMALL_MAX = 24
const stroke = computed(() => (props.size <= SMALL_MAX ? 8 : 6.5))
</script>

<template>
    <svg
        class="brand-mark"
        :width="size"
        :height="size"
        viewBox="0 0 64 64"
        xmlns="http://www.w3.org/2000/svg"
        aria-hidden="true"
        focusable="false"
    >
        <rect class="brand-mark__tile" x="0.75" y="0.75" width="62.5" height="62.5" rx="15.25" :fill="BRAND_COLORS.ink" />
        <path d="M19 47 L32 17 L45 47" fill="none" stroke="#FFFFFF" :stroke-width="stroke" stroke-linecap="round" stroke-linejoin="round" />
        <path d="M24.5 37 H39.5" fill="none" stroke="#FFFFFF" :stroke-width="stroke - 1" stroke-linecap="round" />
        <circle cx="47.5" cy="16.5" r="4.5" :fill="BRAND_COLORS.coral" />
    </svg>
</template>

<style scoped>
.brand-mark {
    display: block;
    flex-shrink: 0;
}
.brand-mark__tile {
    stroke: var(--logo-ring, color-mix(in srgb, currentColor 18%, transparent));
    stroke-width: 1.5;
}
</style>

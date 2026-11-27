<script setup>
/* 通用分页控件（方案 C5）：收敛此前 5 份重复的 .fav-pagination 模板 */
import { computed } from 'vue'

const props = defineProps({
  page: { type: Number, required: true },
  totalPages: { type: Number, required: true },
  pageSize: { type: Number, default: 10 },
})

const emit = defineEmits(['change'])

// 页码省略算法（与历史实现一致：首尾 + 当前±2）
const items = computed(() => {
  const total = props.totalPages
  const cur = props.page
  if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1)
  const pages = [1]
  if (cur > 4) pages.push('...')
  for (let i = Math.max(2, cur - 2); i <= Math.min(total - 1, cur + 2); i++) pages.push(i)
  if (cur < total - 3) pages.push('...')
  pages.push(total)
  return pages
})

function go(p) {
  if (p < 1 || p > props.totalPages) return
  emit('change', p)
}
</script>

<template>
  <div v-if="totalPages > 1" class="fav-pagination">
    <button class="page-btn" :disabled="page <= 1" @click="go(page - 1)">‹</button>
    <template v-for="(p, i) in items" :key="i">
      <span v-if="p === '...'" class="page-dots">…</span>
      <button v-else class="page-btn" :class="{ active: p === page }" @click="go(p)">{{ p }}</button>
    </template>
    <button class="page-btn" :disabled="page >= totalPages" @click="go(page + 1)">›</button>
  </div>
</template>

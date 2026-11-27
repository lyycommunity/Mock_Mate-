/* 通用分页逻辑（方案 C5）
 *
 * 此前 5 个页面各自复制了同样的 PAGE_SIZE / totalPages / pageItems /
 * pageList / goPage，本 composable 把它们收敛到一处。
 *
 * 用法（前端切片模式）：
 *   const { page, totalPages, pageItems, pageList, goPage, reset } = usePagination(list, 10)
 *
 * 服务端分页场景（如 FavoritesView）：total 由后端返回，可传 reactive 的
 * totalRef 覆盖本地计算；goPage 仍可用，业务侧监听 page 变化发起请求。
 */
import { computed, ref, unref, isRef } from 'vue'

export function usePagination(source, pageSize = 10, options = {}) {
  const size = Math.max(1, Number(pageSize) || 10)
  // 服务端分页：外部可传入自己的 page / totalPages ref（复用其请求管理逻辑）
  const page = options.page && isRef(options.page) ? options.page : ref(1)
  const externalTotal = options.totalPages && isRef(options.totalPages)
    ? options.totalPages
    : null

  const totalPages = computed(() => {
    if (externalTotal) return Math.max(1, Number(unref(externalTotal)) || 1)
    const list = unref(source) || []
    return Math.max(1, Math.ceil(list.length / size))
  })

  const pageItems = computed(() => {
    const list = unref(source) || []
    const start = (page.value - 1) * size
    return list.slice(start, start + size)
  })

  function goPage(p) {
    if (p < 1 || p > totalPages.value) return
    page.value = p
  }

  function pageList() {
    const total = totalPages.value
    const cur = page.value
    if (total <= 7) return Array.from({ length: total }, (_, i) => i + 1)
    const pages = [1]
    if (cur > 4) pages.push('...')
    for (let i = Math.max(2, cur - 2); i <= Math.min(total - 1, cur + 2); i++) pages.push(i)
    if (cur < total - 3) pages.push('...')
    pages.push(total)
    return pages
  }

  function reset() {
    page.value = 1
  }

  return { page, totalPages, pageItems, pageList, goPage, reset }
}

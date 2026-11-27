/* Chart.js 按需注册（方案 C5）
 *
 * 只用到了 bar / line / radar 三类图，以及 linear / radialLinear / category
 * 三种 scale 和 Tooltip / Legend 插件。相比 `chart.js/auto` 全量引入，
 * 这里只注册需要的部分，配合 vite manualChunks 减小异步 chunk 体积。
 */
import {
  Chart,
  BarController, LineController, RadarController,
  BarElement, LineElement, PointElement, ArcElement,
  LinearScale, RadialLinearScale, CategoryScale,
  Tooltip, Legend,
} from 'chart.js'

Chart.register(
  BarController, LineController, RadarController,
  BarElement, LineElement, PointElement, ArcElement,
  LinearScale, RadialLinearScale, CategoryScale,
  Tooltip, Legend,
)

export { Chart }

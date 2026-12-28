import * as echarts from 'echarts/core';
import { BarChart, LineChart, PieChart } from 'echarts/charts';
import {
  AxisPointerComponent,
  GridComponent,
  LegendComponent,
  LegendScrollComponent,
  MarkAreaComponent,
  MarkLineComponent,
  TooltipComponent,
} from 'echarts/components';
import { CanvasRenderer } from 'echarts/renderers';
import type { EChartsOption } from 'echarts';
import { useEffect, useRef } from 'react';
import { useTheme } from '../theme/useTheme';

// 按需註冊本 SPA 實際使用之圖表與元件，避免全量載入 22 種圖表與 SVG 渲染器（chunk 瘦身 >50%）
echarts.use([
  BarChart,
  LineChart,
  PieChart,
  GridComponent,
  TooltipComponent,
  LegendComponent,
  LegendScrollComponent,
  AxisPointerComponent,
  MarkAreaComponent,
  MarkLineComponent,
  CanvasRenderer,
]);

interface EChartProps {
  option: EChartsOption;
  /** 容器高度：數字 px 或 CSS 字串；預設 260 */
  height?: number | string;
  className?: string;
}

/**
 * ECharts React 封裝：
 * - 依目前主題（dark/light）動態初始化，主題切換時自動 dispose + reinit
 * - option 變更時 setOption（保留互動狀態，不重建）
 * - ResizeObserver 自動適配容器大小，unmount 時 dispose
 */
export default function EChart({ option, height = 260, className }: EChartProps) {
  const ref = useRef<HTMLDivElement>(null);
  const chartRef = useRef<echarts.ECharts | null>(null);
  const { theme } = useTheme();

  // 主題或容器掛載變化時，(re)建立 chart instance
  useEffect(() => {
    const el = ref.current;
    if (!el) return;

    // dark 模式用內建 'dark' 主題；light 模式用預設（不傳主題名）
    const themeName = theme === 'dark' ? 'dark' : undefined;
    const chart = echarts.init(el, themeName);
    chartRef.current = chart;
    if (option) {
      chart.setOption(option as echarts.EChartsCoreOption, true);
    }

    const ro = new ResizeObserver(() => chart.resize());
    ro.observe(el);

    return () => {
      ro.disconnect();
      chart.dispose();
      chartRef.current = null;
    };
  }, [theme]);

  // option 變更時套用（不重建 instance，保留互動狀態）
  useEffect(() => {
    chartRef.current?.setOption(option as echarts.EChartsCoreOption, true);
  }, [option]);

  return (
    <div
      ref={ref}
      className={className}
      style={{ width: '100%', height, minHeight: 120 }}
    />
  );
}

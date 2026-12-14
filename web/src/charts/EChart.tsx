import { BarChart, LineChart, MapChart, PieChart, ScatterChart } from "echarts/charts";
import { GridComponent, LegendComponent, MarkLineComponent, TooltipComponent, VisualMapComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useEffect, useRef } from "react";

echarts.use([BarChart, LineChart, PieChart, ScatterChart, MapChart, GridComponent, TooltipComponent, LegendComponent, MarkLineComponent, VisualMapComponent, CanvasRenderer]);

export { echarts };

export function EChart({
  option,
  onClick,
  className,
  ariaLabel,
}: {
  option: echarts.EChartsCoreOption;
  onClick?: (params: any) => void;
  className?: string;
  ariaLabel: string;
}) {
  const el = useRef<HTMLDivElement>(null);
  const chart = useRef<echarts.ECharts | null>(null);
  const clickRef = useRef(onClick);
  clickRef.current = onClick;

  useEffect(() => {
    if (!el.current) return;
    const c = echarts.init(el.current, undefined, { renderer: "canvas" });
    chart.current = c;
    c.on("click", (p) => clickRef.current?.(p));
    const ro = new ResizeObserver(() => c.resize({ animation: { duration: 0 } }));
    ro.observe(el.current);
    return () => {
      ro.disconnect();
      c.dispose();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    chart.current?.setOption({ animationDuration: 300, animationDurationUpdate: 250, ...option }, { notMerge: true });
    if (chart.current) chart.current.getZr().setCursorStyle(onClick ? "pointer" : "default");
  }, [option, onClick]);

  return <div ref={el} role="img" aria-label={ariaLabel} className={className ?? "h-full w-full"} />;
}

import { useEffect, useRef, useState } from 'react';

/**
 * 數字滾動動畫 hook：當 value 變動時，從前值平滑過渡到新值。
 * @param value 目標數值
 * @param duration 動畫時長（ms），預設 600
 * @returns 目前顯示的數值（動畫中會逐步逼近 value）
 */
export function useCountUp(value: number | null | undefined, duration = 600): number {
  const [display, setDisplay] = useState<number>(value ?? 0);
  const fromRef = useRef<number>(value ?? 0);
  const rafRef = useRef<number | null>(null);
  const startRef = useRef<number>(0);

  useEffect(() => {
    if (value == null || Number.isNaN(value)) return;
    const from = fromRef.current;
    const to = value;
    if (from === to || window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) {
      fromRef.current = to;
      setDisplay(to);
      return;
    }

    startRef.current = performance.now();

    const tick = (now: number) => {
      const elapsed = now - startRef.current;
      const t = Math.min(elapsed / duration, 1);
      // easeOutCubic
      const eased = 1 - Math.pow(1 - t, 3);
      setDisplay(from + (to - from) * eased);
      if (t < 1) {
        rafRef.current = requestAnimationFrame(tick);
      } else {
        fromRef.current = to;
      }
    };

    rafRef.current = requestAnimationFrame(tick);
    return () => {
      if (rafRef.current) cancelAnimationFrame(rafRef.current);
    };
  }, [value, duration]);

  return display;
}

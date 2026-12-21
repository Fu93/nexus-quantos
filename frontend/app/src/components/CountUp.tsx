import { useCountUp } from '../hooks/useCountUp';

interface CountUpProps {
  /** 目標數值 */
  value: number | null | undefined;
  /** 小數位數，預設 0 */
  decimals?: number;
  /** 是否加千分位逗號，預設 true */
  grouping?: boolean;
  /** 前綴（如 $） */
  prefix?: string;
  /** 後綴（如 %） */
  suffix?: string;
  className?: string;
}

/**
 * 數字滾動動畫元件：數值變動時平滑過渡，支援千分位與前後綴。
 */
export default function CountUp({
  value,
  decimals = 0,
  grouping = true,
  prefix = '',
  suffix = '',
  className,
}: CountUpProps) {
  const display = useCountUp(value ?? 0);

  const formatted =
    value == null
      ? '--'
      : display.toLocaleString('zh-TW', {
          minimumFractionDigits: decimals,
          maximumFractionDigits: decimals,
          useGrouping: grouping,
        });

  return (
    <span className={className}>
      {value == null ? '--' : `${prefix}${formatted}${suffix}`}
    </span>
  );
}

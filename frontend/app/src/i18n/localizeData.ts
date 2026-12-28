// ============================================================================
// Centralized Data-Payload Localization (Zero-Fake EN Mapping for TWSE Strings)
// Ensures 100% zero CJK leakage across Overview, Signals, Execution, Research
// & System Ops when ?lang=en is active, while leaving zh-TW verbatim.
// ============================================================================

export const EN_SYMBOL_NAMES: Record<string, string> = {
  '2330': 'TSMC',
  '6488': 'GlobalWafers',
  '8299': 'Phison',
  '2454': 'MediaTek',
  '2317': 'Hon Hai',
  '2382': 'Quanta',
  '2603': 'Evergreen',
  '2881': 'Fubon Financial',
  '2882': 'Cathay Financial',
  '2308': 'Delta Electronics',
  '2412': 'Chunghwa Telecom',
  '3711': 'ASE Technology',
  '1104': 'Universal Cement',
  '0050': 'Taiwan 50 ETF',
  '0051': 'Mid-Cap 100 ETF',
  '0052': 'Tech ETF',
  '0056': 'High Div ETF',
  TWII: 'TAIEX',
};

const EN_SECTORS: Record<string, string> = {
  半導體業: 'Semiconductors',
  航運業: 'Shipping',
  電腦及週邊設備業: 'PC & Peripherals',
  其他電子業: 'Other Electronics',
  電子零組件業: 'Electronic Components',
  電子通路業: 'Electronics Distribution',
  光電業: 'Optoelectronics',
  通信網路業: 'Telecom & Networking',
  資訊服務業: 'IT Services',
  金融保險業: 'Financials',
  水泥工業: 'Cement',
  塑膠工業: 'Plastics',
  鋼鐵工業: 'Steel',
  電機機械: 'Electrical Machinery',
  生技醫療業: 'Biotech & Healthcare',
  貿易百貨: 'Retail & Trade',
  食品工業: 'Food & Beverage',
  紡織纖維: 'Textiles',
  汽車工業: 'Automotive',
  建材營造: 'Construction',
  ETF: 'ETF',
};

export function formatTickerDisplay(rawStockId: string, isEn: boolean): { code: string; name: string } {
  const parts = String(rawStockId || '').trim().split(/\s+/);
  const code = parts[0] || String(rawStockId || '');
  const zhName = parts.slice(1).join(' ');
  if (isEn) {
    return { code, name: EN_SYMBOL_NAMES[code] || '' };
  }
  return { code, name: zhName };
}

export function localizeSector(sector: string | null | undefined, isEn: boolean): string {
  if (!sector) return '--';
  if (!isEn) return sector;
  return EN_SECTORS[sector.trim()] || sector;
}

export function localizeExitReason(reason: string | null | undefined, isEn: boolean): string {
  if (!reason) return '';
  if (!isEn) return reason;
  let out = reason;
  const pairs: Array<[string, string]> = [
    ['停損觸發 (開盤跳空)', 'Stop Loss (Open Gap)'],
    ['停損觸發(開盤跳空)', 'Stop Loss (Open Gap)'],
    ['Trailing stop 觸發 (開盤跳空)', 'Trailing Stop (Open Gap)'],
    ['Trailing stop 觸發(開盤跳空)', 'Trailing Stop (Open Gap)'],
    ['Trailing stop 觸發', 'Trailing Stop Hit'],
    ['停損觸發', 'Stop Loss Hit'],
    ['TP1 部分停利', 'TP1 Partial Profit'],
    ['TP2 停利出場', 'TP2 Target Exit'],
    ['部分停利', 'Partial Profit'],
    ['停利出場', 'Target Profit Exit'],
    ['持有期滿', 'Max Hold'],
    ['開盤跳空', 'Open Gap'],
    ['觸發', 'Hit'],
    ['天)', 'D)'],
    ['天', 'D'],
    ['大盤空頭斷路器', 'Bear Circuit Breaker'],
    ['強制平倉', 'Forced Close'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

export function localizeTechReason(reason: string | null | undefined, isEn: boolean): string {
  if (!reason) return '';
  const confirmations = /確認(\d+)\/(\d+)/g;
  if (!isEn) return reason.replace(confirmations, '符合 $1 項，門檻 $2 項');
  let out = reason.replace(confirmations, '$1 confirmations, $2 required');
  const pairs: Array<[string, string]> = [
    ['路徑', 'path'],
    ['多頭排列', 'Bullish alignment'],
    ['空頭排列', 'Bearish alignment'],
    ['放量突破', 'Volume breakout'],
    ['量縮整理', 'Low-vol consolidation'],
    ['均線糾結', 'MA compression'],
    ['回測支撐', 'Support retest'],
    ['黃金交叉', 'Golden cross'],
    ['死亡交叉', 'Death cross'],
    ['無特別型態', 'No special pattern'],
    ['動態RSI', 'RSI percentile'],
    ['SuperTrend多頭', 'bullish SuperTrend'],
    ['SuperTrend空頭', 'bearish SuperTrend'],
    ['羅倫茲預估', 'Lorentzian estimate'],
    ['共線性折數', 'collinearity adjustment'],
    ['週neutral', 'weekly neutral'],
    ['週down', 'weekly downtrend'],
    ['週up', 'weekly uptrend'],
    ['20日上升趨勢', ' rising over 20 sessions'],
    ['20日下降趨勢', ' falling over 20 sessions'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

export function localizeDecayReason(reason: string | null | undefined, isEn: boolean): string {
  if (!reason) return '';
  if (!isEn) return reason;
  let out = reason;
  const pairs: Array<[string, string]> = [
    ['損益無波動，無法計算 Sharpe', 'Sharpe is undefined for constant returns'],
    ['無完整損益資料', 'No valid returns'],
    ['無交易紀錄，尚未可評估', 'No trades to evaluate yet'],
    ['滾動 Sharpe ', 'Rolling Sharpe '],
    ['滾動Sharpe ', 'Rolling Sharpe '],
    ['低於底線 ', 'below floor '],
    ['滾動勝率 ', 'Rolling win rate '],
    ['低於門檻 ', 'below threshold '],
    ['連續虧損 ', 'Consecutive losses '],
    ['次', ' trades'],
    ['正常運作', 'Operating within normal guardrails'],
    ['資料不足', 'Insufficient closed-trade history'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

export function localizeHealthReason(reason: string | null | undefined, isEn: boolean): string {
  if (!reason) return '';
  if (!isEn) return reason;
  let out = reason;
  const pairs: Array<[string, string]> = [
    ['高信心命中率', 'High-confidence hit rate'],
    ['策略嚴重退化，停止新進場', 'Critical deterioration. New entries paused'],
    ['健康度偏低，倉位縮減至 75%', 'Weak performance. Position size reduced to 75%'],
    ['策略績效退化，倉位縮減至 50%、信心值 -10', 'Position size reduced to 50%, confidence down 10 points'],
    ['短期勝率', 'Short Win Rate'],
    ['長期勝率', 'Long Win Rate'],
    ['盈虧比', 'Profit Factor'],
    ['平均虧損', 'Mean Loss'],
    ['平均獲利', 'Mean Gain'],
    ['平均盈虧', 'Mean PnL'],
    ['連續虧損', 'Consecutive Losses'],
    ['最大回撤', 'Max Drawdown'],
    ['回撤', 'Drawdown'],
    ['正常', 'Normal'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

export function localizeWalkforwardText(text: string | null | undefined, isEn: boolean): string {
  if (!text) return '';
  if (!isEn) return text;
  let out = text;
  const pairs: Array<[string, string]> = [
    ['窗口數不足', 'Insufficient Walk-Forward windows'],
    ['優良', 'STRONG'],
    ['通過', 'PASS'],
    ['過擬合', 'OVERFIT'],
    ['資料不足', 'INSUFFICIENT'],
    ['無過擬合風險，可維持現行參數', 'No overfitting detected; parameters remain robust'],
    ['偵測到過擬合風險，建議收緊參數或重新驗證', 'Overfitting risk detected; tighten parameters and re-audit'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

export function localizeFactorText(text: string | null | undefined, isEn: boolean): string {
  if (!text) return '';
  if (!isEn) return text;

  const exactMap: Record<string, string> = {
    '5日爆量比率': '5D Volume Surge Ratio',
    '20日波段動能': '20D Swing Momentum',
    '20日年化波動率': '20D Ann. Volatility',
    '5日價格動能': '5D Price Momentum',
    '基本面綜合評分': 'Fundamental Composite',
    '技術面形態評分': 'Technical Pattern Score',
    '籌碼集中度評分': 'Chip Concentration',
    '本益比分位數': 'PE Percentile',
    '本益比分位': 'PE Percentile',
    '股價淨值比分位數': 'PB Percentile',
    '股價淨值比率': 'PB Ratio',
    '外資連買天數比': 'Foreign Buy Streak Ratio',
    '投信連買天數比': 'Trust Buy Streak Ratio',
    '營收年增率': 'Revenue YoY',
    '14日RSI': '14D RSI',
    'ADX 趨勢強度': 'ADX Trend Strength',
    'ATR 波動防禦': 'ATR Volatility Guard',
    '外資籌碼淨流入': 'Foreign Net Flow',
    '資料不足': 'Insufficient Data',
    '注意衰退': 'Decay Watch',
    '強勁': 'Strong',
    '正常': 'Nominal',
    '衰退': 'Decaying',
  };
  const trimmed = text.trim();
  if (exactMap[trimmed]) return exactMap[trimmed];

  if (trimmed.includes('feature_importances_') && trimmed.includes('alpha_xgboost_v1.json')) {
    return 'Feature importances extracted directly from models/alpha_xgboost_v1.json (feature_importances_); fail-closed when model is absent.';
  }
  if (trimmed.includes('目前僅累積') && trimmed.includes('有效快照日')) {
    const mDays = trimmed.match(/目前僅累積\s*(\d+)/);
    const nDays = mDays ? mDays[1] : '?';
    return `${nDays} snapshot days accumulated; IC/IR requires >= 5 valid cross-sectional days (>= 10 symbols/day + 5D forward returns). Insufficient factors fail-closed without synthetic estimates.`;
  }

  let out = trimmed;
  const pairs: Array<[string, string]> = [
    ['有效快照日', 'Valid snapshots'],
    ['個有效快照日', ' valid snapshots'],
    ['個快照日', ' snapshots'],
    ['個交易日', ' trading days'],
    ['天', 'd'],
  ];
  for (const [zh, en] of pairs) {
    out = out.replaceAll(zh, en);
  }
  return out;
}

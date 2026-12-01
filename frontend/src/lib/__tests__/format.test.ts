import { describe, expect, it } from 'vitest';
import {
  formatDateTimeInTimeZone,
  formatCadence,
  formatDecimal,
  formatDistanceMeters,
  formatDuration,
  formatHeartRate,
  formatPace,
  formatStrideMeters,
  formatTrainingEffect,
  formatTrainingLoad,
  formatPercent,
  formatTimeZoneLabel,
  resolveTimeZone,
  dateKeyInTimeZone,
  summarizeErrorDetail,
} from '../format';

describe('format 基础格式化', () => {
  it('配速按 mm:ss 展示，未知值为 —', () => {
    expect(formatPace(360)).toBe('6:00');
    expect(formatPace(359.6)).toBe('6:00');
    expect(formatPace(null)).toBe('—');
    expect(formatPace(undefined)).toBe('—');
  });

  it('时长按 h:mm:ss 展示，不把缺失值当 0', () => {
    expect(formatDuration(3600)).toBe('1:00:00');
    expect(formatDuration(0)).toBe('0:00:00');
    expect(formatDuration(null)).toBe('—');
  });

  it('距离从米换算为 km 并保留两位小数（不足补零）', () => {
    expect(formatDistanceMeters(13000)).toBe('13.00');
    expect(formatDistanceMeters(800)).toBe('0.80');
    expect(formatDistanceMeters(1234.5678)).toBe('1.23');
    expect(formatDistanceMeters(null)).toBe('—');
    expect(formatDistanceMeters(Number.NaN)).toBe('—');
  });

  it('数值展示统一十进制四舍五入、补零，且与空值/零值区分', () => {
    expect(formatDecimal(56.841018, 0)).toBe('57');
    expect(formatDecimal(138.6, 0)).toBe('139');
    expect(formatDecimal(2.400000095, 1)).toBe('2.4');
    expect(formatDecimal(2, 1)).toBe('2.0');
    expect(formatDecimal(1.263599975, 2)).toBe('1.26');
    // 恰好一半时十进制四舍五入（half-up）：0.125 → 0.13、2.5 → 3
    expect(formatDecimal(0.125, 2)).toBe('0.13');
    expect(formatDecimal(2.5, 0)).toBe('3');
    expect(formatDecimal(-0.125, 2)).toBe('-0.13');
    // 1.005 的 double 实际是 1.00499999…，按双精度真值舍入为 1.00（不做“假进位”）
    expect(formatDecimal(1.005, 2)).toBe('1.00');
    expect(formatDecimal(1.0049999, 2)).toBe('1.00');
    expect(formatDecimal(0, 2)).toBe('0.00');
    expect(formatDecimal(null, 2)).toBe('—');
    expect(formatDecimal(undefined, 1)).toBe('—');
    expect(formatDecimal(Number.POSITIVE_INFINITY, 1)).toBe('—');
    expect(formatDecimal(1e21, 0)).toBe('—');  // 超出定点可表示范围，不猜测
    expect(formatTrainingLoad(56.841018)).toBe('57');
    expect(formatCadence(138.6)).toBe('139');
    expect(formatTrainingEffect(2.400000095)).toBe('2.4');
    expect(formatStrideMeters(1.263599975)).toBe('1.26');
  });

  it('覆盖率以百分比展示，0 与 null 语义不同', () => {
    expect(formatPercent(0.75)).toBe('75%');
    expect(formatPercent(0)).toBe('0%');
    expect(formatPercent(null)).toBe('—');
  });

  it('心率缺失不显示 0 bpm', () => {
    expect(formatHeartRate(145)).toBe('145');
    expect(formatHeartRate(null)).toBe('—');
  });

  it('按 IANA 时区取日期，而不是浏览器本地时区', () => {
    expect(dateKeyInTimeZone('2026-11-18T16:30:00Z', 'Asia/Tokyo')).toBe('2026-11-19');
    expect(dateKeyInTimeZone('2026-11-18T16:30:00Z', 'America/Los_Angeles')).toBe('2026-11-18');
    expect(dateKeyInTimeZone('not-a-date', 'Asia/Tokyo')).toBeNull();
  });

  it('无时区 DATETIME 按 UTC 解释后再转换用户时区', () => {
    expect(dateKeyInTimeZone('2026-11-18T16:30:00', 'Asia/Tokyo')).toBe('2026-11-19');
  });

  it('固定时间在 UTC 与 Asia/Tokyo 下分别得到正确本地时间', () => {
    expect(formatDateTimeInTimeZone('2026-11-17T21:55:00', 'UTC')).toBe('2026-11-17 21:55');
    expect(formatDateTimeInTimeZone('2026-11-17T21:55:00Z', 'UTC')).toBe('2026-11-17 21:55');
    expect(formatDateTimeInTimeZone('2026-11-17T21:55:00', 'Asia/Tokyo')).toBe('2026-11-18 06:55');
    expect(formatDateTimeInTimeZone('2026-11-17T21:55:00Z', 'Asia/Tokyo')).toBe('2026-11-18 06:55');
  });

  it('跨本地日期边界时不出现日期错位', () => {
    expect(formatDateTimeInTimeZone('2026-11-18T16:30:00Z', 'Asia/Tokyo')).toBe('2026-11-19 01:30');
    expect(dateKeyInTimeZone('2026-11-18T16:30:00Z', 'Asia/Tokyo')).toBe('2026-11-19');
  });

  it('显式时区偏移按真实瞬间转换，而不是按字符串截断', () => {
    expect(formatDateTimeInTimeZone('2026-11-18T05:55:00+08:00', 'Asia/Tokyo')).toBe('2026-11-18 06:55');
    expect(formatDateTimeInTimeZone('2026-11-18T05:55:00+08:00', 'UTC')).toBe('2026-11-17 21:55');
  });

  it('缺失或非法时区明确回退 UTC，且标签可识别', () => {
    expect(resolveTimeZone('Asia/Tokyo')).toEqual({ timeZone: 'Asia/Tokyo', fallback: false });
    expect(resolveTimeZone('')).toEqual({ timeZone: 'UTC', fallback: true });
    expect(resolveTimeZone(undefined)).toEqual({ timeZone: 'UTC', fallback: true });
    expect(resolveTimeZone('Not/AZone')).toEqual({ timeZone: 'UTC', fallback: true });
    expect(formatTimeZoneLabel(resolveTimeZone('Not/AZone'))).toBe('UTC（回退）');
    expect(formatDateTimeInTimeZone('2026-11-17T21:55:00', 'Not/AZone')).toBe('2026-11-17 21:55');
    expect(formatDateTimeInTimeZone('2026-11-17T21:55:00', '')).toBe('2026-11-17 21:55');
    expect(dateKeyInTimeZone('2026-11-17T21:55:00', 'Not/AZone')).toBeNull();
  });

  it('非法时间值不崩溃，显示缺失值', () => {
    expect(formatDateTimeInTimeZone('not-a-date', 'Asia/Tokyo')).toBe('—');
    expect(formatDateTimeInTimeZone(null, 'Asia/Tokyo')).toBe('—');
  });

  it('把 FastAPI detail 收敛为可读摘要，不直接暴露原始结构', () => {
    expect(summarizeErrorDetail([
      { loc: ['path', 'activity_id'], msg: 'Input should be a valid integer' },
    ])).toBe('Input should be a valid integer');
    expect(summarizeErrorDetail({ message: '未实现' })).toBe('未实现');
    expect(summarizeErrorDetail({ internal: 'traceback' })).toBe('');
    expect(summarizeErrorDetail(null)).toBe('');
  });
});

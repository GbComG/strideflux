import { getLocale } from '../../i18n';

/** 后端桶键 → 界面短标签：2026-W45 → W45；2026-11 → 月份简称（随语言）；2026-11-02 → 11/02。 */
export function bucketText(bucket: string): string {
  const week = /^(\d{4})-W(\d{1,2})$/.exec(bucket);
  if (week) return `W${week[2]}`;
  const day = /^(\d{4})-(\d{2})-(\d{2})$/.exec(bucket);
  if (day) return `${day[2]}/${day[3]}`;
  const month = /^(\d{4})-(\d{2})$/.exec(bucket);
  if (month) {
    // 月份简称按当前语言格式化（zh-CN → 11月，en-US → Nov）；固定 UTC，避免受浏览器时区影响。
    return new Intl.DateTimeFormat(getLocale(), { month: 'short', timeZone: 'UTC' }).format(
      new Date(Date.UTC(2000, Number(month[2]) - 1, 1)),
    );
  }
  return bucket;
}

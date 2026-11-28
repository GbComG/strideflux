/**
 * 导入映射模板（P2-T1）：保存在**本机浏览器**，键 `runnerdata.importTemplates.v1`。
 *
 * 为什么不在服务端：当前契约没有模板端点、数据库也没有模板表；
 * 擅自加表/加端点会破坏"不改契约"的红线。T3 可改用 imported_files 的 mapping_json 历史，
 * 或经用户批准后新增模板存储。限制已在数据管理页明文标注。
 */
import type { CanonicalFieldKey, DistanceUnit } from '../../api/data';

export interface ImportTemplateMapping {
  fields: Partial<Record<CanonicalFieldKey, string>>;
  distanceUnit?: DistanceUnit;
}

export interface ImportTemplate {
  name: string;
  /** 表头签名：表头排序后 join('|')，用于判断"这个模板适用于当前文件" */
  signature: string;
  mapping: ImportTemplateMapping;
  createdAt: string;
}

const STORAGE_KEY = 'runnerdata.importTemplates.v1';

export function signatureOf(headers: string[]): string {
  return [...headers].sort().join('|');
}

function safeParse(raw: string | null): ImportTemplate[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(
      (item): item is ImportTemplate =>
        typeof item === 'object' &&
        item !== null &&
        typeof (item as ImportTemplate).name === 'string' &&
        typeof (item as ImportTemplate).signature === 'string' &&
        typeof (item as ImportTemplate).mapping === 'object',
    );
  } catch {
    return [];
  }
}

export function loadTemplates(): ImportTemplate[] {
  if (typeof window === 'undefined') return [];
  try {
    return safeParse(window.localStorage.getItem(STORAGE_KEY));
  } catch {
    return [];
  }
}

function persist(templates: ImportTemplate[]): boolean {
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(templates));
    return true;
  } catch {
    return false; // 隐私模式/配额满：调用方需提示"未能保存"
  }
}

/** 保存模板；同名覆盖。返回是否写入成功（失败不抛异常，交给界面提示） */
export function saveTemplate(name: string, headers: string[], mapping: ImportTemplateMapping): boolean {
  const trimmed = name.trim();
  if (!trimmed) return false;
  const templates = loadTemplates().filter((item) => item.name !== trimmed);
  templates.push({
    name: trimmed,
    signature: signatureOf(headers),
    mapping,
    createdAt: new Date().toISOString(),
  });
  return persist(templates);
}

export function deleteTemplate(name: string): boolean {
  return persist(loadTemplates().filter((item) => item.name !== name));
}



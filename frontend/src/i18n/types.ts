/** 由 zh-CN 资源推导的消息结构：en-US 必须逐键覆盖，缺键在 tsc 阶段报错。 */
import type zhCN from './locales/zh-CN';

type DeepString<T> = { [K in keyof T]: T[K] extends string ? string : DeepString<T[K]> };

export type Messages = DeepString<typeof zhCN>;

type Paths<T> = {
  [K in keyof T & string]: T[K] extends string ? K : `${K}.${Paths<T[K]>}`;
}[keyof T & string];

/** 全部合法 key 的字面量联合：拼错即类型错误。 */
export type MessageKey = Paths<Messages>;

export type MessageParams = Record<string, string | number | null | undefined>;

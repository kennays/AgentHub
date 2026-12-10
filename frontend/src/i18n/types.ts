import type { zhCN } from "./locales/zh-CN";

export type LocaleId = "zh-CN" | "en-US" | "zh-TW" | "ja-JP" | "ko-KR";

export interface LocaleMeta {
  id: LocaleId;
  nativeName: string;
  shortBadge: string;
  htmlLang: string;
}

export const SUPPORTED_LOCALES: LocaleMeta[] = [
  { id: "zh-CN", nativeName: "简体中文", shortBadge: "简", htmlLang: "zh-CN" },
  { id: "en-US", nativeName: "English", shortBadge: "EN", htmlLang: "en-US" },
  { id: "zh-TW", nativeName: "繁體中文", shortBadge: "繁", htmlLang: "zh-TW" },
  { id: "ja-JP", nativeName: "日本語", shortBadge: "日", htmlLang: "ja-JP" },
  { id: "ko-KR", nativeName: "한국어", shortBadge: "한", htmlLang: "ko-KR" },
];

type DeepStringify<T> = {
  [K in keyof T]: T[K] extends string ? string : DeepStringify<T[K]>;
};

export type TranslationSchema = DeepStringify<typeof zhCN>;

import type { Source } from '../api/types'

/** Человеческие названия площадок — общие для формы на главной и экрана
 * запущенного розыгрыша (/giveaway/:id). */
export const SOURCE_LABELS: Record<Source, string> = {
  instagram: 'Instagram',
  instagram_tags: 'Instagram (отметки)',
  vk: 'VK',
  telegram: 'Telegram',
  import: 'Импорт файла',
}

export const SOURCES: { value: Source; label: string }[] = (
  Object.keys(SOURCE_LABELS) as Source[]
).map((value) => ({ value, label: SOURCE_LABELS[value] }))

export function sourceLabel(source: Source | string): string {
  return SOURCE_LABELS[source as Source] ?? source
}

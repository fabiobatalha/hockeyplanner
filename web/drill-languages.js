import { gettext, locale } from './i18n.js'

export const languages = { fr: gettext('French'), en: gettext('English') }
export const preferredLanguage = locale.startsWith('fr') ? 'fr' : 'en'

export function inLanguage(drill, code) {
  if (!drill.translations) return drill
  const text = drill.translations[code] ?? drill.translations[drill.original_language]
  return { ...drill, description: '', ...text }
}

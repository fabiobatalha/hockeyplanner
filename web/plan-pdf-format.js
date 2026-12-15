import { preferredLanguage } from './drill-languages.js'

export function choosePlanPdfFormat() {
  const language = document.getElementById('pdf-language')
  const viewer = document.getElementById('plan-viewer')
  language.value = viewer?.open ? document.getElementById('viewer-language').value : preferredLanguage
  const dialog = document.getElementById('plan-pdf-format')
  const parent = dialog.parentNode
  const fullscreen = document.fullscreenElement
  if (fullscreen && !fullscreen.contains(dialog)) fullscreen.append(dialog)
  dialog.returnValue = ''
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      if (dialog.parentNode !== parent) parent.append(dialog)
      const format = dialog.returnValue
      resolve(format === 'standard' || format === 'compact' ? { compact: format === 'compact', language: language.value } : null)
    }, { once: true })
    dialog.showModal()
  })
}

export function choosePlanPdfFormat() {
  const dialog = document.getElementById('plan-pdf-format')
  const parent = dialog.parentNode
  const fullscreen = document.fullscreenElement
  if (fullscreen && !fullscreen.contains(dialog)) fullscreen.append(dialog)
  dialog.returnValue = ''
  return new Promise(resolve => {
    dialog.addEventListener('close', () => {
      if (dialog.parentNode !== parent) parent.append(dialog)
      const format = dialog.returnValue
      resolve(format === 'standard' || format === 'compact' ? format : null)
    }, { once: true })
    dialog.showModal()
  })
}

import { gettext } from './i18n.js'
import { navigateWithMessage, showActionMessage } from './action-message.js'
import { currentPresentedDrill, presentPlan } from './plan-viewer.js'
import { activityThumbnail } from './drawing.js'
import { exportActivity, exportTrainingPlan } from './export.js'
import { choosePlanPdfFormat } from './plan-pdf-format.js'
import { claimPlanLink, copyPlatformDrill } from './library.js'
import { newRecordId } from './record-id.js'
import { renderMarkdown } from './markdown.js'
import { appUrl } from './urls.js'

const get = id => document.getElementById(id)
const preview = get('shared-preview')
const { plan, token, platform, platformSource, author, start_index: startIndex = 0 } = JSON.parse(preview.textContent)
const activities = author ? plan.activities.map(drill => ({ ...drill, platformAuthor: author })) : plan.activities
const accept = get('accept-plan-link')
const print = get('print-plan-link')

document.querySelectorAll('.plan-preview-drill').forEach((row, index) => {
  const drill = plan.activities[index]
  row.prepend(activityThumbnail(drill))
  const description = row.querySelector('.formatted-description')
  if (description) renderMarkdown(drill.description, description)
})

accept?.addEventListener('click', async () => {
  accept.disabled = true
  try {
    await claimPlanLink(token)
    navigateWithMessage(appUrl('plans'), gettext('Shared plan added to Shared with me.'))
  } catch (error) {
    showActionMessage(error.message)
    accept.disabled = false
  }
})

get('fullscreen-plan-link').addEventListener('click', () => {
  presentPlan(plan.name, activities, { startIndex })
})

async function printPdf(button, drill) {
  const format = drill ? 'standard' : await choosePlanPdfFormat()
  if (!format) return
  button.disabled = true
  try {
    if (drill) await exportActivity(drill, 'pdf', token, { platform, author })
    else await exportTrainingPlan(plan.name, plan.activities, token, { compact: format === 'compact' })
  } catch {
    showActionMessage(gettext('Could not generate the PDF.'))
  } finally {
    button.disabled = false
  }
}

print?.addEventListener('click', () => printPdf(print))
const viewerPlanPrint = get('print-viewer-plan')
viewerPlanPrint?.addEventListener('click', () => printPdf(viewerPlanPrint))

const activeDrill = () => currentPresentedDrill() ?? activities[startIndex]
for (const button of document.querySelectorAll('[data-preview-pdf]')) {
  button.addEventListener('click', () => printPdf(button, activeDrill()))
}
for (const button of document.querySelectorAll('[data-preview-png]')) {
  button.addEventListener('click', async () => {
    button.disabled = true
    try {
      await exportActivity(activeDrill(), 'png', undefined, { author })
    } catch {
      showActionMessage(gettext('Could not generate the PNG file.'))
    } finally {
      button.disabled = false
    }
  })
}
const copyButtons = document.querySelectorAll('[data-preview-copy]')
if (copyButtons.length) {
  const copyId = newRecordId()
  for (const button of copyButtons) {
    button.addEventListener('click', async () => {
      copyButtons.forEach(control => { control.disabled = true })
      try {
        await copyPlatformDrill(platformSource, copyId)
        showActionMessage(gettext('Drill copied to your library.'))
      } catch (error) {
        const { showPlanLimit } = await import('./plan-limit.js')
        if (!showPlanLimit(error)) showActionMessage(error.message)
      } finally {
        copyButtons.forEach(control => { control.disabled = false })
      }
    })
  }
}

presentPlan(plan.name, activities, { startIndex, auto: true })

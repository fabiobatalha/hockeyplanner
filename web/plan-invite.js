import { gettext } from './i18n.js'
import { navigateWithMessage, showActionMessage } from './action-message.js'
import { currentPresentedDrill, presentPlan } from './plan-viewer.js'
import { activityThumbnail } from './drawing.js'
import { exportActivity, exportTrainingPlan } from './export.js'
import { choosePlanPdfFormat } from './plan-pdf-format.js'
import { claimPlanLink } from './library.js'
import { renderMarkdown } from './markdown.js'
import { appUrl } from './urls.js'

const get = id => document.getElementById(id)
const preview = get('shared-preview')
const { plan, token, platform, standalone, author, start_index: startIndex = 0 } = JSON.parse(preview.textContent)
const printDrill = preview.dataset.printDrill === 'true'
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
  const activities = author ? plan.activities.map(drill => ({ ...drill, platformAuthor: author })) : plan.activities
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

print.addEventListener('click', () => printPdf(print, printDrill || standalone ? plan.activities[startIndex] : null))
const viewerPlanPrint = get('print-viewer-plan')
viewerPlanPrint?.addEventListener('click', () => printPdf(viewerPlanPrint))

const viewerPrint = get('print-viewer-drill')
viewerPrint?.addEventListener('click', () => {
  printPdf(viewerPrint, currentPresentedDrill())
})

presentPlan(plan.name, plan.activities, { startIndex, auto: true })

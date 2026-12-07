import { confirmAction, showActionMessage } from './action-message.js'
import { activityThumbnail } from './drawing.js'
import { request } from './http.js'
import { gettext } from './i18n.js'
import { renderMarkdown } from './markdown.js'

const submissions = JSON.parse(document.getElementById('drill-submissions').textContent)
const cards = document.querySelectorAll('.admin-drill-submission')
let remaining = cards.length

for (const card of cards) {
  const { ownerId, revision, drill } = submissions[Number(card.dataset.submissionIndex)]
  card.querySelector('.plan-preview-drill').prepend(activityThumbnail(drill))
  renderMarkdown(drill.description, card.querySelector('.formatted-description'))
  const buttons = card.querySelectorAll('button[data-review]')
  for (const button of buttons) {
    button.disabled = false
    button.addEventListener('click', async () => {
      const approve = button.dataset.review === 'approve'
      if (!await confirmAction(approve ? gettext('Publish this drill in the public library?')
        : gettext('Decline this drill submission?'), button.textContent)) return
      buttons.forEach(control => { control.disabled = true })
      try {
        await request('admin/platform-drills/' + ownerId + '/' + drill.id + '/review', 'POST', { revision, approve })
        card.remove()
        if (--remaining === 0) document.getElementById('empty-submissions').hidden = false
        showActionMessage(approve ? gettext('Drill published to the platform.') : gettext('Drill submission declined.'))
      } catch (error) {
        showActionMessage(error.message)
        buttons.forEach(control => { control.disabled = false })
      }
    })
  }
}

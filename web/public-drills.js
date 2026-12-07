import { showActionMessage } from './action-message.js'
import { activityThumbnail } from './drawing.js'
import { exportActivity } from './export.js'
import { gettext } from './i18n.js'
import { setupDrillFilters } from './drill-filters.js'

const entries = JSON.parse(document.getElementById('public-drill-data').textContent)
const cards = [...document.querySelectorAll('.public-drill')]
if (cards.length) {
  const empty = document.getElementById('public-filter-empty')
  const platformLabel = gettext('Platform Drill')
  const filters = setupDrillFilters(refresh)
  function refresh() {
    const { active, matches } = filters.criteria()
    let visible = 0
    for (const card of cards) {
      const { drill } = entries[Number(card.dataset.drillIndex)]
      card.hidden = !matches(drill, 'platform', platformLabel)
      if (!card.hidden) visible++
    }
    empty.hidden = visible > 0
    filters.report(active, visible, cards.length)
  }
  filters.enable()
  refresh()
}

for (const card of cards) {
  const { drill, token, author } = entries[Number(card.dataset.drillIndex)]
  card.prepend(activityThumbnail(drill))
  const button = card.querySelector('.public-drill-print')
  button.hidden = false
  button.addEventListener('click', async () => {
    button.disabled = true
    try {
      await exportActivity(drill, 'pdf', token, { platform: true, author })
    } catch {
      showActionMessage(gettext('Could not generate the PDF.'))
    } finally {
      button.disabled = false
    }
  })
}

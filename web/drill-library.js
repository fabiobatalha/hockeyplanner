import { gettext } from './i18n.js'
import { confirmAction, showActionMessage } from './action-message.js'
import { activityThumbnail } from './drawing.js'
import { copyPlatformDrill, deleteRecord, drillShareLink, platformDrillLink, readLibrary } from './library.js'
import { exportActivity } from './export.js'
import { newRecordId } from './record-id.js'
import { showPlanLimit } from './plan-limit.js'
import { currentPresentedDrill, presentPlan } from './plan-viewer.js'
import { markdownText, renderMarkdown } from './markdown.js'
import { prepareLibrary } from './library-onboarding.js'
import { appUrl } from './urls.js'
import { setupDrillFilters } from './drill-filters.js'
import { request } from './http.js'

const get = id => document.getElementById(id)
const filters = setupDrillFilters(refreshLibrary)
const search = get('library-search')
const list = get('activity-list')
const status = get('library-status')
const layoutNames = { half: gettext('Half rink'), quarter: gettext('Quarter rink') }
const drillType = entry => entry.sharedBy ? 'shared' : entry.platformSource ? 'platform' : 'personal'
const typeLabels = { shared: gettext('Shared with me'), personal: gettext('Personal Drill'), platform: gettext('Platform Drill') }
const freePdf = document.body.hasAttribute('data-free-pdf')
const canEditPublished = get('library-page').hasAttribute('data-edit-published')
const canUnpublish = ['admin', 'editorial'].includes(get('library-page').dataset.accountRole)
let activities = []
let platforms = []
let received = []

function drillDescription(source) {
  const description = document.createElement('div')
  description.className = 'formatted-description'
  renderMarkdown(source, description)
  const excerpt = markdownText(source).replace(/\s+/g, ' ').trim()
  if (excerpt.length <= 140 && description.children.length <= 2) return description

  const preview = document.createElement('details')
  preview.className = 'library-description'
  const toggle = document.createElement('summary')
  const snippet = document.createElement('span')
  snippet.className = 'library-description-snippet'
  snippet.textContent = excerpt.length > 140 ? excerpt.slice(0, 140).replace(/\s+\S*$/, '') + '…' : excerpt
  const show = document.createElement('span')
  show.className = 'library-description-show'
  show.textContent = gettext('Show description')
  const hide = document.createElement('span')
  hide.className = 'library-description-hide'
  hide.textContent = gettext('Hide description')
  toggle.append(snippet, show, hide)
  preview.append(toggle, description)
  return preview
}

async function downloadDrill(button, entry, format) {
  button.disabled = true
  try {
    let token
    if (format === 'pdf') {
      if (entry.platformSource) token = (await platformDrillLink(entry.platformSource)).token
      else if (freePdf && !entry.sharedBy) token = (await drillShareLink(entry.id, 'PUT')).token
    }
    await exportActivity(entry, format, token)
  } catch {
    showActionMessage(format === 'pdf' ? gettext('Could not generate the PDF.')
      : gettext('Could not generate the PNG file.'))
  } finally {
    button.disabled = false
  }
}

for (const format of ['pdf', 'png']) {
  const button = document.querySelector(`[data-preview-${format}]`)
  button.addEventListener('click', () => {
    const drill = currentPresentedDrill()
    if (drill) downloadDrill(button, drill, format)
  })
}

function pdfButton(entry) {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = 'PDF'
  button.setAttribute('aria-label', gettext('Download %(format)s for %(title)s', { format: 'PDF', title: entry.title }))
  button.addEventListener('click', () => downloadDrill(button, entry, 'pdf'))
  return button
}

function setTrashIcon(button, label) {
  button.className = 'danger-outline'
  button.title = label
  button.setAttribute('aria-label', label)
  const icon = document.createElement('span')
  icon.className = 'drill-trash-icon'
  icon.setAttribute('aria-hidden', 'true')
  button.replaceChildren(icon)
}

function platformAction(label, handler) {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = label
  button.addEventListener('click', async () => {
    button.disabled = true
    try {
      await handler()
    } catch (error) {
      if (!showPlanLimit(error)) showActionMessage(error.message)
    } finally {
      button.disabled = false
    }
  })
  return button
}

async function refreshRecords() {
  const [data, incoming] = await Promise.all([readLibrary(), request('shared-drills')])
  received = incoming.drills.map(({ owner_id, owner, drill }) => ({ ...drill, sharedBy: owner, ownerId: owner_id }))
  activities = data.drills
  platforms = data.platform_drills ?? []
  refreshLibrary()
}

function refreshLibrary() {
  const { active, matches } = filters.criteria()
  const allDrills = [...activities, ...received, ...platforms]
  get('activity-count').textContent = allDrills.length
  const visibleDrills = allDrills.filter(entry => {
    const entryType = drillType(entry)
    return matches(entry, entryType, typeLabels[entryType])
  })
  filters.report(active, visibleDrills.length, allDrills.length)
  if (!visibleDrills.length) {
    const empty = document.createElement('p')
    empty.className = 'card library-empty'
    empty.textContent = active ? gettext('No drills match your filters.') : gettext('Drills you save will appear here.')
    list.replaceChildren(empty)
    return
  }
  const cards = document.createDocumentFragment()
  for (const entry of visibleDrills) {
    const row = document.createElement('article')
    row.className = 'card activity'
    const details = document.createElement('div')
    details.className = 'activity-details'
    const heading = document.createElement('h2')
    heading.textContent = entry.title
    const layout = document.createElement('p')
    layout.className = 'library-rink-layout'
    layout.textContent = layoutNames[entry.layout] ?? gettext('Full rink')
    const platform = entry.platformSource
    const own = !platform && !entry.sharedBy
    const badges = document.createElement('div')
    badges.className = 'drill-card-badges'
    const badge = document.createElement('span')
    badge.classList.add('drill-type-label', drillType(entry))
    badge.textContent = typeLabels[drillType(entry)]
    badges.append(badge)
    if (entry.min_level != null && entry.max_level != null) {
      const level = document.createElement('span')
      level.className = 'drill-level-badge'
      const minimum = gettext('U%(level)s', { level: entry.min_level })
      const maximum = gettext('U%(level)s', { level: entry.max_level })
      level.textContent = entry.min_level === entry.max_level ? minimum : minimum + ' – ' + maximum
      badges.append(level)
    }
    details.append(badges, heading, layout)
    if (entry.sharedBy) {
      const sender = document.createElement('p')
      sender.textContent = gettext('Shared by %(username)s', { username: entry.sharedBy })
      details.append(sender)
    }
    if (entry.platformAuthor) {
      const author = document.createElement('p')
      author.className = 'library-rink-layout'
      author.textContent = gettext('Original author: %(username)s', { username: entry.platformAuthor })
      details.append(author)
    }
    if (entry.description?.trim()) details.append(drillDescription(entry.description))
    const actions = document.createElement('div')
    actions.className = 'actions'
    const open = document.createElement('a')
    open.className = 'button-link primary'
    open.textContent = gettext('Open in Editor')
    open.setAttribute('aria-label', gettext('Open %(title)s in the editor', { title: entry.title }))
    open.href = appUrl('editor/' + entry.id)
    const remove = document.createElement('button')
    remove.type = 'button'
    setTrashIcon(remove, gettext('Delete %(title)s', { title: entry.title }))
    remove.addEventListener('click', async () => {
      if (!await confirmAction(gettext('Delete “%(title)s” from the library?', { title: entry.title }), gettext('Delete drill'), true)) return
      remove.disabled = true
      try {
        await deleteRecord('drills', entry.id)
      } catch {
        showActionMessage(gettext('Could not delete the drill.'))
        remove.disabled = false
        return
      }
      activities = activities.filter(record => record.id !== entry.id)
      refreshLibrary()
      search.focus()
    })
    if (!platform) {
      const preview = document.createElement('button')
      preview.type = 'button'
      preview.textContent = gettext('Preview')
      preview.setAttribute('aria-label', gettext('Preview %(title)s', { title: entry.title }))
      preview.addEventListener('click', () => presentPlan(entry.title, [entry], { auto: true }))
      if (own) {
        actions.append(open, preview, pdfButton(entry), remove)
      } else {
        const report = document.createElement('a')
        report.className = 'button-link'
        report.textContent = gettext('Report this content')
        report.href = appUrl('report-content#' + new URLSearchParams({ owner: entry.ownerId, drill: entry.id }))
        const leave = platformAction(gettext('Remove'), async () => {
          if (!await confirmAction(gettext('Remove this shared drill from your library?'), gettext('Remove'), true)) return
          await request('shared-drills/' + entry.ownerId + '/' + entry.id, 'DELETE')
          received = received.filter(drill => drill !== entry)
          refreshLibrary()
        })
        actions.append(preview, report, leave)
      }
    } else {
      if (canEditPublished) {
        open.href = appUrl('admin/published-drills/' + platform.ownerId + '/' + platform.drillId + '/edit')
        actions.classList.add('platform-admin-actions')
        open.textContent = gettext('Edit')
        actions.append(open)
      }
      const copyId = newRecordId()
      const copy = platformAction(gettext('Copy'), async () => {
        await copyPlatformDrill(platform, copyId)
        await refreshRecords()
        search.focus()
        showActionMessage(gettext('Drill copied to your library.'))
      })
      copy.className = 'primary'
      copy.setAttribute('aria-label', gettext('Copy %(title)s', { title: entry.title }))
      actions.append(copy)
      const preview = platformAction(gettext('Preview'), async () => {
        const { token } = await platformDrillLink(platform)
        const url = appUrl('share/' + token + '/drill/' + platform.drillId)
        url.searchParams.set('from_library', 'account')
        location.assign(url)
      })
      preview.setAttribute('aria-label', gettext('Preview %(title)s', { title: entry.title }))
      actions.append(preview, pdfButton(entry))
      if (canUnpublish) {
        const label = gettext('Unpublish drill')
        const unpublish = platformAction(label, async () => {
          if (!await confirmAction(gettext('Remove this drill from the platform library and disable its platform share link?'),
            label, true)) return
          await request('admin/platform-drills/' + platform.ownerId + '/' + platform.drillId, 'DELETE')
          platforms = platforms.filter(record =>
            record.platformSource.ownerId !== platform.ownerId || record.platformSource.drillId !== platform.drillId)
          refreshLibrary()
          search.focus()
          showActionMessage(gettext('Drill unpublished.'))
        })
        setTrashIcon(unpublish, label)
        actions.append(unpublish)
      }
    }
    row.append(activityThumbnail(entry), details, actions)
    cards.append(row)
  }
  list.replaceChildren(cards)
}

try {
  await prepareLibrary()
  await refreshRecords()
  filters.enable()
} catch {
  status.textContent = gettext('Could not load the drill library. Reload the page to try again.')
} finally {
  list.setAttribute('aria-busy', 'false')
}

import { request } from './http.js'
import { gettext as t } from './i18n.js'
import { appUrl } from './urls.js'
import { showActionMessage } from './action-message.js'

const bell = document.querySelector('#inbox-bell')
const panel = document.querySelector('#inbox-panel')
const recent = document.querySelector('#inbox-recent')
const banner = document.querySelector('#inbox-alert')
const filters = document.querySelector('#inbox-filter')
const list = document.querySelector('#inbox-list')
const paging = document.querySelector('#inbox-pages')
const admin = document.body.dataset.page === 'admin_notifications'
const categories = {
  moderation: t('Moderation'), publication: t('Publication'), sharing: t('Sharing'),
  groups: t('Groups'), subscription: t('Subscription'),
}
const states = {
  none: t('In-app only'), queued: t('Queued'), sending: t('Sending'),
  sent: t('Sent'), failed: t('Failed'), unknown: t('Delivery uncertain'), skipped: t('Skipped'),
}
const lang = document.documentElement.lang
const relative = new Intl.RelativeTimeFormat(lang, { numeric: 'auto' })
const date = new Intl.DateTimeFormat(lang, { dateStyle: 'medium', timeStyle: 'short' })
const stamp = seconds => date.format(seconds * 1000)
let page = 1
let generation = 0

function ago(seconds) {
  const minutes = Math.max(0, Math.floor((Date.now() / 1000 - seconds) / 60))
  if (minutes < 1) return t('Just now')
  if (minutes < 60) return relative.format(-minutes, 'minute')
  if (minutes < 1440) return relative.format(-Math.floor(minutes / 60), 'hour')
  return relative.format(-Math.floor(minutes / 1440), 'day')
}

function element(tag, text, cls) {
  const node = document.createElement(tag)
  if (text) node.textContent = text
  if (cls) node.className = cls
  return node
}

async function read(id) {
  try {
    await request(id ? 'notifications/' + id + '/read' : 'notifications/read', 'POST')
    refresh()
  } catch (error) {
    showActionMessage(error.message)
  }
}

function card(item, compact) {
  const tracking = admin && !compact
  const row = element('article', '', 'inbox-row')
  row.classList.toggle('is-unread', !item.read)
  row.classList.toggle('is-important', item.important)
  const content = element('div')
  const meta = element('div', '', 'inbox-meta')
  meta.append(element('b', categories[item.category]), element('span', compact ? ago(item.created) : stamp(item.created)))
  content.append(meta, element('strong', (tracking ? item.username + ' · ' : '') + item.title))
  const actions = element('div', '', 'inbox-actions')
  if (tracking) {
    const status = element('span', states[item.mail], 'mail-' + item.mail)
    actions.append(status)
    if (item.canRetry) {
      const retry = element('button', t('Retry email'))
      retry.onclick = async () => {
        retry.disabled = true
        try {
          await request('admin/notifications/' + item.id + '/retry', 'POST')
          refresh()
        } catch (error) {
          retry.disabled = false
          showActionMessage(error.message)
        }
      }
      actions.append(retry)
    }
    const details = [item.read ? t('Read') + ' · ' + stamp(item.read) : t('Unread')]
    if (item.attempts) details.push(t('Attempts') + ' · ' + item.attempts)
    if (item.sent) details.push(t('Sent') + ' · ' + stamp(item.sent))
    if (item.retry && item.attempts) details.push(t('Next attempt') + ' · ' + stamp(item.retry))
    content.append(element('small', details.join('   /   ')))
  } else {
    if (item.message) {
      const message = element('p', item.message)
      message.dir = 'auto'
      content.append(message)
    }
    const label = item.target.startsWith('editor/') ? t('Open drill') : t('View details')
    const link = element('a', label + ' →')
    link.href = appUrl(item.target)
    actions.append(link)
    if (!item.read) {
      const button = element('button', t('Mark as read'))
      button.type = 'button'
      button.onclick = () => read(item.id)
      actions.append(button)
    }
  }
  row.append(content, actions)
  return row
}

function draw(container, items) {
  const compact = container === recent
  const signature = JSON.stringify(items) + (compact ? Math.floor(Date.now() / 60000) : '')
  if (container.signature === signature) return
  container.signature = signature
  container.replaceChildren(...items.map(item => card(item, compact)))
  if (!items.length) container.append(element('p', t('No notifications to display.'), 'inbox-empty'))
}

async function refresh() {
  const current = ++generation
  try {
    const data = await request('notifications?recent=1')
    if (current !== generation) return
    if (bell) {
      const count = bell.querySelector('span')
      count.hidden = !data.unread
      count.textContent = data.unread > 99 ? '99+' : data.unread
      bell.setAttribute('aria-label', t('Notifications') + ' · ' + t('Unread') + ' ' + data.unread)
    }
    document.querySelectorAll('[data-read-all]').forEach(button => { button.hidden = !data.unread })
    draw(recent, data.items)
    banner.hidden = !data.banner
    if (data.banner) {
      banner.querySelector('strong').textContent = data.banner.title
      banner.querySelector('span').textContent = data.banner.message
      banner.querySelector('a').href = appUrl(data.banner.target)
      banner.querySelector('button').onclick = () => read(data.banner.id)
    }
    if (!filters) return
    const params = new URLSearchParams(new FormData(filters))
    params.set('page', page)
    const result = await request((admin ? 'admin/' : '') + 'notifications?' + params)
    if (current !== generation) return
    if (!result.items.length && page > 1) {
      page = 1
      return refresh()
    }
    draw(list, result.items)
    paging.hidden = page === 1 && !result.more
    paging.firstElementChild.disabled = page === 1
    paging.lastElementChild.disabled = !result.more
    paging.querySelector('span').textContent = page
  } catch (error) {
    if (current !== generation) return
    if (error.status === 401) clearInterval(timer)
    for (const container of [recent, list]) {
      if (!container) continue
      container.signature = null
      container.replaceChildren(element('p', t('Could not load notifications.'), 'inbox-empty'))
    }
  }
}

if (filters) {
  function choices(name, all, options) {
    const select = filters.elements[name]
    select.add(new Option(all, ''))
    for (const [key, value] of Object.entries(options)) {
      if (name === 'category' && filters.hasAttribute('data-content-only') && !['moderation', 'publication'].includes(key)) continue
      select.add(new Option(value, key))
    }
  }
  choices('category', t('All categories'), categories)
  choices('status', t('All notifications'), { unread: t('Unread'), read: t('Read') })
  if (admin) choices('mail', t('All delivery statuses'), states)
  let debounce
  filters.onsubmit = event => event.preventDefault()
  filters.oninput = event => {
    clearTimeout(debounce)
    page = 1
    debounce = setTimeout(refresh, event.target.type === 'search' ? 350 : 0)
  }
  paging.firstElementChild.onclick = () => { page--; refresh() }
  paging.lastElementChild.onclick = () => { page++; refresh() }
}

document.querySelectorAll('[data-read-all]').forEach(button => { button.onclick = () => read() })
function placePanel() {
  if (!bell || !panel.matches(':popover-open')) return
  const rect = bell.getBoundingClientRect()
  const left = Math.max(10, Math.min(innerWidth - panel.offsetWidth - 10, rect.right - panel.offsetWidth / 2))
  panel.style.inset = Math.max(10, rect.bottom + 8) + 'px auto auto ' + left + 'px'
}
panel.addEventListener('toggle', event => {
  if (event.newState === 'open') {
    placePanel()
    refresh()
  }
})
addEventListener('resize', placePanel)
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh() })
const timer = setInterval(() => { if (!document.hidden) refresh() }, 30000)
refresh()

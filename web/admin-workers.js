import { gettext, locale } from './i18n.js'
import { request } from './http.js'

const status = document.getElementById('worker-health-status')
const list = document.getElementById('worker-health-list')
const indicator = document.getElementById('worker-health-indicator')
const dateFormat = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })
const retryFormat = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'medium' })
const statuses = {
  starting: gettext('Starting'),
  healthy: gettext('Healthy'),
  degraded: gettext('Degraded'),
  offline: gettext('Offline'),
}
const statusPriority = ['offline', 'degraded', 'starting', 'healthy']

function showHealthIndicator(state) {
  const label = statuses[state] ?? gettext('Could not load worker status.')
  indicator.dataset.status = state
  indicator.setAttribute('aria-label', label)
  indicator.title = label
}

function workerRow(worker) {
  const row = document.createElement('li')
  const title = document.createElement('h3')
  title.textContent = worker.id === 'subscription-reminders' ? gettext('Subscription reminders') : worker.id === 'drill-review' ? gettext('AI drill review') : worker.id
  const badge = document.createElement('span')
  badge.className = 'worker-health-badge'
  badge.dataset.status = worker.status
  badge.textContent = statuses[worker.status]
  const details = document.createElement('dl')
  for (const [label, value] of [
    [gettext('Last heartbeat'), worker.last_seen],
    [gettext('Last check'), worker.last_check],
    [gettext('Last successful run'), worker.last_success],
    [gettext('Next scheduled run'), worker.next_check],
  ]) {
    const term = document.createElement('dt')
    const metric = document.createElement('div')
    term.textContent = label
    const definition = document.createElement('dd')
    if (value) {
      const time = document.createElement('time')
      time.dateTime = value
      time.textContent = dateFormat.format(new Date(value))
      definition.append(time)
    } else {
      definition.textContent = gettext('Not recorded')
    }
    metric.append(term, definition)
    details.append(metric)
  }
  row.append(title, badge, details)
  if (worker.id === 'drill-review' && worker.enabled === false) {
    badge.textContent = gettext('Paused')
  }
  if (worker.error) {
    const errors = {
      configuration: gettext('AI configuration missing'),
      network: gettext('AI service connection failed'),
      timeout: gettext('AI request timed out'),
      invalid_response: gettext('Incomplete or invalid AI response'),
      http_401: gettext('AI authentication failed'),
      http_403: gettext('AI access denied'),
      http_429: gettext('AI rate limit or quota reached'),
    }
    const status = document.createElement('div')
    status.className = 'worker-incident'
    status.classList.toggle('active', worker.failed_jobs > 0)
    const heading = document.createElement('strong')
    heading.textContent = worker.failed_jobs ? gettext('AI review failed') : gettext('Last AI error · no pending retries')
    const message = document.createElement('p')
    const code = worker.error.startsWith('http_') ? 'HTTP ' + worker.error.slice(5) : ''
    const parts = [errors[worker.error] || gettext('AI service error'), code,
      retryFormat.format(new Date(worker.failed_at)), gettext('Failed attempts') + ' ' + worker.attempts]
    if (worker.failed_jobs) parts.push(gettext('Awaiting retry') + ' ' + worker.failed_jobs)
    if (worker.retry_at) parts.push(gettext('Next retry') + ' ' + retryFormat.format(new Date(worker.retry_at)))
    message.textContent = parts.filter(Boolean).join(' · ')
    status.append(heading, message)
    row.append(status)
  }
  return row
}

async function refreshWorkers() {
  try {
    const { workers } = await request('admin/workers/health')
    const state = statusPriority.find(candidate => workers.some(worker => worker.status === candidate))
    showHealthIndicator(state ?? 'unknown')
    if (list) {
      list.replaceChildren(...workers.map(workerRow))
      status.textContent = ''
    }
  } catch {
    showHealthIndicator('unknown')
    if (list) {
      list.replaceChildren()
      status.textContent = gettext('Could not load worker status.')
    }
  } finally {
    setTimeout(refreshWorkers, 30_000)
  }
}

refreshWorkers()

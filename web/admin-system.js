import { request } from './http.js'
import { gettext, locale } from './i18n.js'

const get = id => document.getElementById(id)
const indicator = get('system-health-indicator')
const message = get('system-health-message')
const grid = document.querySelector('.system-health-grid')
const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })
const milliseconds = new Intl.NumberFormat(locale, { style: 'unit', unit: 'millisecond', maximumFractionDigits: 1 })
const number = new Intl.NumberFormat(locale)
const labels = {
  healthy: gettext('Healthy'),
  degraded: gettext('Degraded'),
  offline: gettext('Offline'),
  unknown: gettext('Not recorded'),
}
const statusPriority = ['offline', 'degraded', 'unknown', 'healthy']

function showIndicator(status, label = labels[status]) {
  indicator.dataset.status = status
  indicator.setAttribute('aria-label', label)
  indicator.title = label
}

function badge(id, status) {
  const element = get(id)
  element.dataset.status = status
  element.textContent = labels[status]
}

async function refreshHealth() {
  try {
    const { database, email } = await request('admin/system/health')
    const states = [database.status, email.status]
    const state = statusPriority.find(candidate => states.includes(candidate))
    showIndicator(state ?? 'unknown')
    if (!grid) return
    badge('database-status', database.status)
    badge('email-status', email.status)
    const missing = gettext('Not recorded')
    get('database-latency').textContent = database.latency_ms == null ? missing : milliseconds.format(database.latency_ms)
    get('email-success').textContent = email.last_success ? date.format(new Date(email.last_success)) : missing
    get('email-failure').textContent = email.last_failure ? date.format(new Date(email.last_failure)) : missing
    get('email-failure-count').textContent = email.failures_24h == null ? missing : number.format(email.failures_24h)
    grid.hidden = false
    message.hidden = true
  } catch {
    const error = gettext('Could not load system health.')
    showIndicator('unknown', error)
    if (!grid) return
    grid.hidden = true
    message.hidden = false
    message.textContent = error
  } finally {
    setTimeout(refreshHealth, 30_000)
  }
}

refreshHealth()

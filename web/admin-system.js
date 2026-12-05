import { request } from './http.js'
import { gettext, locale } from './i18n.js'

const get = id => document.getElementById(id)
const indicator = get('system-health-indicator')
const integrationsIndicator = get('integrations-health-indicator')
const message = get('system-health-message')
const grid = get('system-health-grid')
const integrationsMessage = get('integrations-health-message')
const integrationsGrid = get('integrations-health-grid')
const aiResume = get('ai-health-resume')
const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })
const clock = new Intl.DateTimeFormat(locale, { timeStyle: 'medium' })
const milliseconds = new Intl.NumberFormat(locale, { style: 'unit', unit: 'millisecond', maximumFractionDigits: 1 })
const number = new Intl.NumberFormat(locale)
const labels = {
  healthy: gettext('Healthy'),
  degraded: gettext('Degraded'),
  offline: gettext('Offline'),
  unknown: gettext('Not recorded'),
}
const statusPriority = ['offline', 'degraded', 'unknown', 'healthy']
const integrationStatuses = { available: 'healthy', rate_limit: 'degraded', quota: 'offline', unconfigured: 'unknown' }

function showIndicator(indicator, status, label = labels[status]) {
  indicator.dataset.status = status
  indicator.setAttribute('aria-label', label)
  indicator.title = label
}

function badge(id, status) {
  const element = get(id)
  element.dataset.status = status
  element.textContent = labels[status]
}

function renderAIHealth(generation) {
  const { state, retry_after: delay } = generation
  const health = integrationStatuses[state] ?? 'unknown'
  showIndicator(integrationsIndicator, health)
  badge('ai-health-status', health)
  if (aiResume) aiResume.hidden = state !== 'quota'
  let detail = ''
  if (state === 'quota') detail = gettext('AI generation is paused. Check your OpenAI credits or spending limit.')
  if (state === 'rate_limit') detail = gettext('Generation resumes at %(time)s.', { time: clock.format(Date.now() + delay * 1000) })
  if (state === 'unconfigured') detail = gettext('AI drill generation is not configured.')
  get('ai-health-detail').textContent = detail
}

aiResume?.addEventListener('click', async () => {
  aiResume.disabled = true
  try {
    renderAIHealth(await request('admin/drills/generation-status', 'DELETE'))
  } catch (error) {
    get('ai-health-detail').textContent = error.message
  } finally {
    aiResume.disabled = false
  }
})

async function refreshHealth() {
  try {
    const { database, email, drill_generation: generation } = await request('admin/system/health')
    const states = [database.status, email.status]
    const state = statusPriority.find(candidate => states.includes(candidate))
    showIndicator(indicator, state ?? 'unknown')
    if (integrationsGrid) {
      if (!aiResume?.disabled) renderAIHealth(generation)
      integrationsGrid.hidden = false
      integrationsMessage.hidden = true
    } else {
      showIndicator(integrationsIndicator, integrationStatuses[generation.state] ?? 'unknown')
    }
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
    showIndicator(indicator, 'unknown', error)
    showIndicator(integrationsIndicator, 'unknown', error)
    if (integrationsGrid) {
      integrationsGrid.hidden = true
      integrationsMessage.hidden = false
      integrationsMessage.textContent = error
    }
    if (!grid) return
    grid.hidden = true
    message.hidden = false
    message.textContent = error
  } finally {
    setTimeout(refreshHealth, 30_000)
  }
}

refreshHealth()

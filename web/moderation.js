import { request } from './http.js'
import { confirmAction, navigateWithMessage, showActionMessage } from './action-message.js'
import { gettext, locale } from './i18n.js'
import { activityThumbnail } from './drawing.js'

function showPreview(panel, { drills, name }) {
  panel.replaceChildren()
  if (name) {
    const title = document.createElement("h2")
    title.textContent = name
    panel.append(title)
  }
  for (const drill of drills) {
    panel.append(activityThumbnail(drill))
    const versions = Object.values(drill.translations || {})
    for (const version of versions.length ? versions : [drill]) {
      const heading = document.createElement('h2')
      heading.textContent = version.title
      const description = document.createElement('p')
      description.textContent = version.description
      panel.append(heading, description)
    }
  }
  if (!drills.length) panel.append(gettext('This plan has no drills.'))
}

const settings = document.getElementById('review-settings')
const { enabled, minutes, frequency } = settings.elements
const actions = settings.querySelector('.review-actions')
const custom = document.getElementById('review-custom')
const paused = document.getElementById('review-paused')
const dateFormat = new Intl.DateTimeFormat(locale, { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
for (const time of document.querySelectorAll('.ai-settings time')) {
  if (time.dateTime) time.textContent = dateFormat.format(new Date(time.dateTime))
}
const interval = () => frequency.value === 'custom' ? minutes.valueAsNumber : Number(frequency.value)
const initial = enabled ? interval() : null

const reviewNow = document.getElementById('review-now')
const progress = document.getElementById('review-progress')
const reviewPath = 'admin/moderation/review-now'
const badge = document.querySelector('.review-badge')
const buttonLabel = reviewNow.querySelector('span')
const idleLabel = buttonLabel.textContent
const activeLabels = {
  starting: gettext('Starting review…'),
  queued: gettext('Review queued…'),
  running: gettext('Review in progress…'),
}
let reviewing = false
let serverPaused = reviewNow.dataset.state === 'paused'
let timer
let sequence = 0

function showReviewState(state) {
  reviewing = Boolean(activeLabels[state])
  serverPaused = state === 'paused'
  reviewNow.classList.toggle('review-busy', reviewing)
  badge.classList.toggle('review-busy', reviewing)
  badge.classList.toggle('paused', serverPaused)
  const label = activeLabels[state] || idleLabel
  if (buttonLabel.textContent !== label) buttonLabel.textContent = label
  const badgeLabel = activeLabels[state] || (serverPaused ? gettext('Paused') : gettext('Enabled'))
  if (badge.textContent !== badgeLabel) badge.textContent = badgeLabel
  updateSchedule()
}

function showResults(state) {
  progress.textContent = gettext('Review complete · Checked %(count)s · Pending retries %(failed)s', {
    count: state.checked, failed: state.failed,
  })
  const results = document.createElement('a')
  results.href = '?tab=ai'
  results.textContent = gettext('View AI alerts')
  progress.append(' ', results)
}

function updateStats(state) {
  const stats = document.querySelector('.review-stats')
  if (state.last) {
    stats.hidden = false
    const time = stats.querySelector('time')
    time.dateTime = state.last
    time.textContent = dateFormat.format(new Date(state.last))
    document.getElementById('review-checked').textContent = state.checked
    const failed = document.getElementById('review-failed')
    failed.textContent = state.failed
    failed.classList.toggle('review-error', state.failed > 0)
  }
  const next = document.getElementById('review-next-time')
  next.hidden = !state.next
  if (state.next) {
    const time = next.querySelector('time')
    time.dateTime = state.next
    time.textContent = dateFormat.format(new Date(state.next))
  }
}

async function checkReview(start = false) {
  clearTimeout(timer)
  const current = ++sequence
  if (start) {
    showReviewState('starting')
    progress.textContent = gettext('Starting review…')
  }
  try {
    const state = await request(reviewPath, start ? 'POST' : 'GET')
    if (current !== sequence) return
    const wasBusy = reviewing
    showReviewState(state.state)
    if (state.state === 'done') {
      updateStats(state)
      if (wasBusy) showResults(state)
    } else if (state.state === 'paused') {
      if (wasBusy) progress.textContent = gettext('Resume AI review first.')
    } else {
      const message = state.state === 'running'
        ? gettext('AI review is running in the background. You can leave this page.')
        : gettext('Review requested. Waiting for the worker to start.')
      if (progress.textContent !== message) progress.textContent = message
    }
  } catch (error) {
    if (current !== sequence) return
    if (start) showReviewState('done')
    if (start || reviewing) progress.textContent = error.message
  } finally {
    if (current === sequence && !document.hidden) {
      timer = setTimeout(checkReview, reviewing ? 1500 : 5000)
    }
  }
}

reviewNow.addEventListener('click', () => checkReview(true))
document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(timer)
  else checkReview()
})

function updateSchedule() {
  reviewNow.disabled = reviewing || serverPaused
  if (!enabled) return
  reviewNow.disabled ||= !enabled.defaultChecked || !enabled.checked
  const isCustom = frequency.value === 'custom'
  custom.hidden = !isCustom
  minutes.disabled = !enabled.checked || !isCustom
  settings.querySelector('fieldset').disabled = !enabled.checked
  paused.hidden = enabled.checked
  actions.hidden = enabled.checked === enabled.defaultChecked && (!enabled.checked || interval() === initial)
  document.querySelector('.review-pending').hidden = actions.hidden
  settings.querySelector('.review-note:not(#review-paused)').hidden = !enabled.checked
}

settings.addEventListener('input', updateSchedule)
settings.addEventListener('reset', () => queueMicrotask(updateSchedule))
showReviewState(reviewNow.dataset.state)
checkReview()

settings.addEventListener('submit', async event => {
  event.preventDefault()
  if (!enabled || actions.hidden || settings.dataset.busy) return
  const payload = { enabled: enabled.checked, minutes: enabled.checked ? interval() : initial }
  settings.dataset.busy = '1'
  settings.inert = true
  try {
    await request('admin/moderation/schedule', 'PUT', payload)
    navigateWithMessage(location.href, gettext('Review settings saved.'))
  } catch (error) {
    delete settings.dataset.busy
    settings.inert = false
    showActionMessage(error.message)
  }
})

for (const form of document.querySelectorAll('.moderation-form')) {
  const checkbox = form.elements.inform
  checkbox?.addEventListener('change', () => {
    form.elements.message.closest('label').hidden = !checkbox.checked
    const warn = form.querySelector('button[value="warn"]')
    if (warn) warn.hidden = warn.disabled = !checkbox.checked
  })
  form.addEventListener('submit', async event => {
    event.preventDefault()
    const action = event.submitter?.value
    if (!action || form.dataset.busy) return
    const { owner, kind, item, report, fingerprint } = form.dataset
    const inform = Boolean(form.elements.inform?.checked)
    const message = inform ? form.elements.message.value.trim() : ''
    if (action === 'warn' && !message) {
      form.elements.message.focus()
      showActionMessage(gettext('Enter a message for the author.'))
      return
    }
    const reason = form.elements.reason.value.trim()
    const panel = form.querySelector('.moderation-preview')
    const destructive = ['revoke', 'unshare'].includes(action)
    if (action !== 'inspect') {
      const prompt = action === 'warn'
        ? gettext('Send this message by email and in the app?') + ' ' + message
        : destructive ? gettext('This action is permanent. Existing copies will remain available.')
          : gettext('Confirm this moderation action?')
      if (!await confirmAction(prompt, event.submitter.textContent, destructive)) return
    }
    form.dataset.busy = '1'
    try {
      const result = await request('admin/moderation', 'POST', {
        kind, owner, item, review: form.dataset.review || null, report: report || null, fingerprint: fingerprint || null, action, reason, inform, message,
      })
      if (action === 'inspect') {
        showPreview(panel, result)
      } else {
        navigateWithMessage(location.href, inform && ['warn', 'hold', 'restore', 'unshare', 'revoke'].includes(action)
          ? gettext('Action recorded. Notification created.')
          : gettext('Moderation action recorded.'))
      }
    } catch (error) {
      showActionMessage(error.message)
    } finally {
      delete form.dataset.busy
    }
  })
}

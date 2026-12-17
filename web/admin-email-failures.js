import { request } from './http.js'
import { gettext, locale } from './i18n.js'
import { showActionMessage } from './action-message.js'

const list = document.getElementById('email-failures-list')
const status = document.getElementById('email-failures-status')
const date = new Intl.DateTimeFormat(locale, { dateStyle: 'medium', timeStyle: 'short' })
const kinds = {
  security_report: gettext('New security report'),
  confirmation: gettext('Email confirmation'),
  password_reset: gettext('Password reset'),
  subscription: gettext('Subscription reminders'),
}
const states = {
  retrying: gettext('Retry in progress'),
  expired: gettext('Request expired or unavailable'),
  uncertain: gettext('Delivery uncertain · retry unavailable'),
}
let timer

function entry(email) {
  const row = document.createElement('li')
  const details = document.createElement('div')
  const recipient = document.createElement('strong')
  recipient.textContent = email.address
  const metadata = document.createElement('p')
  metadata.textContent = [kinds[email.kind], date.format(new Date(email.occurred_at)), email.error].join(' · ')
  details.append(recipient, metadata)
  row.append(details)
  if (email.state === 'failed') {
    const retry = document.createElement('button')
    retry.type = 'button'
    retry.textContent = gettext('Retry delivery')
    retry.addEventListener('click', async () => {
      retry.disabled = true
      try {
        await request('admin/email-failures/' + email.id + '/retry', 'POST')
      } catch (error) {
        showActionMessage(error.message)
      } finally {
        await refresh()
      }
    })
    row.append(retry)
  } else {
    const state = document.createElement('span')
    state.className = 'worker-health-badge'
    state.textContent = states[email.state]
    row.append(state)
  }
  return row
}

async function refresh() {
  clearTimeout(timer)
  let delay = 30_000
  try {
    const { emails } = await request('admin/email-failures')
    list.replaceChildren(...emails.map(entry))
    status.textContent = emails.length ? '' : gettext('No failed emails recorded.')
    if (emails.some(email => email.state === 'retrying')) delay = 2_000
  } catch (error) {
    list.replaceChildren()
    status.textContent = error.message
  }
  timer = setTimeout(refresh, delay)
}

refresh()

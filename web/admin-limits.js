import { showActionMessage } from './action-message.js'
import { request } from './http.js'
import { gettext } from './i18n.js'

const form = document.getElementById('admin-limits-form')
const drills = document.getElementById('max-drills')
const plans = document.getElementById('max-plans')
const save = form.querySelector('button')

form.addEventListener('submit', async event => {
  event.preventDefault()
  save.disabled = drills.disabled = plans.disabled = true
  try {
    await request('admin/plan-limits', 'PUT', { drills: drills.valueAsNumber, plans: plans.valueAsNumber })
    showActionMessage(gettext('Free plan limits saved.'))
  } catch (error) {
    showActionMessage(error.message)
  } finally {
    save.disabled = drills.disabled = plans.disabled = false
  }
})

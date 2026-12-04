import { confirmAction, showActionMessage } from './action-message.js'
import { request } from './http.js'
import { gettext } from './i18n.js'

const template = document.getElementById('promotion-fields')
const list = document.getElementById('promotion-list')
const status = document.getElementById('promotion-list-status')

function promotionForm(promotion) {
  const form = template.content.firstElementChild.cloneNode(true)
  const { redeem_until: date, duration_days: duration, max_uses: limit, enabled } = form.elements
  const button = form.querySelector('button')
  button.textContent = promotion ? gettext('Save changes') : gettext('Create code')
  if (promotion) {
    form.querySelector('[data-promotion-code-field]').remove()
    form.querySelector('.promotion-code-help').remove()
    date.value = promotion.redeem_until
    duration.value = promotion.duration_days
    limit.value = promotion.max_uses ?? ''
    enabled.checked = promotion.enabled
    const remove = document.createElement('button')
    remove.type = 'button'
    remove.className = 'danger-outline'
    remove.textContent = gettext('Delete')
    remove.addEventListener('click', async () => {
      const message = gettext('Delete the promotion code “%(code)s”? Existing subscriptions will remain active.', {
        code: promotion.code,
      })
      if (!await confirmAction(message, gettext('Delete'), true)) return
      for (const field of form.elements) field.disabled = true
      try {
        await request('admin/promotions/' + encodeURIComponent(promotion.code), 'DELETE')
        await refreshPromotions()
      } catch (error) {
        showActionMessage(error.message)
      } finally {
        for (const field of form.elements) field.disabled = false
      }
    })
    form.append(remove)
  }
  form.addEventListener('submit', async event => {
    event.preventDefault()
    const values = {
      redeem_until: date.value,
      duration_days: duration.valueAsNumber,
      max_uses: limit.value ? limit.valueAsNumber : null,
      enabled: enabled.checked,
    }
    if (!promotion) values.code = form.elements.code.value.trim() || null
    for (const field of form.elements) field.disabled = true
    try {
      if (promotion) {
        await request('admin/promotions/' + encodeURIComponent(promotion.code), 'PUT', values)
        showActionMessage(gettext('Promotion code updated.'))
      } else {
        const { code } = await request('admin/promotions', 'POST', values)
        form.reset()
        showActionMessage(gettext('Promotion code created: %(code)s', { code }))
      }
      await refreshPromotions()
    } catch (error) {
      showActionMessage(error.message)
    } finally {
      for (const field of form.elements) field.disabled = false
    }
  })
  return form
}

function promotionEntry(promotion) {
  const details = document.createElement('details')
  details.className = 'admin-account'
  const summary = document.createElement('summary')
  summary.className = 'admin-account-summary'
  const code = document.createElement('code')
  code.textContent = promotion.code
  const tags = document.createElement('div')
  tags.className = 'admin-account-tags'
  const uses = document.createElement('span')
  uses.textContent = promotion.max_uses == null
    ? gettext('%(used)d used', { used: promotion.uses })
    : gettext('%(used)d of %(limit)d used', { used: promotion.uses, limit: promotion.max_uses })
  const state = document.createElement('span')
  if (promotion.max_uses != null && promotion.uses >= promotion.max_uses) {
    state.classList.add('is-limit-reached')
    state.textContent = gettext('Inactive: Usage limit reached')
  } else {
    state.textContent = promotion.active ? gettext('Active') : gettext('Disabled')
  }
  tags.append(uses, state)
  summary.append(code, tags)
  details.append(summary, promotionForm(promotion))
  return details
}

async function refreshPromotions() {
  try {
    const { promotions } = await request('admin/promotions')
    list.replaceChildren(...promotions.map(promotionEntry))
    status.textContent = promotions.length ? '' : gettext('No promotion codes yet.')
  } catch (error) {
    status.textContent = error.message
  }
}

document.getElementById('create-promotion').append(promotionForm())
await refreshPromotions()

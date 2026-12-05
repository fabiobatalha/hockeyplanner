import { gettext } from './i18n.js'
import { publicUrl } from './urls.js'
import { showActionMessage } from './action-message.js'
import { createPlanLink, disablePlanLink, readPlanLink, readPlanRecipients, revokePlanShare, sharePracticePlan } from './library.js'

export function setupPlanSharing() {
  const dialog = document.getElementById('share-plan')
  const heading = document.getElementById('share-plan-title')
  const form = document.getElementById('share-plan-form')
  const username = document.getElementById('share-username')
  const list = document.getElementById('share-recipients')
  const create = document.getElementById('create-plan-link')
  const linkControls = document.getElementById('plan-link-controls')
  const linkUrl = document.getElementById('plan-link-url')
  const copy = document.getElementById('copy-plan-link')
  const disable = document.getElementById('disable-plan-link')
  const unavailable = document.getElementById('share-plan-link-unavailable')
  let activePlan

  function showLink(token, loaded = true) {
    create.hidden = Boolean(token) || activePlan.readOnly
    disable.hidden = activePlan.readOnly
    unavailable.hidden = !loaded || Boolean(token) || !activePlan.readOnly
    linkControls.hidden = !token
    linkUrl.value = token ? publicUrl('share/' + token).href : ''
  }

  async function changeLink(button, action, message) {
    const plan = activePlan
    if (!plan || button.disabled) return
    button.disabled = true
    try {
      const result = await action(plan.id)
      if (activePlan === plan) {
        showLink(result?.token)
        showActionMessage(message)
      }
    } catch (error) {
      if (activePlan === plan) showActionMessage(error.message)
    } finally {
      if (activePlan === plan) button.disabled = false
    }
  }

  create.addEventListener('click', () => changeLink(create, createPlanLink, gettext('Share link created.')))
  disable.addEventListener('click', () => changeLink(disable, disablePlanLink, gettext('Share link disabled.')))
  copy.addEventListener('click', async () => {
    const url = linkUrl.value
    try {
      await navigator.clipboard.writeText(url)
      showActionMessage(gettext('Link copied.'))
    } catch {
      linkUrl.focus()
      linkUrl.select()
      showActionMessage(gettext('Copy the selected link to share it.'))
    }
  })

  async function refresh(plan) {
    const { recipients } = await readPlanRecipients(plan.id)
    if (activePlan !== plan) return
    list.replaceChildren()
    if (!recipients.length) {
      const row = document.createElement('li')
      row.textContent = gettext('No users have been granted access yet.')
      list.append(row)
    }
    for (const recipient of recipients) {
      const row = document.createElement('li')
      const remove = document.createElement('button')
      remove.type = 'button'
      remove.textContent = gettext('Remove access')
      remove.setAttribute('aria-label', gettext('Remove access for %(username)s', { username: recipient.username }))
      remove.addEventListener('click', async () => {
        remove.disabled = true
        try {
          await revokePlanShare(plan.id, recipient.id)
          await refresh(plan)
          if (activePlan === plan) showActionMessage(gettext('Access removed for %(username)s.', { username: recipient.username }))
        } catch (error) {
          if (activePlan === plan) showActionMessage(error.message)
          remove.disabled = false
        }
      })
      row.append(recipient.username, remove)
      list.append(row)
    }
  }

  form.addEventListener('submit', async event => {
    event.preventDefault()
    const plan = activePlan
    const submit = form.querySelector('button')
    if (!plan || submit.disabled) return
    submit.disabled = true
    try {
      await sharePracticePlan(plan.id, username.value.trim())
      await refresh(plan)
      if (activePlan === plan) {
        form.reset()
        showActionMessage(gettext('Read-only access granted.'))
      }
    } catch (error) {
      if (activePlan === plan) showActionMessage(error.message)
    } finally {
      if (activePlan === plan) submit.disabled = false
    }
  })

  dialog.addEventListener('close', () => { activePlan = null })

  return async function open(plan, readSharedLink) {
    activePlan = { id: plan.id, readOnly: Boolean(readSharedLink) }
    const requested = activePlan
    heading.textContent = gettext('Share %(title)s', { title: plan.name })
    form.hidden = list.hidden = document.getElementById('share-plan-recipients-help').hidden = requested.readOnly
    form.reset()
    form.querySelector('button').disabled = false
    list.replaceChildren()
    showLink(null, false)
    create.disabled = true
    disable.disabled = false
    dialog.showModal()
    try {
      const [, link] = await Promise.all([
        requested.readOnly ? undefined : refresh(requested),
        requested.readOnly ? readSharedLink() : readPlanLink(plan.id),
      ])
      if (activePlan === requested) showLink(link.token)
    } catch (error) {
      if (activePlan === requested) showActionMessage(error.message)
    } finally {
      if (activePlan === requested) create.disabled = false
    }
  }
}

import { gettext, ngettext } from './i18n.js'
import { confirmAction, showActionMessage } from './action-message.js'
import { deleteAccount, readAccounts, updateAccount } from './library.js'
import { request } from './http.js'

function setupAdmin(currentUserId) {
  const list = document.getElementById('admin-users')
  const status = document.getElementById('admin-status')
  const search = document.getElementById('admin-user-search')
  search.value = new URLSearchParams(location.hash.slice(1)).get('user') || ''
  const clearSearch = document.getElementById('clear-admin-user-search')
  const planFilter = document.getElementById('admin-plan-filter')
  const accessFilter = document.getElementById('admin-access-filter')
  const dialog = document.getElementById('delete-account-dialog')
  const warning = document.getElementById('delete-account-warning')
  const deleteStatus = document.getElementById('delete-account-status')
  const remove = document.getElementById('confirm-account-delete')
  const cancel = document.getElementById('cancel-account-delete')
  let target
  let version = 0
  let entries = []
  const normalize = value => value.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()
  const subscription = user => user.days_until_expiration < 0 ? 'expired' : user.tier

  function filterUsers() {
    const terms = normalize(search.value).trim().split(/\s+/).filter(Boolean)
    let visible = 0
    for (const { card, text, user } of entries) {
      const access = user.enabled ? 'enabled' : 'disabled'
      card.hidden = !terms.every(term => text.includes(term))
        || (planFilter.value !== 'all' && planFilter.value !== subscription(user))
        || (accessFilter.value !== 'all' && accessFilter.value !== access)
      if (!card.hidden) visible++
    }
    clearSearch.disabled = !search.value && planFilter.value === 'all' && accessFilter.value === 'all'
    status.textContent = visible ? '' : entries.length ? gettext('No users match your filters.') : gettext('No users found.')
  }

  search.addEventListener('input', filterUsers)
  planFilter.addEventListener('change', filterUsers)
  accessFilter.addEventListener('change', filterUsers)
  clearSearch.addEventListener('click', () => {
    search.value = ''
    planFilter.value = accessFilter.value = 'all'
    search.focus()
    filterUsers()
  })

  dialog.addEventListener('cancel', event => {
    if (remove.disabled) event.preventDefault()
  })
  remove.addEventListener('click', async () => {
    if (!target || remove.disabled) return
    const { id, username } = target
    remove.disabled = cancel.disabled = true
    deleteStatus.textContent = gettext('Deleting account…')
    try {
      await deleteAccount(id)
      dialog.close()
      showActionMessage(gettext('%(username)s and their content were deleted.', { username }))
      await refreshAdmin()
    } catch (error) {
      deleteStatus.textContent = ''
      showActionMessage(error.message)
    } finally {
      remove.disabled = cancel.disabled = false
    }
  })

  function field(form, text, input, id) {
    input.id = id
    const wrapper = document.createElement('div')
    wrapper.className = 'admin-field'
    const label = document.createElement('label')
    label.htmlFor = id
    label.textContent = text
    wrapper.append(label, input)
    form.append(wrapper)
  }

  function select(options, value) {
    const input = document.createElement('select')
    for (const [key, text] of options) input.add(new Option(text, key))
    input.value = value
    return input
  }

  function accountCard(user) {
    const own = user.id === currentUserId
    const card = document.createElement(own ? 'article' : 'details')
    card.className = 'admin-account'
    const header = document.createElement(own ? 'div' : 'summary')
    header.className = 'admin-account-summary'
    const identity = document.createElement('div')
    const heading = document.createElement('h2')
    heading.textContent = user.username
    const email = document.createElement('p')
    email.className = 'admin-account-email'
    email.textContent = user.email ?? gettext('No email on file')
    const counts = document.createElement('dl')
    counts.className = 'admin-account-counts'
    for (const [key, label] of [
      ['drills', gettext('Drills')],
      ['plans', gettext('Practice Plans')],
      ['groups', gettext('Groups')],
    ]) {
      const item = document.createElement('div')
      const term = document.createElement('dt')
      term.textContent = label
      const value = document.createElement('dd')
      value.textContent = user.counts[key]
      item.append(term, value)
      counts.append(item)
    }
    identity.append(heading, email, counts)
    header.append(identity)
    card.append(header)
    const plans = new Map([['free', gettext('Free')], ['full', gettext('Full Access')], ['pending', gettext('Plan not selected')]])
    const tags = document.createElement('div')
    tags.className = 'admin-account-tags'
    const planTag = document.createElement('span')
    const expirationTag = document.createElement('span')
    expirationTag.className = 'admin-expiration-tag'
    const stateTag = document.createElement('span')
    function updateTags(account) {
      const days = account.days_until_expiration
      planTag.textContent = plans.get(days < 0 ? 'full' : account.tier)
      expirationTag.hidden = days == null
      expirationTag.textContent = days < 0 ? gettext('Expired')
        : days === 0 ? gettext('Expires today')
        : days == null ? '' : ngettext('%(num)d day remaining', '%(num)d days remaining', days, { num: days })
      expirationTag.classList.toggle('is-expired', days < 0)
      stateTag.textContent = account.enabled ? gettext('Active') : gettext('Suspended')
      stateTag.classList.toggle('is-disabled', !account.enabled)
    }
    updateTags(user)
    tags.append(planTag, expirationTag, stateTag)
    header.append(tags)
    const expiration = document.createElement('input')
    expiration.type = 'date'
    expiration.value = user.expires_on ?? ''

    if (own) {
      const description = document.createElement('p')
      description.textContent = gettext('Poweruser · Your account · %(plan)s', { plan: plans.get(user.tier) })
      card.append(description)
      if (user.expires_on) {
        const form = document.createElement('form')
        expiration.required = true
        field(form, gettext('Full Access expiration date (UTC)'), expiration, 'admin-own-expiration')
        const save = document.createElement('button')
        save.type = 'submit'
        save.className = 'primary'
        save.textContent = gettext('Save changes')
        form.append(save)
        form.addEventListener('submit', async event => {
          event.preventDefault()
          save.disabled = expiration.disabled = true
          try {
            await request('admin/subscription-expiration', 'PUT', { expires_on: expiration.value })
            showActionMessage(gettext('Changes saved for %(username)s.', { username: user.username }))
            await refreshAdmin()
          } catch (error) {
            showActionMessage(error.message)
          } finally {
            save.disabled = expiration.disabled = false
          }
        })
        card.append(form)
      }
      return card
    }

    const form = document.createElement('form')
    form.setAttribute('aria-label', gettext('Manage %(username)s', { username: user.username }))
    const role = select([['user', gettext('User')], ['poweruser', gettext('Poweruser')]], user.role)
    const access = select([['enabled', gettext('Active')], ['disabled', gettext('Suspended')]], user.enabled ? 'enabled' : 'disabled')
    let savedTier = user.expires_on ? 'full' : user.tier
    const tier = select([...plans].filter(([value]) => value !== 'pending' || savedTier === 'pending'), savedTier)
    function syncTier() {
      role.disabled = access.disabled = user.lifetime_access
      tier.disabled = user.lifetime_access || role.value === 'poweruser'
      if (tier.disabled) tier.value = 'full'
      expiration.disabled = user.lifetime_access || tier.value !== 'full'
      expiration.required = !expiration.disabled
    }
    role.addEventListener('change', () => {
      tier.value = savedTier
      syncTier()
    })
    tier.addEventListener('change', syncTier)
    syncTier()
    field(form, gettext('Role'), role, 'admin-role-' + user.id)
    field(form, gettext('Access'), access, 'admin-access-' + user.id)
    field(form, gettext('Subscription plan'), tier, 'admin-tier-' + user.id)
    if (!user.lifetime_access) field(form, gettext('Full Access expiration date (UTC)'), expiration, 'admin-expiration-' + user.id)
    const save = document.createElement('button')
    save.type = 'submit'
    save.className = 'primary'
    const options = document.createElement('fieldset')
    options.className = 'suspension-options'
    const legend = document.createElement('legend')
    legend.textContent = gettext('Optional revocations')
    options.append(legend)
    function option(text) {
      const label = document.createElement('label')
      const box = document.createElement('input')
      box.type = 'checkbox'
      label.append(box, text)
      options.append(label)
      return box
    }
    const links = option(gettext('Revoke public links and QR codes for personal drills and practice plans'))
    const shares = option(gettext('Revoke direct drill shares and all direct and group practice plan shares'))
    const note = document.createElement('p')
    note.textContent = gettext('Suspension signs the user out. Unchecked items remain accessible. Reactivation does not restore revoked access.')
    options.append(note)
    function syncAccess() {
      options.hidden = access.value !== 'disabled'
      if (options.hidden) links.checked = shares.checked = false
      save.textContent = user.enabled && !options.hidden ? gettext('Suspend account')
        : !user.enabled && options.hidden ? gettext('Reactivate account') : gettext('Save changes')
    }
    access.addEventListener('change', syncAccess)
    syncAccess()
    form.append(options, save)
    if (user.username.toLowerCase() !== 'admin') {
      const deleteButton = document.createElement('button')
      deleteButton.type = 'button'
      deleteButton.className = 'danger-outline'
      deleteButton.textContent = gettext('Delete account')
      deleteButton.setAttribute('aria-label', gettext('Delete account %(username)s', { username: user.username }))
      deleteButton.addEventListener('click', () => {
        target = user
        warning.textContent = gettext('Permanently delete %(username)s, their drills and practice plans? This also ends their sessions and removes their shares. This action cannot be undone.', { username: user.username })
        deleteStatus.textContent = ''
        dialog.showModal()
      })
      form.append(deleteButton)
    }

    form.addEventListener('submit', async event => {
      event.preventDefault()
      if (save.disabled) return
      const changes = { role: role.value, enabled: access.value === 'enabled' }
      if (!changes.enabled) {
        changes.revoke_public_links = links.checked
        changes.revoke_shares = shares.checked
        const revoke = links.checked || shares.checked
        if (user.enabled || revoke) {
          const message = [user.enabled
            ? gettext('Suspend %(username)s and end all active sessions?', { username: user.username })
            : gettext('Revoke access for content shared by %(username)s?', { username: user.username })]
          if (links.checked) message.push(gettext('Public links and QR codes will stop working.'))
          if (shares.checked) message.push(gettext('Direct and group shares will be removed.'))
          if (revoke) message.push(gettext('These revocations cannot be undone.'))
          if (!await confirmAction(message.join(' '), user.enabled ? gettext('Suspend account') : gettext('Revoke access'), true)) return
        }
      }
      if (tier.value !== savedTier && tier.value !== 'pending') changes.tier = tier.value
      if (!expiration.disabled) changes.expires_on = expiration.value
      for (const control of form.elements) control.disabled = true
      try {
        const { user: updated } = await updateAccount(user.id, changes)
        role.value = updated.role
        access.value = updated.enabled ? 'enabled' : 'disabled'
        savedTier = updated.expires_on ? 'full' : updated.tier
        expiration.value = updated.expires_on ?? ''
        if (savedTier === 'pending' && !tier.querySelector('[value="pending"]')) {
          tier.add(new Option(plans.get('pending'), 'pending'))
        }
        tier.value = savedTier
        if (savedTier !== 'pending') tier.querySelector('[value="pending"]')?.remove()
        updateTags(updated)
        Object.assign(user, updated)
        links.checked = shares.checked = false
        syncAccess()
        filterUsers()
        showActionMessage(gettext('Changes saved for %(username)s.', { username: updated.username }))
      } catch (error) {
        showActionMessage(error.message)
      } finally {
        for (const control of form.elements) control.disabled = false
        syncTier()
      }
    })
    card.append(form)
    return card
  }

  async function refreshAdmin() {
    const requested = ++version
    status.textContent = gettext('Loading accounts…')
    search.disabled = planFilter.disabled = accessFilter.disabled = clearSearch.disabled = true
    list.replaceChildren()
    try {
      const { users } = await readAccounts()
      if (version !== requested) return
      entries = users.map(user => ({
        card: accountCard(user),
        user,
        text: normalize([user.username, user.email ?? ''].join(' ')),
      }))
      list.replaceChildren(...entries.map(entry => entry.card))
      search.disabled = planFilter.disabled = accessFilter.disabled = false
      filterUsers()
    } catch (error) {
      if (version === requested) status.textContent = error.message
    }
  }

  return refreshAdmin
}

const refreshAdmin = setupAdmin(document.getElementById('admin-user-id').dataset.id)
await refreshAdmin()

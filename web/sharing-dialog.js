import { gettext } from './i18n.js'
import { publicUrl } from './urls.js'
import { request } from './http.js'
import { submitPlatformDrill } from './library.js'
import { confirmAction } from './action-message.js'

const get = id => document.getElementById(id)

export function shareDrill(id, title) {
  return openSharing('drills', id, title)
}

export function sharePlan(plan, readSharedLink) {
  return openSharing('plans', plan.id, plan.name, readSharedLink)
}

async function openSharing(kind, id, title, readSharedLink) {
  const readOnly = Boolean(readSharedLink)
  const dialog = get('sharing-dialog')
  const form = get('sharing-dialog-form')
  const fields = form.querySelector('fieldset')
  const submit = form.querySelector('[type=submit]')
  const close = get('close-sharing')
  const direct = get('share-direct')
  const username = get('share-username')
  const link = get('share-link')
  const catalog = get('share-catalog')
  const recipients = get('sharing-recipients')
  const url = get('sharing-url')
  const status = get('sharing-status')
  const base = kind + '/' + encodeURIComponent(id)
  const shares = base + '/shares'
  form.reset()
  const linkPath = base + '/link'
  get('sharing-direct-options').hidden = get('sharing-hint').hidden = submit.hidden = readOnly
  get('disable-public-link').hidden = link.hidden = readOnly
  get('sharing-unavailable').hidden = true
  get('sharing-access-note').hidden = readOnly
  direct.disabled = readOnly
  url.value = ''
  dialog.querySelector('.share-options').scrollTop = 0
  status.className = ''
  username.hidden = true
  get('sharing-name').title = title
  fields.disabled = submit.disabled = true
  get('sharing-name').textContent = title
  recipients.replaceChildren()
  get('sharing-link-controls').hidden = true
  if (catalog) showPublication('')
  close.onclick = () => dialog.close()
  dialog.oncancel = event => { if (close.disabled) event.preventDefault() }
  dialog.showModal()

  function update() {
    username.hidden = username.disabled = !direct.checked
    const choices = [direct, link, catalog].filter(box => box?.checked && !box.disabled)
    submit.disabled = readOnly || fields.disabled || !choices.length
    submit.textContent = choices.length === 1 && choices[0] === link ? submit.dataset.create : gettext('Share')
  }
  form.onchange = () => {
    status.textContent = ''
    update()
  }
  direct.onchange = () => {
    update()
    if (direct.checked) username.focus()
  }

  function showLink(token) {
    link.checked = Boolean(token)
    link.disabled = readOnly || link.checked
    get('sharing-unavailable').hidden = !readOnly || link.checked
    get('sharing-link-controls').hidden = !token
    const suffix = kind === 'drills' ? '/drill/' + id : ''
    url.value = token ? publicUrl('share/' + token + suffix).href : ''
  }

  function showPublication(state) {
    catalog.disabled = catalog.checked = Boolean(state)
    get('drill-publication').dataset.state = state
    get('drill-publication').textContent = state === 'published' ? gettext('Published on Platform')
      : state === 'pending' ? gettext('Pending review') : ''
  }

  function renderRecipients(data) {
    recipients.replaceChildren()
    for (const user of data.recipients) {
      const row = document.createElement('div')
      const name = document.createElement('span')
      name.textContent = user.username
      const remove = document.createElement('button')
      remove.type = 'button'
      remove.textContent = gettext('Remove')
      remove.setAttribute('aria-label', gettext('Remove access for %(username)s', { username: user.username }))
      remove.onclick = () => run(async () => {
        await request(shares + '/' + user.id, 'DELETE')
        row.remove()
        status.textContent = gettext('Access removed for %(username)s.', { username: user.username })
      })
      row.append(name, remove)
      recipients.append(row)
    }
  }

  async function run(action, initial = false) {
    fields.disabled = close.disabled = submit.disabled = true
    status.className = ''
    status.textContent = ''
    fields.setAttribute('aria-busy', 'true')
    try {
      await action()
      fields.disabled = false
    } catch (error) {
      status.className = 'error'
      status.textContent = error.message
      fields.disabled = initial
    } finally {
      fields.removeAttribute('aria-busy')
      close.disabled = false
      update()
    }
  }

  function revealLink() {
    get('sharing-link-controls').scrollIntoView({ block: 'nearest' })
  }

  url.onclick = () => url.select()
  get('copy-public-link').onclick = async () => {
    try {
      await navigator.clipboard.writeText(url.value)
      status.className = ''
      status.textContent = gettext('Link copied.')
      revealLink()
    } catch {
      url.focus()
      url.select()
      status.className = ''
      status.textContent = gettext('Copy the selected link to share it.')
    }
  }
  get('disable-public-link').onclick = async () => {
    if (readOnly || !await confirmAction(gettext('Stop access through this link and its QR codes? Previously saved copies and PDFs will remain available.'), gettext('Stop public access'), true)) return
    await run(async () => {
      await request(linkPath, 'DELETE')
      showLink(null)
      status.textContent = gettext('Public access stopped.')
    })
  }

  form.onsubmit = event => {
    event.preventDefault()
    if (submit.disabled) return
    run(async () => {
      if (direct.checked) {
        await request(shares, 'POST', { username: username.value.trim() })
        direct.checked = false
        username.value = ''
        renderRecipients(await request(shares))
      }
      if (link.checked && !link.disabled) {
        showLink((await request(linkPath, 'PUT')).token)
        revealLink()
      }
      if (catalog?.checked && !catalog.disabled) showPublication((await submitPlatformDrill(id)).status)
      status.textContent = gettext('Sharing updated.')
      if (url.value) revealLink()
    })
  }

  await run(async () => {
    const [info, result, data] = await Promise.all([
      catalog ? request(base + '/platform') : null,
      readOnly ? readSharedLink() : request(linkPath),
      readOnly ? null : request(shares),
    ])
    if (catalog) showPublication(info.status)
    showLink(result.token)
    if (data) renderRecipients(data)
    if (result.token) revealLink()
  }, true)
}

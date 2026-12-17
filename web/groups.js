import { confirmAction, showActionMessage } from './action-message.js'
import { request } from './http.js'
import { gettext } from './i18n.js'
import { exportTrainingPlan } from './export.js'
import { readLibrary } from './library.js'
import { choosePlanPdfFormat } from './plan-pdf-format.js'
import { sharePlan } from './sharing-dialog.js'
import { presentPlan } from './plan-viewer.js'
import { appUrl } from './urls.js'

const get = id => document.getElementById(id)
const accountId = get('groups-page').dataset.accountId
const status = get('group-status')
const detail = get('group-detail')
const choice = get('group-plan-choice')
const workspace = get('groups-workspace')
const editor = get('group-editor')
const groupName = get('group-name')
const query = new URLSearchParams(location.search)
let groupId = query.get('group')
let preselectedPlan = query.get('plan')
let group
let ownPlans = []
let editingGroup = false
let editorTrigger

function openEditor(existing, trigger) {
  editingGroup = existing
  editorTrigger = trigger
  get('group-editor-title').textContent = existing ? gettext('Edit group') : gettext('New group')
  get('save-group').textContent = existing ? gettext('Save changes') : gettext('Create group')
  groupName.value = existing ? group.name : ''
  groupName.setCustomValidity('')
  workspace.hidden = get('new-group').hidden = true
  editor.hidden = false
  groupName.focus()
}

function closeEditor() {
  editor.hidden = true
  workspace.hidden = get('new-group').hidden = false
  const target = editorTrigger?.isConnected && !editorTrigger.hidden ? editorTrigger : get('groups-title')
  target.focus()
}

function toggleForm(id, open) {
  get(id).hidden = !open
  get('open-' + id).setAttribute('aria-expanded', String(open))
}

for (const [id, field] of [['share-group-plan', choice], ['add-group-member', get('group-member-name')]]) {
  get('open-' + id).addEventListener('click', () => {
    const open = get(id).hidden
    toggleForm(id, open)
    if (open) field.focus()
  })
}

function url(page, parameters) {
  const link = appUrl(page)
  for (const [key, value] of Object.entries(parameters)) if (value) link.searchParams.set(key, value)
  return link
}

async function handle(control, action, message, label) {
  if (control.disabled) return
  control.disabled = true
  try {
    if (!message || await confirmAction(message, label, true)) await action()
  } catch (error) {
    showActionMessage(error.message)
  } finally {
    control.disabled = false
  }
}

function actionButton(label, action, confirmation) {
  const button = document.createElement('button')
  button.type = 'button'
  button.textContent = label
  if (confirmation) button.className = 'danger-outline'
  button.addEventListener('click', () => handle(button, action, confirmation, label))
  return button
}

function renderList(list, entries, empty, renderEntry) {
  list.replaceChildren()
  for (const entry of entries) list.append(renderEntry(entry))
  if (!entries.length) {
    const item = document.createElement('li')
    item.className = 'group-empty'
    item.textContent = empty
    list.append(item)
  }
}

function pathForPlan(plan) {
  return 'groups/' + group.id + '/plans/' + plan.owner_id + '/' + plan.id
}

function renderGroup() {
  detail.hidden = false
  get('group-title').textContent = group.name
  get('leave-group').hidden = group.is_owner
  for (const id of ['edit-group', 'delete-group', 'open-add-group-member']) get(id).hidden = !group.is_owner
  const shared = new Set(group.plans.filter(plan => plan.owner_id === accountId).map(plan => plan.id))
  const available = ownPlans.filter(plan => !shared.has(plan.id))
  choice.replaceChildren(...available.map(plan => new Option(plan.name, plan.id)))
  const preselected = available.some(plan => plan.id === preselectedPlan)
  if (preselected) choice.value = preselectedPlan
  get('open-share-group-plan').hidden = !available.length
  toggleForm('share-group-plan', preselected)
  toggleForm('add-group-member', false)

  renderList(get('group-members'), group.members, '', member => {
    const row = document.createElement('li')
    const label = document.createElement('span')
    label.textContent = member.is_owner
      ? gettext('%(username)s · Group owner', { username: member.username }) : member.username
    row.append(label)
    if (group.is_owner && !member.is_owner) {
      row.append(actionButton(gettext('Remove'), async () => {
        await request('groups/' + group.id + '/members/' + member.id, 'DELETE')
        await load()
      }, gettext('Remove %(username)s from this group?', { username: member.username })))
    }
    return row
  })

  get('group-pending-panel').hidden = !group.pending.length
  renderList(get('group-pending'), group.pending, '', invitation => {
    const row = document.createElement('li')
    const label = document.createElement('span')
    label.textContent = invitation.username
    row.append(label, actionButton(gettext('Cancel invitation'), async () => {
      await request('groups/' + group.id + '/members/' + invitation.id, 'DELETE')
      await load()
    }))
    return row
  })

  renderList(get('group-plans'), group.plans, gettext('No plans have been shared with this group.'), plan => {
    const row = document.createElement('li')
    const name = document.createElement('strong')
    name.textContent = plan.name
    const actions = document.createElement('div')
    actions.className = 'actions'
    const edit = document.createElement('a')
    edit.className = 'button-link'
    edit.textContent = gettext('Edit Plan')
    edit.href = url('plans', { group: group.id, owner: plan.owner_id, plan: plan.id })
    const path = pathForPlan(plan)
    actions.append(edit, actionButton(gettext('View Fullscreen'), async () => {
      const current = await request(path)
      presentPlan(current.name, current.activities)
    }), actionButton(gettext('Share by link'), () => sharePlan(
      plan, plan.owner_id === accountId ? undefined : async () => ({ token: (await request(path)).share_token }),
    )), actionButton(gettext('Print PDF'), async () => {
      const format = await choosePlanPdfFormat()
      if (!format) return
      try {
        const current = await request(path)
        await exportTrainingPlan(current.name, current.activities, current.share_token, format)
      } catch {
        showActionMessage(gettext('Could not generate the PDF.'))
      }
    }), actionButton(gettext('Remove from group'), async () => {
      await request(path, 'DELETE')
      await load()
    }, gettext('Remove this plan from the group? The owner will keep it.')))
    if (plan.owner_id !== accountId) {
      const report = document.createElement('a')
      report.className = 'button-link'
      report.textContent = gettext('Report this content')
      const target = appUrl('report-content')
      target.hash = new URLSearchParams({ owner: plan.owner_id, plan: plan.id, group: group.id })
      report.href = target
      actions.append(report)
    }
    row.append(name, actions)
    return row
  })
}

async function load() {
  const { groups, invitations } = await request('groups')
  get('group-count').textContent = groups.length
  get('group-invitations-panel').hidden = !invitations.length
  renderList(get('group-invitations'), invitations, '', invitation => {
    const row = document.createElement('li')
    const label = document.createElement('span')
    label.textContent = gettext('%(group)s · Invited by %(username)s', {
      group: invitation.name, username: invitation.inviter,
    })
    const actions = document.createElement('div')
    actions.className = 'actions'
    const path = 'groups/' + invitation.id + '/invitation'
    const accept = actionButton(gettext('Accept invitation'), async () => {
      await request(path, 'POST')
      groupId = invitation.id
      history.replaceState(history.state, '', url('groups', { group: groupId }))
      await load()
    })
    accept.className = 'primary'
    actions.append(accept, actionButton(gettext('Decline invitation'), async () => {
      await request(path, 'DELETE')
      await load()
    }))
    row.append(label, actions)
    return row
  })
  const selected = groups.find(item => item.id === groupId) ?? groups[0]
  groupId = selected?.id
  const links = groups.map(item => {
    const link = document.createElement('a')
    link.href = url('groups', { group: item.id, plan: preselectedPlan })
    const title = document.createElement('strong')
    title.textContent = item.name
    const role = document.createElement('span')
    role.className = 'group-role'
    role.textContent = item.is_owner ? gettext('Group owner') : gettext('Group member')
    link.append(title, role)
    if (item.id === groupId) link.setAttribute('aria-current', 'page')
    return link
  })
  get('group-list').replaceChildren(...links)
  if (!groupId) {
    detail.hidden = true
    status.textContent = gettext('Create a group to share and edit practice plans together.')
    return
  }
  group = await request('groups/' + groupId)
  renderGroup()
  status.textContent = ''
}

function onSubmit(id, action) {
  const form = get(id)
  form.addEventListener('submit', event => {
    event.preventDefault()
    handle(form.querySelector('button[type="submit"]'), action)
  })
}

get('new-group').addEventListener('click', event => openEditor(false, event.currentTarget))
get('edit-group').addEventListener('click', event => openEditor(true, event.currentTarget))
get('cancel-group').addEventListener('click', closeEditor)
groupName.addEventListener('input', () => groupName.setCustomValidity(''))
onSubmit('group-form', async () => {
  const name = groupName.value.trim()
  if (!name) {
    groupName.value = ''
    groupName.reportValidity()
    return
  }
  if (editingGroup) {
    await request('groups/' + group.id, 'PUT', { name })
  } else {
    const { id } = await request('groups', 'POST', { name })
    groupId = id
    history.replaceState(history.state, '', url('groups', { group: id, plan: preselectedPlan }))
  }
  closeEditor()
  await load()
})
onSubmit('share-group-plan', async () => {
  if (!choice.value) return
  await request('groups/' + group.id + '/plans/' + choice.value, 'PUT')
  preselectedPlan = null
  await load()
})
onSubmit('add-group-member', async () => {
  const field = get('group-member-name')
  await request('groups/' + group.id + '/members', 'POST', { username: field.value.trim() })
  field.value = ''
  await load()
})
get('leave-group').addEventListener('click', event => handle(event.currentTarget, async () => {
  await request('groups/' + group.id + '/members/' + accountId, 'DELETE')
  location.replace(appUrl('groups'))
}, gettext('Leave this group? You will lose access to its plans.'), gettext('Leave group')))
get('delete-group').addEventListener('click', event => handle(event.currentTarget, async () => {
  await request('groups/' + group.id, 'DELETE')
  location.replace(appUrl('groups'))
}, gettext('Delete this group? Its shared plans will remain in their owners’ accounts.'), gettext('Delete group')))

try {
  ownPlans = (await readLibrary()).plans
  await load()
} catch (error) {
  status.textContent = error.message
}

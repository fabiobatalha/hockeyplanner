import { request } from './http.js'
import { showActionMessage } from './action-message.js'
import { gettext } from './i18n.js'

for (const form of document.querySelectorAll('.report-item form')) {
  const save = form.querySelector('button')
  save.disabled = false
  form.addEventListener('submit', async event => {
    event.preventDefault()
    if (save.disabled) return
    save.disabled = true
    const status = form.elements.namedItem('status')
    const notes = form.elements.namedItem('notes')
    const previous = form.closest('details').querySelector('.report-state')
    status.disabled = notes.disabled = true
    try {
      await request('admin/security-reports/' + form.dataset.id, 'PUT', {
        status: status.value, notes: notes.value, revision: Number(form.dataset.revision),
      })
      form.dataset.revision = Number(form.dataset.revision) + 1
      for (const filter of document.querySelectorAll('.report-filters a')) {
        const key = new URL(filter.href).searchParams.get('status')
        const count = filter.querySelector('strong')
        if (key === previous.dataset.status) count.textContent = Number(count.textContent) - 1
        if (key === status.value) count.textContent = Number(count.textContent) + 1
      }
      previous.textContent = status.selectedOptions[0].text
      previous.dataset.status = status.value
      const filter = new URL(location.href).searchParams.get('status')
      if (filter && filter !== status.value) {
        form.closest('details').remove()
        if (!document.querySelector('.report-item')) document.querySelector('.report-empty').hidden = false
      }
      showActionMessage(gettext('Report updated.'))
    } catch (error) {
      showActionMessage(error.message)
    } finally {
      save.disabled = status.disabled = notes.disabled = false
    }
  })
}

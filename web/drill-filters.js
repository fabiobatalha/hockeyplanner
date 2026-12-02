import { hasGoalie, matchesGoalie } from './goalie-filter.js'
import { gettext, ngettext } from './i18n.js'
import { drillSearch } from './markdown.js'

export function setupDrillFilters(refresh) {
  const get = id => document.getElementById(id)
  const search = get('library-search')
  const type = get('library-type')
  const goalie = get('library-goalie')
  const minimum = get('filter-min-level')
  const maximum = get('filter-max-level')
  const clear = get('clear-library-filters')
  const status = get('library-status')
  const fields = [search, type, goalie, minimum, maximum]

  search.addEventListener('input', refresh)
  for (const field of [type, goalie, minimum, maximum]) {
    field.addEventListener('change', () => {
      if (minimum.value && maximum.value && Number(minimum.value) > Number(maximum.value)) {
        if (field === minimum) maximum.value = minimum.value
        else if (field === maximum) minimum.value = maximum.value
      }
      refresh()
    })
  }
  clear.addEventListener('click', () => {
    search.value = minimum.value = maximum.value = ''
    type.value = goalie.value = 'all'
    search.focus()
    refresh()
  })

  return {
    enable() {
      for (const field of fields) field.disabled = false
    },
    criteria() {
      const query = search.value.trim()
      const active = Boolean(query || type.value !== 'all' || goalie.value !== 'all' || minimum.value || maximum.value)
      const matchesText = drillSearch(query)
      const low = minimum.value ? Number(minimum.value) : -Infinity
      const high = maximum.value ? Number(maximum.value) : Infinity
      const hasLevelFilter = Boolean(minimum.value || maximum.value)
      clear.disabled = !active
      return {
        active,
        matches(drill, sourceType, sourceLabel) {
          return (type.value === 'all' || type.value === sourceType)
            && matchesGoalie(hasGoalie(drill), goalie.value)
            && (!hasLevelFilter || (drill.min_level != null && drill.max_level != null
              && drill.min_level <= high && drill.max_level >= low))
            && matchesText(drill, sourceLabel)
        },
      }
    },
    report(active, visible, total) {
      status.textContent = active
        ? gettext('%(visible)d of %(total)d drills', { visible, total })
        : ngettext('%(count)d drill', '%(count)d drills', total)
    },
  }
}

export function hasGoalie(drill) {
  return drill.items.some(item => item.type === 'goalie')
}

export function matchesGoalie(hasGoalie, filter) {
  return filter === 'all' || hasGoalie === (filter === 'with')
}

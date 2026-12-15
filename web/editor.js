import { gettext, ngettext } from './i18n.js'
import { confirmAction, showActionMessage } from './action-message.js'
import { showPlanLimit } from './plan-limit.js'
import { drillShareLink, saveRecord, submitPlatformDrill } from './library.js'
import { request } from './http.js'
import { prepareLibrary } from './library-onboarding.js'
import { appUrl } from './urls.js'
import { newRecordId } from './record-id.js'
import { width, height, rinkWidth, rinkHeight, markers, movements, drawRink, drawItem, drawItems, hitsItem, itemPoints, playerTeamColors } from './drawing.js'
import { setupDescriptionEditor } from './description-editor.js'
import { exportActivity } from './export.js'
import { addMovementWaypoint, dividerEnd, flipItems, isStraightMovement, itemBounds, movementEnds, movementWithWaypoints, resizeMovement, smoothFreehandMovement, snapDivider, stationBetween, stationCorners, stationsOverlap, translateItem } from './editor-geometry.js'
import { languages, preferredLanguage } from './drill-languages.js'
import { setupMobileEditor } from './editor-mobile.js'
import { setupDrillGeneration } from './editor-ai.js'

const get = id => document.getElementById(id)
const rink = get('rink')
const editorPage = get('editor-page')
const demo = editorPage.hasAttribute('data-demo')
const restoreDemo = editorPage.hasAttribute('data-restore-demo')
const editorialOwner = editorPage.dataset.editorialOwner
const editingPublication = editorPage.hasAttribute('data-editing-publication')
let editorialRevision = editingPublication ? editorPage.dataset.editorialRevision : Number(editorPage.dataset.editorialRevision)
const demoDraftKey = 'hockeyplanner.sample-drill'
const initialDrill = JSON.parse(get('initial-drill').textContent)
const ctx = rink.getContext('2d')
const surface = rink.parentElement

function fitRink() {
  if (!surface.getClientRects().length) return
  const pageTop = surface.getBoundingClientRect().top + window.scrollY
  surface.style.setProperty('--rink-top', pageTop + 'px')
}

const layoutObserver = new ResizeObserver(fitRink)
for (const element of document.querySelectorAll('.topbar, .page-heading, .rink-card .card-heading')) {
  layoutObserver.observe(element)
}
window.addEventListener('resize', fitRink)
const title = get('title')
const minLevel = get('min-level')
const maxLevel = get('max-level')
const levelPicker = get('drill-levels')
const levelSummary = get('drill-level-summary')
const clearLevels = get('clear-drill-levels')
const levelTicks = [...get('drill-level-ticks').children]
const levels = levelTicks.map(tick => Number(tick.dataset.level))
const rinkLayout = get('rink-layout')
const description = await setupDescriptionEditor(get('description-editor'), get('description'), get('description-mode'))
const save = get('save')
const publicPdfLink = get('pdf-public-link')
const sharePlatform = get('share-platform')
const freePdf = document.body.hasAttribute('data-free-pdf')
const saveCopy = get('save-copy')
const copyDialog = get('copy-drill-dialog')
const copyName = get('copy-drill-name')
const copySubmit = get('confirm-copy-drill')
const copyCancel = get('cancel-copy-drill')
const languageSelect = get('drill-language')
const emptyText = () => ({ title: '', description: '' })
const fresh = () => ({
  id: null, original_language: preferredLanguage, translations: { [preferredLanguage]: emptyText() },
  layout: 'full', items: [],
})
let activeLanguage = preferredLanguage

let savingDrill = false
let submittingDrill = false
let publication = ''
let libraryReady = false
let pendingDrillId
let pendingCopyId
let activity = fresh()
let baseline = JSON.stringify(activity)
let tool = 'select'
let shape = 'straight'
let playerTeam = 'A'
let playerOptionsOpen = false
let orderOptionsOpen = false
let orderNumber = 1
let selected = new Set()
let gesture = null
let curvePointMode = null
const curvePointButtons = { add: get('add-curve-point'), remove: get('remove-curve-point') }
let clipboard = []
let pasteCount = 0
const clipboardKey = 'hockeyplanner.rink-objects.' + editorPage.dataset.accountId
const undo = []
const redo = []

function status(message) {
  get('status').textContent = message
}

function checkStations(items, exclude = new Set()) {
  const stations = items.filter(item => item.type === 'station')
  return !stations.some(station => activity.items.some((item, index) =>
    item.type === 'station' && !exclude.has(index) && stationsOverlap(station, item)))
}

function reportStationOverlap() {
  status(gettext('Practice stations cannot overlap.'))
}

const toolButtons = document.querySelectorAll('[data-tool]')
const playerButton = document.querySelector('[data-tool=player]')
const playerOptions = get('player-options')
const teamButtons = playerOptions.querySelectorAll('button')
const orderButton = document.querySelector('[data-tool=order]')
const orderOptions = get('order-options')
const orderButtons = orderOptions.querySelectorAll('button')
const rotationLabels = new Map([
  ['goal', gettext('Rotate goal')],
  ['jumpBar', gettext('Rotate bar')],
  ['stick', gettext('Rotate stick')],
])

for (const button of toolButtons) {
  const id = button.dataset.tool
  const icon = button.querySelector('.tool-icon')
  const color = (markers[id] ?? movements[id])?.[2]
  if (color) icon.style.setProperty('--icon', color)
  if (icon instanceof HTMLCanvasElement) {
    const item = movements[id] || id === 'iceDivider' ? { type: id, x: 4, y: 16, endX: 28, endY: 16 } : { type: id, x: 16, y: 16 }
    drawItem(icon.getContext('2d'), item)
  }
  button.addEventListener('click', () => {
    if (gesture) return
    orderOptionsOpen = id === 'order' && !orderOptionsOpen
    if (id === 'player') {
      playerOptionsOpen = !playerOptionsOpen
      if (playerOptionsOpen && !selectedPlayers().length) {
        playerTeam = 'A'
        tool = 'player'
        selected.clear()
      }
    } else {
      tool = id
      playerOptionsOpen = false
      selected.clear()
    }
    render()
  })
}

for (const button of teamButtons) {
  button.querySelector('.tool-icon').style.setProperty('--icon', playerTeamColors[button.dataset.playerTeam])
}

for (const button of orderButtons) {
  button.addEventListener('click', () => {
    orderNumber = Number(button.dataset.orderNumber)
    orderOptionsOpen = false
    render()
    orderButton.focus()
  })
}

function selectedPlayers() {
  return [...selected].map(index => activity.items[index]).filter(item => item.type === 'player')
}

function singleSelectedItem() {
  return selected.size === 1 ? activity.items[selected.values().next().value] : null
}

function selectedLine() {
  const item = singleSelectedItem()
  return tool === 'select' && item && (movements[item.type] || item.type === 'iceDivider') ? item : null
}

function selectedStation() {
  const item = singleSelectedItem()
  return (tool === 'select' || tool === 'station') && item?.type === 'station' ? item : null
}

function endpointRadius(pixels) {
  return pixels * rink.width / rink.getBoundingClientRect().width
}

function hitEndpoint(item, point, pixels = 13) {
  const [start, end] = movementEnds(item)
  const fromStart = distance(start, point)
  const fromEnd = distance(end, point)
  if (Math.min(fromStart, fromEnd) > endpointRadius(pixels)) return -1
  return fromStart < fromEnd ? 0 : 1
}

function hitCurvePoint(item, point, pixels = 13) {
  let radius = endpointRadius(pixels)
  let closest = -1
  item.waypoints?.forEach((waypoint, index) => {
    const gap = distance(waypoint, point)
    if (gap < radius) {
      closest = index
      radius = gap
    }
  })
  return closest
}

for (const [mode, button] of Object.entries(curvePointButtons)) {
  button.addEventListener('click', () => {
    if (gesture) return
    curvePointMode = curvePointMode === mode ? null : mode
    render()
  })
}

function render() {
  const visibleWidth = rinkWidth(activity.layout)
  const visibleHeight = rinkHeight(activity.layout)
  if (rink.width !== visibleWidth || rink.height !== visibleHeight) {
    if (rink.width !== visibleWidth) rink.width = visibleWidth
    if (rink.height !== visibleHeight) rink.height = visibleHeight
    surface.style.setProperty('--rink-width', visibleWidth)
    surface.style.setProperty('--rink-height', visibleHeight)
  }
  rinkLayout.value = visibleWidth === width ? 'full' : activity.layout
  rinkLayout.disabled = !!gesture
  drawRink(ctx)
  drawItems(ctx, activity.items, selected, gesture?.kind === 'station' ? gesture.preview : undefined)
  const station = selectedStation()
  if (station) {
    ctx.save()
    ctx.fillStyle = '#fff'
    ctx.strokeStyle = '#174fc9'
    ctx.lineWidth = endpointRadius(2)
    const size = endpointRadius(10)
    for (const point of stationCorners(station)) {
      ctx.fillRect(point.x - size / 2, point.y - size / 2, size, size)
      ctx.strokeRect(point.x - size / 2, point.y - size / 2, size, size)
    }
    ctx.restore()
  }
  const resizable = selectedLine()
  const hasCurvePoints = Boolean(resizable?.waypoints?.length)
  const canAddPoint = resizable && resizable.type !== 'iceDivider' && (isStraightMovement(resizable)
    ? resizable.type !== 'pass' || !hasCurvePoints
    : resizable.bendX !== undefined || Array.isArray(resizable.waypoints))
  if ((curvePointMode === 'add' && !canAddPoint) || (curvePointMode === 'remove' && !hasCurvePoints)) curvePointMode = null
  curvePointButtons.add.hidden = !canAddPoint
  curvePointButtons.remove.hidden = !hasCurvePoints
  for (const [mode, button] of Object.entries(curvePointButtons)) {
    button.disabled = !!gesture
    button.setAttribute('aria-pressed', String(curvePointMode === mode))
  }
  if (resizable) {
    ctx.save()
    ctx.fillStyle = 'white'
    ctx.strokeStyle = '#174fc9'
    ctx.lineWidth = endpointRadius(2)
    for (const end of movementEnds(resizable)) {
      ctx.beginPath()
      ctx.arc(end.x, end.y, endpointRadius(editorPage.classList.contains('mobile-layout') ? 9 : 6), 0, Math.PI * 2)
      ctx.fill()
      ctx.stroke()
    }
    ctx.fillStyle = '#174fc9'
    ctx.strokeStyle = '#fff'
    const size = endpointRadius(editorPage.classList.contains('mobile-layout') ? 12 : 9)
    for (const point of resizable.waypoints ?? []) {
      ctx.fillRect(point.x - size / 2, point.y - size / 2, size, size)
      ctx.strokeRect(point.x - size / 2, point.y - size / 2, size, size)
    }
    ctx.restore()
  }
  if (gesture?.preview && gesture.kind !== 'station') drawItem(ctx, gesture.preview)
  if (gesture?.area) {
    const { left, top, right, bottom } = gesture.area
    ctx.save()
    ctx.fillStyle = '#4582ed22'
    ctx.strokeStyle = '#174fc9'
    ctx.lineWidth = 2
    ctx.setLineDash([6, 4])
    ctx.fillRect(left, top, right - left, bottom - top)
    ctx.strokeRect(left, top, right - left, bottom - top)
    ctx.restore()
  }
  rink.classList.toggle('select', tool === 'select')
  rink.classList.toggle('dragging', gesture?.kind === 'move')
  if (!resizable) rink.classList.remove('resize-endpoint')
  rink.classList.toggle('edit-curve-point', Boolean(curvePointMode))
  for (const button of toolButtons) {
    button.setAttribute('aria-pressed', String(button.dataset.tool === tool))
  }
  if (tool !== 'order') orderOptionsOpen = false
  orderOptions.hidden = !orderOptionsOpen
  orderButton.setAttribute('aria-expanded', String(orderOptionsOpen))
  orderButton.querySelector('.tool-icon').textContent = orderNumber
  for (const button of orderButtons) {
    button.setAttribute('aria-pressed', String(Number(button.dataset.orderNumber) === orderNumber))
  }
  get('undo').disabled = !undo.length || !!gesture
  get('redo').disabled = !redo.length || !!gesture
  const selectionDisabled = !selected.size || !!gesture
  get('remove').disabled = selectionDisabled
  get('flip-horizontal').disabled = get('flip-vertical').disabled = selectionDisabled
  const item = singleSelectedItem()
  const players = selectedPlayers()
  playerOptions.hidden = !playerOptionsOpen
  playerButton.setAttribute('aria-expanded', String(playerOptionsOpen))
  playerButton.querySelector('.tool-icon').style.setProperty('--icon', playerTeamColors[tool === 'player' ? playerTeam : 'A'])
  for (const button of teamButtons) {
    const team = button.dataset.playerTeam
    const active = tool === 'player' ? playerTeam === team : players.length > 0 && players.every(player => (player.team ?? 'A') === team)
    button.setAttribute('aria-pressed', String(active))
    button.disabled = !!gesture
  }
  const canRotate = rotationLabels.has(item?.type)
  const rotation = get('marker-rotation')
  rotation.hidden = !canRotate
  if (canRotate) {
    get('mobile-rotation-label').textContent = rotationLabels.get(item.type)
    rotation.style.setProperty('--marker-x', (item.x / visibleWidth * 100) + '%')
    rotation.style.setProperty('--marker-y', (item.y / visibleHeight * 100) + '%')
    rotation.classList.toggle('left-of-marker', item.x > visibleWidth * .65)
    for (const button of rotation.querySelectorAll('button')) button.disabled = !!gesture
  }
  let hint = gettext('Drag from the start point to the destination to draw a movement.')
  if (shape === 'curve') hint = gettext('Drag to draw a curve. Move the pointer off the straight path to shape the curve.')
  if (shape === 'freehand') hint = gettext('Drag across the rink to draw a freehand path.')
  if (markers[tool]) hint = gettext('Click the rink to place the marker.')
  if (tool === 'order') hint = gettext('Choose a number from 1 to 9, then click the rink to mark the step.')
  if (tool === 'iceDivider') hint = gettext('Drag horizontally or vertically. The divider snaps to the boards or another divider.')
  if (tool === 'station') hint = gettext('Drag across the rink to draw a practice station.')
  if (tool === 'select') hint = gettext('Click to select, Shift-click to add or remove items, or drag from an empty spot to select an area.')
  if (selected.size > 1) hint = gettext('%(count)d items selected. Drag any selected item to move the group.', { count: selected.size })
  if (resizable) hint = gettext('Drag a circular handle to change the movement length, or drag the line to move it.')
  if (resizable?.type === 'iceDivider') hint = gettext('Drag either end to adjust the divider, or drag the line to move it.')
  if (station) hint = gettext('Drag a corner to resize the station, or drag its border to move it.')
  if (resizable?.waypoints?.length) hint = gettext('Drag the square points to reshape the path.')
  if (curvePointMode === 'add') hint = gettext('Choose where to place the new control point.')
  if (curvePointMode === 'remove') hint = gettext('Select the square control point you want to remove.')
  if (players.length) hint += ' ' + gettext('Choose blue or red in the Player tool to change the selected players.')
  if (canRotate) hint = gettext('Drag to move the marker. Use the rotation buttons to change its angle.')
  if (tool === 'pivot') hint = gettext('Click the rink where the player should pivot.')
  if (tool === 'dive') hint = gettext('Click the rink where the player should dive and get up.')
  if (selected.size) hint += ' ' + gettext('Use the arrow keys to move the selection. Copy and paste with Ctrl+C / Ctrl+V (⌘ on Mac).')
  get('hint').textContent = hint
  syncMobile()
}

function remember(previous = structuredClone(activity.items)) {
  undo.push({ items: previous, layout: activity.layout })
  redo.length = 0
}

function restore(from, to) {
  if (!from.length || gesture) return
  to.push({ items: activity.items, layout: activity.layout })
  Object.assign(activity, from.pop())
  selected.clear()
  render()
}

function removeSelected() {
  if (!selected.size || gesture) return
  remember()
  activity.items = activity.items.filter((_, index) => !selected.has(index))
  selected.clear()
  render()
}

function coordinates(event) {
  const box = rink.getBoundingClientRect()
  const visibleWidth = rinkWidth(activity.layout)
  const visibleHeight = rinkHeight(activity.layout)
  return {
    x: Math.max(0, Math.min(visibleWidth, (event.clientX - box.left) * visibleWidth / box.width)),
    y: Math.max(0, Math.min(visibleHeight, (event.clientY - box.top) * visibleHeight / box.height)),
  }
}

const distance = (a, b) => Math.hypot(b.x - a.x, b.y - a.y)
const arrowOffsets = new Map([
  ['ArrowLeft', [-2, 0]], ['ArrowRight', [2, 0]], ['ArrowUp', [0, -2]], ['ArrowDown', [0, 2]],
])

function selectionOffset({ left, right, top, bottom }, dx, dy) {
  const visibleWidth = rinkWidth(activity.layout)
  const visibleHeight = rinkHeight(activity.layout)
  // Keep existing trajectories editable when a rink layout crops them.
  const maxX = right > visibleWidth ? Math.max(right, width) : visibleWidth
  const maxY = bottom > visibleHeight ? Math.max(bottom, height) : visibleHeight
  return {
    x: Math.max(-Math.max(0, left), Math.min(maxX - right, dx)),
    y: Math.max(-Math.max(0, top), Math.min(maxY - bottom, dy)),
  }
}

function smoothPath(points) {
  if (points.length < 3) return points
  // Round each corner twice while preserving the exact start and end.
  for (let pass = 0; pass < 2; pass++) {
    const rounded = [points[0]]
    for (let i = 1; i < points.length; i++) {
      const a = points[i - 1]
      const b = points[i]
      rounded.push(
        { x: .75 * a.x + .25 * b.x, y: .75 * a.y + .25 * b.y },
        { x: .25 * a.x + .75 * b.x, y: .25 * a.y + .75 * b.y },
      )
    }
    rounded.push(points.at(-1))
    points = rounded
  }
  return points
}

function dividerPoint(point, anchor, exclude) {
  const args = [activity.items, rink.width, rink.height, endpointRadius(12)]
  return anchor ? dividerEnd(anchor, point, ...args, exclude) : snapDivider(point, ...args)
}

function movement(start, end, samples) {
  const item = { type: tool, ...start, endX: end.x, endY: end.y }
  if (shape === 'freehand') {
    const points = [...samples]
    if (distance(points.at(-1), end) > 0) points.push(end)
    item.path = smoothPath(points)
    return item
  }
  const dx = end.x - start.x
  const dy = end.y - start.y
  const length = Math.hypot(dx, dy)
  if (shape === 'straight' || length < 4) return item
  const normal = { x: -dy / length, y: dx / length }
  let deviation = 0
  for (const p of samples) {
    const offset = (p.x - start.x) * normal.x + (p.y - start.y) * normal.y
    if (Math.abs(offset) > Math.abs(deviation)) deviation = offset
  }
  const bend = Math.abs(deviation) > 4 ? deviation * 2 : Math.min(75, length * .35)
  item.bendX = (start.x + end.x) / 2 + normal.x * bend
  item.bendY = (start.y + end.y) / 2 + normal.y * bend
  return item
}

function createMarker(point) {
  const item = { type: tool, ...point }
  if (tool === 'player') item.team = playerTeam
  if (tool === 'order') item.number = orderNumber
  return item
}

function placeMarker(item) {
  remember()
  activity.items.push(item)
  if (rotationLabels.has(item.type)) {
    tool = 'select'
    selected.clear()
    selected.add(activity.items.length - 1)
  }
  render()
}

rink.addEventListener('pointerdown', event => {
  if (event.button !== 0 || gesture) return
  event.preventDefault()
  rink.focus({ preventScroll: true })
  const point = coordinates(event)
  const start = tool === 'iceDivider' ? dividerPoint(point) : point
  if (markers[tool]) {
    if (event.pointerType === 'touch') {
      gesture = { kind: 'marker', preview: createMarker(start), pointer: event.pointerId }
      rink.setPointerCapture(event.pointerId)
      render()
      showMagnifier(event)
    } else {
      placeMarker(createMarker(start))
    }
    return
  }
  if (tool === 'select') {
    const tolerance = Math.max(8, 7 * rinkWidth(activity.layout) / rink.getBoundingClientRect().width)
    const resizable = selectedLine()
    const handleSize = event.pointerType === 'touch' ? 21 : 13
    const curvePoint = resizable && !event.shiftKey ? hitCurvePoint(resizable, start, handleSize) : -1
    const endpoint = resizable && !event.shiftKey ? hitEndpoint(resizable, start, handleSize) : -1
    let hit = endpoint < 0 ? activity.items.findLastIndex(item => item.type !== 'station' && hitsItem(ctx, item, start, tolerance)) : -1
    if (hit < 0 && endpoint < 0) hit = activity.items.findLastIndex(item => item.type === 'station' && hitsItem(ctx, item, start, tolerance))
    const station = selectedStation()
    const corners = station && !event.shiftKey ? stationCorners(station) : []
    const corner = corners.findIndex(point => distance(point, start) <= endpointRadius(handleSize))
    if (curvePointMode === 'remove' && resizable && !event.shiftKey) {
      if (curvePoint < 0) return
      remember()
      const selectedIndex = selected.values().next().value
      const remaining = resizable.waypoints.filter((_, index) => index !== curvePoint)
      activity.items[selectedIndex] = movementWithWaypoints(resizable, remaining)
      curvePointMode = null
      render()
      return
    }
    if (corner >= 0) {
      gesture = { kind: 'station-resize', start, corner: corners[corner], anchor: corners[3 - corner],
        index: selected.values().next().value, before: structuredClone(activity.items), pointer: event.pointerId }
    } else if (curvePointMode === 'add' && resizable && !event.shiftKey) {
      if (endpoint >= 0 || curvePoint >= 0) return
      const before = structuredClone(activity.items)
      const selectedIndex = selected.values().next().value
      const { item, index } = addMovementWaypoint(resizable, start)
      activity.items[selectedIndex] = item
      curvePointMode = null
      gesture = { kind: 'curve-point', start, before, original: item, waypoint: index,
        index: selectedIndex, inserted: true, pointer: event.pointerId }
    } else if (curvePoint >= 0) {
      gesture = { kind: 'curve-point', start, before: structuredClone(activity.items), original: resizable,
        waypoint: curvePoint, index: selected.values().next().value, pointer: event.pointerId }
    } else if (endpoint >= 0) {
      gesture = {
        kind: 'resize', start, endpoint, before: structuredClone(activity.items),
        index: selected.values().next().value, pointer: event.pointerId,
      }
    } else if (hit < 0 || event.shiftKey) {
      gesture = {
        kind: 'area', start, previousSelection: selected, pointer: event.pointerId,
        shift: event.shiftKey, hit,
      }
      selected = event.shiftKey ? new Set(selected) : new Set()
    } else {
      if (!selected.has(hit)) selected = new Set([hit])
      const before = structuredClone(activity.items)
      const bounds = itemBounds([...selected].map(index => before[index]))
      gesture = { kind: 'move', start, before, bounds, pointer: event.pointerId }
    }
  } else if (tool === 'station') {
    const station = selectedStation()
    const corners = station ? stationCorners(station) : []
    const tolerance = endpointRadius(event.pointerType === 'touch' ? 21 : 10)
    const corner = corners.findIndex(point => distance(point, start) <= tolerance)
    const hit = activity.items.findLastIndex(item => item.type === 'station' && hitsItem(ctx, item, start, tolerance))
    if (corner >= 0) {
      gesture = { kind: 'station-resize', start, corner: corners[corner], anchor: corners[3 - corner],
        index: selected.values().next().value, before: structuredClone(activity.items), pointer: event.pointerId }
    } else if (hit >= 0) {
      selected = new Set([hit])
      gesture = { kind: 'move', start, before: structuredClone(activity.items),
        bounds: itemBounds([activity.items[hit]]), pointer: event.pointerId }
    } else {
      selected.clear()
      const used = new Set(activity.items.filter(item => item.type === 'station').map(item => item.hue))
      let hue = 195
      for (let attempt = 0; attempt < 360 && used.has(hue); attempt++) hue = (hue + 137) % 360
      gesture = { kind: 'station', start, hue, pointer: event.pointerId }
    }
  } else {
    gesture = { kind: 'draw', start, samples: [start], pointer: event.pointerId }
  }
  if (gesture) rink.setPointerCapture(event.pointerId)
  render()
  if (gesture.kind !== 'area') showMagnifier(event)
})

function updateGesture(event) {
  const p = coordinates(event)
  if (gesture.kind === 'marker') {
    Object.assign(gesture.preview, p)
    return
  }
  const { start } = gesture
  if (gesture.kind === 'station') {
    gesture.preview = stationBetween(start, p, gesture.hue)
    gesture.overlap = !checkStations([gesture.preview])
    return
  }
  if (gesture.kind === 'station-resize') {
    const { before, index, corner, anchor } = gesture
    const original = before[index]
    const target = {
      x: Math.max(0, Math.min(rink.width, corner.x + p.x - start.x)),
      y: Math.max(0, Math.min(rink.height, corner.y + p.y - start.y)),
    }
    const resized = stationBetween(anchor, target, original.hue)
    gesture.overlap = !checkStations([resized], new Set([index]))
    if (gesture.overlap) return
    gesture.moved = resized.width >= 8 && resized.height >= 8 && distance(corner, target) > .5
    activity.items[index] = gesture.moved ? resized : original
    return
  }
  if (gesture.kind === 'draw') {
    if (tool === 'iceDivider') {
      const end = dividerPoint(p, start)
      gesture.preview = { type: tool, ...start, endX: end.x, endY: end.y }
      return
    }
    if (shape !== 'freehand' || distance(gesture.samples.at(-1), p) >= 6) gesture.samples.push(p)
    gesture.preview = movement(start, p, gesture.samples)
    return
  }
  if (gesture.kind === 'area') {
    if (!gesture.area && distance(start, p) < 6) return
    const left = Math.min(start.x, p.x)
    const top = Math.min(start.y, p.y)
    const right = Math.max(start.x, p.x)
    const bottom = Math.max(start.y, p.y)
    gesture.area = { left, top, right, bottom }
    selected.clear()
    activity.items.forEach((item, index) => {
      const visiblePoints = itemPoints(item)
      if (visiblePoints.every(point => point.x >= left && point.x <= right && point.y >= top && point.y <= bottom)) {
        selected.add(index)
      }
    })
    return
  }
  if (gesture.kind === 'resize') {
    const { before, index, endpoint } = gesture
    const original = before[index]
    const ends = movementEnds(original)
    const moving = ends[endpoint]
    let position = {
      x: Math.max(0, Math.min(rink.width, moving.x + p.x - start.x)),
      y: Math.max(0, Math.min(rink.height, moving.y + p.y - start.y)),
    }
    if (original.type === 'iceDivider') {
      if (distance(start, p) <= .5) position = moving
      else position = dividerPoint(position, ends[1 - endpoint], index)
    }
    gesture.moved = distance(moving, position) > .5 && distance(ends[1 - endpoint], position) >= 8
    activity.items[index] = gesture.moved ? resizeMovement(original, endpoint, position) : original
    return
  }
  if (gesture.kind === 'curve-point') {
    const { original, waypoint, index, inserted } = gesture
    const from = original.waypoints[waypoint]
    const position = {
      x: Math.max(0, Math.min(rink.width, from.x + p.x - start.x)),
      y: Math.max(0, Math.min(rink.height, from.y + p.y - start.y)),
    }
    const waypoints = original.waypoints.map((point, slot) => slot === waypoint ? position : point)
    gesture.moved = inserted || distance(from, position) > .5
    activity.items[index] = gesture.moved ? movementWithWaypoints(original, waypoints) : original
    return
  }
  const { x, y } = selectionOffset(gesture.bounds, p.x - start.x, p.y - start.y)
  const translated = [...selected].map(index => [index, translateItem(gesture.before[index], x, y)])
  gesture.overlap = !checkStations(translated.map(([, item]) => item), selected)
  if (gesture.overlap) return
  gesture.moved = x !== 0 || y !== 0
  for (const [index, item] of translated) activity.items[index] = item
}

rink.addEventListener('pointermove', event => {
  if (!gesture) {
    const resizable = selectedLine()
    const point = resizable && !curvePointMode ? coordinates(event) : null
    rink.classList.toggle('resize-endpoint', Boolean(point
      && (hitEndpoint(resizable, point) >= 0 || hitCurvePoint(resizable, point) >= 0)))
    return
  }
  if (gesture.pointer !== event.pointerId) return
  updateGesture(event)
  render()
  if (gesture.kind !== 'area') showMagnifier(event)
})

rink.addEventListener('pointerup', event => {
  if (gesture?.pointer !== event.pointerId) return
  hideMagnifier()
  updateGesture(event)
  if (gesture.kind === 'marker') {
    const { preview } = gesture
    gesture = null
    placeMarker(preview)
    return
  }
  const { before, preview } = gesture
  if (gesture.overlap) reportStationOverlap()
  if (gesture.kind === 'station' && !gesture.overlap && preview.width >= 8 && preview.height >= 8) {
    remember()
    activity.items.push(preview)
    selected.add(activity.items.length - 1)
  }
  const length = gesture.kind !== 'draw' ? 0 : preview?.path
    ? preview.path.reduce((sum, point, i, path) => i ? sum + distance(path[i - 1], point) : sum, 0)
    : preview && Math.hypot(preview.endX - preview.x, preview.endY - preview.y)
  if (length >= 8) {
    remember()
    activity.items.push(preview.path ? smoothFreehandMovement(preview, gesture.samples) : preview)
  }
  if (gesture.moved) remember(before)
  if (gesture.shift && !gesture.area && gesture.hit >= 0) {
    if (selected.has(gesture.hit)) selected.delete(gesture.hit)
    else selected.add(gesture.hit)
  }
  gesture = null
  render()
})

function cancelGesture(event) {
  if (gesture?.pointer !== event.pointerId) return
  hideMagnifier()
  if (gesture.before) activity.items = gesture.before
  if (gesture.previousSelection) selected = gesture.previousSelection
  gesture = null
  render()
}
rink.addEventListener('pointercancel', cancelGesture)
rink.addEventListener('lostpointercapture', cancelGesture)
const { sync: syncMobile, showMagnifier, hideMagnifier } = setupMobileEditor(editorPage, rink, cancelGesture)

for (const input of document.querySelectorAll('[name=shape]')) {
  input.addEventListener('change', () => {
    shape = input.value
    render()
  })
}
rinkLayout.addEventListener('change', () => {
  remember()
  activity.layout = rinkLayout.value
  selected.clear()
  render()
  fitRink()
})

const fullscreen = get('fullscreen')
const fullscreenLabel = get('fullscreen-label')
let expandedEditor = false
// Keep editor messages and plan-limit actions visible inside native fullscreen.
editorPage.append(get('action-message'), get('action-confirmation'), get('plan-limit-dialog'))

function updateFullscreen() {
  const active = expandedEditor || document.fullscreenElement === editorPage
  editorPage.classList.toggle('editor-fullscreen', active)
  fullscreenLabel.textContent = active ? gettext('Exit Fullscreen') : gettext('Edit in fullscreen mode')
  fullscreen.setAttribute('aria-pressed', String(active))
  for (const control of document.querySelectorAll('.topbar, .site-footer, #upgrade-plan')) {
    control.inert = expandedEditor
  }
  fitRink()
}

fullscreen.addEventListener('click', async () => {
  if (expandedEditor) {
    expandedEditor = false
    updateFullscreen()
    return
  }
  if (document.fullscreenElement === editorPage) {
    await document.exitFullscreen()
    return
  }
  try {
    await editorPage.requestFullscreen()
  } catch {
    expandedEditor = true
    updateFullscreen()
  }
})
document.addEventListener('fullscreenchange', updateFullscreen)
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && curvePointMode) {
    curvePointMode = null
    render()
    return
  }
  if (event.key === 'Escape' && expandedEditor && !editorPage.querySelector('dialog[open]')) {
    expandedEditor = false
    updateFullscreen()
    fullscreen.focus()
  }
})

for (const button of teamButtons) {
  const team = button.dataset.playerTeam
  button.addEventListener('click', () => {
    if (gesture) return
    const players = selectedPlayers()
    if (players.length) {
      if (players.some(player => (player.team ?? 'A') !== team)) {
        remember()
        for (const player of players) player.team = team
      }
    } else {
      playerTeam = team
      tool = 'player'
      selected.clear()
    }
    playerOptionsOpen = false
    render()
    playerButton.focus()
  })
}

get('undo').addEventListener('click', () => restore(undo, redo))
get('redo').addEventListener('click', () => restore(redo, undo))
get('remove').addEventListener('click', removeSelected)

function flipSelection(horizontal) {
  if (gesture || !selected.size) return
  const indices = [...selected]
  const flipped = flipItems(indices.map(index => activity.items[index]), horizontal)
  if (!checkStations(flipped, selected)) {
    reportStationOverlap()
    return
  }
  remember()
  indices.forEach((index, i) => { activity.items[index] = flipped[i] })
  render()
}

get('flip-horizontal').addEventListener('click', () => flipSelection(true))
get('flip-vertical').addEventListener('click', () => flipSelection(false))
for (const button of document.querySelectorAll('[data-rotation]')) {
  button.addEventListener('click', () => {
    const item = singleSelectedItem()
    if (gesture || !rotationLabels.has(item?.type)) return
    remember()
    item.rotation = ((item.rotation ?? 0) + Number(button.dataset.rotation) + 360) % 360
    render()
  })
}

function copySelection() {
  if (gesture || !selected.size) return false
  clipboard = structuredClone(activity.items.filter((_, index) => selected.has(index)))
  pasteCount = 0
  try {
    sessionStorage.setItem(clipboardKey, JSON.stringify(clipboard))
  } catch {
    // The in-memory clipboard still works on this page.
  }
  status(ngettext('Object copied.', '%(count)d objects copied.', clipboard.length))
  return true
}

function pasteSelection() {
  if (gesture || savingDrill) return false
  if (!clipboard.length) {
    try {
      clipboard = JSON.parse(sessionStorage.getItem(clipboardKey)) ?? []
    } catch {
      return false
    }
  }
  if (!Array.isArray(clipboard) || !clipboard.length) return false
  const { left, right, top, bottom } = itemBounds(clipboard)
  const shift = ++pasteCount * 18
  const offset = (start, end, limit) => end + shift <= limit ? shift : -Math.min(shift, Math.max(0, start))
  const x = offset(left, right, rink.width)
  const y = offset(top, bottom, rink.height)
  const pasted = clipboard.map(item => translateItem(item, x, y))
  const pastedStations = pasted.filter(item => item.type === 'station')
  if (!checkStations(pasted) || pastedStations.some((item, index) =>
    pastedStations.slice(index + 1).some(other => stationsOverlap(item, other)))) {
    reportStationOverlap()
    return true
  }
  remember()
  selected.clear()
  for (const item of pasted) {
    selected.add(activity.items.length)
    activity.items.push(item)
  }
  tool = 'select'
  playerOptionsOpen = false
  status(ngettext('Object pasted.', '%(count)d objects pasted.', clipboard.length))
  render()
  return true
}

document.addEventListener('keydown', event => {
  if (event.target.closest('input, textarea, select, [contenteditable], #description-editor, dialog[open]')) return
  const direction = arrowOffsets.get(event.key)
  if (direction && !event.altKey && !event.ctrlKey && !event.metaKey && !gesture && tool === 'select' && selected.size) {
    event.preventDefault()
    const bounds = itemBounds([...selected].map(index => activity.items[index]))
    const { x, y } = selectionOffset(bounds, ...direction)
    if (x || y) {
      const translated = [...selected].map(index => [index, translateItem(activity.items[index], x, y)])
      if (!checkStations(translated.map(([, item]) => item), selected)) {
        reportStationOverlap()
        return
      }
      remember()
      for (const [index, item] of translated) activity.items[index] = item
      render()
    }
    return
  }
  if (event.key === 'Delete') removeSelected()
  if (!(event.ctrlKey || event.metaKey)) return
  const key = event.key.toLowerCase()
  if (key === 'c' && !window.getSelection()?.toString() && copySelection()) event.preventDefault()
  if (key === 'v' && pasteSelection()) event.preventDefault()
  if (event.key.toLowerCase() === 'z') {
    event.preventDefault()
    if (event.shiftKey) restore(redo, undo)
    else restore(undo, redo)
  }
  if (event.key.toLowerCase() === 'y') {
    event.preventDefault()
    restore(redo, undo)
  }
})

function captureText() {
  activity.translations[activeLanguage] = { title: title.value, description: description.getValue() }
}

function renderLanguages() {
  const original = activity.original_language
  languageSelect.replaceChildren()
  for (const [code, name] of Object.entries(languages)) {
    const label = code === original ? gettext('%(language)s (original)', { language: name })
      : activity.translations[code] ? name : gettext('Add %(language)s', { language: name })
    languageSelect.add(new Option(label, code))
  }
  languageSelect.value = activeLanguage
  get('translation-actions').hidden = activeLanguage === original
}

function showLanguage(code) {
  activeLanguage = code
  const text = activity.translations[code]
  title.value = text.title
  description.setValue(text.description ?? '')
  title.lang = get('description-editor').lang = get('description').lang = code
  renderLanguages()
}

languageSelect.addEventListener('change', () => {
  captureText()
  const code = languageSelect.value
  if (!activity.translations[code]) {
    const current = activity.translations[activeLanguage]
    if (!activity.id && !current.title.trim() && !current.description.trim()) {
      delete activity.translations[activeLanguage]
      activity.original_language = code
    }
    activity.translations[code] = emptyText()
  }
  resetDrillGeneration?.()
  showLanguage(code)
  title.focus()
})

get('make-original').addEventListener('click', () => {
  activity.original_language = activeLanguage
  renderLanguages()
})

get('remove-translation').addEventListener('click', async () => {
  if (activeLanguage === activity.original_language) return
  if (!await confirmAction(gettext('Remove this translation?'), gettext('Remove translation'), true)) return
  delete activity.translations[activeLanguage]
  resetDrillGeneration?.()
  showLanguage(activity.original_language)
})

function validTranslations() {
  captureText()
  for (const [code, text] of Object.entries(activity.translations)) {
    if (text.title.trim()) continue
    if (activeLanguage !== code) {
      resetDrillGeneration?.()
      showLanguage(code)
    }
    const sheet = get('mobile-editor-sheet')
    if (editorPage.classList.contains('mobile-layout') && !sheet.open) {
      document.querySelector('[data-editor-panel="drill-details-panel"]').click()
    }
    title.value = text.title = ''
    title.reportValidity()
    return false
  }
  return true
}
function renderLevels() {
  const active = activity.min_level != null && activity.max_level != null
  const low = active ? levels.indexOf(activity.min_level) : 0
  const high = active ? levels.indexOf(activity.max_level) : levels.length - 1
  minLevel.value = low
  maxLevel.value = high
  const lowLabel = levelTicks[low].textContent
  const highLabel = levelTicks[high].textContent
  minLevel.setAttribute('aria-valuetext', lowLabel)
  maxLevel.setAttribute('aria-valuetext', highLabel)
  levelPicker.style.setProperty('--level-start', low / (levels.length - 1) * 100 + '%')
  levelPicker.style.setProperty('--level-end', high / (levels.length - 1) * 100 + '%')
  levelPicker.classList.toggle('level-selected', active)
  levelPicker.classList.toggle('level-overlap', low === high)
  levelSummary.value = active ? (low === high ? lowLabel : lowLabel + ' – ' + highLabel) : levelSummary.dataset.empty
  for (const [index, tick] of levelTicks.entries()) {
    tick.classList.toggle('selected-level', active && index >= low && index <= high)
  }
  clearLevels.disabled = !active
}
for (const handle of [minLevel, maxLevel]) {
  handle.addEventListener('input', () => {
    const low = minLevel.valueAsNumber
    const high = maxLevel.valueAsNumber
    activity.min_level = levels[handle === minLevel ? Math.min(low, high) : low]
    activity.max_level = levels[handle === maxLevel ? Math.max(low, high) : high]
    renderLevels()
  })
}
clearLevels.addEventListener('click', () => {
  delete activity.min_level
  delete activity.max_level
  renderLevels()
  minLevel.focus()
})

function hasUnsavedChanges() {
  captureText()
  return JSON.stringify(activity) !== baseline
}

function drillSnapshot() {
  return structuredClone({
    title: title.value, description: description.getValue(), layout: activity.layout, items: activity.items,
    min_level: activity.min_level, max_level: activity.max_level,
  })
}

function drillTexts() {
  return structuredClone({
    ...activity.translations,
    [activeLanguage]: { title: title.value, description: description.getValue() },
  })
}

const resetDrillGeneration = setupDrillGeneration(drillSnapshot, drillTexts, (draft, parts) => {
  if (gesture || savingDrill || submittingDrill) return false
  if (parts.diagram) {
    remember()
    activity.layout = draft.layout
    activity.items = structuredClone(draft.items)
    selected.clear()
    tool = 'select'
    playerOptionsOpen = false
    orderOptionsOpen = false
    if (!activity.min_level && draft.min_level) {
      activity.min_level = draft.min_level
      activity.max_level = draft.max_level
      renderLevels()
    }
  }
  if (parts.description) description.setValue(draft.description)
  if ((parts.description || parts.diagram) && !title.value.trim()) title.value = draft.title
  if (parts.translation) {
    captureText()
    const { language, title: translatedTitle, description: translatedDescription } = parts.translation
    const existing = activity.translations[language]
    activity.translations[language] = {
      title: existing?.title.trim() ? existing.title : translatedTitle,
      description: translatedDescription,
    }
    if (!parts.description && !parts.diagram) showLanguage(language)
    else renderLanguages()
  }
  render()
  return true
})

function confirmDiscard() {
  return confirmAction(gettext('Discard unsaved changes?'), gettext('Discard changes'), true)
}

function load(next, publicationStatus = '', selectedLanguage = preferredLanguage) {
  pendingDrillId = undefined
  pendingCopyId = undefined
  if (publicPdfLink) publicPdfLink.checked = false
  publication = publicationStatus
  activity = structuredClone(next)
  if (!activity.translations) {
    // The sample drill is already localized by the server.
    activity.original_language = preferredLanguage
    activity.translations = { [preferredLanguage]: { title: activity.title, description: activity.description } }
  }
  delete activity.title
  delete activity.description
  for (const [code, text] of Object.entries(activity.translations)) {
    activity.translations[code] = { title: text.title, description: text.description ?? '' }
  }
  showLanguage(activity.translations[selectedLanguage] ? selectedLanguage : activity.original_language)
  captureText()
  baseline = JSON.stringify(activity)
  renderLevels()
  undo.length = redo.length = 0
  selected.clear()
  tool = 'select'
  playerOptionsOpen = false
  updateSaveControls()
  render()
}

get('new').addEventListener('click', async () => {
  if (gesture || savingDrill || submittingDrill || (hasUnsavedChanges() && !await confirmDiscard())) return
  if (demo) {
    load(initialDrill)
    return
  }
  if (restoreDemo) clearDemoDraft()
  resetDrillGeneration?.()
  load(fresh())
  history.replaceState(history.state, '', appUrl('editor'))
  title.focus()
  showActionMessage(gettext('New drill.'))
})

function updateSaveControls() {
  if (!demo) save.textContent = editingPublication ? gettext('Update platform drill')
    : editorialOwner ? gettext('Save editorial copy')
    : activity.id ? gettext('Update Drill') : gettext('Save Drill')
  save.disabled = saveCopy.disabled = !libraryReady || savingDrill || submittingDrill
  saveCopy.hidden = Boolean(editorialOwner) || !activity.id
  if (publicPdfLink) publicPdfLink.disabled = !activity.id || savingDrill
  if (sharePlatform) {
    sharePlatform.dataset.publication = publication
    sharePlatform.disabled = Boolean(publication) || !libraryReady || !activity.id || savingDrill || submittingDrill
    sharePlatform.textContent = publication === 'pending' ? gettext('Pending editorial review')
      : publication === 'published' ? gettext('Published on Platform') : gettext('Share with the platform')
  }
  syncMobile()
}

sharePlatform?.addEventListener('click', async () => {
  if (gesture || sharePlatform.disabled) return
  submittingDrill = true
  updateSaveControls()
  try {
    if (!await confirmAction([
      get('publish-platform-help').textContent,
      gettext('Submit a copy of the last saved version for editorial review? Your original drill will stay in your library.'),
    ].join('\n\n'), gettext('Submit for review'))) return
    const result = await submitPlatformDrill(activity.id)
    publication = result.status
    showActionMessage(publication === 'published' ? gettext('Published on Platform') : gettext('Drill submitted for editorial review.'))
  } catch (error) {
    showActionMessage(error.message || gettext('Could not submit the drill for editorial review.'))
  } finally {
    submittingDrill = false
    updateSaveControls()
  }
})

async function persistDrill(nameForCopy) {
  if (gesture || savingDrill || submittingDrill || !libraryReady) return
  const makingCopy = nameForCopy !== undefined
  const newRecord = makingCopy || !activity.id
  const saved = structuredClone(activity)
  const language = activeLanguage
  for (const [code, text] of Object.entries(saved.translations)) {
    text.title = text.title.trim()
    if (makingCopy) text.title = code === language ? nameForCopy : prefixedCopyName(text.title, code)
  }
  if (makingCopy) saved.id = pendingCopyId ??= newRecordId()
  else saved.id ??= (pendingDrillId ??= newRecordId())
  savingDrill = true
  updateSaveControls()
  copySubmit.disabled = copyCancel.disabled = copyName.disabled = true
  try {
    if (editorialOwner) {
      const endpoint = editingPublication ? 'admin/published-drills/' : 'admin/platform-drills/'
      const result = await request(endpoint + editorialOwner + '/' + saved.id,
        'PUT', { drill: saved, revision: editorialRevision })
      editorialRevision = result.revision
    } else await saveRecord('drills', saved)
    if (restoreDemo) clearDemoDraft()
    const count = get('activity-count')
    if (newRecord) count.textContent = Number(count.textContent) + 1
    if (makingCopy) {
      load(saved, '', language)
      copyDialog.close()
    } else {
      activity.id = saved.id
      captureText()
      for (const [code, text] of Object.entries(activity.translations)) {
        if (text.title.trim() === saved.translations[code]?.title) {
          text.title = text.title.trim()
          if (code === activeLanguage) title.value = text.title
        }
      }
      baseline = JSON.stringify(saved)
    }
    if (!editorialOwner) history.replaceState(history.state, '', appUrl('editor/' + saved.id))
    status('')
    showActionMessage(editingPublication ? gettext('Platform drill updated.')
      : editorialOwner ? gettext('Editorial copy saved.')
      : makingCopy ? gettext('Saved a copy as “%(title)s”.', { title: saved.translations[language].title })
      : newRecord ? gettext('Drill saved to the library.') : gettext('Drill updated.'))
  } catch (error) {
    if (!showPlanLimit(error)) showActionMessage(error.message || gettext('Could not save the drill. Try again.'))
  } finally {
    savingDrill = false
    copySubmit.disabled = copyCancel.disabled = copyName.disabled = false
    updateSaveControls()
  }
}

function clearDemoDraft() {
  try {
    localStorage.removeItem(demoDraftKey)
  } catch {
    // The drill can still be saved to the account if browser storage is unavailable.
  }
}

function readDemoDraft() {
  try {
    const draft = JSON.parse(localStorage.getItem(demoDraftKey))
    if (draft?.translations?.[draft.original_language] && Array.isArray(draft.items)
        && ['full', 'half', 'quarter'].includes(draft.layout)
        && Object.entries(draft.translations).every(([code, text]) =>
          Object.hasOwn(languages, code) && typeof text.title === 'string' && typeof text.description === 'string')) {
      return { ...draft, id: null }
    }
    if (draft && typeof draft.title === 'string' && typeof draft.description === 'string'
        && ['full', 'half', 'quarter'].includes(draft.layout) && Array.isArray(draft.items)) {
      const restored = { id: null, title: draft.title, description: draft.description, layout: draft.layout, items: draft.items }
      const supported = levels.includes(draft.min_level) && levels.includes(draft.max_level)
      if (supported && draft.min_level <= draft.max_level) {
        restored.min_level = draft.min_level
        restored.max_level = draft.max_level
      }
      return restored
    }
  } catch {
    // Fall back to the original sample if the draft is unavailable.
  }
  return initialDrill
}

save.addEventListener('click', () => {
  if (gesture || !validTranslations()) return
  get('mobile-editor-sheet')?.close()
  if (!demo) {
    persistDrill()
    return
  }
  try {
    localStorage.setItem(demoDraftKey, JSON.stringify(activity))
  } catch {
    showActionMessage(gettext('This browser could not keep your sample drill. Enable browser storage and try again.'))
    return
  }
  location.assign(editorPage.dataset.saveUrl)
})

const drillPreview = get('preview-drill') ?? get('preview-demo')
if (drillPreview) {
  drillPreview.addEventListener('click', async () => {
    if (gesture) return
    if (document.fullscreenElement === editorPage) await document.exitFullscreen()
    if (expandedEditor) {
      expandedEditor = false
      updateFullscreen()
    }
    const { presentPlan } = await import('./plan-viewer.js')
    captureText()
    const text = activity.translations[activeLanguage]
    const drill = { ...structuredClone(activity), ...text, title: text.title.trim() || gettext('Untitled Drill') }
    presentPlan(drill.title, [drill], { auto: true, language: activeLanguage })
  })
}
const copyPrefixes = { fr: 'Copie de :', en: 'Copy of :' }
function prefixedCopyName(name, code = activeLanguage) {
  return (copyPrefixes[code] + ' ' + name).slice(0, copyName.maxLength).trimEnd()
}

saveCopy.addEventListener('click', () => {
  if (gesture || savingDrill || !activity.id) return
  if (!validTranslations()) return
  copyName.value = prefixedCopyName(title.value.trim())
  copyName.setCustomValidity('')
  copyDialog.showModal()
  copyName.select()
})
copyName.addEventListener('input', () => copyName.setCustomValidity(''))
copyCancel.addEventListener('click', () => copyDialog.close())
copyDialog.addEventListener('cancel', event => {
  if (savingDrill) event.preventDefault()
})
get('copy-drill-form').addEventListener('submit', event => {
  event.preventDefault()
  const name = copyName.value.trim()
  const copyPrefix = copyPrefixes[activeLanguage]
  const title = name.startsWith(copyPrefix + ' ') ? name : prefixedCopyName(name)
  const savedName = JSON.parse(baseline).translations[activeLanguage]?.title.trim().toLowerCase()
  copyName.setCustomValidity(!name || name === copyPrefix || title.toLowerCase() === savedName
    ? gettext('Enter a name different from the original drill.') : '')
  if (copyName.reportValidity()) persistDrill(title)
})

async function exportDrill(button, format) {
  if (gesture || savingDrill) return
  captureText()
  const snapshot = structuredClone(activity)
  const saved = Boolean(snapshot.id) && JSON.stringify(snapshot) === baseline
  Object.assign(snapshot, snapshot.translations[activeLanguage])
  if (get('plan-viewer').open) {
    const { currentPresentedDrill } = await import('./plan-viewer.js')
    Object.assign(snapshot, currentPresentedDrill())
  }
  const createLink = format === 'pdf' && (freePdf || publicPdfLink?.checked)
  if (createLink && !saved) {
    showActionMessage(gettext('Save your changes before exporting with a public QR code.'))
    return
  }
  button.disabled = true
  try {
    const token = createLink ? (await drillShareLink(snapshot.id, 'PUT')).token : null
    await exportActivity(snapshot, format, token)
    if (format === 'png') showActionMessage(gettext('PNG file ready.'))
  } catch {
    showActionMessage(format === 'pdf' ? gettext('Could not generate the PDF.')
      : gettext('Could not generate the PNG file.'))
  } finally {
    button.disabled = false
  }
}

for (const format of ['pdf', 'png']) {
  const buttons = [get(format), ...document.querySelectorAll(`[data-preview-${format}]`)]
  for (const button of buttons) {
    button.addEventListener('click', () => exportDrill(button, format))
  }
}

load((restoreDemo ? readDemoDraft() : initialDrill) ?? fresh(), sharePlatform?.dataset.publication)
fitRink()

if (!demo && !editorialOwner) await prepareLibrary()
if (get('status').textContent === gettext('Loading the editor…')) status('')
libraryReady = true
updateSaveControls()
if (drillPreview) drillPreview.disabled = false

document.addEventListener('click', async event => {
  const link = event.target.closest('a[href]')
  if (!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey ||
      event.altKey || link.target || link.hasAttribute('download') || link.origin !== location.origin ||
      (link.hash && link.pathname === location.pathname && link.search === location.search) ||
      !hasUnsavedChanges()) return
  event.preventDefault()
  if (await confirmDiscard()) location.assign(link.href)
})

document.querySelector('.language-picker')?.addEventListener('submit', async event => {
  if (!hasUnsavedChanges()) return
  event.preventDefault()
  if (await confirmDiscard()) event.target.submit()
})

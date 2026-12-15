import { gettext } from './i18n.js'
export const width = 1000
export const height = 460

const rinkLogo = new Image()
rinkLogo.src = new URL('./rink-logo.webp', import.meta.url).href
await rinkLogo.decode().catch(() => {})

export function rinkWidth(layout) {
  return layout === 'half' || layout === 'quarter' ? width / 2 : width
}

export function rinkHeight(layout) {
  // Leave room below the centerline for the entire 30-unit goal crease.
  return layout === 'quarter' ? height / 2 + 38 : height
}

export const playerTeamColors = { A: '#174fc9', B: '#bb3345' }

export const asymmetricMarkers = new Set(['stick', 'pivot', 'dive', 'pucks', 'start'])

export const markers = {
  player: [gettext('Player'), 'P', playerTeamColors.A],
  cone: [gettext('Cone'), '▲', '#db561b'],
  jumpBar: [gettext('Bar'), '▬', '#111111'],
  stick: [gettext('Stick'), '', '#23364d'],
  coach: [gettext('Coach'), 'C', '#7947ad'],
  goal: [gettext('Goal'), '∩', '#bb3345'],
  goalie: [gettext('Goalie'), 'G', '#157869'],
  puck: [gettext('Puck'), '●', '#142742'],
  pucks: [gettext('Puck pile'), '⠿', '#142742'],
  shot: [gettext('Shot on goal'), '◎', '#bb3345'],
  order: [gettext('Step number'), '1', '#223955'],
  referee: [gettext('Referee'), 'R', '#111111'],
  start: [gettext('Start'), '▶', '#157869'],
  end: [gettext('End'), '■', '#bb3345'],
  pivot: [gettext('Pivot'), '', '#b45309'],
  dive: [gettext('Dive and get up'), '', '#0d627b'],
}

export const movements = {
  forward: [gettext('Skate forward'), '⟶', '#174fc9'],
  carry: [gettext('Forward with puck'), '∿', '#174fc9'],
  stop: [gettext('Forward and stop'), '⇥', '#174fc9'],
  carryStop: [gettext('Forward with puck and stop'), '∿', '#174fc9'],
  backward: [gettext('Skate backward'), '◠◡', '#7947ad'],
  backwardPuck: [gettext('Backward with puck'), '◠◡', '#7947ad'],
  backwardStop: [gettext('Backward and stop'), '◠◡', '#7947ad'],
  backwardPuckStop: [gettext('Backward with puck and stop'), '◠◡', '#7947ad'],
  pass: [gettext('Pass'), '⇢', '#157869'],
  puckDirection: [gettext('Puck direction'), '', '#111'],
}

export function movementLegend(items) {
  const used = new Set(items.map(item => item.type))
  const types = [...Object.keys(movements), 'pivot', 'dive', 'shot', 'start', 'end']
  return types.filter(type => used.has(type)).map(type => ({
    type,
    label: (movements[type] ?? markers[type])[0],
  }))
}

export function drawMovementSample(ctx, type, x, y) {
  if (movements[type]) drawItem(ctx, { type, x: x + 16, y, endX: x + 112, endY: y })
  else drawItem(ctx, { type, x: x + 60, y })
}

export function drawRink(ctx, clear = true) {
  if (clear) ctx.clearRect(0, 0, width, height)
  ctx.beginPath()
  ctx.roundRect(3, 3, width - 6, height - 6, 90)
  ctx.save()
  ctx.clip()
  ctx.fillStyle = '#f9fcff'
  ctx.fillRect(0, 0, width, height)

  if (rinkLogo.naturalWidth) {
    const logos = [[48, 96, .14, -Math.PI / 2], [500, 190, .20, 0], [952, 96, .14, Math.PI / 2]]
    for (const [x, logoWidth, opacity, angle] of logos) {
      const logoHeight = logoWidth * rinkLogo.naturalHeight / rinkLogo.naturalWidth
      ctx.save()
      ctx.translate(x, height / 2)
      ctx.rotate(angle)
      ctx.globalAlpha = opacity
      ctx.drawImage(rinkLogo, -logoWidth / 2, -logoHeight / 2, logoWidth, logoHeight)
      ctx.restore()
    }
  }

  for (const [x, color, weight] of [
    [93, '#e17c8b', 2], [350, '#78a1eb', 8], [500, '#e17c8b', 6],
    [650, '#78a1eb', 8], [907, '#e17c8b', 2],
  ]) {
    ctx.beginPath()
    ctx.moveTo(x, 0)
    ctx.lineTo(x, height)
    ctx.strokeStyle = color
    ctx.lineWidth = weight
    ctx.stroke()
  }
  for (const [x, y, radius] of [
    [500, 230, 68], [211, 117, 62], [211, 343, 62], [789, 117, 62], [789, 343, 62],
    [384, 117, 0], [384, 343, 0], [616, 117, 0], [616, 343, 0],
  ]) {
    const color = x === 500 ? '#78a1eb' : '#e17c8b'
    if (radius) {
      ctx.beginPath()
      ctx.arc(x, y, radius, 0, 2 * Math.PI)
      ctx.strokeStyle = color
      ctx.lineWidth = 2
      ctx.stroke()
    }
    dot(ctx, x, y, 5, color)
  }
  for (const x of [93, 907]) {
    ctx.beginPath()
    const angle = x === 93 ? -Math.PI / 2 : Math.PI / 2
    ctx.arc(x, 230, 30, angle, angle + Math.PI)
    ctx.fillStyle = '#dceaff'
    ctx.fill()
    ctx.strokeStyle = '#e17c8b'
    ctx.lineWidth = 2
    ctx.stroke()
  }
  ctx.restore()
  ctx.beginPath()
  ctx.roundRect(3, 3, width - 6, height - 6, 90)
  ctx.strokeStyle = '#263f61'
  ctx.lineWidth = 6
  ctx.stroke()
}

function dot(ctx, x, y, radius, color) {
  ctx.beginPath()
  ctx.arc(x, y, radius, 0, 2 * Math.PI)
  ctx.fillStyle = color
  ctx.fill()
}

function drawMarker(ctx, item) {
  const [, icon, markerColor] = markers[item.type]
  const color = item.type === 'player' && item.team === 'B' ? playerTeamColors.B : markerColor
  ctx.translate(item.x, item.y)
  if (item.type !== 'cone') ctx.rotate((item.rotation ?? 0) * Math.PI / 180)
  if (item.mirrored && asymmetricMarkers.has(item.type)) ctx.scale(-1, 1)
  ctx.fillStyle = color
  ctx.strokeStyle = color
  ctx.lineWidth = 3
  switch (item.type) {
    case 'cone':
      ctx.beginPath()
      ctx.moveTo(0, -15)
      ctx.lineTo(12, 11)
      ctx.lineTo(-12, 11)
      ctx.closePath()
      ctx.fill()
      ctx.fillStyle = 'white'
      ctx.fillRect(-5, 2, 10, 2)
      break
    case 'jumpBar':
      ctx.fillRect(-12, -3, 24, 6)
      ctx.fillStyle = '#bb3345'
      ctx.fillRect(-14, -6, 4, 12)
      ctx.fillRect(10, -6, 4, 12)
      break
    case 'stick':
      ctx.lineCap = 'round'
      ctx.lineWidth = 3.5
      ctx.beginPath()
      ctx.moveTo(-12, -11)
      ctx.lineTo(5, 8)
      ctx.stroke()
      ctx.lineWidth = 5
      ctx.beginPath()
      ctx.moveTo(5, 8)
      ctx.quadraticCurveTo(8, 12, 13, 9)
      ctx.stroke()
      break
    case 'goal':
      ctx.fillRect(-15, 9, 30, 3)
      ctx.beginPath()
      ctx.roundRect(-15, -10, 30, 20, [8, 8, 2, 2])
      ctx.fillStyle = '#fff0f1'
      ctx.fill()
      for (const x of [-8, 0, 8]) {
        ctx.moveTo(x, -9)
        ctx.lineTo(x, 9)
      }
      ctx.moveTo(-14, 0)
      ctx.lineTo(14, 0)
      ctx.stroke()
      break
    case 'pucks':
      for (const [x, y] of [[-8, -6], [7, -8], [0, 1], [-10, 8], [10, 8]]) {
        dot(ctx, x, y, 5, color)
      }
      break
    case 'referee':
      dot(ctx, 0, 0, 14, color)
      dot(ctx, 0, 0, 11.5, 'white')
      ctx.clip()
      ctx.fillStyle = color
      ctx.fillRect(-9, -12, 3, 24)
      ctx.fillRect(6, -12, 3, 24)
      ctx.font = 'bold 13px system-ui'
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillText(icon, 0, 0)
      break
    case 'shot':
      dot(ctx, 0, 0, 14, color)
      dot(ctx, 0, 0, 10, 'white')
      dot(ctx, 0, 0, 5, color)
      break
    case 'puck':
      dot(ctx, 0, 0, 7, color)
      break
    case 'dive':
      ctx.lineCap = ctx.lineJoin = 'round'
      ctx.beginPath()
      ctx.moveTo(-12, 13)
      ctx.lineTo(12, 13)
      ctx.moveTo(-6, -10)
      ctx.lineTo(-6, 6)
      ctx.moveTo(-10, 2)
      ctx.lineTo(-6, 6)
      ctx.lineTo(-2, 2)
      ctx.moveTo(6, 6)
      ctx.lineTo(6, -10)
      ctx.moveTo(2, -6)
      ctx.lineTo(6, -10)
      ctx.lineTo(10, -6)
      ctx.stroke()
      break
    case 'pivot':
      ctx.lineCap = ctx.lineJoin = 'round'
      for (const start of [-Math.PI / 2, Math.PI / 2]) {
        const end = start + Math.PI * .8
        ctx.beginPath()
        ctx.arc(0, 0, 12, start, end)
        ctx.stroke()
        ctx.save()
        ctx.translate(12 * Math.cos(end), 12 * Math.sin(end))
        ctx.rotate(end + Math.PI / 2)
        ctx.beginPath()
        ctx.moveTo(-5, -5)
        ctx.lineTo(0, 0)
        ctx.lineTo(-5, 5)
        ctx.stroke()
        ctx.restore()
      }
      break
    default:
      const numbered = item.type === 'order'
      dot(ctx, 0, 0, numbered ? 10 : 14, color)
      ctx.font = numbered ? 'bold 12px system-ui' : 'bold 15px system-ui'
      ctx.textAlign = 'center'
      ctx.textBaseline = 'middle'
      ctx.fillStyle = 'white'
      ctx.fillText(numbered ? String(item.number) : icon, 0, 0)
  }
}

function pointAt(item, t) {
  const { x, y, endX, endY, bendX, bendY } = item
  if (bendX === undefined) return { x: x + (endX - x) * t, y: y + (endY - y) * t }
  const u = 1 - t
  return {
    x: u * u * x + 2 * u * t * bendX + t * t * endX,
    y: u * u * y + 2 * u * t * bendY + t * t * endY,
  }
}

export function itemPoints(item) {
  if (item.type === 'station') return [item, { x: item.x + item.width, y: item.y + item.height }]
  if (item.path) return item.path
  if (item.bendX !== undefined) {
    const points = [pointAt(item, 0), pointAt(item, 1)]
    for (const [start, bend, end] of [[item.x, item.bendX, item.endX], [item.y, item.bendY, item.endY]]) {
      const t = (start - bend) / (start - 2 * bend + end)
      if (t > 0 && t < 1) points.push(pointAt(item, t))
    }
    return points
  }
  return movements[item.type] || item.type === 'iceDivider' ? [item, { x: item.endX, y: item.endY }] : [item]
}

function carriesPuck(item) {
  return ['carry', 'carryStop', 'backwardPuck', 'backwardPuckStop'].includes(item.type)
}

function movesBackward(item) {
  return ['backward', 'backwardPuck', 'backwardStop', 'backwardPuckStop'].includes(item.type)
}

function traceMovement(ctx, item, puckPositions) {
  const backward = movesBackward(item)
  if (backward || carriesPuck(item)) {
    tracePatternedMovement(ctx, item, backward, carriesPuck(item) ? puckPositions : undefined)
    return
  }
  ctx.beginPath()
  ctx.moveTo(item.x, item.y)
  if (item.path) {
    for (const point of item.path.slice(1)) ctx.lineTo(point.x, point.y)
  } else if (item.bendX === undefined) ctx.lineTo(item.endX, item.endY)
  else ctx.quadraticCurveTo(item.bendX, item.bendY, item.endX, item.endY)
}

export function movementPath(item) {
  return item.path ?? Array.from(
    { length: item.bendX === undefined ? 2 : 33 },
    (_, index) => pointAt(item, index / (item.bendX === undefined ? 1 : 32)),
  )
}

function tracePatternedMovement(ctx, item, separated, puckPositions) {
  const points = movementPath(item)
  const segments = []
  let totalLength = 0
  for (let index = 1; index < points.length; index++) {
    const a = points[index - 1]
    const b = points[index]
    const dx = b.x - a.x
    const dy = b.y - a.y
    const length = Math.hypot(dx, dy)
    if (!length) continue
    segments.push({ a, dx: dx / length, dy: dy / length, start: totalLength })
    totalLength += length
  }

  ctx.beginPath()
  if (!segments.length) return

  // Sample by distance to keep the pattern evenly spaced on curves and freehand tracks.
  const patternStart = separated ? Math.min(3, totalLength / 3) : 0
  const end = totalLength - (separated ? 0 : Math.min(9, totalLength / 3))
  let segmentIndex = 0
  function sample(distance, offset = 0) {
    while (segments[segmentIndex + 1]?.start <= distance) segmentIndex++
    const { a, dx, dy, start } = segments[segmentIndex]
    return {
      x: a.x + dx * (distance - start) - dy * offset,
      y: a.y + dy * (distance - start) + dx * offset,
    }
  }
  if (puckPositions) {
    for (let distance = Math.min(patternStart + 24, (patternStart + end) / 2); distance < end; distance += 48) {
      puckPositions.push(sample(distance))
    }
    segmentIndex = 0
  }
  function plot(distance, offset, startStroke = false) {
    const { x, y } = sample(distance, offset)
    if (startStroke) ctx.moveTo(x, y)
    else ctx.lineTo(x, y)
  }

  if (separated) {
    const patternedLength = end - patternStart
    const count = Math.max(1, Math.round(patternedLength / 14))
    const radius = patternedLength / count / 2
    for (let arc = 0; arc < count; arc++) {
      const direction = arc % 2 === 0 ? 1 : -1
      for (let step = 0; step <= 10; step++) {
        const angle = .7 + (Math.PI - 1.4) * step / 10
        const distance = patternStart + radius * (2 * arc + 1 - Math.cos(angle))
        plot(distance, direction * radius * Math.sin(angle), step === 0)
      }
    }
    return
  }

  const amplitude = Math.min(6, end / 3)
  const steps = Math.ceil(end / 1.5)
  plot(0, 0, true)
  for (let step = 1; step <= steps; step++) {
    const distance = end * step / steps
    const offset = amplitude * Math.sin(distance * 2 * Math.PI / 21) * Math.min(1, (end - distance) / 6)
    plot(distance, offset)
  }
}

function tracePuckDirection(ctx, item) {
  const points = movementPath(item)
  ctx.beginPath()
  for (const offset of [-2.5, 2.5]) {
    points.forEach((point, index) => {
      const before = points[Math.max(0, index - 1)]
      const after = points[Math.min(points.length - 1, index + 1)]
      const angle = Math.atan2(after.y - before.y, after.x - before.x)
      const trim = index === points.length - 1 ? Math.min(5, Math.hypot(point.x - before.x, point.y - before.y)) : 0
      const x = point.x - Math.sin(angle) * offset - Math.cos(angle) * trim
      const y = point.y + Math.cos(angle) * offset - Math.sin(angle) * trim
      if (index === 0) ctx.moveTo(x, y)
      else ctx.lineTo(x, y)
    })
  }
}

function drawMovement(ctx, item) {
  const [, , color] = movements[item.type]
  ctx.strokeStyle = ctx.fillStyle = color
  const puckDirection = item.type === 'puckDirection'
  ctx.lineWidth = puckDirection ? 1.5 : 2
  ctx.lineCap = ctx.lineJoin = 'round'
  if (item.type === 'pass') ctx.setLineDash([6, 6])
  const puckPositions = []
  if (puckDirection) tracePuckDirection(ctx, item)
  else traceMovement(ctx, item, puckPositions)
  ctx.stroke()
  ctx.setLineDash([])
  for (const { x, y } of puckPositions) {
    dot(ctx, x, y, 5.4, 'white')
    dot(ctx, x, y, 4, color)
  }

  const end = { x: item.endX, y: item.endY }
  const beforeEnd = item.path?.at(-2) ?? pointAt(item, .98)
  const endAngle = Math.atan2(end.y - beforeEnd.y, end.x - beforeEnd.x)
  const backward = movesBackward(item)
  const tip = backward ? item : end
  const afterStart = backward ? item.path?.[1] ?? pointAt(item, .02) : null
  const angle = backward ? Math.atan2(afterStart.y - item.y, afterStart.x - item.x) : endAngle

  ctx.save()
  ctx.translate(tip.x, tip.y)
  ctx.rotate(angle)
  ctx.beginPath()
  const arrowLength = puckDirection ? 11 : 13
  const arrowHalfWidth = puckDirection ? 5.5 : 7
  ctx.moveTo(-arrowLength, -arrowHalfWidth)
  ctx.lineTo(0, 0)
  ctx.lineTo(-arrowLength, arrowHalfWidth)
  ctx.stroke()
  ctx.restore()

  if (['stop', 'carryStop', 'backwardStop', 'backwardPuckStop'].includes(item.type)) {
    ctx.translate(end.x, end.y)
    ctx.rotate(endAngle)
    ctx.beginPath()
    ctx.moveTo(4, -10)
    ctx.lineTo(4, 10)
    ctx.stroke()
  }
}

function stationLetter(index) {
  let letter = ''
  for (let number = index + 1; number > 0; number = Math.floor((number - 1) / 26)) {
    letter = String.fromCharCode(65 + (number - 1) % 26) + letter
  }
  return letter
}

function stationLabelPosition(item, textWidth) {
  const labelHeight = 16
  const margin = 6
  const cornerCenter = 93
  const radius = cornerCenter - margin
  const top = Math.max(margin, Math.min(height - margin - labelHeight, item.y + 3))
  function iceInset(y) {
    const offset = Math.max(0, cornerCenter - y, y + labelHeight - (height - cornerCenter))
    return cornerCenter - Math.sqrt(Math.max(0, radius ** 2 - offset ** 2))
  }
  const bottom = Math.min(height - margin - labelHeight, item.y + item.height - labelHeight - 3)
  for (let y = top; y <= bottom; y++) {
    const inset = iceInset(y)
    const x = Math.max(item.x + 5, inset)
    if (x + textWidth <= Math.min(item.x + item.width - 5, width - inset)) return { x, y }
  }
  // A station can be too small or too deeply clipped to hold the entire label.
  const inset = iceInset(top)
  return { x: Math.max(inset, Math.min(width - inset - textWidth, item.x + 5)), y: top }
}

export function drawItem(ctx, item, selected = false, stationIndex = 0) {
  ctx.save()
  if (item.type === 'station') {
    ctx.beginPath()
    ctx.roundRect(3, 3, width - 6, height - 6, 90)
    ctx.clip()
    ctx.fillStyle = `hsl(${item.hue} 80% 50% / .17)`
    ctx.strokeStyle = `hsl(${item.hue} 68% 36% / ${selected ? 1 : .65})`
    ctx.lineWidth = selected ? 3 : 1.5
    ctx.fillRect(item.x, item.y, item.width, item.height)
    ctx.strokeRect(item.x, item.y, item.width, item.height)
    ctx.font = '700 14px system-ui, sans-serif'
    ctx.textAlign = 'left'
    ctx.textBaseline = 'top'
    ctx.fillStyle = '#173958'
    const label = gettext('Station %(letter)s', { letter: stationLetter(stationIndex) })
    const { x, y } = stationLabelPosition(item, ctx.measureText(label).width)
    ctx.fillText(label, x, y)
    ctx.restore()
    return
  }
  if (selected) {
    ctx.strokeStyle = '#4582ed'
    ctx.setLineDash([4, 4])
    ctx.lineWidth = 2
    if (movements[item.type] || item.type === 'iceDivider') {
      traceMovement(ctx, item)
      ctx.lineWidth = 11
      ctx.globalAlpha = .35
    } else {
      ctx.beginPath()
      ctx.arc(item.x, item.y, item.type === 'order' ? 16 : 20, 0, 2 * Math.PI)
    }
    ctx.stroke()
    ctx.globalAlpha = 1
    ctx.setLineDash([])
  }
  if (item.type === 'iceDivider') {
    traceMovement(ctx, item)
    ctx.strokeStyle = '#000'
    ctx.lineWidth = 6
    ctx.lineCap = 'round'
    ctx.stroke()
  } else if (movements[item.type]) drawMovement(ctx, item)
  else drawMarker(ctx, item)
  ctx.restore()
}

export function hitsItem(ctx, item, point, tolerance) {
  if (item.type === 'station') {
    const x = point.x - item.x
    const y = point.y - item.y
    return x >= -tolerance && x <= item.width + tolerance && y >= -tolerance && y <= item.height + tolerance
      && Math.min(Math.abs(x), Math.abs(y), Math.abs(x - item.width), Math.abs(y - item.height)) <= tolerance
  }
  if (markers[item.type]) return Math.hypot(item.x - point.x, item.y - point.y) <= 16 + tolerance / 2
  if (movesBackward(item) && Math.hypot(item.x - point.x, item.y - point.y) <= tolerance) return true
  ctx.save()
  ctx.lineWidth = tolerance * 2
  ctx.lineCap = ctx.lineJoin = 'round'
  traceMovement(ctx, item)
  const hit = ctx.isPointInStroke(point.x, point.y)
  ctx.restore()
  return hit
}

export function drawItems(ctx, items, selected, stationPreview) {
  let stationIndex = 0
  items.forEach((item, index) => {
    if (item.type === 'station') drawItem(ctx, item, selected?.has(index), stationIndex++)
  })
  if (stationPreview) drawItem(ctx, stationPreview, false, stationIndex)
  items.forEach((item, index) => {
    if (item.type !== 'station') drawItem(ctx, item, selected?.has(index))
  })
}

export function activityThumbnail(entry, previewWidth = 360, previewHeight = 180) {
  const thumbnail = document.createElement('canvas')
  thumbnail.className = 'activity-thumbnail'
  thumbnail.width = previewWidth
  thumbnail.height = previewHeight
  thumbnail.setAttribute('aria-label', gettext('Rink thumbnail for %(title)s', { title: entry.title }))

  const thumbnailContext = thumbnail.getContext('2d')
  const visibleWidth = rinkWidth(entry.layout)
  const visibleHeight = rinkHeight(entry.layout)
  const scale = Math.min((thumbnail.width - 16) / visibleWidth, (thumbnail.height - 16) / visibleHeight)
  thumbnailContext.translate((thumbnail.width - visibleWidth * scale) / 2, (thumbnail.height - visibleHeight * scale) / 2)
  thumbnailContext.scale(scale, scale)
  thumbnailContext.beginPath()
  thumbnailContext.rect(0, 0, visibleWidth, visibleHeight)
  thumbnailContext.clip()
  drawRink(thumbnailContext, false)
  drawItems(thumbnailContext, entry.items)
  return thumbnail
}

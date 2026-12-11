import { itemPoints } from './drawing.js'

export function itemBounds(items) {
  const bounds = { left: Infinity, right: -Infinity, top: Infinity, bottom: -Infinity }
  for (const item of items) {
    for (const { x, y } of itemPoints(item)) {
      bounds.left = Math.min(bounds.left, x)
      bounds.right = Math.max(bounds.right, x)
      bounds.top = Math.min(bounds.top, y)
      bounds.bottom = Math.max(bounds.bottom, y)
    }
  }
  return bounds
}

export function translateItem(original, x, y) {
  const item = { ...original, x: original.x + x, y: original.y + y }
  if (original.endX !== undefined) {
    item.endX += x
    item.endY += y
  }
  if (original.bendX !== undefined) {
    item.bendX += x
    item.bendY += y
  }
  if (original.path) item.path = original.path.map(point => ({ ...point, x: point.x + x, y: point.y + y }))
  if (original.waypoints) item.waypoints = original.waypoints.map(point => ({ x: point.x + x, y: point.y + y }))
  return item
}

export function movementEnds(item) {
  return [{ x: item.x, y: item.y }, { x: item.endX, y: item.endY }]
}

export function stationCorners(item) {
  const right = item.x + item.width
  const bottom = item.y + item.height
  return [item, { x: right, y: item.y }, { x: item.x, y: bottom }, { x: right, y: bottom }]
}

export function stationBetween(a, b, hue) {
  return {
    type: 'station', hue, x: Math.min(a.x, b.x), y: Math.min(a.y, b.y),
    width: Math.abs(b.x - a.x), height: Math.abs(b.y - a.y),
  }
}

export function stationsOverlap(a, b) {
  const tolerance = 1e-7
  return Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x) > tolerance
    && Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y) > tolerance
}

const curveSamples = 12

function distanceToSegment(point, start, end) {
  const dx = end.x - start.x
  const dy = end.y - start.y
  const lengthSquared = dx * dx + dy * dy
  const projection = lengthSquared ? ((point.x - start.x) * dx + (point.y - start.y) * dy) / lengthSquared : 0
  const t = Math.max(0, Math.min(1, projection))
  return Math.hypot(point.x - start.x - t * dx, point.y - start.y - t * dy)
}

export function smoothFreehandMovement(item, samples) {
  const [start, end] = movementEnds(item)
  const points = [...samples]
  if (points.at(-1).x !== end.x || points.at(-1).y !== end.y) points.push(end)
  const last = points.length - 1
  const retained = new Set()
  const segments = [[0, last]]

  // Keep the points where the original gesture deviates from a straight segment.
  while (segments.length) {
    const [first, final] = segments.pop()
    let farthest = -1
    let deviation = 4
    for (let index = first + 1; index < final; index++) {
      const gap = distanceToSegment(points[index], points[first], points[final])
      if (gap > deviation) {
        farthest = index
        deviation = gap
      }
    }
    if (farthest === -1) continue
    retained.add(farthest)
    segments.push([first, farthest], [farthest, final])
  }
  const waypoints = points.filter((_, index) => retained.has(index))
  if (!waypoints.length) waypoints.push({ x: (start.x + end.x) / 2, y: (start.y + end.y) / 2 })
  return curveWithWaypoints(item, waypoints)
}

export function curveWithWaypoints(original, waypoints) {
  const [start, end] = movementEnds(original)
  const anchors = [start, ...waypoints, end]
  const closed = start.x === end.x && start.y === end.y && waypoints.length > 1
  const tangents = anchors.map((point, index) => {
    const previous = anchors[index - 1] ?? (closed ? anchors.at(-2) : null)
    const next = anchors[index + 1] ?? (closed ? anchors[1] : null)
    const incoming = previous ? { x: point.x - previous.x, y: point.y - previous.y } : null
    const outgoing = next ? { x: next.x - point.x, y: next.y - point.y } : null
    const before = incoming ? Math.hypot(incoming.x, incoming.y) : 0
    const after = outgoing ? Math.hypot(outgoing.x, outgoing.y) : 0
    if (incoming && outgoing) {
      if (!before || !after) return { x: 0, y: 0 }
      // The same tangent on both sides keeps the curve smooth at the waypoint.
      const x = incoming.x / before + outgoing.x / after
      const y = incoming.y / before + outgoing.y / after
      // Shorten the handles as the path approaches a reversal, where a full
      // bisector handle would pull both spans sideways into a loop.
      const scale = Math.min(before, after) * Math.hypot(x, y) / 12
      return { x: x * scale, y: y * scale }
    }
    const direction = incoming ?? outgoing
    return direction ? { x: direction.x / 3, y: direction.y / 3 } : { x: 0, y: 0 }
  })
  const path = [start]
  for (let index = 1; index < anchors.length; index++) {
    const a = anchors[index - 1]
    const b = anchors[index]
    const outgoing = tangents[index - 1]
    const incoming = tangents[index]
    for (let step = 1; step <= curveSamples; step++) {
      const t = step / curveSamples
      const u = 1 - t
      const coordinate = axis => u ** 3 * a[axis] + 3 * u * u * t * (a[axis] + outgoing[axis])
        + 3 * u * t * t * (b[axis] - incoming[axis]) + t ** 3 * b[axis]
      path.push({ x: coordinate('x'), y: coordinate('y') })
    }
  }
  const item = { ...original, waypoints, path }
  delete item.bendX
  delete item.bendY
  return item
}

export function isStraightMovement(item) {
  return item.pathStyle === 'straight' || (!item.path && item.bendX === undefined)
}

export function movementWithWaypoints(original, waypoints) {
  if (!isStraightMovement(original)) return curveWithWaypoints(original, waypoints)
  const item = { ...original }
  if (waypoints.length) {
    const [start, end] = movementEnds(item)
    return { ...item, pathStyle: 'straight', waypoints, path: [start, ...waypoints, end] }
  }
  delete item.pathStyle
  delete item.waypoints
  delete item.path
  return item
}

export function addMovementWaypoint(item, point) {
  const waypoints = [...(item.waypoints ?? [])]
  let index = 0
  let closest = Infinity
  if (waypoints.length) {
    for (let step = 1; step < item.path.length; step++) {
      const a = item.path[step - 1]
      const b = item.path[step]
      const distance = distanceToSegment(point, a, b)
      if (distance < closest) {
        closest = distance
        index = isStraightMovement(item) ? step - 1 : Math.floor((step - 1) / curveSamples)
      }
    }
  }
  waypoints.splice(index, 0, point)
  return { item: movementWithWaypoints(item, waypoints), index }
}

export function resizeMovement(original, endpoint, position) {
  const ends = movementEnds(original)
  const anchor = ends[1 - endpoint]
  const moving = ends[endpoint]
  const dx = moving.x - anchor.x
  const dy = moving.y - anchor.y
  const length = dx * dx + dy * dy
  const newX = position.x - anchor.x
  const newY = position.y - anchor.y
  let transform
  if (length > 1) {
    const scale = (dx * newX + dy * newY) / length
    const rotation = (dx * newY - dy * newX) / length
    transform = point => {
      const x = point.x - anchor.x
      const y = point.y - anchor.y
      return { ...point, x: anchor.x + x * scale - y * rotation, y: anchor.y + x * rotation + y * scale }
    }
  } else {
    // A closed freehand path has no usable endpoint vector. Move points
    // progressively toward the moved endpoint while keeping the other fixed.
    transform = (point, progress) => {
      const weight = endpoint === 0 ? 1 - progress : progress
      return {
        ...point,
        x: point.x + (position.x - moving.x) * weight,
        y: point.y + (position.y - moving.y) * weight,
      }
    }
  }
  ends[endpoint] = position
  const [start, end] = ends
  const item = { ...original, x: start.x, y: start.y, endX: end.x, endY: end.y }
  if (original.waypoints) {
    if (isStraightMovement(original)) return movementWithWaypoints(item, original.waypoints)
    return curveWithWaypoints(item, original.waypoints.map((point, index, points) =>
      transform(point, (index + 1) / (points.length + 1))))
  }
  if (original.bendX !== undefined) {
    const bend = transform({ x: original.bendX, y: original.bendY }, .5)
    item.bendX = bend.x
    item.bendY = bend.y
  }
  if (original.path) {
    item.path = original.path.map((point, i, path) => transform(point, i / (path.length - 1)))
    item.path[0] = { ...item.path[0], ...start }
    item.path[item.path.length - 1] = { ...item.path.at(-1), ...end }
  }
  return item
}

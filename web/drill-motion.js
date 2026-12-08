import { movementPath, movements } from './drawing.js'
import { gettext, locale } from './i18n.js'

const stepRadius = 42
const puckMovements = new Set(['pass', 'puckDirection'])
const carryMovements = new Set(['carry', 'carryStop', 'backwardPuck', 'backwardPuckStop'])
const playbackSpeeds = [.25, .5, .75, 1, 1.25, 1.5, 2]
const speedFormat = new Intl.NumberFormat(locale, { maximumFractionDigits: 2 })

function motionTimeline(items) {
  const markers = items.filter(item => item.type === 'order' && Number.isInteger(item.number))
  if (!markers.length) return []
  const tracks = []
  for (const item of items) {
    if (!Object.hasOwn(movements, item.type)) continue
    const points = movementPath(item)
    const segments = []
    let length = 0
    for (let index = 1; index < points.length; index++) {
      const a = points[index - 1]
      const b = points[index]
      const dx = b.x - a.x
      const dy = b.y - a.y
      const distance = Math.hypot(dx, dy)
      if (!distance) continue
      segments.push({ a, dx, dy, distance, start: length })
      length += distance
    }
    if (!length) continue
    const puck = puckMovements.has(item.type)
    const duration = Math.max(300, length * 1000 / (puck ? 460 : 220))
    tracks.push({ type: item.type, segments, length, duration, step: Infinity, puck })
  }
  assignSteps(tracks, markers)
  tracks.sort((a, b) => a.step - b.step)
  const phases = []
  for (const track of tracks) {
    if (!Number.isFinite(track.step)) continue
    const previous = phases.at(-1)
    if (previous?.step === track.step) {
      previous.tracks.push(track)
      previous.duration = Math.max(previous.duration, track.duration)
    } else {
      phases.push({
        step: track.step,
        tracks: [track],
        duration: track.duration,
        start: previous ? previous.start + previous.duration : 0,
      })
    }
  }
  return phases
}

export function motionTimelines(items) {
  const stations = items.filter(item => item.type === 'station')
  const zones = stations.map(() => [])
  const outside = []
  for (const item of items) {
    if (item.type !== 'order' && !Object.hasOwn(movements, item.type)) continue
    // A movement belongs to the station where it starts, even if it crosses a boundary.
    const { x, y } = item.path?.[0] ?? item
    const zone = stations.findIndex(station => x >= station.x && x <= station.x + station.width
      && y >= station.y && y <= station.y + station.height)
    const zoneItems = zones[zone] ?? outside
    zoneItems.push(item)
  }
  return [...zones, outside].map(motionTimeline).filter(phases => phases.length)
}

function timelineDuration(phases) {
  const last = phases.at(-1)
  return last.start + last.duration
}

function assignSteps(tracks, markers) {
  const distance = (track, marker) => {
    const { x, y } = track.segments[0].a
    return Math.hypot(marker.x - x, marker.y - y)
  }
  const usedMarkers = new Set()
  const counts = new Map()
  for (const marker of markers) counts.set(marker.number, (counts.get(marker.number) ?? 0) + 1)

  for (const track of tracks) {
    let match
    let nearest = stepRadius
    for (const marker of markers) {
      const gap = distance(track, marker)
      if (gap < nearest || (gap === nearest && (!match || marker.number < match.number))) {
        nearest = gap
        match = marker
      }
    }
    if (!match) continue
    track.step = match.number
    usedMarkers.add(match)
  }

  // Repeated numbers explicitly indicate parallel starts. Resolve a missed
  // marker against the nearest unassigned start without stealing a mapped step.
  const matches = []
  for (const marker of markers) {
    if (usedMarkers.has(marker) || counts.get(marker.number) < 2) continue
    for (const track of tracks) {
      if (track.step === Infinity) matches.push({ marker, track, gap: distance(track, marker) })
    }
  }
  matches.sort((a, b) => a.gap - b.gap)
  for (const { marker, track } of matches) {
    if (usedMarkers.has(marker) || track.step !== Infinity) continue
    track.step = marker.number
    usedMarkers.add(marker)
  }
}

function positionOnTrack(track, progress) {
  const distance = track.length * progress
  const segment = track.segments.find(part => part.start + part.distance >= distance) ?? track.segments.at(-1)
  const fraction = Math.min(1, (distance - segment.start) / segment.distance)
  return {
    x: segment.a.x + segment.dx * fraction,
    y: segment.a.y + segment.dy * fraction,
    angle: Math.atan2(segment.dy, segment.dx),
  }
}

function paintIndicator(ctx, track, progress) {
  const { x, y, angle } = positionOnTrack(track, progress)
  const backwards = track.type.startsWith('backward')
  ctx.save()
  ctx.translate(x, y)
  ctx.rotate(backwards ? angle + Math.PI : angle)
  ctx.lineWidth = 2
  ctx.strokeStyle = '#fff'
  const dot = (cx, cy, radius, color) => {
    ctx.fillStyle = color
    ctx.beginPath()
    ctx.arc(cx, cy, radius, 0, Math.PI * 2)
    ctx.fill()
    ctx.stroke()
  }
  if (track.puck) {
    dot(0, 0, 7, '#141820')
  } else {
    dot(0, 0, 10, movements[track.type][2])
    ctx.beginPath()
    ctx.moveTo(-2, -4)
    ctx.lineTo(3, 0)
    ctx.lineTo(-2, 4)
    ctx.stroke()
    if (carryMovements.has(track.type)) dot(9, 8, 4, '#141820')
  }
  ctx.restore()
}

export function setupDrillMotion(diagram, items) {
  const timelines = motionTimelines(items)
  if (!timelines.length) return null
  const parallel = timelines.length > 1
  const total = Math.max(...timelines.map(timelineDuration))
  const context = diagram.getContext('2d')
  const background = document.createElement('canvas')
  background.width = diagram.width
  background.height = diagram.height
  background.getContext('2d').drawImage(diagram, 0, 0)

  const controls = document.createElement('div')
  controls.className = 'drill-motion-controls'
  controls.setAttribute('role', 'group')
  controls.setAttribute('aria-label', gettext('Drill animation'))

  function control(icon, label) {
    const button = document.createElement('button')
    button.type = 'button'
    button.textContent = icon
    button.title = label
    button.setAttribute('aria-label', label)
    return button
  }

  const timeline = document.createElement('div')
  timeline.className = 'drill-motion-timeline'
  const seek = document.createElement('input')
  seek.type = 'range'
  seek.min = '0'
  seek.max = String(total)
  seek.step = 'any'
  seek.setAttribute('aria-label', gettext('Animation position'))
  const time = document.createElement('span')
  time.className = 'drill-motion-time'
  timeline.append(seek, time)

  const transport = document.createElement('div')
  transport.className = 'drill-motion-transport'
  const play = control('▶', gettext('Play animation'))
  play.className = 'drill-motion-play'
  const pause = control('Ⅱ', gettext('Pause animation'))
  const replay = control('↻', gettext('Replay animation'))
  replay.disabled = true
  transport.append(play, pause, replay)
  const status = document.createElement('span')
  status.setAttribute('role', 'status')

  const speedControls = document.createElement('div')
  speedControls.className = 'drill-motion-speed'
  speedControls.setAttribute('role', 'group')
  speedControls.setAttribute('aria-label', gettext('Playback speed'))
  const slower = control('−', gettext('Decrease playback speed'))
  const faster = control('+', gettext('Increase playback speed'))
  const speed = document.createElement('output')
  speed.setAttribute('aria-label', gettext('Playback speed'))
  speedControls.append(slower, speed, faster)
  controls.append(transport, timeline, speedControls, status)

  let frame = null
  let elapsed = 0
  let lastFrame = null
  let lastIndex = 0
  let speedIndex = playbackSpeeds.indexOf(1)
  status.textContent = parallel ? gettext('Parallel playback')
    : gettext('%(position)d of %(total)d', { position: 1, total: timelines[0].length })

  function timestamp(milliseconds) {
    const seconds = Math.floor(milliseconds / 1000)
    return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0')
  }

  const durationLabel = timestamp(Math.ceil(total / 1000) * 1000)
  function updateTimeline() {
    seek.value = String(elapsed)
    seek.style.setProperty('--progress', (100 * elapsed / total) + '%')
    const position = elapsed >= total ? durationLabel : timestamp(elapsed)
    const label = position + ' / ' + durationLabel
    if (time.textContent !== label) {
      time.textContent = label
      seek.setAttribute('aria-valuetext', label)
    }
  }

  function updateButtons() {
    const playing = frame !== null
    const focused = document.activeElement
    play.disabled = playing
    pause.disabled = !playing
    if (playing && focused === play) pause.focus({ preventScroll: true })
    if (!playing && focused === pause) play.focus({ preventScroll: true })
  }

  function updateSpeed() {
    speed.textContent = speedFormat.format(playbackSpeeds[speedIndex]) + '×'
    slower.disabled = speedIndex === 0
    faster.disabled = speedIndex === playbackSpeeds.length - 1
  }

  function restoreDiagram() {
    context.clearRect(0, 0, diagram.width, diagram.height)
    context.drawImage(background, 0, 0)
  }

  function stop() {
    if (frame !== null) cancelAnimationFrame(frame)
    frame = null
    lastFrame = null
    updateButtons()
  }

  function renderFrame() {
    restoreDiagram()
    for (const phases of timelines) {
      const found = phases.findIndex(phase => elapsed < phase.start + phase.duration)
      const index = found < 0 ? phases.length - 1 : found
      const phase = phases[index]
      for (const track of phase.tracks) {
        paintIndicator(context, track, Math.min(1, (elapsed - phase.start) / track.duration))
      }
      if (!parallel && index !== lastIndex) {
        lastIndex = index
        status.textContent = gettext('%(position)d of %(total)d', { position: index + 1, total: phases.length })
      }
    }
    updateTimeline()
  }

  function tick(now) {
    elapsed = Math.min(total, elapsed + (now - (lastFrame ?? now)) * playbackSpeeds[speedIndex])
    lastFrame = now
    renderFrame()
    if (elapsed < total) frame = requestAnimationFrame(tick)
    else stop()
  }

  function start() {
    if (elapsed >= total) elapsed = 0
    frame = requestAnimationFrame(tick)
    replay.disabled = false
    updateButtons()
  }

  play.addEventListener('click', start)
  pause.addEventListener('click', stop)
  seek.addEventListener('input', () => {
    elapsed = seek.valueAsNumber
    lastFrame = null
    replay.disabled = elapsed === 0 && frame === null
    renderFrame()
    if (elapsed >= total) stop()
  })
  slower.addEventListener('click', () => {
    speedIndex--
    updateSpeed()
  })
  faster.addEventListener('click', () => {
    speedIndex++
    updateSpeed()
  })
  replay.addEventListener('click', () => {
    stop()
    elapsed = 0
    lastIndex = -1
    start()
  })
  updateButtons()
  updateSpeed()
  updateTimeline()
  return { controls, stop }
}

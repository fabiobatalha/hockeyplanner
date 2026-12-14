export function setupMobileEditor(page, rink, cancelGesture) {
  const media = window.matchMedia(
    '(max-width: 740px), (pointer: coarse) and (orientation: landscape) and (max-height: 540px)',
  )
  const dock = page.querySelector('#mobile-editor-dock')
  const sheet = page.querySelector('#mobile-editor-sheet')
  const content = page.querySelector('#mobile-editor-sheet-content')
  const rotation = page.querySelector('#marker-rotation')
  const surface = rink.parentElement
  const viewport = surface.parentElement
  const reset = page.querySelector('#mobile-reset-view')
  const magnifier = page.querySelector('#mobile-rink-magnifier')
  const lens = magnifier.getContext('2d')
  const activeTool = page.querySelector('#mobile-active-tool')
  const controls = [...page.querySelectorAll('[data-editor-action]')].map(button => {
    const action = button.dataset.editorAction
    const original = action === 'select' ? page.querySelector('[data-tool="select"]') : document.getElementById(action)
    button.addEventListener('click', () => {
      if (action === 'save' && !page.querySelector('#title').value.trim()) {
        if (!sheet.open) dock.querySelector('[data-editor-panel="drill-details-panel"]').click()
      } else if (sheet.contains(button)) sheet.close()
      original.click()
    })
    return { button, original }
  })
  let restorePanel
  let opener
  let zoom = 1
  let x = 0
  let y = 0
  const touchPoints = new Map()
  let pinch

  function sync() {
    if (!media.matches) return
    const selected = page.querySelector('[data-tool][aria-pressed="true"]')
    const label = selected?.lastChild.textContent.trim() ?? ''
    if (activeTool.textContent !== label) activeTool.textContent = label
    for (const { button, original } of controls) {
      button.disabled = original.disabled
      if (original.hasAttribute('aria-pressed')) button.setAttribute('aria-pressed', original.getAttribute('aria-pressed'))
    }
  }

  for (const button of dock.querySelectorAll('[data-editor-panel]')) {
    button.addEventListener('click', () => {
      const panel = document.getElementById(button.dataset.editorPanel)
      const next = panel.nextSibling
      const parent = panel.parentNode
      restorePanel = () => parent.insertBefore(panel, next)
      opener = button
      sheet.dataset.panel = panel.id
      sheet.setAttribute('aria-labelledby', panel.getAttribute('aria-labelledby'))
      content.append(panel)
      sheet.showModal()
    })
  }

  sheet.addEventListener('close', () => {
    restorePanel?.()
    restorePanel = undefined
    if (media.matches) opener?.focus({ preventScroll: true })
  })
  sheet.addEventListener('click', event => {
    if (event.target === sheet) {
      const { top } = sheet.getBoundingClientRect()
      if (event.clientY < top) sheet.close()
      return
    }
    if (event.target.closest('[data-player-team], [data-order-number]')) sheet.close()
    const tool = event.target.closest('[data-tool]')
    if (tool && !['player', 'order'].includes(tool.dataset.tool)) sheet.close()
  })
  sheet.addEventListener('change', event => {
    if (event.target.name === 'shape') sheet.close()
  })

  function applyView() {
    const limitX = Math.max(0, (surface.offsetWidth * zoom - viewport.clientWidth) / 2)
    const limitY = surface.offsetHeight * (zoom - 1) / 2
    x = Math.max(-limitX, Math.min(limitX, x))
    y = Math.max(-limitY, Math.min(limitY, y))
    surface.style.transform = zoom === 1 ? '' : `translate(${x}px, ${y}px) scale(${zoom})`
    reset.hidden = zoom === 1
  }

  function resetView() {
    zoom = 1
    x = y = 0
    applyView()
  }

  function hideMagnifier() {
    magnifier.hidden = true
  }

  function showMagnifier(event) {
    if (!media.matches || event.pointerType !== 'touch') return
    const size = 116
    const offset = 26
    const { clientX: fingerX, clientY: fingerY } = event
    const bounds = rink.getBoundingClientRect()
    const left = Math.max(8, Math.min(window.innerWidth - size - 8, fingerX - size / 2))
    const above = fingerY - size - offset
    const top = above >= 8 ? above : Math.min(window.innerHeight - size - 8, fingerY + offset)
    magnifier.style.left = left + 'px'
    magnifier.style.top = top + 'px'

    const center = magnifier.width / 2
    const scale = 4
    lens.fillStyle = '#f9fcff'
    lens.fillRect(0, 0, magnifier.width, magnifier.height)
    lens.drawImage(rink, center - (fingerX - bounds.left) * scale, center - (fingerY - bounds.top) * scale,
      bounds.width * scale, bounds.height * scale)
    lens.beginPath()
    lens.moveTo(center - 18, center)
    lens.lineTo(center + 18, center)
    lens.moveTo(center, center - 18)
    lens.lineTo(center, center + 18)
    lens.strokeStyle = '#fff'
    lens.lineWidth = 6
    lens.stroke()
    lens.strokeStyle = '#102346'
    lens.lineWidth = 2
    lens.stroke()
    magnifier.hidden = false
  }

  function updateLayout() {
    page.classList.toggle('mobile-layout', media.matches)
    if (sheet.open) sheet.close()
    const target = media.matches ? page.querySelector('#mobile-marker-rotation') : surface
    target.append(rotation)
    touchPoints.clear()
    document.body.classList.remove('rink-touch-active')
    pinch = null
    hideMagnifier()
    resetView()
    sync()
  }

  reset.addEventListener('click', resetView)
  media.addEventListener('change', updateLayout)
  page.querySelector('#rink-layout').addEventListener('change', resetView)
  new ResizeObserver(applyView).observe(surface)
  page.classList.add('mobile-ready')
  updateLayout()

  function touchGeometry() {
    const [first, second] = touchPoints.values()
    const bounds = viewport.getBoundingClientRect()
    return {
      distance: Math.max(1, Math.hypot(second.x - first.x, second.y - first.y)),
      x: (first.x + second.x) / 2 - (bounds.left + bounds.width / 2),
      y: (first.y + second.y) / 2 - (bounds.top + bounds.height / 2),
    }
  }

  rink.addEventListener('pointerdown', event => {
    if (!media.matches || event.pointerType !== 'touch') return
    event.preventDefault()
    touchPoints.set(event.pointerId, { x: event.clientX, y: event.clientY })
    document.body.classList.add('rink-touch-active')
    rink.setPointerCapture(event.pointerId)
    if (touchPoints.size < 2 && !pinch) return
    event.stopImmediatePropagation()
    const [first] = touchPoints.keys()
    cancelGesture({ pointerId: first })
    if (touchPoints.size === 2) pinch = { ...touchGeometry(), zoom, offsetX: x, offsetY: y }
  }, true)

  document.addEventListener('selectstart', event => {
    if (touchPoints.size) event.preventDefault()
  }, true)
  rink.addEventListener('contextmenu', event => {
    if (touchPoints.size || event.pointerType === 'touch') event.preventDefault()
  })

  rink.addEventListener('pointermove', event => {
    if (!touchPoints.has(event.pointerId)) return
    touchPoints.set(event.pointerId, { x: event.clientX, y: event.clientY })
    if (!pinch) return
    event.stopImmediatePropagation()
    if (touchPoints.size < 2) return
    const next = touchGeometry()
    zoom = Math.min(3, Math.max(1, pinch.zoom * next.distance / pinch.distance))
    const ratio = zoom / pinch.zoom
    x = next.x - (pinch.x - pinch.offsetX) * ratio
    y = next.y - (pinch.y - pinch.offsetY) * ratio
    applyView()
  }, true)

  for (const type of ['pointerup', 'pointercancel', 'lostpointercapture']) {
    rink.addEventListener(type, event => {
      if (!touchPoints.delete(event.pointerId)) return
      if (!touchPoints.size) document.body.classList.remove('rink-touch-active')
      if (!pinch) return
      event.stopImmediatePropagation()
      if (!touchPoints.size) pinch = null
      else if (touchPoints.size >= 2) pinch = { ...touchGeometry(), zoom, offsetX: x, offsetY: y }
    }, true)
  }

  return { sync, showMagnifier, hideMagnifier }
}

import assert from 'node:assert/strict'
import test from 'node:test'

// The drawing module loads the rink logo and the page locale on import.
globalThis.Image = class { async decode() {} }
globalThis.document = { getElementById: () => null, documentElement: { lang: 'fr' } }
const { flipItems } = await import('../web/editor-geometry.js')

test('horizontal flip uses one shared centre and leaves text upright', () => {
  const items = [
    { type: 'player', team: 'B', x: 20, y: 35 },
    { type: 'order', number: 2, x: 60, y: 70 },
    { type: 'station', x: 80, y: 100, width: 40, height: 40, hue: 70 },
    { type: 'stick', x: 90, y: 80, rotation: 30 },
  ]
  const flipped = flipItems(items, true)
  assert.deepEqual(flipped, [
    { ...items[0], x: 120 },
    { ...items[1], x: 80 },
    { ...items[2], x: 20 },
    { ...items[3], x: 50, rotation: 330, mirrored: true },
  ])
  assert.deepEqual(flipItems(flipped, true), items)
})

test('vertical flip reflects endpoints, curves and freehand controls together', () => {
  const items = [
    { type: 'iceDivider', x: 50, y: 10, endX: 50, endY: 190 },
    { type: 'forward', x: 60, y: 60, endX: 150, endY: 130, bendX: 120, bendY: 50 },
    { type: 'pass', x: 90, y: 70, endX: 120, endY: 125,
      path: [{ x: 90, y: 70 }, { x: 110, y: 80 }, { x: 120, y: 125 }],
      waypoints: [{ x: 110, y: 80 }] },
  ]
  const flipped = flipItems(items, false)
  assert.deepEqual(flipped[0], { ...items[0], y: 190, endY: 10 })
  assert.deepEqual(flipped[1], { ...items[1], y: 140, endY: 70, bendY: 150 })
  assert.deepEqual(flipped[2].path.map(point => point.y), [130, 120, 75])
  assert.deepEqual(flipped[2].waypoints, [{ x: 110, y: 120 }])
  assert.deepEqual(flipItems(flipped, false), items)
})

test('both flips reposition cones without turning them upside down', () => {
  const cone = { type: 'cone', x: 30, y: 50 }
  const items = [cone, { type: 'player', x: 130, y: 180 }]
  assert.deepEqual(flipItems(items, true)[0], { ...cone, x: 130 })
  assert.deepEqual(flipItems(items, false)[0], { ...cone, y: 180 })
})

test('cones saved upside down are drawn with the base at the bottom', async () => {
  const { drawItem } = await import('../web/drawing.js')
  const points = []
  const ctx = {
    save() {}, restore() {}, translate() {}, beginPath() {}, closePath() {}, fill() {}, fillRect() {},
    moveTo(x, y) { points.push([x, y]) },
    lineTo(x, y) { points.push([x, y]) },
    rotate() { assert.fail('Cones must remain upright') },
  }
  drawItem(ctx, { type: 'cone', x: 30, y: 50, rotation: 180 })
  assert.ok(points[0][1] < points[1][1])
  assert.equal(points[1][1], points[2][1])
})

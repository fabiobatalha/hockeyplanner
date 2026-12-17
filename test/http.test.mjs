import assert from 'node:assert/strict'
import test from 'node:test'

test('accepted requests expose JSON review status and allow empty replies', async () => {
  globalThis.location = { origin: 'https://example.org' }
  globalThis.document = {
    body: { dataset: { root: '/' } },
    documentElement: { lang: 'en' },
    getElementById: () => null,
  }
  const { request } = await import('../web/http.js')
  globalThis.fetch = async () => Response.json({ state: 'queued' }, { status: 202 })
  assert.deepEqual(await request('admin/moderation/review-now', 'POST'), { state: 'queued' })
  globalThis.fetch = async () => new Response(null, { status: 202 })
  assert.equal(await request('empty', 'POST'), undefined)
})

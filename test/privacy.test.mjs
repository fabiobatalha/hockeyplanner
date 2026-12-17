import assert from 'node:assert/strict'
import test from 'node:test'

test('analytics skips private fragments for both integrations', async () => {
  const tags = []
  const dataset = { containerId: 'GTM-TEST1234' }
  globalThis.window = {}
  globalThis.location = { hash: '#reset-password/private', origin: 'https://example.org', pathname: '/' }
  globalThis.document = {
    getElementById: () => ({ dataset }),
    createElement: () => ({}),
    head: { append: tag => tags.push(tag.src) },
  }
  await import('../web/analytics.js?private')
  assert.deepEqual(tags, [])
  location.hash = ''
  await import('../web/analytics.js?public')
  assert.deepEqual(tags, ['https://www.googletagmanager.com/gtm.js?id=GTM-TEST1234'])
  dataset.containerId = ''
  dataset.measurementId = 'G-TEST1234'
  location.hash = '#confirm-email/private'
  await import('../web/analytics.js?private-ga')
  assert.equal(tags.length, 1)
  location.hash = ''
  await import('../web/analytics.js?public-ga')
  assert.equal(tags[1], 'https://www.googletagmanager.com/gtag/js?id=G-TEST1234')
})

test('legacy library upload requires confirmation naming the account', async () => {
  globalThis.document = {
    documentElement: { lang: 'en' },
    body: { dataset: { root: '/' } },
    getElementById: id => id === 'account-name-label' ? { textContent: 'coach' } : null,
  }
  globalThis.location = { origin: 'https://example.org' }
  const records = new Map([['gelo-tatico.activities.v1', '[{"title":"Practice"}]']])
  globalThis.localStorage = {
    getItem: key => records.get(key),
    setItem: (key, value) => records.set(key, value),
  }
  let uploads = 0
  globalThis.fetch = async () => {
    uploads++
    return { ok: true, status: 204 }
  }
  const { importLegacyLibrary } = await import('../web/library.js')
  globalThis.confirm = message => {
    assert.match(message, /coach/)
    return false
  }
  await importLegacyLibrary()
  assert.equal(uploads, 0)
  globalThis.confirm = () => true
  await importLegacyLibrary()
  await importLegacyLibrary()
  assert.equal(uploads, 1)
})

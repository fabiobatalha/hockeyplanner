function clearTabStorage() {
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith('hockeyplanner.rink-objects.') || key === 'hockeyplanner.action-message') {
        sessionStorage.removeItem(key)
      }
    }
  } catch {
    // Storage may be disabled. Signing out must still succeed.
  }
}

const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('hockeyplanner.logout') : null
channel?.addEventListener('message', clearTabStorage)

export function clearAccountStorage() {
  clearTabStorage()
  channel?.postMessage('logout')
}

/**
 * Lightweight client playback diagnostic reporter.
 *
 * Posts compact lifecycle & playback events (visibility, freeze/resume, ended,
 * waiting/stalled, play() rejected, filler bridging, buffer ahead seconds) to
 * `POST api/diag`. Strictly metadata only — never sends book text or titles.
 */

const FLUSH_DEBOUNCE_MS = 1200
const MAX_BATCH = 25
const MAX_LOCAL_RING = 120

const IMMEDIATE_EVENTS = new Set([
  'page_freeze',
  'pagehide',
  'play_rejected',
  'outage_pause',
  'audio_error',
])

function makeSessionId() {
  try {
    const bytes = new Uint8Array(4)
    crypto.getRandomValues(bytes)
    return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  } catch {
    return Math.random().toString(16).slice(2, 10)
  }
}

export class PlaybackDiag {
  constructor({ endpoint = 'api/diag', getContext = () => ({}) } = {}) {
    this.endpoint = endpoint
    this.getContext = getContext
    this.sessionId = makeSessionId()
    this.embedded = (() => {
      try { return window.parent && window.parent !== window } catch { return true }
    })()
    this._queue = []
    this._recent = []
    this._timer = null
  }

  log(event, extra = {}, { immediate = false } = {}) {
    if (!event) return
    const ctx = this.getContext() || {}
    const row = {
      client_ts: new Date().toISOString(),
      session_id: this.sessionId,
      embedded: this.embedded,
      visibility: typeof document !== 'undefined' ? document.visibilityState : 'unknown',
      online: typeof navigator !== 'undefined' ? navigator.onLine !== false : true,
      ...ctx,
      ...extra,
      event: String(event),
    }
    this._recent.push(row)
    if (this._recent.length > MAX_LOCAL_RING) {
      this._recent.splice(0, this._recent.length - MAX_LOCAL_RING)
    }
    this._queue.push(row)
    if (this._queue.length > MAX_BATCH * 3) {
      this._queue.splice(0, this._queue.length - MAX_BATCH * 3)
    }
    if (immediate || IMMEDIATE_EVENTS.has(event) || (event === 'visibility_change' && row.visibility === 'hidden')) {
      this.flush({ beacon: true })
    } else if (!this._timer) {
      this._timer = setTimeout(() => {
        this._timer = null
        this.flush()
      }, FLUSH_DEBOUNCE_MS)
      this._timer.unref?.()
    }
  }

  flush({ beacon = false } = {}) {
    if (this._timer) {
      clearTimeout(this._timer)
      this._timer = null
    }
    if (!this._queue.length) return
    const batch = this._queue.splice(0, MAX_BATCH)
    const body = JSON.stringify({ events: batch })

    if (beacon && typeof navigator !== 'undefined' && typeof navigator.sendBeacon === 'function') {
      try {
        const blob = new Blob([body], { type: 'application/json' })
        if (navigator.sendBeacon(this.endpoint, blob)) {
          if (this._queue.length) this.flush({ beacon: true })
          return
        }
      } catch {}
    }

    if (typeof fetch !== 'function') return
    fetch(this.endpoint, {
      method: 'POST',
      credentials: 'same-origin',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body,
    }).catch(() => {})
  }

  recent() {
    return this._recent.slice()
  }
}

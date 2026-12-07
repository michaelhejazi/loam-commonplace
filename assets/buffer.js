/**
 * Time-based AudioBufferManager for on-demand per-paragraph book playback.
 *
 * Keeps approximately 2 minutes behind (`BUFFER_BEHIND_S = 120`) and 10 minutes
 * ahead (`BUFFER_AHEAD_S = 600`) synthesized and buffered locally as Blob object
 * URLs, measured in audio duration rather than paragraph counts.
 *
 * - Evicts played audio once it falls past the behind-buffer window.
 * - Survives dead zones by continuing playback from buffered Blobs.
 * - Backs off on network errors and refills immediately when connectivity returns.
 */

export const BUFFER_BEHIND_S = 120
export const BUFFER_AHEAD_S = 600
export const MAX_CONCURRENT_SYNTH = 5
export const TRANSIENT_RETRY_DELAYS_MS = Object.freeze([150, 450])

function isTransientAudioError(err) {
  const msg = String(err?.message || err || '')
  if (err?.code === 'no_key' || /no voice api key/i.test(msg)) return false
  const status = Number(err?.status)
  if (status === 502 || status === 503 || status === 504) return true
  if (status >= 400 && status < 500) return false
  if (err instanceof TypeError) return true
  return /\b(?:502|503|504)\b|bad gateway|failed to fetch|load failed|network|econnreset|eof|socket|timeout|aborted/i.test(msg)
}

export class AudioBufferManager {
  constructor({
    bookId,
    units = [],
    voice = 'Aoede',
    behindS = BUFFER_BEHIND_S,
    aheadS = BUFFER_AHEAD_S,
    concurrency = MAX_CONCURRENT_SYNTH,
    fetchUnitAudio,
    createObjectURL = (blob) => URL.createObjectURL(blob),
    revokeObjectURL = (url) => { try { URL.revokeObjectURL(url) } catch {} },
    onUpdate = () => {},
    onUnitReady = () => {},
    retryBaseMs = 1000,
    retryMaxMs = 15000,
    transientRetryDelaysMs = TRANSIENT_RETRY_DELAYS_MS,
    prefetchEnabled = true,
  }) {
    this.bookId = bookId
    this.units = units
    this.voice = voice
    this.behindS = behindS
    this.aheadS = aheadS
    this.concurrency = Math.max(1, concurrency)
    this.effectiveConcurrency = this.concurrency
    this._successStreak = 0
    this.fetchUnitAudio = fetchUnitAudio
    this.createObjectURL = createObjectURL
    this.revokeObjectURL = revokeObjectURL
    this.onUpdate = onUpdate
    this.onUnitReady = onUnitReady
    this.retryBaseMs = retryBaseMs
    this.retryMaxMs = retryMaxMs
    this.transientRetryDelaysMs = Array.isArray(transientRetryDelaysMs) ? transientRetryDelaysMs : []
    this.prefetchEnabled = Boolean(prefetchEnabled)

    this.currentIndex = 0
    /** @type {Map<number, {status: 'ready'|'loading'|'failed', meta?: any, objectUrl?: string, blobSize?: number, duration_s: number, attempts: number, nextRetryAt: number, error?: string}>} */
    this.cache = new Map()
    this.waiters = new Map()
    this.inFlight = 0
    this.offline = false
    this.disposed = false
    this.retryTimer = null
    this._generation = 0
  }

  /** Estimate or actual duration of unit at index i. */
  unitDuration(i) {
    const entry = this.cache.get(i)
    if (entry?.status === 'ready' && Number.isFinite(entry.duration_s) && entry.duration_s > 0) {
      return entry.duration_s
    }
    const u = this.units[i]
    const est = Number(u?.est_duration_s)
    return Number.isFinite(est) && est > 0 ? est : 8
  }

  /** Compute inclusive [start, end] indices covering behindS behind and aheadS ahead. */
  targetWindow(center = this.currentIndex) {
    const n = this.units.length
    if (n === 0) return { start: 0, end: -1, behindTargetS: 0, aheadTargetS: 0 }
    const c = Math.max(0, Math.min(n - 1, center))

    let start = c
    let behind = 0
    while (start > 0 && behind < this.behindS) {
      start -= 1
      behind += this.unitDuration(start)
    }

    let end = c
    let ahead = 0
    while (end < n - 1 && ahead < this.aheadS) {
      end += 1
      ahead += this.unitDuration(end)
    }

    return { start, end, behindTargetS: behind, aheadTargetS: ahead }
  }

  /** Switch narration voice, flushing buffered ahead/behind units and ignoring stale in-flight fetches. */
  setVoice(nextVoice, { preserveCurrent = false } = {}) {
    if (this.disposed || typeof nextVoice !== 'string' || !nextVoice.trim()) return false
    const clean = nextVoice.trim()
    if (clean === this.voice) return false

    this.voice = clean
    this._generation += 1
    this.inFlight = 0
    this.offline = false
    this._successStreak = 0
    this.effectiveConcurrency = this.concurrency
    if (this.retryTimer) {
      clearTimeout(this.retryTimer)
      this.retryTimer = null
    }

    for (const [idx, entry] of [...this.cache.entries()]) {
      if (preserveCurrent && idx === this.currentIndex && entry.status === 'ready') {
        continue
      }
      if (entry.objectUrl) this.revokeObjectURL(entry.objectUrl)
      this.cache.delete(idx)
    }

    for (const idx of this.waiters.keys()) {
      if (!this.cache.has(idx)) {
        this._startFetch(idx)
      }
    }

    if (this.prefetchEnabled) this.pump()
    this.onUpdate(this.stats())
    return true
  }

  /** Enable or pause background lookahead/behind prefetching (e.g. off on open, on once Play starts). */
  setPrefetchEnabled(enabled) {
    if (this.disposed) return
    const next = Boolean(enabled)
    if (this.prefetchEnabled === next) return
    this.prefetchEnabled = next
    if (!next && this.retryTimer) {
      clearTimeout(this.retryTimer)
      this.retryTimer = null
    }
    if (next) this.pump()
    this.onUpdate(this.stats())
  }

  /** Set current playback unit index, evict stale played units, and refill window when prefetch is enabled. */
  setCurrentIndex(index) {
    if (this.disposed || this.units.length === 0) return
    this.currentIndex = Math.max(0, Math.min(this.units.length - 1, index))
    this.evictOutsideWindow()
    if (this.prefetchEnabled) this.pump()
    this.onUpdate(this.stats())
  }

  /** Drop audio that has moved past the behind-buffer window (or far ahead after a jump). */
  evictOutsideWindow() {
    const { start, end } = this.targetWindow(this.currentIndex)
    // Allow a small hysteresis (one extra unit on either side) to avoid thrashing on a seek back
    const keepStart = Math.max(0, start - 1)
    const keepEnd = Math.min(this.units.length - 1, end + 1)
    let evicted = 0
    for (const [idx, entry] of this.cache.entries()) {
      if (idx < keepStart || idx > keepEnd) {
        if (entry.status === 'loading') continue
        if (entry.objectUrl) this.revokeObjectURL(entry.objectUrl)
        this.cache.delete(idx)
        evicted += 1
      }
    }
    return evicted
  }

  /** Get ready entry for index immediately if buffered, else wait for it to load. */
  async ensureUnit(index) {
    if (this.disposed) throw new Error('Buffer manager disposed')
    const i = Math.max(0, Math.min(this.units.length - 1, index))
    const existing = this.cache.get(i)
    if (existing?.status === 'ready') return existing

    // Clear retry backoff if caller explicitly needs this unit right now
    if (existing?.status === 'failed') {
      existing.nextRetryAt = 0
    }

    const promise = new Promise((resolve, reject) => {
      const list = this.waiters.get(i) || []
      list.push({ resolve, reject })
      this.waiters.set(i, list)
    })
    this._startFetch(i)
    return promise
  }

  getReady(index) {
    const entry = this.cache.get(index)
    return entry?.status === 'ready' ? entry : null
  }

  getEntry(index) {
    return this.cache.get(index) || null
  }

  /** Called when browser connectivity returns (`online` event) or manual retry. */
  onOnline() {
    if (this.disposed) return
    this.offline = false
    for (const entry of this.cache.values()) {
      if (entry.status === 'failed') {
        entry.attempts = 0
        entry.nextRetryAt = 0
      }
    }
    if (this.retryTimer) {
      clearTimeout(this.retryTimer)
      this.retryTimer = null
    }
    this.pump()
    this.onUpdate(this.stats())
  }

  /** Priority order: current unit, then forward up to 10m ahead, then backward up to 2m behind. */
  _desiredQueue() {
    const { start, end } = this.targetWindow(this.currentIndex)
    if (end < start) return []
    const order = [this.currentIndex]
    for (let i = this.currentIndex + 1; i <= end; i += 1) order.push(i)
    for (let i = this.currentIndex - 1; i >= start; i -= 1) order.push(i)
    return order
  }

  pump() {
    if (this.disposed || !this.prefetchEnabled || this.units.length === 0) return
    const now = Date.now()
    let earliestRetry = Infinity

    for (const idx of this._desiredQueue()) {
      if (this.inFlight >= this.effectiveConcurrency) break
      const cur = this.cache.get(idx)
      if (cur?.status === 'ready' || cur?.status === 'loading') continue
      if (cur?.status === 'failed' && cur.nextRetryAt > now) {
        earliestRetry = Math.min(earliestRetry, cur.nextRetryAt)
        continue
      }
      this._startFetch(idx)
    }

    if (earliestRetry < Infinity && !this.retryTimer) {
      const wait = Math.max(50, earliestRetry - now)
      this.retryTimer = setTimeout(() => {
        this.retryTimer = null
        this.pump()
      }, wait)
      this.retryTimer.unref?.()
    }
  }

  async _startFetch(idx) {
    if (this.disposed) return
    const cur = this.cache.get(idx)
    if (cur?.status === 'ready' || cur?.status === 'loading') return
    const unit = this.units[idx]
    if (!unit) return

    const gen = this._generation
    const voice = this.voice
    const attempts = (cur?.attempts || 0) + 1
    this.cache.set(idx, {
      status: 'loading',
      duration_s: this.unitDuration(idx),
      attempts,
      nextRetryAt: 0,
    })
    this.inFlight += 1
    this.onUpdate(this.stats())

    try {
      let result = null
      let lastErr = null
      const maxRetries = this.transientRetryDelaysMs.length
      for (let tryIdx = 0; tryIdx <= maxRetries; tryIdx += 1) {
        try {
          result = await this.fetchUnitAudio(unit, voice, { lookahead: this.prefetchEnabled })
          lastErr = null
          break
        } catch (err) {
          lastErr = err
          if (this.disposed || gen !== this._generation) return
          const canRetry = tryIdx < maxRetries && isTransientAudioError(err) && globalThis.navigator?.onLine !== false
          if (!canRetry) throw err
          const waitMs = Math.max(0, Number(this.transientRetryDelaysMs[tryIdx]) || 0)
          if (waitMs > 0) {
            await new Promise((resolve) => {
              const t = setTimeout(resolve, waitMs)
              t.unref?.()
            })
          }
          if (this.disposed || gen !== this._generation) return
        }
      }
      if (lastErr) throw lastErr
      const { meta, blob, arrayBuffer } = result
      if (this.disposed || gen !== this._generation) return
      const objectUrl = blob ? this.createObjectURL(blob) : meta.audio_url
      const duration_s = Number(meta?.duration_s) || this.unitDuration(idx)
      const entry = {
        status: 'ready',
        meta,
        blob: blob || null,
        arrayBuffer: arrayBuffer || null,
        objectUrl,
        blobSize: blob?.size || arrayBuffer?.byteLength || 0,
        duration_s,
        attempts: 0,
        nextRetryAt: 0,
      }
      this.cache.set(idx, entry)
      this.offline = false
      this._successStreak += 1
      if (this.effectiveConcurrency < this.concurrency && this._successStreak >= 2) {
        this.effectiveConcurrency = Math.min(this.concurrency, this.effectiveConcurrency + 1)
        this._successStreak = 0
      }
      this._resolveWaiters(idx, entry)
      try { this.onUnitReady(idx, entry) } catch {}
    } catch (err) {
      if (this.disposed || gen !== this._generation) return
      const errMsg = String(err?.message || err || 'Network error')
      const isRateLimit = /\b429\b|rate.?limit|quota|too many/i.test(errMsg)
      this._successStreak = 0
      if (isRateLimit) {
        this.effectiveConcurrency = Math.max(1, Math.floor(this.effectiveConcurrency / 2))
      }
      const delay = Math.min(this.retryMaxMs, this.retryBaseMs * (2 ** Math.min(attempts - 1, 5)))
      const failed = {
        status: 'failed',
        duration_s: this.unitDuration(idx),
        attempts,
        nextRetryAt: Date.now() + delay,
        error: errMsg,
      }
      this.cache.set(idx, failed)
      if (!isRateLimit) this.offline = true
      this._rejectWaiters(idx, err)
    } finally {
      if (gen === this._generation) {
        this.inFlight = Math.max(0, this.inFlight - 1)
        if (!this.disposed) {
          this.evictOutsideWindow()
          if (this.prefetchEnabled) this.pump()
          this.onUpdate(this.stats())
        }
      }
    }
  }

  _resolveWaiters(idx, entry) {
    const list = this.waiters.get(idx)
    if (!list) return
    this.waiters.delete(idx)
    for (const w of list) w.resolve(entry)
  }

  _rejectWaiters(idx, err) {
    const list = this.waiters.get(idx)
    if (!list) return
    this.waiters.delete(idx)
    for (const w of list) w.reject(err)
  }

  stats() {
    const { start, end } = this.targetWindow(this.currentIndex)
    let behindReadyS = 0
    let aheadReadyS = 0
    let readyCount = 0
    let loadingCount = 0
    let failedCount = 0

    for (let i = this.currentIndex - 1; i >= start; i -= 1) {
      const e = this.cache.get(i)
      if (e?.status === 'ready') behindReadyS += e.duration_s
      else break
    }
    for (let i = this.currentIndex + 1; i <= end; i += 1) {
      const e = this.cache.get(i)
      if (e?.status === 'ready') aheadReadyS += e.duration_s
      else break
    }
    for (const e of this.cache.values()) {
      if (e.status === 'ready') readyCount += 1
      else if (e.status === 'loading') loadingCount += 1
      else if (e.status === 'failed') failedCount += 1
    }
    return {
      currentIndex: this.currentIndex,
      windowStart: start,
      windowEnd: end,
      behindReadyS: Math.round(behindReadyS),
      aheadReadyS: Math.round(aheadReadyS),
      readyCount,
      loadingCount,
      failedCount,
      offline: this.offline,
    }
  }

  dispose() {
    this.disposed = true
    if (this.retryTimer) {
      clearTimeout(this.retryTimer)
      this.retryTimer = null
    }
    for (const entry of this.cache.values()) {
      if (entry.objectUrl) this.revokeObjectURL(entry.objectUrl)
    }
    this.cache.clear()
    for (const list of this.waiters.values()) {
      for (const w of list) w.reject(new Error('Disposed'))
    }
    this.waiters.clear()
  }
}

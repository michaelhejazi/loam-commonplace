/**
 * Continuous walking-reader audio playback engine for Commonplace.
 *
 * Designed so Android Chrome with the screen off never sees a track-end pause
 * or silent hidden page:
 *
 * - Primary mode (`mse`): Uses a single persistent `<audio>` element backed by
 *   MediaSource + `SourceBuffer('audio/mpeg')` in `sequence` mode. Pre-appends
 *   several minutes of upcoming paragraph MP3s directly into the native C++
 *   media pipeline, crossing paragraphs, headings, figures, tables, and chapter
 *   boundaries with zero `ended` events, zero `src` swaps, and zero gesture-less
 *   `play()` calls. Old audio past 2 minutes behind is pruned continuously so
 *   an hour-plus walk stays bounded to ~3 MB in `SourceBuffer`.
 *
 * - Late-paragraph bridging: If playback approaches the end of buffered audio
 *   before the next paragraph arrives (e.g. after a chapter jump or a brief
 *   network blip), appends 1-second ultra-quiet (~ -58.5 dBFS) comfort-tone
 *   MP3 chunks directly into the stream so Chromium's AudioStreamMonitor
 *   (silence floor -72.25 dBFS) never marks the hidden tab inaudible and never
 *   suspends background fetches. Voice resumes automatically the instant the
 *   paragraph arrives.
 *
 * - Long outages: After `outagePauseMs` without connectivity, pauses cleanly,
 *   marks `waitingForNetwork` so the lock screen explains the pause, and
 *   resumes automatically when connectivity or buffered audio returns.
 *
 * - Fallback mode (`element`): For browsers without `audio/mpeg` MSE (e.g. iOS
 *   Safari), keeps a looping comfort-tone keepalive `<audio>` running while
 *   playing, swaps `src` synchronously when buffered, never calls `pause()` on
 *   `ended`, and handles not-yet-ready transitions + outage recovery identically.
 */

export const MSE_AHEAD_S = 240
export const MSE_BEHIND_S = 120
export const FILLER_LOW_WATER_S = 0.9
export const OUTAGE_PAUSE_MS = 25000

export function supportsAudioMpegMse(mediaSourceCtor = globalThis.MediaSource) {
  try {
    return typeof mediaSourceCtor === 'function' && mediaSourceCtor.isTypeSupported('audio/mpeg')
  } catch {
    return false
  }
}

async function readEntryBytes(entry) {
  if (!entry) return null
  if (entry.arrayBuffer instanceof ArrayBuffer) return entry.arrayBuffer
  if (ArrayBuffer.isView(entry.arrayBuffer)) {
    return entry.arrayBuffer.buffer.slice(
      entry.arrayBuffer.byteOffset,
      entry.arrayBuffer.byteOffset + entry.arrayBuffer.byteLength,
    )
  }
  if (entry.blob && typeof entry.blob.arrayBuffer === 'function') {
    const ab = await entry.blob.arrayBuffer()
    entry.arrayBuffer = ab
    return ab
  }
  return null
}

export class ContinuousPlayer {
  constructor({
    audioEl,
    keepaliveEl = null,
    comfortUrl = 'api/audio/comfort.mp3',
    fetchComfortBytes = null,
    MediaSourceCtor = globalThis.MediaSource,
    createObjectURL = (obj) => URL.createObjectURL(obj),
    revokeObjectURL = (url) => { try { URL.revokeObjectURL(url) } catch {} },
    forceMode = null,
    mseAheadS = MSE_AHEAD_S,
    mseBehindS = MSE_BEHIND_S,
    fillerLowWaterS = FILLER_LOW_WATER_S,
    outagePauseMs = OUTAGE_PAUSE_MS,
    pumpIntervalMs = 350,
    getUnits = () => [],
    getBuffer = () => null,
    getRate = () => 1.2,
    onStateChange = () => {},
    onUnitAdvance = () => {},
    onTimeTick = () => {},
    onBookEnded = () => {},
    onDiag = () => {},
  }) {
    this.audioEl = audioEl
    this.keepaliveEl = keepaliveEl
    this.comfortUrl = comfortUrl
    this._fetchComfortBytes = fetchComfortBytes
    this._MediaSourceCtor = MediaSourceCtor
    this._createObjectURL = createObjectURL
    this._revokeObjectURL = revokeObjectURL
    this.mseAheadS = mseAheadS
    this.mseBehindS = mseBehindS
    this.fillerLowWaterS = fillerLowWaterS
    this.outagePauseMs = outagePauseMs
    this.pumpIntervalMs = pumpIntervalMs

    this.getUnits = getUnits
    this.getBuffer = getBuffer
    this.getRate = getRate
    this.onStateChange = onStateChange
    this.onUnitAdvance = onUnitAdvance
    this.onTimeTick = onTimeTick
    this.onBookEnded = onBookEnded
    this.onDiag = onDiag

    const useMse = forceMode === 'mse'
      ? supportsAudioMpegMse(MediaSourceCtor)
      : forceMode === 'element'
        ? false
        : supportsAudioMpegMse(MediaSourceCtor)
    this.mode = useMse ? 'mse' : 'element'

    // Public observable playback state
    this.unitIndex = 0
    this.unitMeta = null
    this.localTime = 0
    this.playing = false
    this.wantPlaying = false
    this.preparingUnit = false
    this.bufferingLate = false
    this.waitingForNetwork = false
    this.playbackError = ''

    // Internal coordination
    this._loadTicket = 0
    this._inTransition = false
    this._loadedUnitId = null
    this._waitingUnitIndex = -1
    this._comfortBytes = null
    this._comfortLoading = null
    this._comfortObjectUrl = null
    this._disposed = false

    // MSE stream state
    this._ms = null
    this._msUrl = null
    this._sb = null
    this._sbGen = 0
    this._sbChain = Promise.resolve()
    this._segments = []
    this._nextAppendIndex = 0
    this._streamEnded = false
    this._pumping = false
    this._pumpAgain = false
    this._fillerStartedAt = 0
    this._fillerWaitingFor = -1
    this._pumpTimer = null
    this._elementWaitTimer = null
    this._lastLowBufferDiagAt = 0

    this._boundListeners = []
    this._attachAudioEvents()
  }

  _on(target, event, handler) {
    if (!target || typeof target.addEventListener !== 'function') return
    target.addEventListener(event, handler)
    this._boundListeners.push([target, event, handler])
  }

  _emitState(patch = {}) {
    Object.assign(this, patch)
    this.onStateChange({
      mode: this.mode,
      unitIndex: this.unitIndex,
      unitMeta: this.unitMeta,
      currentTime: this.localTime,
      playing: this.playing,
      wantPlaying: this.wantPlaying,
      preparingUnit: this.preparingUnit,
      bufferingLate: this.bufferingLate,
      waitingForNetwork: this.waitingForNetwork,
      playbackError: this.playbackError,
    })
  }

  _diag(event, extra = {}, opts = {}) {
    const buf = this.getBuffer()?.stats?.()
    this.onDiag(event, {
      mode: this.mode,
      unit_index: this.unitIndex,
      unit_id: this.getUnits()[this.unitIndex]?.id || null,
      unit_kind: this.getUnits()[this.unitIndex]?.kind || null,
      chapter_index: this.getUnits()[this.unitIndex]?.chapter_index ?? null,
      playing: this.playing,
      want_playing: this.wantPlaying,
      paused: Boolean(this.audioEl?.paused),
      ended: Boolean(this.audioEl?.ended),
      ready_state: Number(this.audioEl?.readyState ?? 0),
      current_time: Math.round((this.localTime || 0) * 100) / 100,
      buf_ahead_s: buf?.aheadReadyS ?? null,
      buf_behind_s: buf?.behindReadyS ?? null,
      mse_ahead_s: this.mode === 'mse' ? Math.round(this.mseAheadSeconds() * 10) / 10 : null,
      in_flight: buf?.loadingCount ?? null,
      rate: this.getRate(),
      ...extra,
    }, opts)
  }

  applyPlaybackRate() {
    const r = this.getRate()
    this.audioEl.preservesPitch = true
    this.audioEl.mozPreservesPitch = true
    this.audioEl.webkitPreservesPitch = true
    this.audioEl.defaultPlaybackRate = r
    this.audioEl.playbackRate = r
  }

  currentDuration() {
    if (this.mode === 'mse') {
      const seg = this._findUnitSegment(this.unitIndex)
      if (seg && Number.isFinite(seg.duration) && seg.duration > 0) return seg.duration
    } else if (Number.isFinite(this.audioEl.duration) && this.audioEl.duration > 0) {
      return this.audioEl.duration
    }
    const metaDur = Number(this.unitMeta?.duration_s)
    if (Number.isFinite(metaDur) && metaDur > 0) return metaDur
    const est = Number(this.getUnits()[this.unitIndex]?.est_duration_s)
    return Number.isFinite(est) && est > 0 ? est : 0
  }

  mseAheadSeconds() {
    if (this.mode !== 'mse' || !this._sb) return 0
    const end = this._bufferedEnd()
    return Math.max(0, end - (this.audioEl.currentTime || 0))
  }

  isLoadedFor(unitId) {
    if (!unitId) return false
    if (this.mode === 'mse') {
      return Boolean(this._ms && this._ms.readyState !== 'closed' && this._findUnitSegment(this.unitIndex)?.unitId === unitId)
    }
    return Boolean(this.audioEl.src && this._loadedUnitId === unitId)
  }

  /** Preload the tiny comfort-tone MP3 into RAM so it is ready offline. */
  async warmComfortAudio() {
    if (this._comfortBytes) return this._comfortBytes
    if (this._comfortLoading) return this._comfortLoading
    this._comfortLoading = (async () => {
      try {
        if (typeof this._fetchComfortBytes === 'function') {
          this._comfortBytes = await this._fetchComfortBytes()
          return this._comfortBytes
        }
        if (typeof fetch !== 'function') return null
        const res = await fetch(this.comfortUrl, { credentials: 'same-origin' })
        if (!res.ok) return null
        const ab = await res.arrayBuffer()
        this._comfortBytes = ab
        return ab
      } catch {
        return null
      } finally {
        this._comfortLoading = null
      }
    })()
    return this._comfortLoading
  }

  _startKeepalive() {
    if (this.mode !== 'element' || !this.keepaliveEl) return
    try {
      if (!this.keepaliveEl.src) {
        if (this._comfortBytes && typeof Blob === 'function') {
          if (!this._comfortObjectUrl) {
            this._comfortObjectUrl = this._createObjectURL(new Blob([this._comfortBytes], { type: 'audio/mpeg' }))
          }
          this.keepaliveEl.src = this._comfortObjectUrl
        } else {
          this.keepaliveEl.src = this.comfortUrl
        }
      }
      this.keepaliveEl.loop = true
      if (this.keepaliveEl.paused) {
        const p = this.keepaliveEl.play()
        if (p && typeof p.catch === 'function') p.catch(() => {})
      }
    } catch {}
  }

  _stopKeepalive() {
    if (!this.keepaliveEl) return
    try { this.keepaliveEl.pause() } catch {}
  }

  _startPumpTimer() {
    if (this._pumpTimer || this._disposed) return
    this._pumpTimer = setInterval(() => {
      if (this._disposed || !this.wantPlaying || this.waitingForNetwork) return
      if (this.mode === 'mse') {
        this._pumpMse()
      } else if (this.bufferingLate && this._waitingUnitIndex >= 0) {
        this._checkElementWaitProgress()
      }
    }, this.pumpIntervalMs)
    this._pumpTimer.unref?.()
  }

  _stopPumpTimer() {
    if (this._pumpTimer) {
      clearInterval(this._pumpTimer)
      this._pumpTimer = null
    }
  }

  _attachAudioEvents() {
    this._on(this.audioEl, 'timeupdate', () => this._handleTimeUpdate())
    this._on(this.audioEl, 'play', () => {
      if (this._inTransition) return
      this._emitState({ playing: true, playbackError: '' })
    })
    this._on(this.audioEl, 'playing', () => {
      if (this._inTransition) return
      this._emitState({ playing: true, playbackError: '' })
    })
    this._on(this.audioEl, 'pause', () => {
      if (this._inTransition || this.audioEl.ended) return
      if (this.waitingForNetwork) {
        this._emitState({ playing: false })
        return
      }
      // External pause (e.g. phone call / Bluetooth disconnect / OS focus loss)
      this._stopKeepalive()
      this._emitState({ playing: false })
    })
    this._on(this.audioEl, 'waiting', () => {
      if (this._inTransition || !this.wantPlaying) return
      this._diag('audio_waiting')
      if (this.mode === 'mse') this._pumpMse()
    })
    this._on(this.audioEl, 'stalled', () => {
      if (this._inTransition || !this.wantPlaying) return
      this._diag('audio_stalled')
      if (this.mode === 'mse') this._pumpMse()
    })
    this._on(this.audioEl, 'error', () => {
      if (this._inTransition || !this.audioEl.getAttribute?.('src')) return
      const err = this.audioEl.error
      this._diag('audio_error', {
        error_name: err ? `MediaError(${err.code})` : 'MediaError',
        error_msg: err?.message || '',
      }, { immediate: true })
      if (this.wantPlaying && !this.waitingForNetwork) {
        // Recover by rebuilding the stream at the current position
        this.loadUnit(this.unitIndex, {
          autoplay: true,
          seekTime: this.localTime,
          forceReset: true,
          fromEnded: true,
        })
      }
    })
    this._on(this.audioEl, 'ended', () => this._handleEnded())
  }

  _bufferedEnd() {
    try {
      const b = this._sb?.buffered
      if (b && b.length > 0) return b.end(b.length - 1)
    } catch {}
    if (this._segments.length > 0) {
      return this._segments[this._segments.length - 1].mediaEnd
    }
    return 0
  }

  _findUnitSegment(unitIndex) {
    const wantVoice = this.getBuffer()?.voice
    for (let i = this._segments.length - 1; i >= 0; i -= 1) {
      const s = this._segments[i]
      if (s.kind === 'unit' && s.unitIndex === unitIndex) {
        if (unitIndex !== this.unitIndex && wantVoice && s.meta?.voice && s.meta.voice !== wantVoice) {
          continue
        }
        return s
      }
    }
    return null
  }

  _findSegmentAt(mediaTime) {
    if (!this._segments.length) return null
    for (let i = 0; i < this._segments.length; i += 1) {
      const s = this._segments[i]
      if (mediaTime >= s.mediaStart - 0.01 && mediaTime < s.mediaEnd - 0.005) {
        return s
      }
    }
    if (mediaTime >= this._segments[this._segments.length - 1].mediaStart - 0.01) {
      return this._segments[this._segments.length - 1]
    }
    return this._segments[0]
  }

  _handleTimeUpdate() {
    const units = this.getUnits()
    if (!units.length || this._inTransition || this.preparingUnit) return

    if (this.mode === 'mse') {
      if (!this._segments.length) return
      const mt = this.audioEl.currentTime || 0
      const seg = this._findSegmentAt(mt)
      if (!seg) return

      if (seg.kind === 'filler') {
        // If user rewound and the target unit is already appended right after this old filler, skip cleanly past it
        const targetSeg = this._findUnitSegment(seg.waitingForIndex)
        if (targetSeg && targetSeg.mediaStart >= seg.mediaEnd - 0.05) {
          this.audioEl.currentTime = targetSeg.mediaStart
          return
        }
        if (!this.bufferingLate) {
          this._emitState({ bufferingLate: true })
        }
        if (this.wantPlaying && !this.waitingForNetwork) this._pumpMse()
        return
      }

      const local = Math.max(0, Math.min(seg.duration || 0, mt - seg.mediaStart))
      if (this.bufferingLate) {
        this._clearFillerWait('resumed_unit')
      }

      if (seg.unitIndex !== this.unitIndex) {
        const prevIdx = this.unitIndex
        this.unitIndex = seg.unitIndex
        this.unitMeta = seg.meta
        this.localTime = local
        this._loadedUnitId = seg.unitId
        this.getBuffer()?.setCurrentIndex?.(seg.unitIndex)
        this.onUnitAdvance(prevIdx, seg.unitIndex, seg.meta, { fromAuto: true })
        this._diag('unit_advance', { unit_index: seg.unitIndex, unit_id: seg.unitId })
        this._checkBufferLowDiag()
      } else {
        this.localTime = local
      }
      this.onTimeTick(this.unitIndex, local, seg.meta)
      if (this.wantPlaying && !this.waitingForNetwork) {
        this._pumpMse()
      }
      return
    }

    // Element fallback mode
    const curUnit = units[this.unitIndex]
    if (!curUnit || !this._loadedUnitId || this._loadedUnitId !== curUnit.id) return
    const nowT = this.audioEl.currentTime || 0
    this.localTime = nowT
    this.onTimeTick(this.unitIndex, nowT, this.unitMeta)
  }

  _checkBufferLowDiag() {
    const stats = this.getBuffer()?.stats?.()
    const now = Date.now()
    if (stats && stats.aheadReadyS < 30 && now - this._lastLowBufferDiagAt > 15000) {
      this._lastLowBufferDiagAt = now
      this._diag('buffer_low', { buf_ahead_s: stats.aheadReadyS })
    }
  }

  _handleEnded() {
    const units = this.getUnits()
    if (!units.length || this._inTransition || this.preparingUnit) return

    this._diag('audio_ended')

    if (this.mode === 'mse') {
      if (this._streamEnded || this._nextAppendIndex >= units.length) {
        // Real end of book
        this.wantPlaying = false
        this._stopPumpTimer()
        this._emitState({ playing: false, wantPlaying: false, bufferingLate: false, waitingForNetwork: false })
        this.onBookEnded()
        return
      }
      // Unexpected end before end of book (e.g. frozen past buffered end)
      if (this.wantPlaying) {
        this.loadUnit(this._nextAppendIndex, { autoplay: true, seekTime: 0, fromEnded: true, forceReset: true })
      }
      return
    }

    // Element fallback mode
    const curUnit = units[this.unitIndex]
    if (!curUnit || !this._loadedUnitId || this._loadedUnitId !== curUnit.id) return

    const nextIdx = this.unitIndex + 1
    if (nextIdx >= units.length) {
      this.wantPlaying = false
      this._stopKeepalive()
      this._stopPumpTimer()
      this._emitState({ playing: false, wantPlaying: false, bufferingLate: false, waitingForNetwork: false })
      this.onBookEnded()
      return
    }

    // Never call pause() on ended! Keep keepalive alive and transition cleanly.
    this._advanceElementFromEnded(this.unitIndex, nextIdx)
  }

  async _advanceElementFromEnded(prevIdx, nextIdx) {
    const units = this.getUnits()
    const mgr = this.getBuffer()
    if (!mgr || nextIdx >= units.length) return

    const ticket = ++this._loadTicket
    this._startKeepalive()
    mgr.setCurrentIndex(nextIdx)

    // Fast synchronous path when next unit is already buffered in RAM
    const ready = mgr.getReady(nextIdx)
    if (ready) {
      this._applyElementUnit(prevIdx, nextIdx, ready, 0, { fromAuto: true })
      await this._playAudioWithRetry(ticket)
      return
    }

    // Next unit is NOT ready yet: keep keepalive audible and wait for it!
    this._waitingUnitIndex = nextIdx
    this._fillerStartedAt = Date.now()
    this._fillerWaitingFor = nextIdx
    this._emitState({ bufferingLate: true, preparingUnit: true, playbackError: '' })
    this._diag('filler_start', { unit_index: nextIdx, detail: 'element_not_ready' })
    this._startPumpTimer()

    while (!this._disposed && ticket === this._loadTicket && this.wantPlaying) {
      try {
        const entry = await mgr.ensureUnit(nextIdx)
        if (this._disposed || ticket !== this._loadTicket || !this.wantPlaying) return
        this._clearFillerWait('element_ready')
        this._waitingUnitIndex = -1
        this._applyElementUnit(prevIdx, nextIdx, entry, 0, { fromAuto: true })
        await this._playAudioWithRetry(ticket)
        return
      } catch (err) {
        if (this._disposed || ticket !== this._loadTicket || !this.wantPlaying) return
        const waitedMs = Date.now() - this._fillerStartedAt
        if (waitedMs >= this.outagePauseMs) {
          this._enterOutagePause(nextIdx, err)
          return
        }
        // Brief drop: keep keepalive running and retry shortly (or wake immediately on onUnitReady / online)
        await new Promise((resolve) => {
          const wake = () => {
            clearTimeout(t)
            if (this._wakeElementSleep === wake) this._wakeElementSleep = null
            resolve()
          }
          const t = setTimeout(wake, 600)
          t.unref?.()
          this._wakeElementSleep = wake
        })
      }
    }
  }

  _checkElementWaitProgress() {
    if (!this._fillerStartedAt || this.waitingForNetwork || this._waitingUnitIndex < 0) return
    const waitedMs = Date.now() - this._fillerStartedAt
    if (waitedMs >= this.outagePauseMs) {
      this._enterOutagePause(this._waitingUnitIndex)
    }
  }

  _applyElementUnit(prevIdx, nextIdx, entry, startAt, { fromAuto = false } = {}) {
    const units = this.getUnits()
    const targetUnit = units[nextIdx]
    const targetSrc = entry.objectUrl
    if (this.audioEl.src !== targetSrc) {
      this.audioEl.src = targetSrc
    }
    this._loadedUnitId = targetUnit?.id || entry.meta?.unit_id || null
    this.applyPlaybackRate()
    if (startAt > 0) {
      try { this.audioEl.currentTime = Math.max(0, startAt) } catch {}
    }
    this.unitIndex = nextIdx
    this.unitMeta = entry.meta
    this.localTime = startAt
    this.preparingUnit = false
    this.bufferingLate = false
    this.waitingForNetwork = false
    this.playbackError = ''
    if (fromAuto) {
      this.onUnitAdvance(prevIdx, nextIdx, entry.meta, { fromAuto: true })
      this._diag('unit_advance', { unit_index: nextIdx, unit_id: this._loadedUnitId })
      this._checkBufferLowDiag()
    } else {
      this._emitState({})
    }
  }

  async _playAudioWithRetry(ticket) {
    for (let attempt = 0; attempt < 2; attempt += 1) {
      if (this._disposed || (ticket !== undefined && ticket !== this._loadTicket) || !this.wantPlaying) return false
      this.applyPlaybackRate()
      try {
        await this.audioEl.play()
        if (this._disposed || (ticket !== undefined && ticket !== this._loadTicket)) return false
        this._emitState({ playing: true, preparingUnit: false, playbackError: '' })
        return true
      } catch (err) {
        const name = String(err?.name || 'Error')
        const msg = String(err?.message || err || '')
        this._diag('play_rejected', { error_name: name, error_msg: msg, detail: `attempt=${attempt + 1}` }, { immediate: true })
        if (attempt === 0 && (name === 'AbortError' || /interrupted/i.test(msg))) {
          await new Promise((r) => { const t = setTimeout(r, 80); t.unref?.() })
          continue
        }
        // Keep wantPlaying true if hidden so resume/visibilitychange can recover, unless user must tap
        this._emitState({
          playing: false,
          preparingUnit: false,
          playbackError: 'Tap Play to start audio.',
        })
        return false
      }
    }
    return false
  }

  _clearFillerWait(detail = '') {
    if (this._fillerStartedAt > 0) {
      const waitMs = Date.now() - this._fillerStartedAt
      this._fillerStartedAt = 0
      this._fillerWaitingFor = -1
      this._emitState({ bufferingLate: false })
      this._diag('filler_stop', { wait_ms: waitMs, detail })
    } else if (this.bufferingLate) {
      this._emitState({ bufferingLate: false })
    }
  }

  _enterOutagePause(unitIndex, err = null) {
    const waitMs = this._fillerStartedAt ? Date.now() - this._fillerStartedAt : 0
    this._fillerStartedAt = 0
    this._fillerWaitingFor = -1
    this._waitingUnitIndex = unitIndex
    this._stopKeepalive()
    this._stopPumpTimer()
    this._inTransition = true
    try { this.audioEl.pause() } catch {}
    this._inTransition = false
    this._emitState({
      playing: false,
      preparingUnit: false,
      bufferingLate: false,
      waitingForNetwork: true,
      playbackError: 'Paused — waiting for connection',
    })
    this._diag('outage_pause', {
      unit_index: unitIndex,
      wait_ms: waitMs,
      error_msg: err ? String(err?.message || err) : '',
    }, { immediate: true })
  }

  // ---------------- MSE Helpers ----------------

  _disposeMse() {
    this._sbGen += 1
    this._segments = []
    this._streamEnded = false
    this._sb = null
    const oldMs = this._ms
    this._ms = null
    if (oldMs) {
      try { if (oldMs.readyState === 'open') oldMs.endOfStream() } catch {}
    }
    if (this._msUrl) {
      this._revokeObjectURL(this._msUrl)
      this._msUrl = null
    }
    this._sbChain = Promise.resolve()
  }

  async _openFreshMse() {
    this._disposeMse()
    const gen = this._sbGen
    const ms = new this._MediaSourceCtor()
    const url = this._createObjectURL(ms)
    this._ms = ms
    this._msUrl = url

    const opened = new Promise((resolve, reject) => {
      const onOpen = () => resolve()
      const onClose = () => reject(new Error('MediaSource closed before sourceopen'))
      ms.addEventListener('sourceopen', onOpen, { once: true })
      ms.addEventListener('sourceclose', onClose, { once: true })
    })

    this._inTransition = true
    try {
      this.audioEl.src = url
    } finally {
      this._inTransition = false
    }

    await opened
    if (this._disposed || gen !== this._sbGen || this._ms !== ms) {
      return null
    }
    const sb = ms.addSourceBuffer('audio/mpeg')
    try { sb.mode = 'sequence' } catch {}
    this._sb = sb
    return { ms, sb, gen }
  }

  _enqueueSb(gen, fn, { allowEnded = false } = {}) {
    const okState = () => {
      if (!this._ms) return false
      return allowEnded ? this._ms.readyState !== 'closed' : this._ms.readyState === 'open'
    }
    const run = async () => {
      if (this._disposed || gen !== this._sbGen || !this._sb || !okState()) {
        return null
      }
      const sb = this._sb
      if (sb.updating) {
        await new Promise((resolve) => sb.addEventListener('updateend', resolve, { once: true }))
      }
      if (this._disposed || gen !== this._sbGen || !this._sb || !okState()) {
        return null
      }
      return await fn(sb, this._ms)
    }
    this._sbChain = this._sbChain.then(run, run)
    return this._sbChain
  }

  _sbAppend(gen, arrayBuffer) {
    return this._enqueueSb(gen, async (sb) => {
      const start = Number.isFinite(sb.timestampOffset) ? sb.timestampOffset : this._bufferedEnd()
      const doAppend = () => new Promise((resolve, reject) => {
        const onEnd = () => {
          sb.removeEventListener('error', onErr)
          resolve()
        }
        const onErr = (e) => {
          sb.removeEventListener('updateend', onEnd)
          reject(e?.error || new Error('SourceBuffer append error'))
        }
        sb.addEventListener('updateend', onEnd, { once: true })
        sb.addEventListener('error', onErr, { once: true })
        sb.appendBuffer(arrayBuffer)
      })
      try {
        await doAppend()
      } catch (err) {
        if (err?.name === 'QuotaExceededError') {
          // Prune aggressively behind currentTime and retry once
          const ct = this.audioEl.currentTime || 0
          const cut = Math.max(0, ct - 15)
          if (cut > 1) {
            await new Promise((resolve) => {
              sb.addEventListener('updateend', resolve, { once: true })
              try { sb.remove(0, cut) } catch { resolve() }
            })
            this._segments = this._segments.filter((s) => s.mediaEnd > cut)
            await doAppend()
          } else {
            throw err
          }
        } else {
          throw err
        }
      }
      const end = Number.isFinite(sb.timestampOffset) && sb.timestampOffset > start
        ? sb.timestampOffset
        : this._bufferedEnd()
      return { mediaStart: start, mediaEnd: end }
    })
  }

  _sbRemove(gen, start, end) {
    return this._enqueueSb(gen, async (sb) => {
      if (end <= start) return false
      await new Promise((resolve) => {
        const done = () => {
          sb.removeEventListener('error', done)
          resolve()
        }
        sb.addEventListener('updateend', done, { once: true })
        sb.addEventListener('error', done, { once: true })
        try {
          sb.remove(start, end)
        } catch {
          resolve()
        }
      })
      return true
    })
  }

  _sbEndOfStream(gen) {
    return this._enqueueSb(gen, async (_sb, ms) => {
      if (ms.readyState === 'open') {
        try { ms.endOfStream() } catch {}
      }
      return true
    })
  }

  async _pumpMse() {
    if (this._disposed || this.mode !== 'mse' || !this._ms || !this._sb || this._ms.readyState !== 'open') return
    if (this._pumping) {
      this._pumpAgain = true
      return
    }
    this._pumping = true
    const gen = this._sbGen
    try {
      const units = this.getUnits()
      const mgr = this.getBuffer()
      if (!units.length || !mgr) return

      // 1. Prune old audio past mseBehindS behind currentTime
      const ct = this.audioEl.currentTime || 0
      if (ct > this.mseBehindS + 20 && this._segments.length > 2) {
        let pruneEnd = 0
        let dropCount = 0
        const threshold = ct - this.mseBehindS
        for (let i = 0; i < this._segments.length - 1; i += 1) {
          const s = this._segments[i]
          if (s.mediaEnd < threshold && s.unitIndex !== this.unitIndex) {
            pruneEnd = s.mediaEnd
            dropCount = i + 1
          } else {
            break
          }
        }
        if (pruneEnd > 0 && dropCount > 0) {
          await this._sbRemove(gen, 0, pruneEnd)
          if (gen !== this._sbGen) return
          this._segments.splice(0, dropCount)
        }
      }

      // 2. Append ready upcoming units up to mseAheadS (only once prefetch/playback is active)
      if (mgr.prefetchEnabled || this.wantPlaying) {
        while (
          !this._disposed &&
          gen === this._sbGen &&
          this._nextAppendIndex < units.length &&
          !this._streamEnded
        ) {
          const ahead = this._bufferedEnd() - (this.audioEl.currentTime || 0)
          if (ahead >= this.mseAheadS) break
          const idx = this._nextAppendIndex
          const ready = mgr.getReady(idx)
          if (!ready) break
          const bytes = await readEntryBytes(ready)
          if (gen !== this._sbGen || !bytes) break
          const span = await this._sbAppend(gen, bytes)
          if (gen !== this._sbGen || !span) break
          const dur = Math.max(0.05, span.mediaEnd - span.mediaStart)
          this._segments.push({
            kind: 'unit',
            unitIndex: idx,
            unitId: units[idx].id,
            meta: ready.meta,
            mediaStart: span.mediaStart,
            mediaEnd: span.mediaEnd,
            duration: Number(ready.meta?.duration_s) || dur,
          })
          this._nextAppendIndex = idx + 1
          if (this._fillerWaitingFor >= 0 && this._nextAppendIndex > this._fillerWaitingFor) {
            this._clearFillerWait('unit_appended')
          }
        }

        if (gen === this._sbGen && this._nextAppendIndex >= units.length && !this._streamEnded) {
          this._streamEnded = true
          await this._sbEndOfStream(gen)
          return
        }
      }

      // 3. Bridge a not-yet-ready next paragraph with ultra-quiet comfort-tone filler
      if (
        gen === this._sbGen &&
        this.wantPlaying &&
        !this.waitingForNetwork &&
        this._nextAppendIndex < units.length &&
        !mgr.getReady(this._nextAppendIndex)
      ) {
        const nextIdx = this._nextAppendIndex
        // Kick fetch if not yet queued or if backoff window has elapsed (respects offline backoff)
        const nextEntry = mgr.getEntry?.(nextIdx)
        if (!nextEntry || (nextEntry.status === 'failed' && Date.now() >= (nextEntry.nextRetryAt || 0))) {
          mgr.ensureUnit(nextIdx).catch(() => {})
        }

        const remaining = this._bufferedEnd() - (this.audioEl.currentTime || 0)
        if (remaining < this.fillerLowWaterS) {
          if (!this._fillerStartedAt) {
            this._fillerStartedAt = Date.now()
            this._fillerWaitingFor = nextIdx
            this._diag('filler_start', { unit_index: nextIdx, mse_ahead_s: Math.round(remaining * 100) / 100 })
          }
          const waitedMs = Date.now() - this._fillerStartedAt
          if (waitedMs >= this.outagePauseMs) {
            this._enterOutagePause(nextIdx)
            return
          }
          const comfort = await this.warmComfortAudio()
          if (gen === this._sbGen && comfort && !mgr.getReady(nextIdx)) {
            const span = await this._sbAppend(gen, comfort)
            if (gen === this._sbGen && span) {
              this._segments.push({
                kind: 'filler',
                waitingForIndex: nextIdx,
                mediaStart: span.mediaStart,
                mediaEnd: span.mediaEnd,
                duration: Math.max(0.1, span.mediaEnd - span.mediaStart),
              })
              if (waitedMs > 800 && !this.bufferingLate) {
                this._emitState({ bufferingLate: true })
              }
            }
          }
        }
      }
    } catch (err) {
      this._diag('audio_error', { error_name: err?.name || 'MsePumpError', error_msg: String(err?.message || err) })
    } finally {
      this._pumping = false
      if (this._pumpAgain && !this._disposed && gen === this._sbGen) {
        this._pumpAgain = false
        this._pumpMse()
      }
    }
  }

  // ---------------- Public Playback Controls ----------------

  async loadUnit(
    index,
    { autoplay = false, seekSentenceId = null, seekTime = 0, fromEnded = false, forceReset = false } = {},
  ) {
    const units = this.getUnits()
    const mgr = this.getBuffer()
    if (!units.length || !mgr) return

    const clamped = Math.max(0, Math.min(units.length - 1, index))
    const ticket = ++this._loadTicket
    const targetUnit = units[clamped]

    if (autoplay) {
      this.wantPlaying = true
      this.waitingForNetwork = false
      this._waitingUnitIndex = -1
    }

    // Fast path in MSE mode: if target unit is ALREADY inside our active SourceBuffer, just seek!
    if (
      this.mode === 'mse' &&
      !forceReset &&
      this._ms &&
      this._ms.readyState !== 'closed' &&
      this._sb
    ) {
      const existingSeg = this._findUnitSegment(clamped)
      if (existingSeg) {
        let startAt = Math.max(0, Number(seekTime) || 0)
        if (seekSentenceId && existingSeg.meta?.sentences) {
          const found = existingSeg.meta.sentences.find((s) => s.id === seekSentenceId)
          if (found) startAt = found.start_s
        }
        const prevIdx = this.unitIndex
        const targetT = existingSeg.mediaStart + Math.min(startAt, Math.max(0, existingSeg.duration - 0.05))
        this.audioEl.currentTime = targetT
        this.unitIndex = clamped
        this.unitMeta = existingSeg.meta
        this.localTime = startAt
        this._loadedUnitId = existingSeg.unitId
        this.preparingUnit = false
        this.bufferingLate = false
        this.waitingForNetwork = false
        this.playbackError = ''
        this.applyPlaybackRate()
        mgr.setCurrentIndex(clamped)
        if (prevIdx !== clamped) {
          this.onUnitAdvance(prevIdx, clamped, existingSeg.meta, { fromAuto: false })
        } else {
          this._emitState({})
        }
        this._pumpMse()
        if (autoplay) {
          await this.play()
        }
        return
      }
    }

    // Cold load / stream reset path
    const prevIdx = this.unitIndex
    this._loadedUnitId = null
    this._fillerStartedAt = 0
    this._fillerWaitingFor = -1

    if (!fromEnded) {
      this._inTransition = true
      try { this.audioEl.pause() } catch {}
      this._inTransition = false
      if (!autoplay) {
        this.wantPlaying = false
        this._stopKeepalive()
        this._stopPumpTimer()
      }
    }

    const cachedReady = mgr.getReady(clamped)
    this._emitState({
      unitIndex: clamped,
      unitMeta: cachedReady?.meta || null,
      localTime: Math.max(0, Number(seekTime) || 0),
      preparingUnit: !cachedReady,
      bufferingLate: false,
      playbackError: '',
    })

    mgr.setCurrentIndex(clamped)

    let entry
    try {
      entry = await mgr.ensureUnit(clamped)
    } catch (err) {
      if (this._disposed || ticket !== this._loadTicket) return
      if (autoplay || this.wantPlaying) {
        this._enterOutagePause(clamped, err)
      } else {
        this._emitState({
          preparingUnit: false,
          playing: false,
          playbackError: String(err?.message || 'Could not load audio for this paragraph.'),
        })
      }
      return
    }
    if (this._disposed || ticket !== this._loadTicket) return

    let startAt = Math.max(0, Number(seekTime) || 0)
    if (seekSentenceId && entry.meta?.sentences) {
      const found = entry.meta.sentences.find((s) => s.id === seekSentenceId)
      if (found) startAt = found.start_s
    }

    if (this.mode === 'mse') {
      const bytes = await readEntryBytes(entry)
      if (this._disposed || ticket !== this._loadTicket) return
      if (bytes) {
        const opened = await this._openFreshMse()
        if (this._disposed || ticket !== this._loadTicket || !opened) return
        const { gen } = opened
        const span = await this._sbAppend(gen, bytes)
        if (this._disposed || ticket !== this._loadTicket || !span) return
        const dur = Math.max(0.05, span.mediaEnd - span.mediaStart)
        this._segments.push({
          kind: 'unit',
          unitIndex: clamped,
          unitId: targetUnit.id,
          meta: entry.meta,
          mediaStart: span.mediaStart,
          mediaEnd: span.mediaEnd,
          duration: Number(entry.meta?.duration_s) || dur,
        })
        this._nextAppendIndex = clamped + 1
        this._loadedUnitId = targetUnit.id
        this.applyPlaybackRate()
        if (startAt > 0.01) {
          try {
            this.audioEl.currentTime = Math.min(startAt, Math.max(0, span.mediaEnd - 0.05))
          } catch {}
        }
        this._emitState({
          unitIndex: clamped,
          unitMeta: entry.meta,
          localTime: startAt,
          preparingUnit: false,
          bufferingLate: false,
          waitingForNetwork: false,
          playbackError: '',
        })
        if (prevIdx !== clamped && fromEnded) {
          this.onUnitAdvance(prevIdx, clamped, entry.meta, { fromAuto: true })
        }
        // Kick pre-appending upcoming ready units immediately
        this._pumpMse()
        if (autoplay) {
          await this.play()
        }
        return
      }
      // Fallback to element if entry had no binary buffer
      this.mode = 'element'
    }

    // Element mode cold load
    this._applyElementUnit(prevIdx, clamped, entry, startAt, { fromAuto: fromEnded && prevIdx !== clamped })
    if (autoplay) {
      await this.play()
    }
  }

  async play() {
    const units = this.getUnits()
    const mgr = this.getBuffer()
    if (!units.length || !mgr) return false

    this.wantPlaying = true
    this.waitingForNetwork = false
    this._waitingUnitIndex = -1

    // Warm comfort tone in background so it is cached in RAM before any offline blip
    this.warmComfortAudio().catch(() => {})

    const curUnit = units[this.unitIndex]
    const needsLoad = this.mode === 'mse'
      ? (!this._ms || this._ms.readyState === 'closed' || !this._findUnitSegment(this.unitIndex))
      : (!this.audioEl.src || !this._loadedUnitId || this._loadedUnitId !== curUnit?.id)

    if (needsLoad) {
      await this.loadUnit(this.unitIndex, { autoplay: true, seekTime: this.localTime, forceReset: true })
      return this.playing
    }

    if (this.mode === 'element') {
      this._startKeepalive()
    }
    this._startPumpTimer()

    const ok = await this._playAudioWithRetry(this._loadTicket)
    if (ok) {
      mgr.setPrefetchEnabled(true)
      this._diag('play_start')
      if (this.mode === 'mse') this._pumpMse()
    }
    return ok
  }

  pause({ userInitiated = true } = {}) {
    if (userInitiated) {
      this.wantPlaying = false
      this.waitingForNetwork = false
      this._waitingUnitIndex = -1
      this._fillerStartedAt = 0
      this._fillerWaitingFor = -1
    }
    this._stopKeepalive()
    this._stopPumpTimer()
    this._inTransition = true
    try { this.audioEl.pause() } catch {}
    this._inTransition = false
    this.getBuffer()?.setPrefetchEnabled(false)
    this._emitState({
      playing: false,
      wantPlaying: this.wantPlaying,
      bufferingLate: false,
      waitingForNetwork: this.waitingForNetwork,
    })
    if (userInitiated) {
      this._diag('play_pause')
    }
  }

  seekLocal(targetLocalS) {
    const clamped = Math.max(0, Number(targetLocalS) || 0)
    if (this.mode === 'mse') {
      const seg = this._findUnitSegment(this.unitIndex)
      if (!seg) return false
      const target = seg.mediaStart + Math.min(clamped, Math.max(0, seg.duration - 0.05))
      this.audioEl.currentTime = target
      this.localTime = clamped
      this._emitState({ localTime: clamped })
      return true
    }
    this.audioEl.currentTime = clamped
    this.localTime = clamped
    this._emitState({ localTime: clamped })
    return true
  }

  /** Flush future pre-appended segments after the current unit (e.g. mid-paragraph voice change). */
  truncateAfterCurrentUnit() {
    if (this.mode !== 'mse' || !this._sb || !this._ms || this._ms.readyState === 'closed') return
    const curSeg = this._findUnitSegment(this.unitIndex)
    if (!curSeg) {
      this._disposeMse()
      return
    }
    const idxInSegs = this._segments.indexOf(curSeg)
    if (idxInSegs >= 0) {
      this._segments = this._segments.slice(0, idxInSegs + 1)
    }
    this._nextAppendIndex = curSeg.unitIndex + 1
    this._streamEnded = false
    const gen = this._sbGen
    const cutAt = curSeg.mediaEnd + 0.002
    this._enqueueSb(gen, async (sb) => {
      await new Promise((resolve) => {
        const done = () => { sb.removeEventListener('error', done); resolve() }
        sb.addEventListener('updateend', done, { once: true })
        sb.addEventListener('error', done, { once: true })
        try { sb.remove(cutAt, Infinity) } catch { resolve() }
      })
      try { sb.timestampOffset = curSeg.mediaEnd } catch {}
    }, { allowEnded: true }).then(() => {
      if (gen === this._sbGen && this.wantPlaying) this._pumpMse()
    })
  }

  /** Completely drop loaded audio (e.g. voice change before paragraph started, or closing book). */
  reset() {
    this._loadTicket += 1
    this.wantPlaying = false
    this.waitingForNetwork = false
    this._waitingUnitIndex = -1
    this._fillerStartedAt = 0
    this._fillerWaitingFor = -1
    this._loadedUnitId = null
    this._stopKeepalive()
    this._stopPumpTimer()
    this._inTransition = true
    try { this.audioEl.pause() } catch {}
    this._disposeMse()
    try { this.audioEl.removeAttribute?.('src') } catch {}
    try { this.audioEl.load?.() } catch {}
    this._inTransition = false
    this._emitState({
      unitMeta: null,
      playing: false,
      wantPlaying: false,
      preparingUnit: false,
      bufferingLate: false,
      waitingForNetwork: false,
    })
  }

  /** Called by AudioBufferManager whenever any unit transitions to ready. */
  onUnitReady(idx) {
    if (this._disposed) return
    if (this.waitingForNetwork && this.wantPlaying && idx === this._waitingUnitIndex) {
      this._diag('outage_resume', { unit_index: idx, detail: 'unit_ready' })
      this.waitingForNetwork = false
      this._waitingUnitIndex = -1
      this._emitState({ waitingForNetwork: false, playbackError: '' })
      const keepOffset = idx === this.unitIndex ? this.localTime : 0
      this.loadUnit(idx, { autoplay: true, seekTime: keepOffset, fromEnded: true, forceReset: true })
      return
    }
    if (this.mode === 'mse' && this.wantPlaying && !this.waitingForNetwork) {
      this._pumpMse()
    }
  }

  /** Called on browser online / resume / visibilitychange -> visible to recover from freezes or drops. */
  recover(reason = 'recover') {
    if (this._disposed) return
    const mgr = this.getBuffer()
    if (reason === 'online' || reason === 'resume' || reason === 'visible') {
      mgr?.onOnline()
      if (typeof this._wakeElementSleep === 'function') this._wakeElementSleep()
    }
    if (!this.wantPlaying) return

    if (this.waitingForNetwork && this._waitingUnitIndex >= 0) {
      const targetIdx = this._waitingUnitIndex
      if (mgr?.getReady(targetIdx)) {
        this.onUnitReady(targetIdx)
      } else {
        mgr?.ensureUnit(targetIdx).catch(() => {})
      }
      return
    }

    if (this.mode === 'mse') {
      this._handleTimeUpdate()
      this._startPumpTimer()
      this._pumpMse()
      if (this.audioEl.paused || this.audioEl.ended) {
        if (!this._ms || this._ms.readyState === 'closed' || this.audioEl.error) {
          this.loadUnit(this.unitIndex, { autoplay: true, seekTime: this.localTime, forceReset: true, fromEnded: true })
        } else {
          this._playAudioWithRetry(this._loadTicket)
        }
      }
      return
    }

    // Element fallback mode recovery
    this._startKeepalive()
    if (this.audioEl.ended) {
      const nextIdx = this.unitIndex + 1
      if (nextIdx < this.getUnits().length) {
        this._advanceElementFromEnded(this.unitIndex, nextIdx)
      }
    } else if (this.audioEl.paused && !this.preparingUnit && !this.bufferingLate) {
      this._playAudioWithRetry(this._loadTicket)
    }
  }

  dispose() {
    this.reset()
    this._disposed = true
    if (this._comfortObjectUrl) {
      this._revokeObjectURL(this._comfortObjectUrl)
      this._comfortObjectUrl = null
    }
    for (const [target, ev, fn] of this._boundListeners) {
      try { target.removeEventListener(ev, fn) } catch {}
    }
    this._boundListeners = []
  }
}

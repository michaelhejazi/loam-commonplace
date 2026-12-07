/**
 * Node unit tests for the client-side AudioBufferManager (2 min behind / 10 min ahead,
 * eviction, network drop during dead zone, and automatic refill when online returns)
 * and the MarkController (grace window, 3-tap grow, Undo, Media Session trigger).
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { AudioBufferManager, MAX_CONCURRENT_SYNTH } from '../assets/buffer.js'
import { MarkController, TOAST_DURATION_MS, isMarkableSentence, resolveTargetSentence } from '../assets/mark.js'
import { ContinuousPlayer } from '../assets/player.js'

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

test('AudioBufferManager keeps ~2 min behind and ~10 min ahead, evicts stale audio, and refills after network drop', async () => {
  // 40 units of 30 seconds each = 20 minutes of book
  const units = Array.from({ length: 40 }, (_, i) => ({
    id: `u${String(i).padStart(5, '0')}`,
    unit_index: i,
    est_duration_s: 30,
  }))

  let networkUp = true
  const fetched = []
  const revoked = []

  const mgr = new AudioBufferManager({
    bookId: 'test-book',
    units,
    behindS: 120, // 2 min = 4 units behind
    aheadS: 600,  // 10 min = 20 units ahead
    concurrency: 4,
    retryBaseMs: 5000, // long backoff so onOnline() proves immediate recovery
    transientRetryDelaysMs: [4, 8],
    createObjectURL: (b) => `blob:unit-${b.id}`,
    revokeObjectURL: (u) => revoked.push(u),
    fetchUnitAudio: async (unit) => {
      if (!networkUp) throw new Error('Network offline')
      fetched.push(unit.unit_index)
      await sleep(2)
      return {
        meta: { unit_id: unit.id, duration_s: 30, audio_url: `/api/audio/${unit.id}.mp3`, sentences: [] },
        blob: { id: unit.unit_index, size: 12000 },
      }
    },
  })

  // Start at unit 5 -> should buffer behind [1..4] (120s) and ahead [6..25] (600s)
  mgr.setCurrentIndex(5)
  for (let i = 0; i < 80 && (mgr.stats().aheadReadyS < 600 || mgr.stats().behindReadyS < 120); i += 1) await sleep(10)
  const st1 = mgr.stats()
  assert.equal(st1.behindReadyS, 120, 'Should buffer 2 minutes behind')
  assert.equal(st1.aheadReadyS, 600, 'Should buffer 10 minutes ahead')
  assert.equal(st1.offline, false)

  // Drop network mid-walk and advance to unit 12!
  networkUp = false
  mgr.setCurrentIndex(12)
  await sleep(40)

  // Unit 12 was ALREADY buffered before the network dropped -> playback continues seamlessly!
  const readyDuringOutage = mgr.getReady(12)
  assert.ok(readyDuringOutage, 'Already-buffered audio stays playable during dead zone')
  assert.equal(readyDuringOutage.objectUrl, 'blob:unit-12')

  // Earlier units past the 2-minute behind window were evicted and their ObjectURLs revoked!
  assert.ok(revoked.includes('blob:unit-1'), 'Played audio past 2 min behind must be evicted')
  assert.ok(mgr.stats().failedCount > 0, 'Units beyond pre-outage buffer fail while offline')
  assert.equal(mgr.stats().offline, true)

  // Network returns! Call onOnline() -> buffer refills back to 10 minutes ahead (units 13..32)
  networkUp = true
  mgr.onOnline()
  for (let i = 0; i < 100 && (mgr.stats().aheadReadyS < 600 || mgr.stats().behindReadyS < 120); i += 1) await sleep(10)
  const st2 = mgr.stats()
  assert.equal(st2.offline, false, 'Offline flag clears once network returns')
  assert.equal(st2.aheadReadyS, 600, 'Buffer refills to 10 minutes ahead after reconnect')
  assert.equal(st2.behindReadyS, 120, 'Behind buffer holds 2 minutes')
  assert.ok(mgr.getReady(32), 'Unit 32 (10 minutes ahead of 12) is ready after refill')

  mgr.dispose()
})

test('MarkController handles 1s grace window, 3-tap growth (●○○ -> ●●○ -> ●●●), Undo, and earbud chime', async () => {
  const sentences = [
    { id: 's1', start_s: 0.0, end_s: 4.5, text: 'First sentence.' },
    { id: 's2', start_s: 4.9, end_s: 9.2, text: 'Second sentence.' },
    { id: 's3', start_s: 9.6, end_s: 13.0, text: 'Third sentence.' },
  ]

  // Tapped 0.6s after s2 started -> grace window picks s1 (the sentence just heard!)
  assert.equal(resolveTargetSentence({ sentences, currentTime: 5.5 }), 's1')
  // Tapped 2.0s into s2 -> picks s2
  assert.equal(resolveTargetSentence({ sentences, currentTime: 6.9 }), 's2')
  // Tapped 0.5s into first sentence of unit -> picks prevSentenceId from previous unit
  assert.equal(resolveTargetSentence({ sentences, currentTime: 0.5, prevSentenceId: 's0_prev' }), 's0_prev')

  const calls = []
  const chimes = []
  const vibrates = []
  const ctrl = new MarkController({
    createMark: async ({ sentId, scope }) => {
      calls.push(['create', sentId, scope])
      return { mark: { id: 'm_1', sent_id: sentId, scope, text: 'Second sentence.' } }
    },
    growMark: async (id, scope) => {
      calls.push(['grow', id, scope])
      return {
        mark: {
          id,
          sent_id: 's2',
          scope,
          text: scope === 2 ? 'First sentence. Second sentence.' : 'First sentence. Second sentence. Third sentence.',
        },
      }
    },
    deleteMark: async (id) => { calls.push(['delete', id]) },
    vibrate: (p) => { vibrates.push(p); return true },
    chime: (lv) => chimes.push(lv),
  })

  // 3 rapid taps via Media Session nexttrack
  const r1 = await ctrl.tap({ sentId: 's2', via: 'mediaSession', hidden: true })
  assert.equal(r1.scope, 1)
  const r2 = await ctrl.tap({ sentId: 's2', via: 'mediaSession', hidden: true })
  assert.equal(r2.scope, 2)
  const r3 = await ctrl.tap({ sentId: 's2', via: 'mediaSession', hidden: true })
  assert.equal(r3.scope, 3)

  assert.deepEqual(calls, [
    ['create', 's2', 1],
    ['grow', 'm_1', 2],
    ['grow', 'm_1', 3],
  ])
  assert.deepEqual(chimes, [1, 2, 3], 'Media Session earbud taps trigger 1/2/3 confirmation ticks')
  assert.equal(vibrates.length, 3)

  // Undo removes the mark cleanly
  const undone = await ctrl.undo()
  assert.equal(undone, true)
  assert.equal(ctrl.active, null)
  assert.deepEqual(calls.at(-1), ['delete', 'm_1'])
})

test('Figure right before a marked sentence is never targeted by Mark or the 1s grace window', () => {
  const figureSentences = [
    { id: 's_fig', start_s: 0.0, end_s: 13.4, text: '[Figure]' },
  ]
  const realSentences = [
    { id: 's_real_1', start_s: 0.0, end_s: 5.2, text: 'IF YOU ARE LIKE MOST PEOPLE, you don’t often think about lobsters—unless you’re eating one.' },
    { id: 's_real_2', start_s: 5.9, end_s: 11.2, text: 'However, these interesting and delicious crustaceans are very much worth considering.' },
  ]

  assert.equal(isMarkableSentence(figureSentences[0], 'figure'), false)
  assert.equal(isMarkableSentence(figureSentences[0], 'paragraph'), false, '[Figure] text is never markable even if kind is missing')
  assert.equal(isMarkableSentence(realSentences[0], 'paragraph'), true)

  // 1. Tapping Mark while the figure unit itself is active and nothing real has been heard yet -> null (never [Figure]!)
  assert.equal(
    resolveTargetSentence({ sentences: figureSentences, currentTime: 4.0, unitKind: 'figure', heardPrevSentenceId: null }),
    null,
  )

  // 2. Tapping Mark while a figure unit is active AFTER a real sentence was heard -> falls back to the real sentence, never [Figure]
  assert.equal(
    resolveTargetSentence({ sentences: figureSentences, currentTime: 4.0, unitKind: 'figure', heardPrevSentenceId: 's_earlier_real' }),
    's_earlier_real',
  )

  // 3. Tapping Mark 0.4s into the first real sentence right after a [Figure] unit (inside 1s grace window!)
  // Because the preceding unit was a figure, heardPrevSentenceId is null -> marks s_real_1, NEVER s_fig!
  assert.equal(
    resolveTargetSentence({ sentences: realSentences, currentTime: 0.4, unitKind: 'paragraph', heardPrevSentenceId: null }),
    's_real_1',
  )

  // 4. Same scenario when a REAL sentence immediately preceded this unit and was heard -> grace window reaches back cleanly
  assert.equal(
    resolveTargetSentence({ sentences: realSentences, currentTime: 0.4, unitKind: 'paragraph', heardPrevSentenceId: 's_prev_real' }),
    's_prev_real',
  )

  // 5. Within the same unit, 0.5s into s_real_2 -> grace window reaches back to s_real_1
  assert.equal(
    resolveTargetSentence({ sentences: realSentences, currentTime: 6.4, unitKind: 'paragraph', heardPrevSentenceId: null }),
    's_real_1',
  )
})

test('AudioBufferManager synthesizes multiple paragraphs concurrently and backs off politely on 429', async () => {
  assert.ok(MAX_CONCURRENT_SYNTH >= 5, `Expected concurrent prefetch >= 5, got ${MAX_CONCURRENT_SYNTH}`)
  const units = Array.from({ length: 16 }, (_, i) => ({
    id: `u${i}`,
    unit_index: i,
    est_duration_s: 45,
  }))
  let active = 0
  let peak = 0
  let rateLimitedOnce = false

  const mgr = new AudioBufferManager({
    bookId: 'conc-book',
    units,
    behindS: 60,
    aheadS: 600,
    concurrency: MAX_CONCURRENT_SYNTH,
    retryBaseMs: 20,
    createObjectURL: (b) => `blob:${b.id}`,
    revokeObjectURL: () => {},
    fetchUnitAudio: async (unit) => {
      active += 1
      peak = Math.max(peak, active)
      try {
        await sleep(15)
        if (unit.unit_index === 3 && !rateLimitedOnce) {
          rateLimitedOnce = true
          throw new Error('Gemini TTS error (429): rate limit')
        }
        return {
          meta: { unit_id: unit.id, duration_s: 45, audio_url: `/api/audio/${unit.id}.mp3`, sentences: [] },
          blob: { id: unit.unit_index, size: 1024 },
        }
      } finally {
        active -= 1
      }
    },
  })

  mgr.setCurrentIndex(0)
  for (let i = 0; i < 80 && mgr.stats().aheadReadyS < 600; i += 1) await sleep(10)
  const st = mgr.stats()
  assert.ok(peak >= 4, `Expected >= 4 concurrent fetches in flight, saw peak=${peak}`)
  assert.equal(st.offline, false, 'A single 429 rate-limit must not flip the player into offline state')
  assert.ok(st.aheadReadyS >= 600, `Expected >= 600s buffered ahead, got ${st.aheadReadyS}`)
  assert.equal(mgr.effectiveConcurrency, MAX_CONCURRENT_SYNTH, 'Effective concurrency recovers after 429 clears')
  mgr.dispose()
})

test('AudioBufferManager silently retries transient 502 and network errors twice before failing or marking Offline', async () => {
  const units = [
    { id: 'u0', unit_index: 0, est_duration_s: 30 },
    { id: 'u1', unit_index: 1, est_duration_s: 30 },
    { id: 'u2', unit_index: 2, est_duration_s: 30 },
  ]
  const attemptsByUnit = new Map()
  const offlineSnapshots = []

  const mgr = new AudioBufferManager({
    bookId: 'retry-book',
    units,
    behindS: 0,
    aheadS: 60,
    concurrency: 3,
    retryBaseMs: 5000,
    transientRetryDelaysMs: [5, 10],
    createObjectURL: (b) => `blob:${b.id}`,
    revokeObjectURL: () => {},
    onUpdate: (st) => { offlineSnapshots.push(st.offline) },
    fetchUnitAudio: async (unit) => {
      const n = (attemptsByUnit.get(unit.id) || 0) + 1
      attemptsByUnit.set(unit.id, n)
      // u0 fails twice with 502 Bad Gateway, succeeds on 3rd attempt
      if (unit.id === 'u0' && n <= 2) {
        const err = new Error('HTTP 502')
        err.status = 502
        throw err
      }
      // u1 fails once with TypeError (network EOF), succeeds on 2nd attempt
      if (unit.id === 'u1' && n === 1) {
        throw new TypeError('Failed to fetch')
      }
      return {
        meta: { unit_id: unit.id, duration_s: 30, audio_url: `/api/audio/${unit.id}.mp3`, sentences: [] },
        blob: { id: unit.unit_index, size: 1024 },
      }
    },
  })

  mgr.setCurrentIndex(0)
  const e0 = await mgr.ensureUnit(0)
  const e1 = await mgr.ensureUnit(1)
  assert.equal(e0.status, 'ready')
  assert.equal(e1.status, 'ready')
  assert.equal(attemptsByUnit.get('u0'), 3, 'u0 retried twice after two 502s and succeeded')
  assert.equal(attemptsByUnit.get('u1'), 2, 'u1 retried once after network TypeError and succeeded')
  assert.equal(mgr.stats().failedCount, 0)
  assert.equal(mgr.stats().offline, false)
  assert.equal(offlineSnapshots.includes(true), false, 'Transient 502 / network hiccup must never flash Offline')
  mgr.dispose()
})

test('AudioBufferManager with prefetchEnabled=false prepares only the opened unit until Play enables prefetch', async () => {
  const units = Array.from({ length: 12 }, (_, i) => ({
    id: `u${i}`,
    unit_index: i,
    est_duration_s: 30,
  }))
  const fetched = []
  const mgr = new AudioBufferManager({
    bookId: 'lazy-open-book',
    units,
    behindS: 60,
    aheadS: 180,
    concurrency: 5,
    prefetchEnabled: false,
    createObjectURL: (b) => `blob:${b.id}`,
    revokeObjectURL: () => {},
    fetchUnitAudio: async (unit) => {
      fetched.push(unit.unit_index)
      await sleep(5)
      return {
        meta: { unit_id: unit.id, duration_s: 30, audio_url: `/api/audio/${unit.id}.mp3`, sentences: [] },
        blob: { id: unit.unit_index, size: 512 },
      }
    },
  })

  // Opening a book sets current index and ensures ONLY the first paragraph
  mgr.setCurrentIndex(2)
  const first = await mgr.ensureUnit(2)
  await sleep(30)
  assert.equal(first.status, 'ready')
  assert.deepEqual(fetched, [2], 'Opening must prepare only the current paragraph, never prefetch minutes ahead')
  assert.equal(mgr.stats().aheadReadyS, 0)

  // Tapping Play enables lookahead/behind buffering immediately
  mgr.setPrefetchEnabled(true)
  for (let i = 0; i < 80 && (mgr.stats().aheadReadyS < 180 || mgr.stats().behindReadyS < 60); i += 1) await sleep(10)
  assert.ok(mgr.stats().aheadReadyS >= 180, `Expected >= 180s buffered ahead after Play, got ${mgr.stats().aheadReadyS}`)
  assert.ok(mgr.stats().behindReadyS >= 60, `Expected >= 60s buffered behind after Play, got ${mgr.stats().behindReadyS}`)
  mgr.dispose()
})

test('AudioBufferManager.setVoice flushes ahead-buffer, ignores stale in-flight fetches, and refills with new voice', async () => {
  const units = Array.from({ length: 14 }, (_, i) => ({
    id: `u${i}`,
    unit_index: i,
    est_duration_s: 30,
  }))
  const calls = []
  const revoked = []
  let releaseSlowOldFetch = null

  const mgr = new AudioBufferManager({
    bookId: 'voice-switch-book',
    units,
    voice: 'Aoede',
    behindS: 60,
    aheadS: 180,
    concurrency: 4,
    createObjectURL: (b) => `blob:${b.voice}:${b.id}`,
    revokeObjectURL: (u) => revoked.push(u),
    fetchUnitAudio: async (unit, voice) => {
      calls.push([unit.unit_index, voice])
      // Make unit 8 slow in the old voice so it is still in-flight when voice switches!
      if (unit.unit_index === 8 && voice === 'Aoede') {
        await new Promise((resolve) => { releaseSlowOldFetch = resolve })
      } else {
        await sleep(3)
      }
      return {
        meta: { unit_id: unit.id, voice, duration_s: 30, audio_url: `/api/audio/${voice}-${unit.id}.mp3`, sentences: [] },
        blob: { id: unit.unit_index, voice, size: 1024 },
      }
    },
  })

  mgr.setCurrentIndex(2)
  // Wait until current unit + several ahead units are buffered in Aoede, and unit 8 is in-flight
  for (let i = 0; i < 80 && (!mgr.getReady(2) || !mgr.getReady(5) || !releaseSlowOldFetch); i += 1) await sleep(10)
  assert.equal(mgr.getReady(2).meta.voice, 'Aoede')
  assert.equal(mgr.getReady(5).meta.voice, 'Aoede')

  // Mid-book voice change: preserveCurrent keeps unit 2, flushes ahead (3..8) & behind (0..1)
  const changed = mgr.setVoice('Charon', { preserveCurrent: true })
  assert.equal(changed, true)
  assert.equal(mgr.getReady(2)?.meta.voice, 'Aoede', 'Current mid-paragraph unit stays playable')
  assert.equal(mgr.getReady(3), null, 'Ahead unit must be flushed immediately on voice change')
  assert.ok(revoked.includes('blob:Aoede:5'), 'Evicted old-voice ObjectURLs must be revoked')

  // Resolve the stale in-flight Aoede request for unit 8 -> must be ignored, never overwrite Charon!
  releaseSlowOldFetch()
  for (let i = 0; i < 100 && mgr.stats().aheadReadyS < 180; i += 1) await sleep(10)

  assert.equal(mgr.getReady(3)?.meta.voice, 'Charon', 'Next paragraph uses new voice Charon')
  assert.equal(mgr.getReady(8)?.meta.voice, 'Charon', 'Stale in-flight old-voice fetch must not overwrite new voice')

  // Switching with preserveCurrent=false flushes current unit too
  mgr.setVoice('Kore', { preserveCurrent: false })
  assert.equal(mgr.getReady(2), null, 'Current unit flushed when preserveCurrent is false')
  const e2 = await mgr.ensureUnit(2)
  assert.equal(e2.meta.voice, 'Kore')
  mgr.dispose()
})

test('MarkController gives generous time for Undo and pauses dismissal while hovered/focused', async () => {
  assert.ok(TOAST_DURATION_MS >= 10000, `Expected mark pop-up duration >= 10s, got ${TOAST_DURATION_MS}`)
  let dismissed = false
  const ctrl = new MarkController({
    createMark: async ({ sentId, scope }) => ({ mark: { id: 'm_hold', sent_id: sentId, scope, text: 'Held quote.' } }),
    growMark: async (id, scope) => ({ mark: { id, sent_id: 's1', scope, text: 'Held quote.' } }),
    deleteMark: async () => {},
    vibrate: () => true,
    toastMs: 60,
    onChange: (active) => { if (active === null) dismissed = true },
  })

  await ctrl.tap({ sentId: 's1' })
  ctrl.pauseTimer()
  await sleep(110)
  assert.equal(dismissed, false, 'Mark pop-up must not dismiss while hovered/focused')
  assert.ok(ctrl.active, 'Active mark remains reachable for Undo')
  const undone = await ctrl.undo()
  assert.equal(undone, true)
  assert.equal(ctrl.active, null)
})

function makeFakeAudio() {
  const listeners = new Map()
  return {
    src: '',
    currentTime: 0,
    duration: NaN,
    paused: true,
    ended: false,
    readyState: 4,
    loop: false,
    playbackRate: 1,
    defaultPlaybackRate: 1,
    error: null,
    pauseCalls: 0,
    playCalls: 0,
    srcSets: [],
    addEventListener(type, fn, opts) {
      if (!listeners.has(type)) listeners.set(type, [])
      listeners.get(type).push({ fn, once: Boolean(opts?.once) })
    },
    removeEventListener(type, fn) {
      const list = listeners.get(type)
      if (!list) return
      listeners.set(type, list.filter((x) => x.fn !== fn))
    },
    emit(type, evt = {}) {
      const list = [...(listeners.get(type) || [])]
      for (const item of list) {
        if (item.once) this.removeEventListener(type, item.fn)
        item.fn(evt)
      }
    },
    setAttribute(k, v) { if (k === 'src') this.src = v },
    getAttribute(k) { return k === 'src' ? this.src : null },
    removeAttribute(k) { if (k === 'src') this.src = '' },
    load() {},
    async play() {
      this.playCalls += 1
      this.paused = false
      this.ended = false
      this.emit('play')
      this.emit('playing')
    },
    pause() {
      this.pauseCalls += 1
      this.paused = true
      this.emit('pause')
    },
  }
}

function makeFakeMediaSourceClass(durationFromBytes) {
  const instances = []
  class FakeSourceBuffer {
    constructor(parentMs) {
      this._ms = parentMs
      this.mode = 'segments'
      this.updating = false
      this.timestampOffset = 0
      this.ranges = []
      this.removes = []
      this._listeners = new Map()
    }
    get buffered() {
      const r = this.ranges
      return {
        length: r.length,
        start: (i) => r[i][0],
        end: (i) => r[i][1],
      }
    }
    addEventListener(type, fn, opts) {
      if (!this._listeners.has(type)) this._listeners.set(type, [])
      this._listeners.get(type).push({ fn, once: Boolean(opts?.once) })
    }
    removeEventListener(type, fn) {
      const list = this._listeners.get(type)
      if (!list) return
      this._listeners.set(type, list.filter((x) => x.fn !== fn))
    }
    _emit(type, evt = {}) {
      const list = [...(this._listeners.get(type) || [])]
      for (const item of list) {
        if (item.once) this.removeEventListener(type, item.fn)
        item.fn(evt)
      }
    }
    appendBuffer(ab) {
      this.updating = true
      const dur = durationFromBytes(ab)
      const s = this.timestampOffset
      const e = s + dur
      this.timestampOffset = e
      if (this.ranges.length === 0) {
        this.ranges.push([s, e])
      } else {
        this.ranges[this.ranges.length - 1][1] = Math.max(this.ranges[this.ranges.length - 1][1], e)
      }
      queueMicrotask(() => {
        this.updating = false
        this._emit('updateend')
      })
    }
    remove(start, end) {
      if (this._ms && this._ms.readyState === 'ended') this._ms.readyState = 'open'
      this.updating = true
      this.removes.push([start, end])
      const next = []
      for (const [rs, re] of this.ranges) {
        if (end <= rs || start >= re) {
          next.push([rs, re])
        } else {
          if (start > rs) next.push([rs, start])
          if (end < re) next.push([end, re])
        }
      }
      this.ranges = next
      queueMicrotask(() => {
        this.updating = false
        this._emit('updateend')
      })
    }
  }

  class FakeMediaSource {
    static isTypeSupported(mime) {
      return mime === 'audio/mpeg'
    }
    constructor() {
      this.readyState = 'closed'
      this.sourceBuffers = []
      this.endedStream = false
      this._listeners = new Map()
      instances.push(this)
    }
    addEventListener(type, fn, opts) {
      if (!this._listeners.has(type)) this._listeners.set(type, [])
      this._listeners.get(type).push({ fn, once: Boolean(opts?.once) })
    }
    removeEventListener(type, fn) {
      const list = this._listeners.get(type)
      if (!list) return
      this._listeners.set(type, list.filter((x) => x.fn !== fn))
    }
    _emit(type) {
      const list = [...(this._listeners.get(type) || [])]
      for (const item of list) {
        if (item.once) this.removeEventListener(type, item.fn)
        item.fn()
      }
    }
    _open() {
      this.readyState = 'open'
      this._emit('sourceopen')
    }
    addSourceBuffer() {
      const sb = new FakeSourceBuffer(this)
      this.sourceBuffers.push(sb)
      return sb
    }
    endOfStream() {
      this.endedStream = true
      this.readyState = 'ended'
    }
  }
  return { FakeMediaSource, instances }
}

test('ContinuousPlayer element-fallback bridges ended when next paragraph is not yet ready', async () => {
  const units = Array.from({ length: 4 }, (_, i) => ({
    id: `u${i}`,
    unit_index: i,
    chapter_index: 0,
    kind: 'paragraph',
    est_duration_s: 3,
    sentences: [{ id: `s${i}`, text: `Sentence ${i}.` }],
  }))
  let releaseUnit1 = null
  const audioEl = makeFakeAudio()
  const keepaliveEl = makeFakeAudio()
  const advances = []
  const diagEvents = []

  const mgr = new AudioBufferManager({
    bookId: 'elem-not-ready',
    units,
    behindS: 10,
    aheadS: 30,
    concurrency: 2,
    prefetchEnabled: false,
    createObjectURL: (b) => `blob:u-${b.id}`,
    revokeObjectURL: () => {},
    fetchUnitAudio: async (unit) => {
      if (unit.unit_index === 1) {
        await new Promise((r) => { releaseUnit1 = r })
      } else {
        await sleep(2)
      }
      return {
        meta: { unit_id: unit.id, duration_s: 3, audio_url: `/api/audio/${unit.id}.mp3`, sentences: [] },
        blob: { id: unit.unit_index, size: 1000 },
      }
    },
    onUnitReady: (idx) => player.onUnitReady(idx),
  })

  const player = new ContinuousPlayer({
    audioEl,
    keepaliveEl,
    forceMode: 'element',
    outagePauseMs: 5000,
    pumpIntervalMs: 30,
    getUnits: () => units,
    getBuffer: () => mgr,
    getRate: () => 1.2,
    onUnitAdvance: (prev, next) => advances.push([prev, next]),
    onDiag: (ev, data) => diagEvents.push({ ev, ...data }),
  })

  await player.loadUnit(0, { autoplay: true })
  assert.equal(player.unitIndex, 0)
  assert.equal(player.playing, true)
  assert.equal(keepaliveEl.paused, false, 'Keepalive audio must run while playing in element mode')

  // Wait until unit 1 fetch has started (still pending)
  for (let i = 0; i < 40 && !releaseUnit1; i += 1) await sleep(5)
  assert.ok(releaseUnit1, 'Unit 1 should be in-flight')

  const pausesBeforeEnded = audioEl.pauseCalls
  audioEl.ended = true
  audioEl.emit('ended')
  await sleep(20)

  assert.equal(audioEl.pauseCalls, pausesBeforeEnded, 'Must never call pause() on ended in element fallback')
  assert.equal(keepaliveEl.paused, false, 'Keepalive must stay audible while waiting for late next paragraph')
  assert.equal(player.bufferingLate, true)
  assert.equal(player.wantPlaying, true)
  assert.ok(diagEvents.some((e) => e.ev === 'filler_start'))

  // Now the delayed paragraph arrives -> must automatically resume playback without user action!
  releaseUnit1()
  for (let i = 0; i < 60 && player.unitIndex !== 1; i += 1) await sleep(10)

  assert.equal(player.unitIndex, 1)
  assert.equal(player.playing, true)
  assert.equal(player.bufferingLate, false)
  assert.deepEqual(advances, [[0, 1]])
  assert.ok(diagEvents.some((e) => e.ev === 'filler_stop'))
  assert.ok(diagEvents.some((e) => e.ev === 'unit_advance' && e.unit_index === 1))

  player.dispose()
  mgr.dispose()
})

test('ContinuousPlayer MSE mode plays continuously across units, bridges late paragraphs with comfort filler, prunes behind, and truncates on voice switch', async () => {
  const units = Array.from({ length: 6 }, (_, i) => ({
    id: `u${i}`,
    unit_index: i,
    chapter_index: i >= 3 ? 1 : 0,
    kind: i === 2 ? 'figure' : 'paragraph',
    est_duration_s: 3,
    sentences: [{ id: `s${i}`, start_s: 0, end_s: 3, text: `Sentence ${i}.` }],
  }))
  let releaseUnit2 = null
  const audioEl = makeFakeAudio()
  const { FakeMediaSource, instances } = makeFakeMediaSourceClass((ab) => {
    const view = new Float64Array(ab)
    return view[0]
  })
  const makeBytes = (sec) => {
    const ab = new ArrayBuffer(8)
    new Float64Array(ab)[0] = sec
    return ab
  }
  const advances = []
  const diagEvents = []

  const mgr = new AudioBufferManager({
    bookId: 'mse-stream-book',
    units,
    voice: 'Aoede',
    behindS: 60,
    aheadS: 120,
    concurrency: 2,
    prefetchEnabled: false,
    createObjectURL: (b) => `blob:u-${b.id}`,
    revokeObjectURL: () => {},
    fetchUnitAudio: async (unit, voice) => {
      if (unit.unit_index === 2 && voice === 'Aoede') {
        await new Promise((r) => { releaseUnit2 = r })
      } else {
        await sleep(2)
      }
      return {
        meta: { unit_id: unit.id, voice, duration_s: 3, audio_url: `/api/audio/${voice}-${unit.id}.mp3`, sentences: unit.sentences },
        blob: { id: unit.unit_index, size: 1000 },
        arrayBuffer: makeBytes(3.0),
      }
    },
    onUnitReady: (idx) => player.onUnitReady(idx),
  })

  const player = new ContinuousPlayer({
    audioEl,
    MediaSourceCtor: FakeMediaSource,
    createObjectURL: (obj) => {
      if (obj instanceof FakeMediaSource) {
        queueMicrotask(() => obj._open())
        return 'blob:mse-stream-1'
      }
      return 'blob:other'
    },
    revokeObjectURL: () => {},
    fetchComfortBytes: async () => makeBytes(1.0),
    mseAheadS: 30,
    mseBehindS: 4,
    fillerLowWaterS: 0.9,
    outagePauseMs: 5000,
    pumpIntervalMs: 20,
    getUnits: () => units,
    getBuffer: () => mgr,
    getRate: () => 1.2,
    onUnitAdvance: (prev, next) => advances.push([prev, next]),
    onDiag: (ev, data) => diagEvents.push({ ev, ...data }),
  })

  assert.equal(player.mode, 'mse')
  await player.loadUnit(0, { autoplay: true })
  // Wait for unit 1 to append and unit 2 fetch to start
  for (let i = 0; i < 60 && (!releaseUnit2 || player._segments.length < 2); i += 1) await sleep(10)
  assert.equal(instances.length, 1, 'Should open only a single MediaSource across paragraphs')
  assert.equal(player._segments.length, 2, 'Units 0 and 1 should both be pre-appended in sequence')

  // Cross paragraph boundary from unit 0 (0..3s) into unit 1 (3..6s) with zero ended events!
  audioEl.currentTime = 3.2
  audioEl.emit('timeupdate')
  assert.equal(player.unitIndex, 1)
  assert.ok(Math.abs(player.localTime - 0.2) < 0.05)
  assert.equal(player.currentDuration(), 3)
  assert.deepEqual(advances, [[0, 1]])

  // Approach end of buffered audio (6.0s) while unit 2 (figure) is still NOT ready -> comfort filler bridges!
  audioEl.currentTime = 5.5
  audioEl.emit('timeupdate')
  for (let i = 0; i < 40 && !player._segments.some((s) => s.kind === 'filler'); i += 1) await sleep(10)
  assert.ok(player._segments.some((s) => s.kind === 'filler'), 'Comfort-tone filler must append before underrun')
  assert.ok(diagEvents.some((e) => e.ev === 'filler_start'))

  // Now release unit 2 -> appends immediately after filler, filler_stop logged, units 3..5 also append across chapter boundary
  releaseUnit2()
  for (let i = 0; i < 80 && !player._findUnitSegment(3); i += 1) await sleep(10)
  assert.ok(diagEvents.some((e) => e.ev === 'filler_stop'))
  const seg2 = player._findUnitSegment(2)
  const seg3 = player._findUnitSegment(3)
  assert.ok(seg2 && seg3, 'Figure unit 2 and next-chapter unit 3 should be appended continuously')

  // Playback crossing filler into unit 2 and chapter 2 (unit 3)
  audioEl.currentTime = seg2.mediaStart + 0.1
  audioEl.emit('timeupdate')
  assert.equal(player.unitIndex, 2)
  audioEl.currentTime = seg3.mediaStart + 0.1
  audioEl.emit('timeupdate')
  assert.equal(player.unitIndex, 3)

  // Mid-paragraph voice change truncates pre-appended units after current unit (3) and refills with new voice
  mgr.setVoice('Charon', { preserveCurrent: true })
  player.truncateAfterCurrentUnit()
  for (let i = 0; i < 80 && player._findUnitSegment(4)?.meta?.voice !== 'Charon'; i += 1) await sleep(10)
  assert.equal(player._findUnitSegment(4)?.meta?.voice, 'Charon', 'Upcoming unit after voice switch must use new voice')

  player.dispose()
  mgr.dispose()
})

test('ContinuousPlayer pauses cleanly on long network outage and auto-resumes when network returns', async () => {
  const units = Array.from({ length: 4 }, (_, i) => ({
    id: `u${i}`,
    unit_index: i,
    chapter_index: 0,
    kind: 'paragraph',
    est_duration_s: 3,
    sentences: [],
  }))
  let networkUp = true
  const audioEl = makeFakeAudio()
  const keepaliveEl = makeFakeAudio()
  const diagEvents = []

  const mgr = new AudioBufferManager({
    bookId: 'outage-book',
    units,
    behindS: 10,
    aheadS: 30,
    concurrency: 1,
    prefetchEnabled: false,
    retryBaseMs: 4000,
    transientRetryDelaysMs: [5],
    createObjectURL: (b) => `blob:outage-${b.id}`,
    revokeObjectURL: () => {},
    fetchUnitAudio: async (unit) => {
      if (!networkUp) throw new Error('Network offline')
      await sleep(2)
      return {
        meta: { unit_id: unit.id, duration_s: 3, audio_url: `/api/audio/${unit.id}.mp3`, sentences: [] },
        blob: { id: unit.unit_index, size: 1000 },
      }
    },
    onUnitReady: (idx) => player.onUnitReady(idx),
  })

  const player = new ContinuousPlayer({
    audioEl,
    keepaliveEl,
    forceMode: 'element',
    outagePauseMs: 90,
    pumpIntervalMs: 25,
    getUnits: () => units,
    getBuffer: () => mgr,
    getRate: () => 1.0,
    onDiag: (ev, data) => diagEvents.push({ ev, ...data }),
  })

  await player.loadUnit(0, { autoplay: false })
  networkUp = false
  await player.play()

  // Unit 0 ends while network is down and unit 1 is not buffered
  audioEl.ended = true
  audioEl.emit('ended')

  // Wait past outagePauseMs -> must pause cleanly with waitingForNetwork=true
  for (let i = 0; i < 40 && !player.waitingForNetwork; i += 1) await sleep(15)
  assert.equal(player.waitingForNetwork, true)
  assert.equal(player.playing, false)
  assert.equal(player.wantPlaying, true)
  assert.ok(diagEvents.some((e) => e.ev === 'outage_pause'))

  // Network returns -> recover('online') automatically fetches unit 1 and resumes playback!
  networkUp = true
  player.recover('online')
  for (let i = 0; i < 60 && !player.playing; i += 1) await sleep(15)
  assert.equal(player.waitingForNetwork, false)
  assert.equal(player.playing, true)
  assert.equal(player.unitIndex, 1)
  assert.ok(diagEvents.some((e) => e.ev === 'outage_resume'))

  player.dispose()
  mgr.dispose()
})

test('AudioBufferManager does not retry HTTP 503 no_key responses', async () => {
  let calls = 0
  const mgr = new AudioBufferManager({
    bookId: 'nokey-book',
    units: [
      { id: 'u0', unit_index: 0, est_duration_s: 10 },
      { id: 'u1', unit_index: 1, est_duration_s: 10 },
    ],
    prefetchEnabled: false,
    transientRetryDelaysMs: [5, 10],
    fetchUnitAudio: async () => {
      calls += 1
      const err = new Error('No voice API key is set.')
      err.status = 503
      err.code = 'no_key'
      throw err
    },
  })
  await assert.rejects(() => mgr.ensureUnit(0), /No voice API key/)
  assert.equal(calls, 1)
  mgr.dispose()
})

/**
 * Node unit tests for Commonplace note voice integration (`assets/note_voice.js`):
 * - Fallback order: Dictation plugin -> Commonplace server key -> Browser SpeechRecognition -> none
 * - Live read of Dictation's device setting `loam-ui.dictation` via Dictation's own `createPreferences()`
 * - Real markdown parsing of `/x/dictation/terms` via Dictation's own `vaultTerms()` + book names
 * - Chosen microphone `deviceId` (and OverconstrainedError fallback to default mic)
 * - Hold-to-speak and Note sheet cursor insertion through both Dictation and minimal fallbacks
 * - Draft persistence store and tap-vs-hold gesture state machine
 */
import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import { test } from 'node:test'
import { pathToFileURL } from 'node:url'
import path from 'node:path'

import {
  HOLD_DELAY_MS,
  buildBookVocab,
  createDraftStore,
  createHoldTapTracker,
  createNoteVoice,
  extractFallbackTerms,
  insertTextAtCursor,
  resolveVoiceBackend,
} from '../assets/note_voice.js'

const DICTATION_PAGE_DIR = process.env.LOAM_DICTATION_PAGE_DIR
  || path.resolve(import.meta.dirname, '../../dictation/page')
const LOAM_UI_PUBLIC_DIR = process.env.LOAM_UI_PUBLIC_DIR
  || path.resolve(os.homedir(), 'agents/app/public')
const HAS_SIBLING_DICTATION = fs.existsSync(path.join(DICTATION_PAGE_DIR, 'engine.js'))
  && fs.existsSync(path.join(LOAM_UI_PUBLIC_DIR, 'plugin-loader.js'))

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function makeMemoryStorage(initial = {}) {
  const map = new Map(Object.entries(initial))
  return {
    getItem: (k) => (map.has(k) ? map.get(k) : null),
    setItem: (k, v) => map.set(k, String(v)),
    removeItem: (k) => map.delete(k),
    _map: map,
  }
}

function makeFakeStream() {
  const tracks = [{ stopped: false, stop() { this.stopped = true } }]
  return { tracks, getTracks: () => tracks }
}

function makeFakeMediaRecorderClass(payloadSize = 640) {
  const instances = []
  class FakeMediaRecorder {
    static isTypeSupported(mime) {
      return mime === 'audio/webm;codecs=opus' || mime === 'audio/webm'
    }
    constructor(stream, opts = {}) {
      this.stream = stream
      this.opts = opts
      this.mimeType = opts.mimeType || 'audio/webm'
      this.state = 'inactive'
      this._listeners = new Map()
      instances.push(this)
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, [])
      this._listeners.get(type).push(fn)
    }
    _emit(type, evt = {}) {
      for (const fn of [...(this._listeners.get(type) || [])]) fn(evt)
    }
    start() {
      this.state = 'recording'
    }
    stop() {
      if (this.state === 'inactive') return
      this.state = 'inactive'
      const data = new Blob([new Uint8Array(payloadSize).fill(7)], { type: this.mimeType })
      queueMicrotask(() => {
        this._emit('dataavailable', { data })
        this._emit('stop', {})
      })
    }
  }
  return { FakeMediaRecorder, instances }
}

function makeFakeSpeechRecognitionClass() {
  const instances = []
  class FakeSpeechRecognition {
    constructor() {
      this.lang = ''
      this.interimResults = false
      this.continuous = false
      this._listeners = new Map()
      this.started = false
      this.stopped = false
      instances.push(this)
    }
    addEventListener(type, fn) {
      if (!this._listeners.has(type)) this._listeners.set(type, [])
      this._listeners.get(type).push(fn)
    }
    emit(type, evt = {}) {
      for (const fn of [...(this._listeners.get(type) || [])]) fn(evt)
    }
    start() {
      this.started = true
    }
    stop() {
      this.stopped = true
      queueMicrotask(() => this.emit('end', {}))
    }
    abort() {
      this.stopped = true
      queueMicrotask(() => {
        this.emit('error', { error: 'aborted' })
        this.emit('end', {})
      })
    }
  }
  return { FakeSpeechRecognition, instances }
}

function makeDictationImporter() {
  return async (url) => {
    if (url === '/plugin-loader.js') {
      return import(pathToFileURL(path.join(LOAM_UI_PUBLIC_DIR, 'plugin-loader.js')).href)
    }
    if (url === '/audio-session.js') {
      return { audioSessionType: () => {} }
    }
    if (url === '/ui.js') {
      const h = (tag, attrs = {}, ...children) => ({ tag, attrs, children })
      const icon = {
        mic: () => ({ icon: 'mic' }),
        close: () => ({ icon: 'close' }),
        check: () => ({ icon: 'check' }),
        minus: () => ({ icon: 'minus' }),
        plus: () => ({ icon: 'plus' }),
      }
      return { h, icon, morph: null }
    }
    if (url.startsWith('/api/plugins/dictation/files/page/')) {
      const name = url.slice('/api/plugins/dictation/files/page/'.length)
      return import(pathToFileURL(path.join(DICTATION_PAGE_DIR, name)).href)
    }
    throw new Error(`Unexpected dynamic import in test: ${url}`)
  }
}

test('resolveVoiceBackend enforces exact fallback order (dictation -> server -> browser -> none)', () => {
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: true,
      dictationMode: 'record',
      serverTranscribeAvailable: true,
      canRecord: true,
      hasSpeechRecognition: true,
    }),
    { kind: 'dictation', mode: 'record' },
  )
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: true,
      dictationMode: 'browser',
      serverTranscribeAvailable: true,
      canRecord: true,
      hasSpeechRecognition: true,
    }),
    { kind: 'dictation', mode: 'browser' },
  )
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: true,
      dictationMode: null,
      serverTranscribeAvailable: false,
      canRecord: false,
      hasSpeechRecognition: false,
    }),
    { kind: 'none', mode: null },
  )
  // Dictation off: server key + MediaRecorder wins over browser SpeechRecognition
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: false,
      dictationMode: null,
      serverTranscribeAvailable: true,
      canRecord: true,
      hasSpeechRecognition: true,
    }),
    { kind: 'server', mode: 'record' },
  )
  // Dictation off: server key without MediaRecorder falls through to browser SpeechRecognition
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: false,
      dictationMode: null,
      serverTranscribeAvailable: true,
      canRecord: false,
      hasSpeechRecognition: true,
    }),
    { kind: 'browser', mode: 'browser' },
  )
  // Dictation off: no server key falls through to browser SpeechRecognition
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: false,
      dictationMode: null,
      serverTranscribeAvailable: false,
      canRecord: true,
      hasSpeechRecognition: true,
    }),
    { kind: 'browser', mode: 'browser' },
  )
  // Dictation off: nothing available -> none (mic hidden, typing still works)
  assert.deepEqual(
    resolveVoiceBackend({
      dictationEnabled: false,
      dictationMode: null,
      serverTranscribeAvailable: false,
      canRecord: true,
      hasSpeechRecognition: false,
    }),
    { kind: 'none', mode: null },
  )
})

test('createNoteVoice reads real loam-ui.dictation preferences live via Dictation createPreferences(), parses raw terms note markdown, merges book names, and uses chosen mic', { skip: !HAS_SIBLING_DICTATION }, async () => {
  const storage = makeMemoryStorage({
    'loam-ui.dictation': JSON.stringify({
      mode: 'record',
      polish: 'full',
      deviceId: 'usb-mic-7',
      maxMinutes: 9,
      terms: [],
    }),
  })

  const gumCalls = []
  let failExactOnce = false
  const streams = []
  const fakeMedia = {
    async getUserMedia(constraints) {
      gumCalls.push(constraints)
      if (failExactOnce && constraints?.audio?.deviceId?.exact) {
        failExactOnce = false
        throw Object.assign(new Error('not found'), { name: 'OverconstrainedError' })
      }
      const s = makeFakeStream()
      streams.push(s)
      return s
    },
  }
  const { FakeMediaRecorder } = makeFakeMediaRecorderClass(512)

  // Temporarily install navigator.mediaDevices + MediaRecorder for Dictation's engine.js
  const prevNav = Object.getOwnPropertyDescriptor(globalThis, 'navigator')
  const prevMR = globalThis.MediaRecorder
  Object.defineProperty(globalThis, 'navigator', {
    configurable: true,
    value: { language: 'en-US', mediaDevices: fakeMedia, vibrate: () => true },
  })
  globalThis.MediaRecorder = FakeMediaRecorder

  const transcribeRequests = []
  const holdResults = []
  const sheetResults = []
  const captureLog = []
  const sheetField = {
    value: 'Opening sentence here.',
    selectionEnd: 8,
    isConnected: false,
    focus() {},
    setSelectionRange(a, b) { this.selectionStart = a; this.selectionEnd = b },
  }

  const fakeFetch = async (url, init = {}) => {
    if (url === '/api/plugins') {
      return new Response(JSON.stringify({
        plugins: [{ id: 'dictation', effective: true, on: true, broken: null }],
      }), { status: 200, headers: { 'content-type': 'application/json' } })
    }
    if (url === '/x/dictation/status') {
      return new Response(JSON.stringify({ provider: 'google' }), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }
    if (url === '/x/dictation/terms') {
      // Exact live Dictation response shape: raw Markdown `text`, NOT `terms` array!
      return new Response(JSON.stringify({
        path: '99_SYSTEM/Dictation terms.md',
        obsidian_url: 'obsidian://open?vault=vault&file=99_SYSTEM%2FDictation%20terms',
        modified: '2026-12-03T00:00:00Z',
        text: '---\ntitle: Terms\n---\n# Names\n- Kowalski\n- Northstar, Commonplace\n',
      }), { status: 200, headers: { 'content-type': 'application/json' } })
    }
    if (url === '/x/dictation/transcribe') {
      const form = init.body
      const style = String(form.get('style'))
      const terms = JSON.parse(String(form.get('terms') || '[]'))
      const providerHeader = init.headers?.['x-speech-provider'] ?? null
      transcribeRequests.push({ style, terms, providerHeader })
      const reply = transcribeRequests.length === 1
        ? 'Northstar pull insight.'
        : 'clarified'
      const body = { text: reply, biased: true }
      if (style && style !== 'said') body.polish = { level: style, ran: true }
      return new Response(JSON.stringify(body), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      })
    }
    throw new Error(`Unexpected fetch: ${url}`)
  }

  const nv = createNoteVoice({
    getField: () => sheetField,
    getBookVocab: () => ({
      bookTitle: 'Harbor Field Notes',
      bookAuthor: 'Elena Vance',
      chapterTitle: 'Chapter 3: Tidal Charts',
      unitText: 'In theory, Mercer and Vance explain why AcmeCorp surveys bays.',
      quote: 'However, AcmeCorp prefers local gauges.',
    }),
    getServerTranscribeAvailable: () => true,
    onSheetTextChange: (txt) => sheetResults.push(txt),
    onHoldTranscript: (txt) => holdResults.push(txt),
    onCaptureChange: (active, who) => captureLog.push([active, who]),
    fetchImpl: fakeFetch,
    importer: makeDictationImporter(),
    storage,
    mediaDevices: fakeMedia,
    MediaRecorderCtor: FakeMediaRecorder,
    SpeechRecognitionCtor: null,
    doc: null,
    win: null,
  })

  try {
    await nv.refresh()
    assert.deepEqual(nv.backend(), { kind: 'dictation', mode: 'record', provider: 'google' })
    // A setting saved before Dictation 1.3 (`polish: 'full'`) reads as its new style.
    assert.equal(nv.getPreferences().style, 'rewrite')
    assert.equal(nv.getPreferences().deviceId, 'usb-mic-7')
    assert.equal(nv.getPreferences().maxMinutes, 9)

    // 1. Hold-to-speak uses deviceId='usb-mic-7', style='rewrite', vault markdown terms + book names
    const started = await nv.startHold()
    assert.equal(started, true)
    await sleep(15)
    assert.deepEqual(gumCalls[0], { audio: { deviceId: { exact: 'usb-mic-7' } } })
    nv.stopHold()
    for (let i = 0; i < 40 && holdResults.length === 0; i += 1) await sleep(10)
    assert.deepEqual(holdResults, ['Northstar pull insight.'])
    assert.equal(transcribeRequests[0].style, 'rewrite')
    assert.equal(transcribeRequests[0].providerHeader, 'google')
    assert.ok(transcribeRequests[0].terms.includes('Kowalski'), 'Must parse vault terms note markdown')
    assert.ok(transcribeRequests[0].terms.includes('Northstar'))
    assert.ok(transcribeRequests[0].terms.includes('Commonplace'))
    assert.ok(transcribeRequests[0].terms.includes('Harbor Field Notes'))
    assert.ok(transcribeRequests[0].terms.includes('Elena Vance'))
    assert.ok(transcribeRequests[0].terms.includes('AcmeCorp'))
    assert.ok(streams[0].tracks[0].stopped, 'Microphone track must stop on release')
    assert.ok(captureLog.some(([a, w]) => a === false && w === 'hold'))

    // 2. Changing `loam-ui.dictation` live takes effect on next take without reload + OverconstrainedError falls back to default mic
    storage.setItem('loam-ui.dictation', JSON.stringify({
      mode: 'record',
      style: 'said',
      deviceId: 'unplugged-mic',
      maxMinutes: 2,
    }))
    assert.equal(nv.getPreferences().style, 'said')
    failExactOnce = true

    // Sheet mic: tap to start, tap to stop, inserts at caret=8 ("Opening |sentence here.")
    assert.equal(nv.toggleSheetMic(), true)
    await sleep(15)
    assert.deepEqual(gumCalls[1], { audio: { deviceId: { exact: 'unplugged-mic' } } })
    assert.deepEqual(gumCalls[2], { audio: true }, 'Disconnected chosen mic falls back to system default')
    assert.equal(nv.toggleSheetMic(), true) // tap again to stop & keep
    for (let i = 0; i < 40 && sheetResults.length === 0; i += 1) await sleep(10)
    assert.equal(transcribeRequests[1].style, 'said')
    assert.equal(sheetResults[0], 'Opening clarified sentence here.')

    // 3. Corrupted localStorage falls back cleanly to Dictation's own DICTATION_DEFAULTS
    storage.setItem('loam-ui.dictation', '{not-valid-json')
    assert.deepEqual(nv.getPreferences(), {
      mode: 'record',
      maxMinutes: 5,
      deviceId: null,
      style: 'clean',
      terms: [],
    })
  } finally {
    nv.dispose()
    if (prevNav) Object.defineProperty(globalThis, 'navigator', prevNav)
    else delete globalThis.navigator
    globalThis.MediaRecorder = prevMR
  }
})

test('createNoteVoice falls back to api/transcribe when Dictation is off and a key is present, then browser SpeechRecognition when no key is present', async () => {
  const streams = []
  const fakeMedia = {
    async getUserMedia() {
      const s = makeFakeStream()
      streams.push(s)
      return s
    },
  }
  const { FakeMediaRecorder } = makeFakeMediaRecorderClass(512)
  const { FakeSpeechRecognition, instances: srInstances } = makeFakeSpeechRecognitionClass()

  let serverHasKey = true
  const apiCalls = []
  const sheetField = { value: 'Hello world', selectionEnd: 5, isConnected: false, focus() {}, setSelectionRange() {} }
  const sheetEdits = []
  const holdTexts = []

  const nv = createNoteVoice({
    getField: () => sheetField,
    getBookVocab: () => ({ bookTitle: 'Harbor', bookAuthor: 'Elena Vance', unitText: 'Northstar rules.' }),
    getServerTranscribeAvailable: () => serverHasKey,
    onSheetTextChange: (t) => sheetEdits.push(t),
    onHoldTranscript: (t) => holdTexts.push(t),
    fetchImpl: async (url, init = {}) => {
      apiCalls.push(url)
      if (url === '/api/plugins') {
        return new Response(JSON.stringify({
          plugins: [{ id: 'dictation', effective: true, on: false, broken: null }],
        }), { status: 200, headers: { 'content-type': 'application/json' } })
      }
      if (url === 'api/transcribe') {
        assert.ok(init.body instanceof FormData)
        const terms = JSON.parse(String(init.body.get('terms') || '[]'))
        assert.ok(terms.includes('Northstar'))
        return new Response(JSON.stringify({ ok: true, text: 'from fallback server' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }
      throw new Error(`Unexpected fetch when Dictation is off: ${url}`)
    },
    importer: async () => { throw new Error('Must not import Dictation modules when Dictation is off') },
    mediaDevices: fakeMedia,
    MediaRecorderCtor: FakeMediaRecorder,
    SpeechRecognitionCtor: FakeSpeechRecognition,
    doc: null,
    win: null,
  })

  try {
    await nv.refresh()
    assert.deepEqual(nv.backend(), { kind: 'server', mode: 'record', provider: null })

    // Server fallback hold-to-speak posts to api/transcribe (never /x/dictation/transcribe)
    await nv.startHold()
    await sleep(10)
    nv.stopHold()
    for (let i = 0; i < 40 && holdTexts.length === 0; i += 1) await sleep(10)
    assert.deepEqual(holdTexts, ['from fallback server'])
    assert.ok(apiCalls.includes('api/transcribe'))
    assert.ok(!apiCalls.some((u) => u.startsWith('/x/dictation/')))
    assert.ok(streams[0].tracks[0].stopped)

    // Remove server key -> automatically drops down to browser SpeechRecognition
    serverHasKey = false
    assert.deepEqual(nv.backend(), { kind: 'browser', mode: 'browser', provider: null })
    assert.equal(nv.toggleSheetMic(), true)
    assert.equal(srInstances.length, 1)
    const sr = srInstances[0]
    // Simulate interim updates replaced cleanly (no duplicate stacking!)
    sr.emit('result', { resultIndex: 0, results: [{ isFinal: false, 0: { transcript: 'brave' } }] })
    sr.emit('result', { resultIndex: 0, results: [{ isFinal: true, 0: { transcript: 'brave new' } }] })
    sr.emit('result', {
      resultIndex: 1,
      results: [
        { isFinal: true, 0: { transcript: 'brave new' } },
        { isFinal: false, 0: { transcript: 'quiet' } },
      ],
    })
    // Tap mic again to stop -> lands at cursor=5 ("Hello| world")
    assert.equal(nv.toggleSheetMic(), true)
    assert.equal(sheetEdits.at(-1), 'Hello brave new quiet world')
  } finally {
    nv.dispose()
  }
})

test('createDraftStore persists non-empty drafts with anchor and clears on empty/whitespace or corrupt JSON', () => {
  const storage = makeMemoryStorage()
  const store1 = createDraftStore(storage)
  assert.equal(store1.has('b1'), false)

  store1.set('b1', { sentId: 's42', quote: 'Pull beats push.', text: 'Remember this for onboarding.' })
  assert.equal(store1.has('b1'), true)

  // New instance reads persisted draft
  const store2 = createDraftStore(storage)
  const got = store2.get('b1')
  assert.equal(got.sentId, 's42')
  assert.equal(got.quote, 'Pull beats push.')
  assert.equal(got.text, 'Remember this for onboarding.')

  // Whitespace-only clears draft
  store2.set('b1', { sentId: 's42', quote: 'Pull beats push.', text: '   \n\t ' })
  assert.equal(store2.has('b1'), false)
  assert.equal(storage.getItem('loam-reading.noteDrafts'), null)

  // Corrupt JSON does not throw
  const bad = createDraftStore(makeMemoryStorage({ 'loam-reading.noteDrafts': '{broken' }))
  assert.equal(bad.get('b1'), null)
})

test('createHoldTapTracker cleanly separates quick taps from holds and deduplicates synthetic clicks', () => {
  let clock = 1000
  let timers = []
  let nextId = 1
  const events = []
  let allowHold = true
  let currentAnchor = { sentId: 's1', quote: 'First.' }

  const tracker = createHoldTapTracker({
    delayMs: HOLD_DELAY_MS,
    canHold: () => allowHold,
    getAnchor: () => currentAnchor,
    onTap: (a) => events.push(['tap', a.sentId]),
    onHoldStart: (a) => events.push(['holdStart', a.sentId]),
    onHoldEnd: (a) => events.push(['holdEnd', a.sentId]),
    now: () => clock,
    setTimer: (fn, ms) => {
      const id = nextId++
      timers.push({ id, fn, at: clock + ms })
      return id
    },
    clearTimer: (id) => {
      timers = timers.filter((t) => t.id !== id)
    },
  })

  // Quick tap (< HOLD_DELAY_MS) captures anchor at pointerdown even if sentence advances before pointerup
  assert.equal(tracker.down({ pointerId: 1, pointerType: 'touch' }), true)
  currentAnchor = { sentId: 's2', quote: 'Second.' }
  clock += 120
  assert.equal(tracker.up(1), 'tap')
  assert.deepEqual(events, [['tap', 's1']])
  // Immediate synthetic click right after pointerup is deduplicated
  assert.equal(tracker.clickFallback(), false)
  // Later keyboard/assistive click works
  clock += 500
  assert.equal(tracker.clickFallback(), true)
  assert.deepEqual(events.at(-1), ['tap', 's2'])

  // Hold >= HOLD_DELAY_MS starts hold and release ends hold
  events.length = 0
  assert.equal(tracker.down({ pointerId: 2, pointerType: 'mouse', button: 2 }), false, 'Right-click ignored')
  assert.equal(tracker.down({ pointerId: 3, pointerType: 'touch' }), true)
  clock += HOLD_DELAY_MS
  const due = timers.splice(0)
  for (const t of due) t.fn()
  assert.equal(tracker.isHeld(), true)
  assert.equal(tracker.up(3), 'hold')
  assert.deepEqual(events, [['holdStart', 's2'], ['holdEnd', 's2']])

  // When voice is unavailable (canHold=false), even a long press opens the sheet on release
  events.length = 0
  allowHold = false
  assert.equal(tracker.down({ pointerId: 4, pointerType: 'touch' }), true)
  assert.equal(timers.length, 0)
  clock += 1000
  assert.equal(tracker.up(4), 'tap')
  assert.deepEqual(events, [['tap', 's2']])
})

test('insertTextAtCursor, buildBookVocab, and extractFallbackTerms handle spacing and deduping', () => {
  assert.deepEqual(insertTextAtCursor('', 0, 'hello'), { text: 'hello', caret: 5 })
  assert.deepEqual(insertTextAtCursor('see you tomorrow', 7, 'at noon'), { text: 'see you at noon tomorrow', caret: 15 })
  assert.deepEqual(insertTextAtCursor('see you tomorrow', 8, 'at noon'), { text: 'see you at noon tomorrow', caret: 15 })
  assert.deepEqual(insertTextAtCursor('already spaced ', 15, 'end'), { text: 'already spaced end', caret: 18 })

  const v = buildBookVocab({ bookTitle: '  Harbor ', bookAuthor: 'Elena Vance', chapterTitle: 'Ch 1', unitText: 'Text.' })
  assert.deepEqual(v, { explicit: ['Harbor', 'Elena Vance'], title: 'Ch 1', texts: ['Text.'] })

  const fb = extractFallbackTerms({ bookTitle: 'Harbor', bookAuthor: 'Elena Vance', unitText: 'Northstar meets harbor and Northstar.' })
  assert.deepEqual(fb.slice(0, 3), ['Harbor', 'Elena Vance', 'Northstar'])
})

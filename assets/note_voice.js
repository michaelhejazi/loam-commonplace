/**
 * Voice & draft controller for Commonplace notes.
 *
 * When Loam's Dictation plugin is on, both Hold-to-speak and the Note sheet's
 * mic reuse Dictation's own page modules (`/api/plugins/dictation/files/page/`),
 * device preferences (`loam-ui.dictation` via `createPreferences`), vault terms
 * note (`/x/dictation/terms` parsed by Dictation's `vaultTerms`), vocabulary
 * merger (`dictationVocabulary`), live take surface (`takeSurface`), and server
 * (`/x/dictation/transcribe`) — zero copied Dictation code, so any future update
 * to Dictation reaches Commonplace automatically.
 *
 * When Dictation is off, falls back minimally in strict order:
 *   1. Commonplace's own `POST api/transcribe` (when a Google or OpenAI key is present)
 *   2. The browser's own SpeechRecognition / webkitSpeechRecognition
 *   3. None (no mic offered; typing still works)
 */

export const HOLD_DELAY_MS = 280
export const DRAFT_STORAGE_KEY = 'loam-reading.noteDrafts'

const DICTATION_FILES = '/api/plugins/dictation/files/page/'
const DICTATION_STATUS = '/x/dictation/status'
const DEFAULT_WAVE = Object.freeze([9, 15, 11, 18, 8, 14])
const FALLBACK_MIME_CANDIDATES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/ogg;codecs=opus',
  'audio/mp4',
]

/**
 * Decide which voice backend is active without side effects.
 *
 * @param {{
 *   dictationEnabled: boolean,
 *   dictationMode: 'record' | 'browser' | null,
 *   serverTranscribeAvailable: boolean,
 *   canRecord: boolean,
 *   hasSpeechRecognition: boolean,
 * }} opts
 * @returns {{ kind: 'dictation' | 'server' | 'browser' | 'none', mode: 'record' | 'browser' | null }}
 */
export function resolveVoiceBackend({
  dictationEnabled = false,
  dictationMode = null,
  serverTranscribeAvailable = false,
  canRecord = false,
  hasSpeechRecognition = false,
} = {}) {
  if (dictationEnabled) {
    if (dictationMode === 'record' || dictationMode === 'browser') {
      return { kind: 'dictation', mode: dictationMode }
    }
    return { kind: 'none', mode: null }
  }
  if (serverTranscribeAvailable && canRecord) {
    return { kind: 'server', mode: 'record' }
  }
  if (hasSpeechRecognition) {
    return { kind: 'browser', mode: 'browser' }
  }
  return { kind: 'none', mode: null }
}

/**
 * Assemble the book-specific biasing context handed to Dictation's own
 * `dictationVocabulary()` alongside the owner's vault Names & Terms note.
 */
export function buildBookVocab({
  bookTitle = '',
  bookAuthor = '',
  chapterTitle = '',
  unitText = '',
  quote = '',
} = {}) {
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim()
  const explicit = [clean(bookTitle), clean(bookAuthor)].filter(Boolean)
  const texts = [clean(unitText), clean(quote)].filter(Boolean)
  return {
    explicit,
    title: clean(chapterTitle) || null,
    texts,
  }
}

/**
 * Simple proper-noun extraction used ONLY by the minimal fallback when
 * Dictation is off.
 */
export function extractFallbackTerms({ bookTitle = '', bookAuthor = '', unitText = '', quote = '' } = {}) {
  const out = []
  const seen = new Set()
  const add = (raw) => {
    const s = String(raw || '').replace(/\s+/g, ' ').trim()
    if (!s || s.length > 80) return
    const key = s.toLowerCase()
    if (seen.has(key)) return
    seen.add(key)
    out.push(s)
  }
  add(bookTitle)
  add(bookAuthor)
  for (const m of `${unitText || ''} ${quote || ''}`.matchAll(/\b[A-Z][a-zA-Z'-]{2,}\b/g)) {
    add(m[0])
    if (out.length >= 60) break
  }
  return out
}

/**
 * Minimal cursor-insertion helper used ONLY by the fallback when Dictation is off
 * (when Dictation is on, Dictation's own `mergeAt()` inserts words).
 */
export function insertTextAtCursor(currentText, caret, said) {
  const base = String(currentText ?? '')
  const words = String(said ?? '').trim()
  const at = caret === null || caret === undefined
    ? base.length
    : Math.max(0, Math.min(Number(caret) || 0, base.length))
  if (!words) return { text: base, caret: at }
  const before = base.slice(0, at)
  const after = base.slice(at)
  const lead = before === '' || /\s$/.test(before) ? '' : ' '
  const tail = after === '' || /^\s/.test(after) ? '' : ' '
  return {
    text: `${before}${lead}${words}${tail}${after}`,
    caret: before.length + lead.length + words.length,
  }
}

/**
 * Per-book draft store for unsaved typed notes. Closing a sheet with text keeps
 * the draft (and its original anchored sentence) until reopened, saved, or discarded.
 */
export function createDraftStore(storage = null, key = DRAFT_STORAGE_KEY) {
  let cache = {}
  try {
    const raw = storage?.getItem?.(key)
    if (raw) {
      const parsed = JSON.parse(raw)
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        cache = parsed
      }
    }
  } catch {
    cache = {}
  }

  function persist() {
    try {
      const keys = Object.keys(cache)
      if (!keys.length) storage?.removeItem?.(key)
      else storage?.setItem?.(key, JSON.stringify(cache))
    } catch {}
  }

  function get(bookId) {
    if (!bookId) return null
    const d = cache[bookId]
    if (!d || typeof d !== 'object' || !String(d.text || '').trim()) return null
    return { ...d }
  }

  function set(bookId, draft) {
    if (!bookId) return null
    const text = String(draft?.text ?? '')
    if (!text.trim()) {
      clear(bookId)
      return null
    }
    const entry = {
      sentId: draft.sentId || null,
      quote: String(draft.quote || ''),
      unitText: String(draft.unitText || ''),
      chapterTitle: String(draft.chapterTitle || ''),
      text,
      dictated: Boolean(draft.dictated),
      typed: Boolean(draft.typed),
      savedAt: draft.savedAt || Date.now(),
    }
    cache[bookId] = entry
    persist()
    return { ...entry }
  }

  function clear(bookId) {
    if (!bookId || !(bookId in cache)) return
    delete cache[bookId]
    persist()
  }

  function has(bookId) {
    return get(bookId) !== null
  }

  return { get, set, clear, has }
}

/**
 * Hold-vs-tap pointer tracker for the Note button:
 * - Never pauses playback on pointerdown.
 * - Release before `delayMs` -> synchronous `onTap(anchor)` (preserves mobile keyboard gesture).
 * - Still held at `delayMs` -> `onHoldStart(anchor)`; subsequent release -> `onHoldEnd()`.
 */
export function createHoldTapTracker({
  delayMs = HOLD_DELAY_MS,
  canHold = () => true,
  getAnchor = () => null,
  onTap = () => {},
  onHoldStart = () => {},
  onHoldEnd = () => {},
  onHoldCancel = null,
  now = () => Date.now(),
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
} = {}) {
  let press = null
  let lastHandledAt = 0

  function clearPressTimer() {
    if (press?.timer != null) {
      clearTimer(press.timer)
      press.timer = null
    }
  }

  return {
    down({ pointerId = 1, button = 0, pointerType = 'touch' } = {}) {
      if (pointerType === 'mouse' && button !== 0) return false
      if (press) return false
      const anchor = getAnchor()
      const current = { pointerId, anchor, held: false, timer: null }
      press = current
      if (canHold()) {
        current.timer = setTimer(() => {
          if (press !== current) return
          current.timer = null
          current.held = true
          onHoldStart(current.anchor)
        }, delayMs)
      }
      return true
    },
    up(pointerId = 1) {
      if (!press || press.pointerId !== pointerId) return null
      const finished = press
      clearPressTimer()
      press = null
      lastHandledAt = now()
      if (finished.held) {
        onHoldEnd(finished.anchor)
        return 'hold'
      }
      onTap(finished.anchor)
      return 'tap'
    },
    cancel(pointerId = 1) {
      if (!press || (pointerId != null && press.pointerId !== pointerId)) return false
      const finished = press
      clearPressTimer()
      press = null
      lastHandledAt = now()
      if (finished.held) {
        if (typeof onHoldCancel === 'function') onHoldCancel(finished.anchor)
        else onHoldEnd(finished.anchor)
      }
      return true
    },
    clickFallback() {
      if (press) return false
      if (now() - lastHandledAt < 400) return false
      onTap(getAnchor())
      return true
    },
    isPressed() {
      return Boolean(press)
    },
    isHeld() {
      return Boolean(press?.held)
    },
    reset() {
      clearPressTimer()
      press = null
    },
  }
}

function fmtShortClock(ms) {
  const total = Math.max(0, Math.floor(ms / 1000))
  const m = Math.floor(total / 60)
  const s = String(total % 60).padStart(2, '0')
  return `${m}:${s}`
}

function pickFallbackMime(MediaRecorderCtor) {
  if (typeof MediaRecorderCtor?.isTypeSupported !== 'function') return ''
  for (const mime of FALLBACK_MIME_CANDIDATES) {
    try {
      if (MediaRecorderCtor.isTypeSupported(mime)) return mime
    } catch {}
  }
  return ''
}

function levelsToWaveBars(levels) {
  if (!Array.isArray(levels) || !levels.length) return [...DEFAULT_WAVE]
  const out = []
  for (let i = 0; i < 6; i += 1) {
    const lv = levels[levels.length - 1 - (5 - i)] ?? 0
    out.push(Math.round(Math.min(22, Math.max(6, 6 + lv * 16))))
  }
  return out
}

function makeEl(doc, tag, attrs = {}, ...children) {
  const el = doc.createElement(tag)
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue
    if (k === 'class') el.className = v
    else if (k === 'text') el.textContent = String(v)
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v)
    else el.setAttribute(k, v === true ? '' : String(v))
  }
  for (const ch of children.flat()) {
    if (ch == null || ch === false) continue
    el.appendChild(typeof ch === 'string' ? doc.createTextNode(ch) : ch)
  }
  return el
}

/**
 * Unified voice adapter for Commonplace's Listen Hold-to-speak and Note sheet mic.
 */
export function createNoteVoice({
  getField = () => null,
  getBookVocab = () => ({}),
  getServerTranscribeAvailable = () => false,
  onSheetTextChange = () => {},
  onHoldTranscript = () => {},
  onHoldNotice = () => {},
  onCaptureChange = () => {},
  onUpdate = () => {},
  openSettings = () => {},
  fetchImpl = (...args) => globalThis.fetch(...args),
  importer = (url) => import(url),
  storage = undefined,
  mediaDevices = undefined,
  MediaRecorderCtor = undefined,
  SpeechRecognitionCtor = undefined,
  doc = globalThis.document ?? null,
  win = globalThis.window ?? null,
} = {}) {
  const getStorage = () => {
    if (storage !== undefined) return storage
    try { return globalThis.localStorage } catch { return null }
  }
  const getMedia = () => (mediaDevices !== undefined ? mediaDevices : globalThis.navigator?.mediaDevices ?? null)
  const getRecorderCtor = () => (MediaRecorderCtor !== undefined ? MediaRecorderCtor : globalThis.MediaRecorder ?? null)
  const getSpeechCtor = () => (
    SpeechRecognitionCtor !== undefined
      ? SpeechRecognitionCtor
      : (globalThis.SpeechRecognition ?? globalThis.webkitSpeechRecognition ?? null)
  )
  const canRecord = () => Boolean(getRecorderCtor() && getMedia()?.getUserMedia)

  // Dictation plugin state (loaded dynamically from Loam only when Dictation is on)
  let dictationEnabled = false
  let dictationProvider = null
  let revision = 0
  let loading = null
  let pendingRefresh = null
  let ui = null
  let store = null
  let local = null
  let service = null

  // Shared ownership between the Note sheet ('sheet') and Hold-to-speak ('hold')
  let owner = null // 'sheet' | 'hold' | null
  let lastOwner = null
  let capturing = false
  let scheduled = false
  let lastHoldPhase = 'idle'
  let disposed = false

  const holdField = {
    value: '',
    selectionEnd: 0,
    isConnected: false,
    focus() {},
    setSelectionRange() {},
  }

  // Minimal fallback state (only used when Dictation plugin is off)
  let fb = null // { token, owner, mode: 'record'|'browser', phase: 'recording'|'cleaning', started, elapsed, caret, stream, recorder, chunks, mime, tick, abort, cancelled, recogniser, finals, interim, words, levels }
  let fbTokenSeq = 0
  let fbSheetNotice = ''

  function emitCapture(active, who) {
    if (active === capturing) return
    capturing = active
    onCaptureChange(active, who || owner || lastOwner)
  }

  function scheduleUpdate({ holdOnly = false } = {}) {
    if (disposed || scheduled) return
    scheduled = true
    queueMicrotask(() => {
      scheduled = false
      if (disposed) return
      const hs = holdState()
      const phase = hs.recording ? 'recording' : hs.transcribing ? 'cleaning' : 'idle'
      const phaseChanged = phase !== lastHoldPhase
      lastHoldPhase = phase
      // Re-attach owner if Dictation restarted a take via its own Retry / Try again notice
      const activeDictTake = service?.takeIn('file')
      if (!owner && activeDictTake && !fb && lastOwner) {
        owner = lastOwner
      } else if (owner && service && !activeDictTake && !fb) {
        lastOwner = owner
        owner = null
      }
      onUpdate({
        owner: owner || lastOwner,
        holdWaveOnly: holdOnly && !phaseChanged && phase === 'recording',
        holdPhaseChanged: phaseChanged,
      })
    })
  }

  function ensureDictationStylesheet() {
    if (!doc?.head) return
    if (doc.querySelector('link[data-reading-dictation-css]')) return
    const link = doc.createElement('link')
    link.rel = 'stylesheet'
    link.href = `${DICTATION_FILES}style.css`
    link.dataset.readingDictationCss = '1'
    doc.head.appendChild(link)
  }

  async function ensureDictationLoaded() {
    if (service) return service
    if (loading) return loading
    loading = (async () => {
      ensureDictationStylesheet()
      const [loaderMod, audioMod, uiMod, dictate, settingsMod, engineMod] = await Promise.all([
        importer('/plugin-loader.js'),
        importer('/audio-session.js'),
        importer('/ui.js'),
        importer(`${DICTATION_FILES}dictate.js`),
        importer(`${DICTATION_FILES}settings.js`),
        importer(`${DICTATION_FILES}engine.js`),
      ])

      ui = uiMod
      const settings = loaderMod.pluginSettings('dictation', getStorage())
      store = settingsMod.createPreferences(settings)

      let takeNotice = null
      local = {
        rec: null,
        mics: { loaded: false, list: [], named: false, error: '' },
        termsNote: { loaded: false, found: false, path: null, vaultPath: null, terms: [], readAt: null, error: '' },
      }
      // Always read `loam-ui.dictation` live through Dictation's own `createPreferences()`
      Object.defineProperty(local, 'dictation', {
        enumerable: true,
        get: () => store.dictation,
        set: (value) => {
          store.dictation = value
        },
      })
      Object.defineProperty(local, 'takeNotice', {
        enumerable: true,
        get: () => takeNotice,
        set: (value) => {
          takeNotice = value
          const who = owner || lastOwner
          if (value && who === 'hold') {
            // Suppress routine "No terms note yet" during eyes-free walks
            if (value.text && value.text !== service?.NO_TERMS_NOTE) {
              onHoldNotice(value)
            }
            takeNotice = null
          }
          scheduleUpdate()
        },
      })

      const host = {
        ...dictate,
        // Combine owner's vault Names & Terms note (already parsed by Dictation's `vaultTerms()`)
        // with the active book's title, author, chapter title, and anchored paragraph names.
        dictationVocabulary: (args = {}) => {
          const ctx = buildBookVocab(getBookVocab?.() || {})
          const noteTerms = Array.isArray(args.extra) ? args.extra : []
          const room = Math.max(0, dictate.VOCABULARY_MAX_TERMS - ctx.explicit.length)
          return dictate.dictationVocabulary({
            ...args,
            title: ctx.title,
            texts: ctx.texts,
            extra: [...noteTerms.slice(0, room), ...ctx.explicit],
          })
        },
        state: local,
        store,
        fetch: (url, init) => fetchImpl(url, { credentials: 'same-origin', ...init }),
        h: ui.h,
        icon: ui.icon,
        audioSessionType: (type) => {
          try { audioMod.audioSessionType?.(type) } catch {}
          if (type === 'playback') emitCapture(false, owner || lastOwner)
        },
        provider: () => dictationProvider,
        guide: { open: () => openSettings?.('plugins', 'dictation') },
        goSettings: (page, id) => openSettings?.(page || 'plugins', id || 'dictation'),
        captureStarted: () => {
          emitCapture(true, owner || lastOwner)
        },
        browserTakeLanded: () => {},
        activeThread: () => null,
        get fileField() {
          if (owner === 'hold') return holdField
          return getField?.() ?? null
        },
        files: {
          edit: (md) => {
            const who = owner || lastOwner
            if (who === 'hold') {
              lastOwner = 'hold'
              owner = null
              holdField.value = ''
              onHoldTranscript(String(md || '').trim())
            } else {
              onSheetTextChange(String(md ?? ''))
            }
            scheduleUpdate()
          },
        },
        get root() {
          return doc?.getElementById('note-sheet-host') || doc?.getElementById('app') || null
        },
        schedule: () => {
          scheduleUpdate({ holdOnly: owner === 'hold' })
        },
        draft: null,
        editorDraft: null,
        readField: () => ({ caret: null }),
        caretPoint: () => null,
        setMarkdown: () => {},
        growDraft: () => {},
        saveDraft: () => {},
        longAgo: () => '',
      }

      service = engineMod.mount(host, {})
      return service
    })().catch((err) => {
      loading = null
      throw err
    })
    return loading
  }

  async function runRefresh() {
    const id = ++revision
    let nextEnabled = dictationEnabled
    try {
      const res = await fetchImpl('/api/plugins', {
        credentials: 'same-origin',
        headers: { accept: 'application/json' },
      })
      if (res.ok) {
        const out = await res.json().catch(() => null)
        if (Array.isArray(out?.plugins)) {
          const row = out.plugins.find((p) => p.id === 'dictation' && p.effective)
            || out.plugins.find((p) => p.id === 'dictation')
          nextEnabled = Boolean(row && row.on && !row.broken)
        }
      } else if (res.status === 404 || res.status === 405) {
        const st = await fetchImpl(DICTATION_STATUS, { credentials: 'same-origin' })
        nextEnabled = st.ok
      }
    } catch {
      // Keep last known state across transient network hiccup
    }
    if (id !== revision || disposed) return backend()

    if (!nextEnabled) {
      const changed = dictationEnabled || dictationProvider !== null
      dictationEnabled = false
      dictationProvider = null
      if (service) {
        service.discardTake()
        service.stopLive()
        service.hush()
        emitCapture(false, owner || lastOwner)
        owner = null
      }
      if (changed) scheduleUpdate()
      return backend()
    }

    let nextProvider = dictationProvider
    try {
      const stRes = await fetchImpl(DICTATION_STATUS, { credentials: 'same-origin' })
      if (id !== revision || disposed) return backend()
      if (stRes.ok) {
        const status = await stRes.json().catch(() => null)
        if (status?.provider) nextProvider = status.provider
      } else if (stRes.status === 404 || stRes.status === 502 || stRes.status === 503) {
        dictationEnabled = false
        dictationProvider = null
        service?.discardTake?.()
        service?.stopLive?.()
        emitCapture(false, owner || lastOwner)
        owner = null
        scheduleUpdate()
        return backend()
      }
    } catch {
      // Keep previous provider if transient error
    }

    try {
      await ensureDictationLoaded()
    } catch {
      if (id !== revision || disposed) return backend()
      dictationEnabled = false
      dictationProvider = null
      scheduleUpdate()
      return backend()
    }
    if (id !== revision || disposed) return backend()

    const changed = !dictationEnabled || dictationProvider !== nextProvider
    dictationEnabled = true
    dictationProvider = nextProvider
    if (changed) scheduleUpdate()
    return backend()
  }

  function refresh() {
    const p = runRefresh().finally(() => {
      if (pendingRefresh === p) pendingRefresh = null
    })
    pendingRefresh = p
    return p
  }

  function backend() {
    const mode = dictationEnabled && service && dictationProvider
      ? service.dictationMode()
      : null
    const resolved = resolveVoiceBackend({
      dictationEnabled: Boolean(dictationEnabled && service && dictationProvider),
      dictationMode: mode,
      serverTranscribeAvailable: Boolean(getServerTranscribeAvailable?.()),
      canRecord: canRecord(),
      hasSpeechRecognition: Boolean(getSpeechCtor()),
    })
    return { ...resolved, provider: dictationEnabled ? dictationProvider : null }
  }

  function isAvailable() {
    return backend().kind !== 'none'
  }

  // ---------------- Minimal Fallback (only when Dictation is off) ----------------

  function releaseFallbackTracks(cur) {
    if (!cur || cur.released) return
    cur.released = true
    if (cur.tick) {
      clearInterval(cur.tick)
      cur.tick = null
    }
    try {
      for (const tr of cur.stream?.getTracks?.() ?? []) tr.stop()
    } catch {}
    cur.stream = null
    emitCapture(false, cur.owner)
  }

  function landFallbackWords(cur, rawWords) {
    const words = String(rawWords || '').trim()
    if (cur.owner === 'hold') {
      if (!words) {
        onHoldNotice({ text: 'No words heard in that recording.', quiet: true })
      } else {
        onHoldTranscript(words)
      }
      return
    }
    if (!words) {
      fbSheetNotice = 'Heard no words.'
      scheduleUpdate()
      return
    }
    const field = getField?.()
    if (field) {
      const next = insertTextAtCursor(field.value, cur.caret, words)
      field.value = next.text
      onSheetTextChange(next.text)
      setTimeout(() => {
        if (!field.isConnected || field.value !== next.text || fb) return
        try {
          field.focus({ preventScroll: true })
          field.setSelectionRange?.(next.caret, next.caret)
        } catch {}
      }, 0)
    } else {
      onSheetTextChange(words)
    }
    scheduleUpdate()
  }

  async function startFallbackServer(who) {
    if (fb) return false
    const media = getMedia()
    const RecCtor = getRecorderCtor()
    if (!media?.getUserMedia || !RecCtor) return false
    const field = who === 'sheet' ? getField?.() : null
    const caret = field ? (field.selectionEnd ?? field.value.length) : null
    const token = ++fbTokenSeq
    const cur = {
      token,
      owner: who,
      mode: 'record',
      phase: 'recording',
      started: Date.now(),
      elapsed: 0,
      caret,
      stream: null,
      recorder: null,
      chunks: [],
      mime: '',
      tick: null,
      abort: null,
      cancelled: false,
      released: false,
      levels: [...DEFAULT_WAVE],
    }
    fb = cur
    lastOwner = who
    if (who === 'sheet') fbSheetNotice = ''
    emitCapture(true, who)
    scheduleUpdate()

    let stream
    try {
      stream = await media.getUserMedia({ audio: true })
    } catch (err) {
      if (fb !== cur || cur.cancelled || cur.token !== token) return false
      fb = null
      releaseFallbackTracks(cur)
      const msg = err?.name === 'NotAllowedError'
        ? 'Microphone permission is needed to record.'
        : `Microphone unavailable${err?.message ? `: ${err.message}` : '.'}`
      if (who === 'hold') onHoldNotice({ text: msg, quiet: false })
      else fbSheetNotice = msg
      scheduleUpdate()
      return false
    }

    if (fb !== cur || cur.cancelled || cur.token !== token) {
      for (const tr of stream.getTracks?.() ?? []) tr.stop()
      return false
    }

    cur.stream = stream
    cur.mime = pickFallbackMime(RecCtor)
    const opts = cur.mime ? { mimeType: cur.mime, audioBitsPerSecond: 32000 } : { audioBitsPerSecond: 32000 }
    const recorder = new RecCtor(stream, opts)
    cur.recorder = recorder
    cur.started = Date.now()
    recorder.addEventListener('dataavailable', (e) => {
      if (e.data && e.data.size > 0) cur.chunks.push(e.data)
    })
    recorder.addEventListener('stop', async () => {
      releaseFallbackTracks(cur)
      if (cur.cancelled || fb !== cur) return
      const blob = new Blob(cur.chunks, { type: recorder.mimeType || cur.mime || 'audio/webm' })
      if (!blob || blob.size < 200) {
        fb = null
        const msg = who === 'hold' ? 'Hold a little longer to speak, or tap to write.' : 'Heard no words.'
        if (who === 'hold') onHoldNotice({ text: msg, quiet: true })
        else fbSheetNotice = msg
        scheduleUpdate()
        return
      }
      cur.phase = 'cleaning'
      scheduleUpdate()
      const controller = typeof AbortController === 'function' ? new AbortController() : null
      cur.abort = () => controller?.abort()
      try {
        const terms = extractFallbackTerms(getBookVocab?.() || {})
        const form = new FormData()
        form.append('audio', blob, 'note.webm')
        form.append('terms', JSON.stringify(terms))
        const res = await fetchImpl('api/transcribe', {
          method: 'POST',
          body: form,
          credentials: 'same-origin',
          signal: controller?.signal,
        })
        if (cur.cancelled || fb !== cur) return
        const data = await res.json().catch(() => ({}))
        fb = null
        if (res.status === 422) {
          landFallbackWords(cur, '')
          return
        }
        if (!res.ok) {
          const msg = data?.error || `Could not transcribe (${res.status}).`
          if (who === 'hold') onHoldNotice({ text: msg, quiet: false })
          else fbSheetNotice = msg
          scheduleUpdate()
          return
        }
        landFallbackWords(cur, data?.text || '')
      } catch (err) {
        if (cur.cancelled || fb !== cur) return
        fb = null
        const msg = `Could not transcribe: ${err?.message || err}`
        if (who === 'hold') onHoldNotice({ text: msg, quiet: false })
        else fbSheetNotice = msg
        scheduleUpdate()
      }
    })

    cur.tick = setInterval(() => {
      if (fb !== cur || cur.phase !== 'recording') return
      cur.elapsed = Date.now() - cur.started
      if (who === 'hold') {
        const t = cur.elapsed / 150
        cur.levels = [0, 1, 2, 3, 4, 5].map((i) => Math.round(7 + Math.abs(Math.sin(t + i * 0.9)) * 12))
      }
      scheduleUpdate({ holdOnly: who === 'hold' })
    }, 120)
    recorder.start(250)
    try { globalThis.navigator?.vibrate?.(40) } catch {}
    scheduleUpdate()
    return true
  }

  function startFallbackBrowser(who) {
    if (fb) return false
    const Recog = getSpeechCtor()
    if (!Recog) return false
    const field = who === 'sheet' ? getField?.() : null
    const caret = field ? (field.selectionEnd ?? field.value.length) : null
    const token = ++fbTokenSeq
    const recogniser = new Recog()
    recogniser.lang = globalThis.navigator?.language || 'en-US'
    recogniser.interimResults = true
    recogniser.continuous = true

    const cur = {
      token,
      owner: who,
      mode: 'browser',
      phase: 'recording',
      started: Date.now(),
      elapsed: 0,
      caret,
      recogniser,
      finals: [],
      interim: '',
      words: '',
      listening: true,
      stopping: false,
      cancelled: false,
      released: false,
      tick: null,
      levels: [...DEFAULT_WAVE],
      onEnded: null,
    }
    fb = cur
    lastOwner = who
    if (who === 'sheet') fbSheetNotice = ''

    const computeWords = () => {
      const tidy = (s) => String(s || '').replace(/\s+/g, ' ').trim()
      const settled = cur.finals.map(tidy).filter(Boolean).join(' ')
      const guess = tidy(cur.interim)
      cur.words = [settled, guess].filter(Boolean).join(' ')
    }

    recogniser.addEventListener('result', (event) => {
      if (fb !== cur || cur.cancelled) return
      let interim = ''
      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const transcript = event.results[i]?.[0]?.transcript || ''
        if (event.results[i]?.isFinal) cur.finals.push(transcript)
        else interim += transcript
      }
      cur.interim = interim
      computeWords()
      scheduleUpdate()
    })

    const finishEnd = () => {
      if (cur.tick) {
        clearInterval(cur.tick)
        cur.tick = null
      }
      cur.listening = false
      emitCapture(false, who)
      if (typeof cur.onEnded === 'function') {
        const cb = cur.onEnded
        cur.onEnded = null
        cb()
      } else {
        scheduleUpdate()
      }
    }

    recogniser.addEventListener('end', finishEnd)
    recogniser.addEventListener('error', (event) => {
      const code = event?.error || ''
      finishEnd()
      if (code === 'aborted' || cur.cancelled || fb !== cur) return
      if (!cur.words) {
        fb = null
        const msg = code === 'not-allowed'
          ? 'Microphone permission is needed to dictate.'
          : 'Browser speech recognition could not hear speech.'
        if (who === 'hold') onHoldNotice({ text: msg, quiet: false })
        else fbSheetNotice = msg
        scheduleUpdate()
      }
    })

    cur.tick = setInterval(() => {
      if (fb !== cur) return
      cur.elapsed = Date.now() - cur.started
      if (who === 'hold') {
        const t = cur.elapsed / 150
        cur.levels = [0, 1, 2, 3, 4, 5].map((i) => Math.round(7 + Math.abs(Math.sin(t + i * 0.9)) * 12))
      }
      scheduleUpdate({ holdOnly: who === 'hold' })
    }, 200)

    emitCapture(true, who)
    try {
      recogniser.start()
      try { globalThis.navigator?.vibrate?.(40) } catch {}
    } catch {
      if (cur.tick) clearInterval(cur.tick)
      fb = null
      emitCapture(false, who)
      const msg = 'Browser speech recognition could not start.'
      if (who === 'hold') onHoldNotice({ text: msg, quiet: false })
      else fbSheetNotice = msg
      scheduleUpdate()
      return false
    }
    scheduleUpdate()
    return true
  }

  function stopFallback({ keep = true } = {}) {
    const cur = fb
    if (!cur) return
    if (!keep) {
      cur.cancelled = true
      cur.abort?.()
      if (cur.mode === 'browser') {
        if (cur.tick) clearInterval(cur.tick)
        try { cur.recogniser?.abort?.() } catch { try { cur.recogniser?.stop?.() } catch {} }
        emitCapture(false, cur.owner)
      } else {
        try {
          if (cur.recorder && cur.recorder.state !== 'inactive') cur.recorder.stop()
        } catch {}
        releaseFallbackTracks(cur)
      }
      fb = null
      scheduleUpdate()
      return
    }

    if (cur.mode === 'record') {
      if (cur.phase !== 'recording') return
      if (!cur.recorder) {
        // Released before getUserMedia resolved
        cur.cancelled = true
        releaseFallbackTracks(cur)
        fb = null
        const msg = cur.owner === 'hold' ? 'Hold a little longer to speak, or tap to write.' : 'Heard no words.'
        if (cur.owner === 'hold') onHoldNotice({ text: msg, quiet: true })
        else fbSheetNotice = msg
        scheduleUpdate()
        return
      }
      cur.phase = 'cleaning'
      try {
        if (cur.recorder.state !== 'inactive') cur.recorder.stop()
      } finally {
        releaseFallbackTracks(cur)
      }
      scheduleUpdate()
      return
    }

    // Browser speech recognition stop & keep
    if (cur.stopping) return
    cur.stopping = true
    if (cur.tick) {
      clearInterval(cur.tick)
      cur.tick = null
    }
    const finalize = () => {
      if (fb !== cur || cur.cancelled) return
      fb = null
      emitCapture(false, cur.owner)
      landFallbackWords(cur, cur.words)
    }
    if (!cur.listening || cur.words) {
      try { cur.recogniser?.stop?.() } catch {}
      finalize()
      return
    }
    const waitTimer = setTimeout(finalize, 380)
    cur.onEnded = () => {
      clearTimeout(waitTimer)
      finalize()
    }
    try { cur.recogniser?.stop?.() } catch {
      clearTimeout(waitTimer)
      finalize()
    }
  }

  // ---------------- Public Operations ----------------

  async function startHold() {
    if (pendingRefresh) {
      await Promise.race([pendingRefresh.catch(() => {}), new Promise((r) => setTimeout(r, 1500))])
    }
    if (disposed) return false
    const active = backend()
    if (active.kind === 'none') return false
    if (active.kind === 'dictation') {
      if (service.takeIn('file')) return false
      owner = 'hold'
      lastOwner = 'hold'
      holdField.value = ''
      holdField.selectionEnd = 0
      service.hush()
      service.pressMic('file')
      scheduleUpdate()
      return Boolean(service.takeIn('file'))
    }
    if (active.kind === 'server') return startFallbackServer('hold')
    if (active.kind === 'browser') return startFallbackBrowser('hold')
    return false
  }

  function stopHold() {
    if (fb && fb.owner === 'hold') {
      stopFallback({ keep: true })
      return
    }
    if (service && owner === 'hold') {
      const take = service.takeIn('file')
      if (!take) {
        emitCapture(false, 'hold')
        owner = null
        scheduleUpdate()
        return
      }
      if (take.phase !== 'recording') return
      if (take.mode === 'record' && !service.recording) {
        // Released while microphone permission / open was still in flight
        service.discardTake()
        emitCapture(false, 'hold')
        owner = null
        onHoldNotice({ text: 'Hold a little longer to speak, or tap to write.', quiet: true })
        scheduleUpdate()
        return
      }
      if (take.mode === 'live' && !String(take.words || '').trim()) {
        service.keepTake()
        emitCapture(false, 'hold')
        owner = null
        onHoldNotice({ text: 'No words heard in that recording.', quiet: true })
        scheduleUpdate()
        return
      }
      service.keepTake()
      scheduleUpdate()
    }
  }

  function cancelHold() {
    if (fb && fb.owner === 'hold') {
      stopFallback({ keep: false })
      return
    }
    if (service && owner === 'hold') {
      service.discardTake()
      service.stopLive()
      emitCapture(false, 'hold')
      owner = null
      scheduleUpdate()
    }
  }

  function activeSheetDictationTake() {
    if (!service) return null
    const take = service.takeIn('file')
    if (!take) return null
    if (owner === 'sheet' || (owner === null && lastOwner === 'sheet')) {
      owner = 'sheet'
      return take
    }
    return null
  }

  function toggleSheetMic() {
    if (fb) {
      if (fb.owner !== 'sheet') return false
      if (fb.phase === 'recording') stopFallback({ keep: true })
      return true
    }
    if (service && owner === 'hold' && service.takeIn('file')) return false
    const existingTake = activeSheetDictationTake()
    if (existingTake) {
      if (existingTake.phase === 'recording') {
        if (existingTake.mode === 'record' && !service.recording) {
          service.discardTake()
          emitCapture(false, 'sheet')
          owner = null
          scheduleUpdate()
        } else {
          service.keepTake()
          scheduleUpdate()
        }
      }
      return true
    }
    const active = backend()
    if (active.kind === 'none') return false
    fbSheetNotice = ''
    if (active.kind === 'dictation') {
      owner = 'sheet'
      lastOwner = 'sheet'
      service.hush()
      service.pressMic('file')
      scheduleUpdate()
      return Boolean(service.takeIn('file'))
    }
    if (active.kind === 'server') {
      startFallbackServer('sheet')
      return true
    }
    if (active.kind === 'browser') {
      return startFallbackBrowser('sheet')
    }
    return false
  }

  function cancelSheetMic() {
    if (fb && fb.owner === 'sheet') {
      stopFallback({ keep: false })
      return true
    }
    if (activeSheetDictationTake()) {
      service.discardTake()
      service.stopLive()
      emitCapture(false, 'sheet')
      owner = null
      scheduleUpdate()
      return true
    }
    return false
  }

  function resetForSheet() {
    fbSheetNotice = ''
    if (fb && fb.owner === 'sheet') stopFallback({ keep: false })
    if (activeSheetDictationTake()) {
      service.discardTake()
      service.stopLive()
      emitCapture(false, 'sheet')
      owner = null
    }
    if (owner !== 'hold') service?.hush?.()
  }

  function hushSheet() {
    if (fbSheetNotice) {
      fbSheetNotice = ''
      scheduleUpdate()
    }
    if (owner !== 'hold') service?.hush?.()
  }

  function sheetPhase() {
    if (fb && fb.owner === 'sheet') return fb.phase
    const take = activeSheetDictationTake()
    if (take) return take.phase
    return 'idle'
  }

  function holdState() {
    if (fb && fb.owner === 'hold') {
      return {
        recording: fb.phase === 'recording',
        transcribing: fb.phase === 'cleaning',
        levels: fb.levels,
        mode: fb.mode,
      }
    }
    if (service && owner === 'hold') {
      const take = service.takeIn('file')
      if (take?.phase === 'recording') {
        return {
          recording: true,
          transcribing: false,
          levels: take.mode === 'record' ? levelsToWaveBars(take.levels) : [...DEFAULT_WAVE],
          mode: take.mode,
        }
      }
      if (take?.phase === 'cleaning') {
        return { recording: false, transcribing: true, levels: [...DEFAULT_WAVE], mode: take.mode }
      }
    }
    return { recording: false, transcribing: false, levels: [...DEFAULT_WAVE], mode: null }
  }

  function sheetTakeSurface() {
    const take = activeSheetDictationTake()
    if (take) return service.takeSurface(take)
    if (fb && fb.owner === 'sheet' && doc) {
      const cleaning = fb.phase === 'cleaning'
      const bodyText = cleaning
        ? 'Transcribing…'
        : fb.mode === 'browser'
          ? (fb.words || (fb.listening ? 'Listening…' : 'Heard nothing'))
          : 'Recording…'
      return makeEl(
        doc,
        'div',
        {
          class: `note-fb-take ${fb.mode} ${fb.phase}`,
          role: 'group',
          'aria-label': cleaning ? 'Transcribing recording' : 'Recording note',
        },
        makeEl(doc, 'span', { class: 'note-fb-clock', text: cleaning ? 'Transcribing' : fmtShortClock(fb.elapsed) }),
        makeEl(doc, 'span', { class: `note-fb-text${fb.mode === 'browser' && fb.words ? ' has-words' : ''}`, text: bodyText }),
        makeEl(
          doc,
          'span',
          { class: 'note-fb-actions' },
          makeEl(doc, 'button', {
            class: 'note-fb-btn cancel',
            type: 'button',
            text: 'Cancel',
            onmousedown: (e) => e.preventDefault(),
            onclick: () => stopFallback({ keep: false }),
          }),
          cleaning
            ? null
            : makeEl(doc, 'button', {
                class: 'note-fb-btn done',
                type: 'button',
                text: 'Done',
                onmousedown: (e) => e.preventDefault(),
                onclick: () => stopFallback({ keep: true }),
              }),
        ),
      )
    }
    return null
  }

  function sheetNoticeNode() {
    if (dictationEnabled && service && owner !== 'hold') {
      return service.takeNoticeLine()
    }
    if (fbSheetNotice && doc) {
      return makeEl(doc, 'div', { class: 'note-fb-notice', role: 'status', text: fbSheetNotice })
    }
    return null
  }

  const onStorage = (event) => {
    if (event.key === 'loam-ui.dictation') scheduleUpdate()
  }
  const onVisibility = () => {
    if (doc?.visibilityState !== 'visible') return
    service?.screen?.shown?.()
    refresh()
  }
  const onPageHide = () => {
    if (fb) stopFallback({ keep: false })
    service?.discardTake?.()
    service?.stopLive?.()
  }

  win?.addEventListener?.('storage', onStorage)
  doc?.addEventListener?.('visibilitychange', onVisibility)
  win?.addEventListener?.('pagehide', onPageHide)

  function dispose() {
    disposed = true
    win?.removeEventListener?.('storage', onStorage)
    doc?.removeEventListener?.('visibilitychange', onVisibility)
    win?.removeEventListener?.('pagehide', onPageHide)
    if (fb) stopFallback({ keep: false })
    service?.discardTake?.()
    service?.stopLive?.()
    service?.dispose?.()
  }

  return {
    refresh,
    backend,
    isAvailable,
    startHold,
    stopHold,
    cancelHold,
    toggleSheetMic,
    cancelSheetMic,
    resetForSheet,
    hushSheet,
    sheetPhase,
    holdState,
    sheetTakeSurface,
    sheetNoticeNode,
    followTake: () => service?.followTake?.(),
    getPreferences: () => (store ? store.dictation : null),
    morph: (parent, children) => {
      if (!parent) return
      const clean = children.filter(Boolean)
      if (ui?.morph) ui.morph(parent, clean)
      else parent.replaceChildren(...clean)
    },
    debugState: () => ({
      ...backend(),
      dictationEnabled,
      dictationLoaded: Boolean(service),
      owner,
      sheetPhase: sheetPhase(),
      hold: holdState(),
      preferences: store ? store.dictation : null,
    }),
    dispose,
  }
}

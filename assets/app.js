/**
 * Loam Reading — Frontend application.
 *
 * Views:
 *   1. library — Cover-forward shelf with Continue band, pure cover grid, Book Sheet
 *   2. listen  — Calm walking player on phone; full-bleed chapter-rail studio on desktop
 *   3. text    — Clean Newsreader serif book reader with inline marks & hand highlighting
 *   4. note    — Editorial book note view matching Mockup Screen 4 + Open in Files bridge
 */

import { AudioBufferManager, BUFFER_BEHIND_S, BUFFER_AHEAD_S, MAX_CONCURRENT_SYNTH } from './buffer.js'
import { PlaybackDiag } from './diag.js'
import { MarkController, isMarkableSentence, resolveTargetSentence, scopeMeta } from './mark.js'
import { createDraftStore, createHoldTapTracker, createNoteVoice, HOLD_DELAY_MS } from './note_voice.js'
import { ContinuousPlayer } from './player.js'

const RATES = [1, 1.2, 1.5, 1.75, 2]
const COLORS = ['rust', 'yellow', 'green', 'blue', 'pink']
const STORAGE_RATE_KEY = 'loam-reading.rate'
const STORAGE_LAST_BOOK_KEY = 'loam-reading.lastBook'
const READING_ENGAGE_SECONDS = 5.0

const DEFAULT_VOICES = [
  { id: 'Zephyr', label: 'Zephyr · Female', gender: 'Female', openai_voice: 'shimmer' },
  { id: 'Puck', label: 'Puck · Male', gender: 'Male', openai_voice: 'echo' },
  { id: 'Charon', label: 'Charon · Male', gender: 'Male', openai_voice: 'onyx' },
  { id: 'Kore', label: 'Kore · Female', gender: 'Female', openai_voice: 'nova' },
  { id: 'Fenrir', label: 'Fenrir · Male', gender: 'Male', openai_voice: 'fable' },
  { id: 'Leda', label: 'Leda · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Orus', label: 'Orus · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Aoede', label: 'Aoede · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Callirrhoe', label: 'Callirrhoe · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Autonoe', label: 'Autonoe · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Enceladus', label: 'Enceladus · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Iapetus', label: 'Iapetus · Male', gender: 'Male', openai_voice: 'ash' },
  { id: 'Umbriel', label: 'Umbriel · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Algieba', label: 'Algieba · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Despina', label: 'Despina · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Erinome', label: 'Erinome · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Algenib', label: 'Algenib · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Rasalgethi', label: 'Rasalgethi · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Laomedeia', label: 'Laomedeia · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Achernar', label: 'Achernar · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Alnilam', label: 'Alnilam · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Schedar', label: 'Schedar · Male', gender: 'Male', openai_voice: 'sage' },
  { id: 'Gacrux', label: 'Gacrux · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Pulcherrima', label: 'Pulcherrima · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Achird', label: 'Achird · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Zubenelgenubi', label: 'Zubenelgenubi · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Vindemiatrix', label: 'Vindemiatrix · Female', gender: 'Female', openai_voice: 'alloy' },
  { id: 'Sadachbia', label: 'Sadachbia · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Sadaltager', label: 'Sadaltager · Male', gender: 'Male', openai_voice: 'alloy' },
  { id: 'Sulafat', label: 'Sulafat · Female', gender: 'Female', openai_voice: 'alloy' },
]

const COVER_PALETTES = [
  ['#7E3F28', '#FBF4EC', '#D8A68C'],
  ['#284B45', '#F0F7F4', '#9CC2B8'],
  ['#4A3C35', '#F8F3ED', '#C9B7A9'],
  ['#334459', '#F1F5FA', '#A7B9CE'],
  ['#5E4534', '#FAF4EE', '#CEB59F'],
  ['#6A383E', '#FBF2F3', '#D4A3A8'],
  ['#3D5140', '#F2F7F2', '#A9C2AD'],
  ['#4D3F57', '#F6F2F9', '#BFB1CA'],
]

// ---------------- Loam Account Theme & Mode Sync ----------------

function updateThemeColorMeta() {
  const meta = document.querySelector('meta[name="theme-color"]')
  if (!meta) return
  try {
    const bg = getComputedStyle(document.documentElement).getPropertyValue('--paper-page').trim()
    if (bg) {
      meta.setAttribute('content', bg)
      return
    }
  } catch {}
  meta.setAttribute('content', document.documentElement.dataset.theme === 'dark' ? '#1A1917' : '#EEEAE3')
}

function applyTheme(mode, look = null) {
  const root = document.documentElement
  if (mode === 'light' || mode === 'dark') {
    root.dataset.theme = mode
  }
  if (look && typeof look === 'string') {
    root.dataset.look = look
    try { globalThis.LoamThemeFonts?.(look) } catch {}
  }
  updateThemeColorMeta()
}

function syncThemeFromLoam() {
  const root = document.documentElement
  const params = new URLSearchParams(location.search)
  const forcedMode = params.get('mode') || params.get('theme')
  const forcedLook = params.get('look')

  // Mirror parent Loam frame theme/look/options when embedded inside Loam
  try {
    const parentRoot = window.parent?.document?.documentElement
    if (parentRoot && parentRoot !== root) {
      const pTheme = parentRoot.dataset?.theme
      const pLook = parentRoot.dataset?.look
      if (!forcedMode && (pTheme === 'light' || pTheme === 'dark')) root.dataset.theme = pTheme
      if (!forcedLook && pLook) root.dataset.look = pLook
      for (const attr of [...parentRoot.attributes]) {
        if (attr.name.startsWith('data-option-')) root.setAttribute(attr.name, attr.value)
      }
    }
  } catch {}

  if (forcedMode === 'light' || forcedMode === 'dark') root.dataset.theme = forcedMode
  if (forcedLook) root.dataset.look = forcedLook

  if (root.dataset.theme !== 'light' && root.dataset.theme !== 'dark') {
    root.dataset.theme = window.matchMedia?.('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'
  }
  if (!root.dataset.look) root.dataset.look = 'latte'
  try { globalThis.LoamThemeFonts?.(root.dataset.look) } catch {}
  updateThemeColorMeta()
}

syncThemeFromLoam()

try {
  const parentRoot = window.parent?.document?.documentElement
  if (parentRoot && parentRoot !== document.documentElement) {
    const obs = new MutationObserver(() => syncThemeFromLoam())
    obs.observe(parentRoot, { attributes: true })
  }
} catch {}

window.matchMedia?.('(prefers-color-scheme: dark)')?.addEventListener?.('change', () => {
  const params = new URLSearchParams(location.search)
  if (!params.get('mode') && !params.get('theme')) syncThemeFromLoam()
})

// Register standalone Reading PWA service worker for Android share_target
if ('serviceWorker' in navigator && location.pathname.startsWith('/x/reading/')) {
  navigator.serviceWorker.register('sw.js', { scope: '/x/reading/' }).catch(() => {})
}

// ---------------- Voice & Rate Preferences ----------------

function activeVoiceMeta(voiceId = state.voice) {
  return state.voices.find((v) => v.id === voiceId) || DEFAULT_VOICES.find((v) => v.id === voiceId) || { id: voiceId || 'Aoede', gender: 'Female', label: `${voiceId || 'Aoede'} · Female` }
}

function savedRate() {
  try {
    const r = Number(localStorage.getItem(STORAGE_RATE_KEY))
    if (RATES.includes(r)) return r
  } catch {}
  return 1.2
}

// ---------------- Helpers ----------------

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag)
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue
    if (k === 'class') el.className = v
    else if (k === 'text') el.textContent = String(v)
    else if (k === 'value') el.value = String(v)
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v)
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v)
    else el.setAttribute(k, v === true ? '' : String(v))
  }
  for (const ch of children.flat()) {
    if (ch == null || ch === false) continue
    el.appendChild(typeof ch === 'string' || typeof ch === 'number' ? document.createTextNode(String(ch)) : ch)
  }
  return el
}

function bookTitle(b) {
  return b?.clean_title || b?.display_title || b?.title || 'Untitled'
}

function bookSubtitle(b) {
  return b?.subtitle || ''
}

function bookAuthor(b) {
  return b?.display_author || b?.author || ''
}

function statusLabelOf(status) {
  return { reading: 'Reading', want_to_read: 'Want to read', finished: 'Finished' }[status] || 'Want to read'
}

function fmtClock(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00'
  const s = Math.floor(seconds)
  const hrs = Math.floor(s / 3600)
  const mins = Math.floor((s % 3600) / 60)
  const secs = String(s % 60).padStart(2, '0')
  return hrs > 0 ? `${hrs}:${String(mins).padStart(2, '0')}:${secs}` : `${mins}:${secs}`
}

function fmtDurationBrief(seconds) {
  if (!Number.isFinite(seconds) || seconds <= 0) return ''
  const mins = Math.round(seconds / 60)
  if (mins < 60) return `${Math.max(1, mins)}m`
  const hrs = Math.floor(mins / 60)
  const rem = mins % 60
  return rem ? `${hrs}h ${rem}m` : `${hrs}h`
}

function fmtLocalTag(iso) {
  if (!iso) return ''
  try {
    const d = new Date(iso)
    const day = d.toLocaleDateString(undefined, { weekday: 'short' })
    const time = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit', hour12: false }).replace(/^0/, '')
    return `${day} · ${time}`
  } catch {
    return ''
  }
}

function fmtPausedDuration(iso) {
  if (!iso) return ''
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return ''
    const secs = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000))
    if (secs < 60) return 'just now'
    const mins = Math.floor(secs / 60)
    if (mins < 60) return `for ${mins} min`
    const hrs = Math.floor(mins / 60)
    if (hrs < 48) return `for ${hrs} ${hrs === 1 ? 'hour' : 'hours'}`
    return `since ${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}`
  } catch {
    return ''
  }
}

function fmtSyncedAgo(iso) {
  if (!iso) return ''
  try {
    const d = new Date(iso)
    if (Number.isNaN(d.getTime())) return ''
    const secs = Math.max(0, Math.floor((Date.now() - d.getTime()) / 1000))
    if (secs < 60) return 'synced just now'
    const mins = Math.floor(secs / 60)
    if (mins < 60) return `synced ${mins} min ago`
    const hrs = Math.floor(mins / 60)
    if (hrs < 24) return `synced ${hrs}h ago`
    return `synced ${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}`
  } catch {
    return ''
  }
}

function rmStateOf(b) {
  const rm = b?.remarkable || {}
  if (['preparing', 'sending', 'removing', 'failed'].includes(rm.state)) return rm.state
  if (rm.state === 'in_finished' || (rm.on_remarkable && rm.in_finished)) return 'in_finished'
  if (rm.state === 'synced' || rm.on_remarkable) return 'synced'
  return 'none'
}

function isOnRemarkableFilter(b) {
  return rmStateOf(b) !== 'none'
}

const RM_SHORT = { paper_pro: 'Paper Pro', move: 'Move', rm2: 'reMarkable 2' }
const RM_BUSY = ['preparing', 'sending', 'removing']

/** The owner's tablets, plus any other tablet still holding this book. */
function rmTabletsFor(b) {
  const st = state.remarkableStatus || {}
  const mine = Array.isArray(st.devices) && st.devices.length
    ? st.devices.map((d) => ({ id: d.id, short: d.short_name || RM_SHORT[d.id] || 'reMarkable' }))
    : [{ id: st.device_model || 'paper_pro', short: RM_SHORT[st.device_model] || 'reMarkable' }]
  const copies = b?.remarkable?.copies || {}
  for (const id of Object.keys(copies)) {
    if (!mine.some((d) => d.id === id) && rmStateOf({ remarkable: copies[id] }) !== 'none') {
      mine.push({ id, short: RM_SHORT[id] || 'reMarkable' })
    }
  }
  return mine.map((d) => {
    const copy = copies[d.id] || {}
    return { ...d, copy, st: rmStateOf({ remarkable: copy }), many: mine.length > 1, label: mine.length > 1 ? d.short : 'reMarkable' }
  })
}

function rmErrorText(copy) {
  return copy.error || "Couldn't prepare this book"
}

/** What to say about a book's copies on a card or a cover: one line per thing worth saying. */
function rmStateLines(b, { surface = 'card' } = {}) {
  const tablets = rmTabletsFor(b)
  const tile = surface === 'tile'
  const lines = []
  for (const t of tablets) {
    const to = t.many ? t.short : 'your reMarkable'
    if (t.st === 'preparing') lines.push({ state: t.st, tone: 'working', busy: true, text: tile ? 'Preparing…' : `Preparing for ${to}…` })
    if (t.st === 'sending') lines.push({ state: t.st, tone: 'working', busy: true, text: tile ? 'Sending…' : `Sending to ${to}…` })
    if (t.st === 'removing') lines.push({ state: t.st, tone: 'working', busy: true, text: tile ? 'Removing…' : `Removing from ${to}…` })
  }
  for (const t of tablets.filter((x) => x.st === 'failed')) {
    const plain = rmErrorText(t.copy)
    lines.push({
      state: 'failed',
      tone: 'failed',
      device: t.id,
      text: tile ? (plain.length > 22 ? "Couldn't send" : plain) : (t.many ? `${t.short}: ${plain}` : plain),
    })
  }
  const on = tablets.filter((t) => t.st === 'synced' || t.st === 'in_finished')
  if (on.length) {
    const finished = on.every((t) => t.st === 'in_finished')
    const where = !on[0].many
      ? (tile ? 'reMarkable' : 'your reMarkable')
      : (on.length === 2 && tablets.length === 2 ? 'both tablets' : on.map((t) => t.short).join(' and '))
    const synced = fmtSyncedAgo(on.map((t) => t.copy.last_synced_at || '').sort().pop())
    lines.push({
      state: finished ? 'in_finished' : 'synced',
      tone: 'on-device',
      text: finished
        ? (tile ? `Finished · ${on[0].many ? where : 'rM'}` : `In Finished on ${where}`)
        : (tile || !synced ? `On ${where}` : `On ${where} · ${synced}`),
    })
  }
  return lines
}

/** A tablet's own row in the book sheet. */
function rmTabletLine(t) {
  if (t.st === 'preparing') return 'Setting the pages…'
  if (t.st === 'sending') return 'Sending…'
  if (t.st === 'removing') return 'Removing…'
  if (t.st === 'failed') return rmErrorText(t.copy)
  if (t.st === 'none') {
    if (state.remarkableStatus?.paired === false) return 'Not paired yet'
    return t.copy.removed_from_remarkable ? 'Deleted on the tablet' : 'Not sent'
  }
  const page = t.copy.fallback_page
    ? `Pick up at p. ${t.copy.fallback_page}`
    : (t.copy.tablet_page ? `At p. ${t.copy.tablet_page}` : null)
  const synced = fmtSyncedAgo(t.copy.last_synced_at)
  return [t.st === 'in_finished' ? 'In Finished' : page, synced].filter(Boolean).join(' · ') || 'On the tablet'
}

/** Page numbers differ between tablets, so a mark names its own once a book has been on two. */
function rmMarkLabel(m) {
  const seen = new Set(Object.entries(state.book?.remarkable?.copies || {}).filter(([, c]) => c.remarkable_doc_id).map(([id]) => id))
  for (const x of state.book?.marks || state.marks || []) if (x.source === 'remarkable' && x.device) seen.add(x.device)
  const short = RM_SHORT[m.device]
  if (seen.size < 2 || !short) return 'reMarkable'
  return short.startsWith('reMarkable') ? short : `reMarkable ${short}`
}

/** Where the owner is: the tablet's page while it is ahead of the last time they listened here. */
function readingPlace(b) {
  const rp = b?.remarkable_place
  if (rp?.progress_pct != null && b.remarkable?.on_remarkable) return { ...rp, onTablet: true }
  return b?.place || {}
}

function withTabletState(b, device, patch) {
  const rm = b.remarkable || {}
  const copy = { ...(rm.copies?.[device] || {}), error: null, error_stage: null, error_detail: null, ...patch }
  return { ...b, remarkable: { ...rm, state: patch.state, copies: { ...(rm.copies || {}), [device]: copy } } }
}

function sanitizeEngineReason(reason, detail) {
  const raw = String(reason || '').trim()
  if (!raw) return { plain: 'Phone listening keeps working.', detail: detail || '' }
  // Never surface compiler traces or multi-line stack dumps on the main banner
  if (raw.includes('\n') || /typst compile|traceback|error:\s*expected/i.test(raw)) {
    return {
      plain: 'Sync hit a problem. Phone listening keeps working.',
      detail: detail || raw,
    }
  }
  return { plain: raw, detail: detail || '' }
}

function inkImageUrl(ink) {
  if (!ink) return null
  const raw = String(ink).trim()
  if (/^(?:https?:|data:|blob:|api\/ink\/)/i.test(raw)) return raw
  const cleaned = raw.replace(/^\/+/, '')
  return `api/ink/${cleaned.split('/').map(encodeURIComponent).join('/')}`
}

function hashString(str) {
  let hval = 2166136261
  const s = String(str || 'book')
  for (let i = 0; i < s.length; i += 1) {
    hval ^= s.charCodeAt(i)
    hval = Math.imul(hval, 16777619)
  }
  return hval >>> 0
}

function titleCaseIfAllCaps(s) {
  const letters = s.replace(/[^A-Za-z]/g, '')
  if (letters.length >= 2 && letters === letters.toUpperCase()) {
    return s.toLowerCase().replace(/\b([a-z])/g, (_, c) => c.toUpperCase())
  }
  return s
}

function shortChapterLabel(ch, chIdx = 0) {
  const raw = String(ch?.title || '').replace(/\s+/g, ' ').trim()
  if (!raw) return `Ch. ${chIdx + 1}`

  const mChapter = raw.match(/^(?:chapter|ch\.?)\s+([0-9]+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten)\b/i)
  if (mChapter) {
    const num = mChapter[1].length <= 4 && /^[ivxlcdm]+$/i.test(mChapter[1]) ? mChapter[1].toUpperCase() : titleCaseIfAllCaps(mChapter[1])
    return `Ch. ${num}`
  }
  const mNamedNum = raw.match(/^(rule|part|section|book|act|lesson|step|letter|essay|law|habit|principle|appendix)\s+([0-9]+|[ivxlcdm]+|[A-Z])\b/i)
  if (mNamedNum) {
    const word = mNamedNum[1][0].toUpperCase() + mNamedNum[1].slice(1).toLowerCase()
    const num = /^[ivxlcdm]+$/i.test(mNamedNum[2]) && mNamedNum[2].length <= 4 ? mNamedNum[2].toUpperCase() : mNamedNum[2]
    return `${word} ${num}`
  }
  const mNamed = raw.match(/^(foreword|preface|prologue|overture|introduction|intro|epilogue|coda|afterword|conclusion|acknowledgements|acknowledgments|endnotes|notes|bibliography|copyright|contents|dedication|author[’']s note)\b/i)
  if (mNamed) {
    const w = mNamed[1]
    if (/^acknowledg/i.test(w)) return 'Acknowledgements'
    if (/^intro/i.test(w)) return 'Intro'
    return titleCaseIfAllCaps(w[0].toUpperCase() + w.slice(1))
  }

  let head = raw.split(/\s*(?:\/|:|\||—|–|\s-\s)\s*/)[0].trim() || raw
  head = titleCaseIfAllCaps(head)
  if (head.length <= 22) return head
  const words = head.split(' ')
  let acc = ''
  for (const w of words) {
    const cand = acc ? `${acc} ${w}` : w
    if (cand.length > 20 && acc) break
    acc = cand
  }
  return acc.length < head.length ? `${acc}…` : acc
}

function chapterOpeningKicker(ch, chIdx) {
  const title = String(ch?.title || '').trim()
  if (/^(?:foreword|preface|prologue|overture|introduction|afterword|epilogue|coda|a note from|author[’']s note)/i.test(title)) {
    return 'Opening'
  }
  if (/^(?:rule|part|chapter|section|lesson|habit|principle|appendix)\b/i.test(title)) {
    return shortChapterLabel(ch, chIdx)
  }
  // Count non-frontmatter ordinal for clean "Chapter N" / "Section N" kicker
  const nonFm = state.chapters.filter((c) => !c.is_front_matter)
  const ord = nonFm.findIndex((c) => c.index === chIdx)
  if (ord >= 0) return `Section ${ord + 1}`
  return `Section ${chIdx + 1}`
}

async function apiJson(method, path, body = undefined) {
  const opts = { method, credentials: 'same-origin', headers: {} }
  if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json'
    opts.body = JSON.stringify(body)
  }
  const res = await fetch(path, opts)
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const err = new Error(data?.error || `HTTP ${res.status}`)
    err.status = res.status
    if (data?.code) err.code = data.code
    err.data = data
    throw err
  }
  return data
}

let chimeCtx = null
function playMarkChime(level) {
  const count = level === 'undo' ? 1 : Number(level) || 1
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext
    if (!Ctx) return
    chimeCtx ??= new Ctx()
    if (chimeCtx.state === 'suspended') chimeCtx.resume().catch(() => {})
    const now = chimeCtx.currentTime
    const baseHz = level === 'undo' ? 420 : 620
    for (let i = 0; i < count; i += 1) {
      const t = now + i * 0.085
      const osc = chimeCtx.createOscillator()
      const gain = chimeCtx.createGain()
      osc.type = 'sine'
      osc.frequency.value = baseHz + i * 95
      gain.gain.setValueAtTime(0.0001, t)
      gain.gain.exponentialRampToValueAtTime(0.045, t + 0.012)
      gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.068)
      osc.connect(gain)
      gain.connect(chimeCtx.destination)
      osc.start(t)
      osc.stop(t + 0.072)
    }
  } catch {}
}

function formatNoteCount(spokenCount, typedCount = 0) {
  const n = Number(spokenCount) || 0
  if (!n) return null
  if (Number(typedCount) > 0) return `${n} ${n === 1 ? 'note' : 'notes'}`
  return `${n} spoken`
}

function loamSettingsHref(page = 'api-keys', provider = null) {
  const qs = new URLSearchParams({ modal: 'settings' })
  if (page && page !== 'root') qs.set('section', page)
  if (provider) qs.set('provider', provider)
  return `/?${qs.toString()}`
}

function openLoamSettings(page = 'api-keys', provider = null) {
  if (window.parent && window.parent !== window) {
    window.parent.postMessage({ reading: 'settings', page, provider }, location.origin)
  } else {
    location.assign(loamSettingsHref(page, provider))
  }
}

function renderApiKeysLink(label = 'Open API keys in Settings', className = 'settings-link') {
  return h('a', {
    class: className,
    href: loamSettingsHref('api-keys', null),
    'data-action': 'open-api-keys',
    onclick: (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return
      if (window.parent && window.parent !== window) {
        e.preventDefault()
        openLoamSettings('api-keys', null)
      }
    },
  }, h('span', { text: label }), ICONS.external(12))
}

function libraryFolderPath() {
  return (state.libraryFolder?.path || 'Books').replace(/\/+$/, '')
}

function formatFolderCrumb(notePath = '') {
  const raw = String(notePath || '')
  const slash = raw.lastIndexOf('/')
  const dir = slash > 0 ? raw.slice(0, slash) : libraryFolderPath()
  return dir.split('/').filter(Boolean).join(' / ')
}

function isSpeechMissing() {
  return Boolean(state.speechLoaded && state.speech?.available === false)
}

function validateFolderInput(raw) {
  const cleaned = String(raw ?? '').trim().replace(/\\/g, '/')
  if (!cleaned) return { ok: false, error: 'Enter a folder path inside your vault (for example, Books).' }
  if (/[\x00-\x1f\x7f]/.test(cleaned)) return { ok: false, error: 'Folder path contains unsupported characters.' }
  if (cleaned.startsWith('/') || cleaned.startsWith('~') || /^[A-Za-z]:/.test(cleaned)) {
    return { ok: false, error: 'Choose a folder inside your vault (for example, Books or Library/Books).' }
  }
  const parts = cleaned.split('/').map((s) => s.trim()).filter(Boolean)
  if (!parts.length) return { ok: false, error: 'Choose a subfolder inside your vault.' }
  if (parts.some((s) => s === '.' || s === '..')) {
    return { ok: false, error: "Folder path cannot contain '.' or '..'." }
  }
  const norm = parts.join('/')
  const low = norm.toLowerCase()
  if (parts.includes('.git') || parts[0] === '15_CONVERSATIONS' || low === '99_system/loam' || low.startsWith('99_system/loam/')) {
    return { ok: false, error: 'That system folder cannot be used as your library folder.' }
  }
  return { ok: true, path: norm }
}

// Track loaded/failed covers in memory so re-renders never flicker or show grey tiles
const loadedCovers = new Set()
const failedCovers = new Set()
// Cache lazy-loaded TOCs per book so expanding Contents again is instant
const bookContentsCache = new Map()
let rmPollTimer = null

// ---------------- Application State ----------------

const state = {
  view: 'library', // 'library' | 'listen' | 'text' | 'note'
  statusTab: 'all', // 'all' | 'reading' | 'want_to_read' | 'finished' | 'on_remarkable'
  search: '',
  books: [],
  loadingLibrary: true,
  dragOver: false,
  cardMenuBookId: null, // open ⋯ popover on a library card

  // Book Sheet (opened instantly from Library or topbar Info button; Contents load lazily on click)
  bookSheet: null, // { bookId, summary, contents, contentsOpen, contentsLoading, contentsError, statusMenuOpen }

  // Voice Settings Sheet (server-saved narration voice + live book samples)
  voice: 'Aoede',
  speech: { available: true, provider: 'google', tts_model: '' },
  speechLoaded: false,
  transcribe: { available: false, provider: 'none' },
  voices: DEFAULT_VOICES,
  voiceSheet: null, // { loading, filter, samplePreview, playingVoice, loadingVoice, savingVoice, savedVoice, error }

  // Library folder setting & picker sheet
  libraryFolder: { path: 'Books', exists: false, configured: false, from_env: false, source: 'default', book_count: 0 },
  folderSheet: null, // { loading, saving, rescanning, input, folders, error }

  // Active book
  book: null,
  chapters: [],
  units: [],
  totalUnits: 0,
  marks: [],
  noteData: null,

  // Listening playback
  unitIndex: 0,
  unitMeta: null,
  currentTime: 0,
  playing: false,
  preparingUnit: false,
  bufferingLate: false,
  waitingForNetwork: false,
  playbackError: '',
  rate: savedRate(),
  bufferStats: null,
  markToast: null,
  chapterDrawerOpen: false,
  drive: (() => { try { return localStorage.getItem('commonplace.drive') === '1' } catch { return false } })(),
  jumpSheet: null, // { openCh: Set<number>, showFm: bool, pick: { unitIndex, title, chapterIdx, quote } | null }
  jumpBack: null, // { unitIndex, time, label }

  // Playback engagement tracking (#6: don't flip to Reading on open)
  sessionPlayedS: 0,
  lastTickAudioTime: null,
  engagedInBook: false,
  placeDirty: false,
  scrubbing: false,

  // Hold to speak & Note sheet
  recording: false,
  transcribing: false,
  waveLevels: [9, 15, 11, 18, 8, 14],
  recordAnchorSentId: null,
  recordAnchor: null,
  resumeAfterRecord: false,
  resumeAfterSheetMic: false,
  noteSheet: null, // { mode: 'new'|'edit', fromPlayer, bookId, markId, sentId, quote, unitText, chapterTitle, text, restoredDraft, quoteExpanded, saving, error, dictated, typed }
  noteToast: null, // { markId, text, quote, sentId, input }

  // Text view
  textChapterIndex: 0,
  textChapterData: null,
  selectedSentId: null,
  selectedColor: 'rust',
  marginModal: null, // { mark, draft }
  editingMarkId: null,
  editingMarkDraft: '',

  // reMarkable sync status & plugin presence (from /api/books and /api/status)
  remarkableStatus: null,
  remarkableAvailable: false,

  // Heard-sentence tracking (figure-safe Mark + 1s grace window)
  lastHeardSentId: null,
  prevUnitHeardSentId: null,

  // Flash banner
  flash: '',
}

let flashTimer = null
function showFlash(msg, ms = 3200) {
  state.flash = msg
  clearTimeout(flashTimer)
  flashTimer = setTimeout(() => {
    state.flash = ''
    render()
  }, ms)
  render()
}

// Single persistent DOM <audio> element reused across units for Android lock-screen focus
const audioEl = document.getElementById('book-audio') || new Audio()
audioEl.preload = 'auto'
const keepaliveEl = document.getElementById('book-keepalive') || new Audio()
keepaliveEl.preload = 'auto'
keepaliveEl.loop = true

// Dedicated sample <audio> element so voice auditioning never fights the book player
const sampleAudioEl = new Audio()
sampleAudioEl.preload = 'auto'
let sampleTicket = 0

let lastMediaMetaKey = ''
let lastPosUpdateAt = 0
let pendingRenderOnVisible = false
let lastServerPrefetchKey = ''
let lastServerPrefetchAt = 0

function restoreMediaSessionAfterSample() {
  const ms = navigator.mediaSession
  if (!ms) return
  if (state.book) {
    lastMediaMetaKey = ''
    registerMediaSessionHandlers()
    updateMediaSessionMetadata()
    updateMediaSessionPosition(true)
    try { ms.playbackState = state.playing ? 'playing' : 'paused' } catch {}
  } else {
    lastMediaMetaKey = ''
    try { ms.metadata = null } catch {}
    try { ms.playbackState = 'none' } catch {}
  }
}

function stopVoiceSample({ redraw = true } = {}) {
  sampleTicket += 1
  try { sampleAudioEl.pause() } catch {}
  sampleAudioEl.removeAttribute('src')
  try { sampleAudioEl.load() } catch {}
  if (state.voiceSheet) {
    state.voiceSheet.playingVoice = null
    state.voiceSheet.loadingVoice = null
  }
  restoreMediaSessionAfterSample()
  if (redraw) render()
}

sampleAudioEl.addEventListener('ended', () => {
  stopVoiceSample({ redraw: true })
})

sampleAudioEl.addEventListener('error', () => {
  if (!sampleAudioEl.getAttribute('src')) return
  const failedVoice = state.voiceSheet?.playingVoice || state.voiceSheet?.loadingVoice
  stopVoiceSample({ redraw: false })
  if (state.voiceSheet && failedVoice) {
    state.voiceSheet.error = `Couldn’t play ${failedVoice}’s sample. Try again.`
  }
  render()
})

function applyPlaybackRate() {
  audioEl.preservesPitch = true
  audioEl.mozPreservesPitch = true
  audioEl.webkitPreservesPitch = true
  audioEl.defaultPlaybackRate = state.rate
  audioEl.playbackRate = state.rate
}

applyPlaybackRate()

/** @type {AudioBufferManager | null} */
let bufferMgr = null
/** @type {MarkController | null} */
let markCtrl = null
let savePlaceTimer = null
let lastScrolledUnitIndex = -1

const diag = new PlaybackDiag({
  endpoint: 'api/diag',
  getContext: () => ({
    book_id: state.book?.id || null,
    unit_index: state.unitIndex,
    unit_id: state.units[state.unitIndex]?.id || null,
    chapter_index: state.units[state.unitIndex]?.chapter_index ?? null,
    playing: state.playing,
    rate: state.rate,
    buf_ahead_s: state.bufferStats?.aheadReadyS ?? null,
    buf_behind_s: state.bufferStats?.behindReadyS ?? null,
  }),
})

function triggerServerPrefetch(fromIndex = state.unitIndex) {
  if (!state.book || !state.units.length) return
  const idx = Math.max(0, Math.min(state.units.length - 1, fromIndex))
  const key = `${state.book.id}:${idx}:${state.voice}`
  const now = Date.now()
  if (key === lastServerPrefetchKey && now - lastServerPrefetchAt < 3000) return
  lastServerPrefetchKey = key
  lastServerPrefetchAt = now
  apiJson('POST', `api/books/${encodeURIComponent(state.book.id)}/prefetch`, {
    from_unit_index: idx,
    voice: state.voice,
    ahead_s: BUFFER_AHEAD_S,
  }).catch(() => {})
}

function recordPreviousUnitHeard(prevUnitIndex) {
  const prevUnit = state.units[prevUnitIndex]
  if (!prevUnit) {
    state.prevUnitHeardSentId = null
    return
  }
  if (prevUnit.kind === 'figure' || prevUnit.kind === 'table') {
    state.prevUnitHeardSentId = null
    return
  }
  const prevMeta = bufferMgr?.getReady(prevUnitIndex)?.meta
  const sents = prevMeta?.sentences?.length ? prevMeta.sentences : (prevUnit.sentences || [])
  let lastMarkable = null
  for (let i = sents.length - 1; i >= 0; i -= 1) {
    if (isMarkableSentence(sents[i], prevUnit.kind)) {
      lastMarkable = sents[i].id
      break
    }
  }
  state.prevUnitHeardSentId = lastMarkable
  if (lastMarkable) state.lastHeardSentId = lastMarkable
}

const forcedPlayerMode = (() => {
  try {
    const m = new URLSearchParams(location.search).get('mse')
    if (m === '0' || m === 'false') return 'element'
    if (m === '1' || m === 'true') return 'mse'
  } catch {}
  return null
})()

const player = new ContinuousPlayer({
  audioEl,
  keepaliveEl,
  comfortUrl: 'api/audio/comfort.mp3',
  forceMode: forcedPlayerMode,
  getUnits: () => state.units,
  getBuffer: () => bufferMgr,
  getRate: () => state.rate,
  onDiag: (ev, extra, opts) => diag.log(ev, extra, opts),
  onStateChange: (next) => {
    const prevPlaying = state.playing
    const prevErr = state.playbackError
    const prevWait = state.waitingForNetwork
    const prevBufLate = state.bufferingLate
    const prevPrep = state.preparingUnit
    const prevIdx = state.unitIndex

    state.unitIndex = next.unitIndex
    state.unitMeta = next.unitMeta
    state.currentTime = next.currentTime
    state.playing = next.playing
    state.preparingUnit = next.preparingUnit
    state.bufferingLate = next.bufferingLate
    state.waitingForNetwork = next.waitingForNetwork
    state.playbackError = next.playbackError
    if (!next.playing) state.lastTickAudioTime = null

    if (navigator.mediaSession && state.book) {
      try {
        navigator.mediaSession.playbackState = next.playing ? 'playing' : 'paused'
      } catch {}
    }
    if (
      prevWait !== next.waitingForNetwork ||
      prevBufLate !== next.bufferingLate ||
      prevIdx !== next.unitIndex
    ) {
      updateMediaSessionMetadata()
    }
    if (prevPlaying !== next.playing || prevIdx !== next.unitIndex) {
      updateMediaSessionPosition(true)
    }
    if (
      prevPlaying !== next.playing ||
      prevErr !== next.playbackError ||
      prevWait !== next.waitingForNetwork ||
      prevBufLate !== next.bufferingLate ||
      prevPrep !== next.preparingUnit ||
      prevIdx !== next.unitIndex
    ) {
      render()
    }
  },
  onUnitAdvance: (prevIndex, nextIndex, nextMeta, { fromAuto } = {}) => {
    if (fromAuto) {
      if (!state.engagedInBook && state.sessionPlayedS >= 1.5) {
        state.engagedInBook = true
        scheduleSavePlace(true, { promoteReading: true })
      }
      // Look at the immediately preceding unit for the 1s grace window
      recordPreviousUnitHeard(nextIndex > 0 ? nextIndex - 1 : prevIndex)
    } else {
      state.prevUnitHeardSentId = null
    }
    state.unitIndex = nextIndex
    state.unitMeta = nextMeta
    state.currentTime = player.localTime
    state.lastTickAudioTime = state.currentTime
    bufferMgr?.setCurrentIndex(nextIndex)
    updateMediaSessionMetadata()
    updateMediaSessionPosition(true)
    if (shouldPersistPlace()) scheduleSavePlace()
    render()
  },
  onTimeTick: (unitIdx, localTime) => {
    const curUnit = state.units[unitIdx]
    if (!curUnit) return
    state.currentTime = localTime

    if (state.playing && !audioEl.paused) {
      if (state.lastTickAudioTime !== null) {
        const dt = localTime - state.lastTickAudioTime
        if (dt > 0 && dt <= 2.5) {
          state.sessionPlayedS += dt
          state.placeDirty = true
        }
      }
      state.lastTickAudioTime = localTime

      // #6: Promote Want to read -> Reading only once audio has genuinely played for a bit!
      if (!state.engagedInBook && state.sessionPlayedS >= READING_ENGAGE_SECONDS) {
        state.engagedInBook = true
        scheduleSavePlace(true, { promoteReading: true })
      }

      if (curUnit.kind !== 'figure' && curUnit.kind !== 'table') {
        const sents = currentSentences()
        const activeSent = sents[activeSentenceIndex()]
        if (isMarkableSentence(activeSent, curUnit.kind) && localTime - (activeSent.start_s || 0) >= 0.2) {
          state.lastHeardSentId = activeSent.id
        }
      }
    }
    updateMediaSessionPosition(false)
    if (state.view === 'listen' && !document.hidden) updateListenLiveHighlights()
  },
  onBookEnded: () => {
    state.playing = false
    state.lastTickAudioTime = null
    bufferMgr?.setPrefetchEnabled(false)
    if (navigator.mediaSession) navigator.mediaSession.playbackState = 'paused'
    if (shouldPersistPlace()) scheduleSavePlace(true)
    render()
  },
})

// Draft persistence for unsaved typed notes (one pending draft per book)
const noteDrafts = createDraftStore((() => {
  try { return localStorage } catch { return null }
})())

// ---------------- Media Session API ----------------

function updateMediaSessionMetadata() {
  const ms = navigator.mediaSession
  if (!ms || !state.book) return
  const unit = state.units[state.unitIndex]
  const ch = state.chapters[unit?.chapter_index ?? 0]
  const chLabel = ch?.title || `Ch. ${(unit?.chapter_index ?? 0) + 1}`
  let artist = `${chLabel} · ${bookAuthor(state.book) || 'Loam'}`
  if (state.waitingForNetwork) {
    artist = `Paused · waiting for connection · ${chLabel}`
  } else if (state.bufferingLate) {
    artist = `Buffering… · ${chLabel}`
  }
  const title = bookTitle(state.book)
  const key = `${state.book.id}|${title}|${artist}`
  if (key === lastMediaMetaKey) return
  lastMediaMetaKey = key
  try {
    if (typeof MediaMetadata === 'function') {
      const coverAbs = new URL(state.book.cover_url, location.href).href
      ms.metadata = new MediaMetadata({
        title,
        artist,
        album: 'Commonplace',
        artwork: [
          { src: coverAbs, sizes: '240x360', type: 'image/webp' },
          { src: new URL('icon.svg', location.href).href, sizes: '64x64', type: 'image/svg+xml' },
        ],
      })
    }
  } catch {}
}

function updateMediaSessionPosition(force = false) {
  const ms = navigator.mediaSession
  if (!ms || typeof ms.setPositionState !== 'function') return
  const now = Date.now()
  if (!force && now - lastPosUpdateAt < 500) return
  const dur = player.currentDuration()
  if (!Number.isFinite(dur) || dur <= 0) return
  const pos = Math.max(0, Math.min(dur, state.currentTime || 0))
  lastPosUpdateAt = now
  try {
    ms.setPositionState({
      duration: dur,
      playbackRate: state.rate,
      position: pos,
    })
  } catch {}
}

function seekInCurrentUnit(targetLocalS, { persist = true } = {}) {
  const clamped = Math.max(0, Number(targetLocalS) || 0)
  if (persist) {
    state.placeDirty = true
    clearRemarkableBannerLocal()
  }
  const ok = player.seekLocal(clamped)
  if (!ok) {
    loadUnit(state.unitIndex, { autoplay: state.playing, seekTime: clamped, savePlace: persist })
    return false
  }
  state.currentTime = player.localTime
  state.lastTickAudioTime = state.currentTime
  updateMediaSessionPosition(true)
  if (persist && shouldPersistPlace()) scheduleSavePlace()
  render()
  return true
}

function registerMediaSessionHandlers() {
  const ms = navigator.mediaSession
  if (!ms || typeof ms.setActionHandler !== 'function') return
  const handlers = {
    play: () => startPlayback(),
    pause: () => pausePlayback(),
    stop: () => pausePlayback(),
    previoustrack: () => prevSentence(),
    seekbackward: () => prevSentence(),
    seekforward: () => nextSentence(),
    seekto: (details) => {
      if (typeof details?.seekTime === 'number' && Number.isFinite(details.seekTime)) {
        seekInCurrentUnit(details.seekTime)
      }
    },
    nexttrack: () => triggerMark({ via: 'mediaSession' }),
  }
  for (const [action, fn] of Object.entries(handlers)) {
    try { ms.setActionHandler(action, fn) } catch {}
  }
}

// ---------------- Audio Playback & Buffer Engine ----------------

function currentSentences() {
  const u = state.units[state.unitIndex]
  if (state.unitMeta?.sentences?.length && (!u || state.unitMeta.unit_id === u.id)) {
    return state.unitMeta.sentences
  }
  if (!u?.sentences?.length) return []
  let t = 0
  return u.sentences.map((s) => {
    const dur = Number(s.est_s) || 3
    const row = { id: s.id, para_id: s.para_id, start_s: t, end_s: t + dur, text: s.text }
    t += dur
    return row
  })
}

function activeSentenceIndex() {
  const sents = currentSentences()
  if (!sents.length) return 0
  const ct = state.currentTime
  let idx = 0
  for (let i = 0; i < sents.length; i += 1) {
    if (ct >= sents[i].start_s - 0.04) idx = i
    else break
  }
  return idx
}

function shouldPersistPlace() {
  if (!state.book) return false
  return state.book.status === 'reading' || state.engagedInBook
}

function hasUnsavedPlace() {
  return Boolean(state.placeDirty || state.playing || savePlaceTimer)
}

function isIsoNewer(candidate, baseline) {
  if (!candidate) return false
  if (!baseline) return true
  const cMs = Date.parse(candidate)
  const bMs = Date.parse(baseline)
  if (!Number.isNaN(cMs) && !Number.isNaN(bMs)) return cMs > bMs
  return String(candidate) > String(baseline)
}

function shouldShowRemarkableResumeBanner(b) {
  if (!state.remarkableAvailable || !b) return false
  if (!b.remarkable?.on_remarkable) return false
  const rp = b.remarkable_place
  if (!rp || rp.page == null || !rp.para_id) return false
  if (b.place?.para_id && b.place.para_id === rp.para_id) return false
  if (b.place?.updated_at && !isIsoNewer(rp.at, b.place.updated_at)) return false
  if (!state.units.length) return false
  const curUnit = state.units[state.unitIndex]
  if (curUnit && Array.isArray(curUnit.para_ids) && curUnit.para_ids.includes(rp.para_id)) return false
  const sents = currentSentences()
  const curSent = sents[activeSentenceIndex()]
  if (curSent?.para_id && curSent.para_id === rp.para_id) return false
  return state.units.some((u) => Array.isArray(u.para_ids) && u.para_ids.includes(rp.para_id))
}

function clearRemarkableBannerLocal(bookId = state.book?.id) {
  if (!bookId) return false
  let cleared = false
  if (state.book?.id === bookId && state.book.remarkable_place) {
    state.book.remarkable_place = null
    cleared = true
  }
  const idx = state.books.findIndex((x) => x.id === bookId)
  if (idx >= 0 && state.books[idx].remarkable_place) {
    state.books[idx] = { ...state.books[idx], remarkable_place: null }
    cleared = true
  }
  if (state.bookSheet?.bookId === bookId && state.bookSheet.summary?.remarkable_place) {
    state.bookSheet.summary = { ...state.bookSheet.summary, remarkable_place: null }
  }
  return cleared
}

async function continueFromRemarkablePlace() {
  const b = state.book
  const rp = b?.remarkable_place
  if (!b || !rp?.para_id) return
  const targetIdx = state.units.findIndex((x) => (x.para_ids || []).includes(rp.para_id))
  clearRemarkableBannerLocal(b.id)
  if (targetIdx < 0) {
    render()
    return
  }
  const targetUnit = state.units[targetIdx]
  const targetSent = (targetUnit?.sentences || []).find((s) => s.para_id === rp.para_id)
  state.engagedInBook = true
  await loadUnit(targetIdx, {
    autoplay: false,
    seekSentenceId: targetSent?.id || null,
    seekTime: 0,
    savePlace: false,
  })
  scheduleSavePlace(true, { promoteReading: true })
}

function dismissRemarkablePlace() {
  const b = state.book
  const rp = b?.remarkable_place
  if (!b || !rp) return
  const payload = { page: rp.page, at: rp.at || '' }
  clearRemarkableBannerLocal(b.id)
  render()
  apiJson('POST', `api/books/${encodeURIComponent(b.id)}/remarkable/place/dismiss`, payload)
    .then((res) => {
      if (res?.book) applyUpdatedBook(res.book)
    })
    .catch(() => {})
}

function scheduleSavePlace(immediate = false, { promoteReading = false } = {}) {
  if (!state.book || !state.units.length) return
  if (!promoteReading && !shouldPersistPlace()) return
  const doSave = () => {
    savePlaceTimer = null
    state.placeDirty = false
    const u = state.units[state.unitIndex]
    if (!u || !state.book) return
    const sents = currentSentences()
    const activeSent = sents[activeSentenceIndex()] || sents[0]
    const pct = state.units.length > 1
      ? Math.min(100, Math.round((state.unitIndex / (state.units.length - 1)) * 1000) / 10)
      : 100
    const place = {
      unit_index: state.unitIndex,
      unit_id: u.id,
      para_id: activeSent?.para_id || u.para_ids?.[0] || null,
      sent_id: activeSent?.id || u.sentence_ids?.[0] || null,
      chapter_index: u.chapter_index,
      chapter_title: state.chapters[u.chapter_index]?.title || '',
      offset_s: Math.round((state.currentTime || 0) * 100) / 100,
      progress_pct: pct,
    }
    state.book.place = { ...(state.book.place || {}), ...place }
    clearRemarkableBannerLocal(state.book.id)
    if (promoteReading && state.book.status === 'want_to_read') {
      state.book.status = 'reading'
    }
    const payload = promoteReading ? { place, promote_reading: true } : { place }
    apiJson('PATCH', `api/books/${encodeURIComponent(state.book.id)}`, payload)
      .then((res) => {
        if (res?.book) {
          if (state.book?.id === res.book.id) state.book = res.book
          const idx = state.books.findIndex((x) => x.id === res.book.id)
          if (idx >= 0) state.books[idx] = res.book
        }
      })
      .catch(() => {})
  }
  clearTimeout(savePlaceTimer)
  if (immediate) doSave()
  else savePlaceTimer = setTimeout(doSave, 2200)
}

function initBufferForBook() {
  bufferMgr?.dispose()
  if (!state.book || !state.units.length) return
  const bookId = state.book.id
  // #6: Start with prefetchEnabled=false so opening a book prepares ONLY the first paragraph!
  bufferMgr = new AudioBufferManager({
    bookId,
    units: state.units,
    voice: state.voice,
    behindS: BUFFER_BEHIND_S,
    aheadS: BUFFER_AHEAD_S,
    concurrency: MAX_CONCURRENT_SYNTH,
    prefetchEnabled: false,
    fetchUnitAudio: async (unit, voice, opts = {}) => {
      const meta = await apiJson(
        'POST',
        `api/books/${encodeURIComponent(bookId)}/units/${encodeURIComponent(unit.id)}/audio`,
        { voice, lookahead: Boolean(opts?.lookahead) },
      )
      const res = await fetch(meta.audio_url, { credentials: 'same-origin' })
      if (!res.ok) {
        const err = new Error(`Audio fetch HTTP ${res.status}`)
        err.status = res.status
        throw err
      }
      const arrayBuffer = await res.arrayBuffer()
      const blob = new Blob([arrayBuffer], { type: res.headers.get('content-type') || 'audio/mpeg' })
      return { meta, blob, arrayBuffer }
    },
    onUnitReady: (idx) => {
      player.onUnitReady(idx)
    },
    onUpdate: (stats) => {
      state.bufferStats = stats
      if (state.view === 'listen' && !document.hidden) renderStatusRowOnly()
    },
  })
}

async function loadUnit(
  index,
  { autoplay = false, seekSentenceId = null, seekTime = 0, fromEnded = false, savePlace = true } = {},
) {
  if (!state.book || !state.units.length) return
  const clamped = Math.max(0, Math.min(state.units.length - 1, index))
  if (savePlace && !fromEnded) {
    state.placeDirty = true
    clearRemarkableBannerLocal()
  }
  if (!fromEnded) {
    state.prevUnitHeardSentId = null
  }
  state.lastTickAudioTime = null

  if (isSpeechMissing()) {
    const targetUnit = state.units[clamped]
    let startAt = Math.max(0, Number(seekTime) || 0)
    if (seekSentenceId && targetUnit?.sentences?.length) {
      let acc = 0
      for (const s of targetUnit.sentences) {
        if (s.id === seekSentenceId) { startAt = acc; break }
        acc += Number(s.est_s) || 3
      }
    }
    state.unitIndex = clamped
    state.unitMeta = null
    state.currentTime = startAt
    state.playing = false
    state.preparingUnit = false
    state.bufferingLate = false
    state.waitingForNetwork = false
    state.playbackError = ''
    player.unitIndex = clamped
    player.localTime = startAt
    player.wantPlaying = false
    state.lastTickAudioTime = startAt
    updateMediaSessionMetadata()
    updateMediaSessionPosition(true)
    if (savePlace && shouldPersistPlace()) scheduleSavePlace()
    render()
    return
  }

  if (autoplay) {
    registerMediaSessionHandlers()
    triggerServerPrefetch(clamped)
  }
  await player.loadUnit(clamped, { autoplay, seekSentenceId, seekTime, fromEnded })
  state.lastTickAudioTime = state.currentTime
  updateMediaSessionMetadata()
  updateMediaSessionPosition(true)
  if (savePlace && shouldPersistPlace()) scheduleSavePlace()
  render()
}

async function startPlayback() {
  if (!state.book || !state.units.length || state.recording) return
  if (isSpeechMissing()) {
    await loadStatus()
    if (isSpeechMissing()) {
      showFlash('Add a Google (Gemini) or OpenAI key in Settings › Connections › API keys to listen.', 4500)
      render()
      return
    }
  }
  if (state.voiceSheet?.playingVoice || state.voiceSheet?.loadingVoice || !sampleAudioEl.paused) {
    stopVoiceSample({ redraw: false })
  }
  if (clearRemarkableBannerLocal()) render()
  registerMediaSessionHandlers()
  updateMediaSessionMetadata()
  triggerServerPrefetch(state.unitIndex)
  const ok = await player.play()
  if (ok) {
    state.placeDirty = true
    state.lastTickAudioTime = state.currentTime
    updateMediaSessionPosition(true)
    render()
  }
}

function pausePlayback() {
  const wasPlaying = state.playing
  player.pause({ userInitiated: true })
  state.lastTickAudioTime = null
  if ((wasPlaying || hasUnsavedPlace()) && shouldPersistPlace()) scheduleSavePlace(true)
  render()
}

function togglePlayback() {
  if (state.playing) pausePlayback()
  else startPlayback()
}

function nextSentence() {
  const sents = currentSentences()
  if (!sents.length) return
  const curIdx = activeSentenceIndex()
  if (curIdx + 1 < sents.length) {
    seekInCurrentUnit(sents[curIdx + 1].start_s)
    return
  }
  if (state.unitIndex + 1 < state.units.length) {
    loadUnit(state.unitIndex + 1, { autoplay: state.playing, seekTime: 0 })
  }
}

function prevSentence() {
  const sents = currentSentences()
  if (!sents.length) return
  const curIdx = activeSentenceIndex()
  const cur = sents[curIdx]
  if (state.currentTime - cur.start_s > 2.2) {
    seekInCurrentUnit(cur.start_s)
    return
  }
  if (curIdx > 0) {
    seekInCurrentUnit(sents[curIdx - 1].start_s)
    return
  }
  if (state.unitIndex > 0) {
    const prevUnit = state.units[state.unitIndex - 1]
    const lastSentId = prevUnit?.sentences?.[prevUnit.sentences.length - 1]?.id || null
    loadUnit(state.unitIndex - 1, { autoplay: state.playing, seekSentenceId: lastSentId })
  } else {
    seekInCurrentUnit(0)
  }
}

function cycleRate() {
  const idx = RATES.indexOf(state.rate)
  state.rate = RATES[(idx + 1) % RATES.length]
  try { localStorage.setItem(STORAGE_RATE_KEY, String(state.rate)) } catch {}
  applyPlaybackRate()
  updateMediaSessionPosition(true)
  render()
}

document.addEventListener('visibilitychange', () => {
  diag.log('visibility_change', {
    detail: document.visibilityState,
    mse_ahead_s: player.mode === 'mse' ? Math.round(player.mseAheadSeconds() * 10) / 10 : null,
  }, { immediate: document.hidden })
  if (document.hidden) {
    if (hasUnsavedPlace() && shouldPersistPlace()) scheduleSavePlace(true)
  } else {
    player.recover('visible')
    if (pendingRenderOnVisible) render()
    updateMediaSessionPosition(true)
  }
})

document.addEventListener('freeze', () => {
  diag.log('page_freeze', {
    mse_ahead_s: player.mode === 'mse' ? Math.round(player.mseAheadSeconds() * 10) / 10 : null,
  }, { immediate: true })
  if (hasUnsavedPlace() && shouldPersistPlace()) scheduleSavePlace(true)
})

document.addEventListener('resume', () => {
  diag.log('page_resume', {
    mse_ahead_s: player.mode === 'mse' ? Math.round(player.mseAheadSeconds() * 10) / 10 : null,
  })
  if (player.wantPlaying) triggerServerPrefetch(state.unitIndex)
  player.recover('resume')
  if (!document.hidden && pendingRenderOnVisible) render()
})

window.addEventListener('pagehide', () => {
  diag.log('page_hide', {}, { immediate: true })
  if (hasUnsavedPlace() && shouldPersistPlace()) scheduleSavePlace(true)
})

window.addEventListener('pageshow', (e) => {
  if (e.persisted) {
    diag.log('page_resume', { detail: 'bfcache' })
    player.recover('resume')
  }
})

window.addEventListener('online', () => {
  diag.log('network_online', { detail: navigator.connection?.effectiveType || '' })
  if (player.wantPlaying) triggerServerPrefetch(state.unitIndex)
  player.recover('online')
})

window.addEventListener('offline', () => {
  diag.log('network_offline', {}, { immediate: true })
})

navigator.connection?.addEventListener?.('change', () => {
  diag.log('network_online', {
    detail: `conn:${navigator.connection?.effectiveType || 'unknown'}:${navigator.onLine ? 'on' : 'off'}`,
  })
  if (navigator.onLine && player.wantPlaying) {
    player.recover('online')
  }
})

// ---------------- Mark Controller ----------------

function initMarkController() {
  markCtrl?.dismiss()
  if (!state.book) return
  const bookId = state.book.id
  markCtrl = new MarkController({
    createMark: async ({ sentId, scope, color }) => {
      const res = await apiJson('POST', `api/books/${encodeURIComponent(bookId)}/marks`, {
        sent_id: sentId,
        scope,
        color,
        source: 'phone',
      })
      state.marks.push(res.mark)
      return res
    },
    growMark: async (markId, scope) => {
      const res = await apiJson('PATCH', `api/books/${encodeURIComponent(bookId)}/marks/${encodeURIComponent(markId)}`, {
        scope,
      })
      const idx = state.marks.findIndex((m) => m.id === markId)
      if (idx >= 0) state.marks[idx] = res.mark
      return res
    },
    deleteMark: async (markId) => {
      state.marks = state.marks.filter((m) => m.id !== markId)
      render()
      await apiJson('DELETE', `api/books/${encodeURIComponent(bookId)}/marks/${encodeURIComponent(markId)}`)
      render()
    },
    chime: (level) => playMarkChime(level),
    onChange: (active) => {
      state.markToast = active
      render()
    },
  })
}

async function triggerMark({ via = 'button' } = {}) {
  if (!state.book || !markCtrl) return
  dismissNoteToast({ redraw: false })
  const curUnit = state.units[state.unitIndex]
  const unitKind = curUnit?.kind || 'paragraph'
  const sents = currentSentences()
  const targetSentId = resolveTargetSentence({
    sentences: sents,
    currentTime: state.currentTime,
    unitKind,
    heardPrevSentenceId:
      unitKind === 'figure' || unitKind === 'table'
        ? state.lastHeardSentId
        : state.prevUnitHeardSentId,
  })
  if (!targetSentId) {
    showFlash('Nothing to mark on a figure — play a sentence first.')
    return
  }
  try {
    await markCtrl.tap({
      sentId: targetSentId,
      color: 'rust',
      via,
      hidden: document.hidden,
    })
  } catch (err) {
    showFlash(`Could not save mark: ${err.message}`)
  }
}

async function undoActiveMark() {
  if (!markCtrl) return
  try {
    const ok = await markCtrl.undo()
    if (ok) showFlash('Mark removed')
  } catch (err) {
    showFlash(`Could not undo: ${err.message}`)
  }
}

// ---------------- Notes: Hold to Speak, Note Sheet & Dictation ----------------

const NOTE_TOAST_MS = 10000
let noteToastTimer = null
let noteToastPaused = false
let noteToastExpiresAt = 0
let noteToastRemainingMs = NOTE_TOAST_MS
let pendingHoldSub = ''
let noteSheetRefs = null // { scrim, sheet, textarea, fieldWrap, takeSlot, noticeSlot, micBtn, saveBtn, discardBtn, errorEl, quoteEl }
let noteWinPointerListeners = null

function detachNoteWindowPointerListeners() {
  if (!noteWinPointerListeners) return
  window.removeEventListener('pointerup', noteWinPointerListeners.up, true)
  window.removeEventListener('pointercancel', noteWinPointerListeners.cancel, true)
  noteWinPointerListeners = null
}

function attachNoteWindowPointerListeners(pointerId) {
  detachNoteWindowPointerListeners()
  const up = (ev) => {
    if (ev.pointerId !== pointerId) return
    detachNoteWindowPointerListeners()
    notePress.up(pointerId)
  }
  const cancel = (ev) => {
    if (ev.pointerId !== pointerId) return
    detachNoteWindowPointerListeners()
    notePress.cancel(pointerId)
  }
  noteWinPointerListeners = { up, cancel }
  window.addEventListener('pointerup', up, true)
  window.addEventListener('pointercancel', cancel, true)
}

function showNoteToast(mark, { label = 'Note saved', sub = '' } = {}) {
  if (!mark?.id) return
  clearTimeout(flashTimer)
  state.flash = ''
  clearTimeout(noteToastTimer)
  noteToastTimer = null
  noteToastPaused = false
  noteToastRemainingMs = NOTE_TOAST_MS
  noteToastExpiresAt = Date.now() + NOTE_TOAST_MS
  state.noteToast = {
    markId: mark.id,
    label,
    text: String(mark.spoken_text || '').trim(),
    quote: String(mark.text || '').trim(),
    sentId: mark.sent_id || null,
    input: mark.input || 'spoken',
    sub: sub || '',
  }
  noteToastTimer = setTimeout(() => {
    noteToastTimer = null
    state.noteToast = null
    render()
  }, NOTE_TOAST_MS)
  render()
}

function dismissNoteToast({ redraw = true } = {}) {
  clearTimeout(noteToastTimer)
  noteToastTimer = null
  noteToastPaused = false
  if (!state.noteToast) return
  state.noteToast = null
  if (redraw) render()
}

function pauseNoteToast() {
  if (!state.noteToast || noteToastPaused) return
  noteToastPaused = true
  if (noteToastTimer) {
    clearTimeout(noteToastTimer)
    noteToastTimer = null
  }
  noteToastRemainingMs = Math.max(4000, noteToastExpiresAt - Date.now())
}

function resumeNoteToast() {
  if (!state.noteToast || !noteToastPaused) return
  noteToastPaused = false
  const ms = Math.max(4000, noteToastRemainingMs)
  noteToastExpiresAt = Date.now() + ms
  noteToastTimer = setTimeout(() => {
    noteToastTimer = null
    state.noteToast = null
    render()
  }, ms)
}

function findSentenceMeta(sentId) {
  if (!sentId) return null
  const curSents = currentSentences()
  const curUnit = state.units[state.unitIndex]
  const inCur = curSents.find((s) => s.id === sentId)
  if (inCur && curUnit) {
    const ch = state.chapters[curUnit.chapter_index]
    return {
      sentId,
      quote: String(inCur.text || '').trim(),
      unitText: String(curUnit.spoken_text || (curUnit.sentences || []).map((s) => s.text).join(' ') || '').trim(),
      chapterTitle: String(ch?.title || '').trim(),
    }
  }
  for (const u of state.units) {
    const found = (u.sentences || []).find((s) => s.id === sentId)
    if (found) {
      const ch = state.chapters[u.chapter_index]
      return {
        sentId,
        quote: String(found.text || '').trim(),
        unitText: String(u.spoken_text || (u.sentences || []).map((s) => s.text).join(' ') || '').trim(),
        chapterTitle: String(ch?.title || '').trim(),
      }
    }
  }
  if (state.textChapterData) {
    const ch = state.chapters[state.textChapterIndex]
    for (const p of state.textChapterData.paragraphs || []) {
      const found = (p.sentences || []).find((s) => s.id === sentId)
      if (found) {
        return {
          sentId,
          quote: String(found.text || '').trim(),
          unitText: String(p.text || '').trim(),
          chapterTitle: String(ch?.title || '').trim(),
        }
      }
    }
  }
  return { sentId, quote: '', unitText: '', chapterTitle: '' }
}

function resolveNoteAnchor() {
  if (!state.book || !state.units.length) return null
  const curUnit = state.units[state.unitIndex]
  const unitKind = curUnit?.kind || 'paragraph'
  const sents = currentSentences()
  let anchorSentId = resolveTargetSentence({
    sentences: sents,
    currentTime: state.currentTime,
    unitKind,
    heardPrevSentenceId:
      unitKind === 'figure' || unitKind === 'table'
        ? state.lastHeardSentId
        : state.prevUnitHeardSentId,
  })
  if (!anchorSentId && state.lastHeardSentId) {
    anchorSentId = state.lastHeardSentId
  }
  if (!anchorSentId) {
    const forward = state.units.slice(state.unitIndex).find(
      (u) => u.kind !== 'figure' && u.kind !== 'table' && (u.sentences || []).some((s) => isMarkableSentence(s, u.kind)),
    )
    const sent = (forward?.sentences || []).find((s) => isMarkableSentence(s, forward.kind))
    anchorSentId = sent?.id || null
  }
  if (!anchorSentId) {
    for (let i = state.unitIndex - 1; i >= 0; i -= 1) {
      const u = state.units[i]
      if (u.kind === 'figure' || u.kind === 'table') continue
      const sent = [...(u.sentences || [])].reverse().find((s) => isMarkableSentence(s, u.kind))
      if (sent) {
        anchorSentId = sent.id
        break
      }
    }
  }
  if (!anchorSentId) return null
  return findSentenceMeta(anchorSentId)
}

function updateBookSummaryNoteCounts(bookId) {
  if (!bookId || state.book?.id !== bookId) return
  const marks = state.marks || []
  const markCount = marks.filter((m) => m.kind !== 'spoken').length
  const spokenCount = marks.filter(
    (m) => m.kind === 'spoken' || (!['margin_note', 'inserted_page'].includes(m.kind) && Boolean((m.spoken_text || '').trim())),
  ).length
  const typedCount = marks.filter((m) => m.input === 'typed').length
  state.book = { ...state.book, mark_count: markCount, spoken_count: spokenCount, typed_count: typedCount }
  const idx = state.books.findIndex((b) => b.id === bookId)
  if (idx >= 0) {
    state.books[idx] = { ...state.books[idx], mark_count: markCount, spoken_count: spokenCount, typed_count: typedCount }
  }
}

async function saveHoldTranscript(rawText) {
  const transcript = String(rawText || '').trim()
  const anchor = state.recordAnchor
  const anchorSentId = anchor?.sentId || state.recordAnchorSentId
  const bookId = state.book?.id
  if (!transcript) {
    showFlash('No words heard in that recording.')
    return
  }
  if (!bookId || !anchorSentId) return
  try {
    const res = await apiJson('POST', `api/books/${encodeURIComponent(bookId)}/spoken-note`, {
      sent_id: anchorSentId,
      spoken_text: transcript,
      source: 'phone',
      input: 'spoken',
    })
    if (state.book?.id === bookId && res?.mark) {
      state.marks.push(res.mark)
      updateBookSummaryNoteCounts(bookId)
      try { navigator.vibrate?.([30, 40, 30]) } catch {}
      markCtrl?.dismiss()
      const sub = pendingHoldSub
      pendingHoldSub = ''
      showNoteToast(res.mark, { label: 'Note saved', sub })
      if (state.view === 'note') await loadBookNote()
    }
  } catch (err) {
    pendingHoldSub = ''
    showFlash(`Could not save note: ${err.message}`)
  }
}

const noteVoice = createNoteVoice({
  getField: () => noteSheetRefs?.textarea ?? null,
  getBookVocab: () => {
    const ctx = state.noteSheet || state.recordAnchor || null
    const curUnit = state.units[state.unitIndex]
    const ch = state.chapters[curUnit?.chapter_index ?? 0]
    return {
      bookTitle: bookTitle(state.book),
      bookAuthor: bookAuthor(state.book),
      chapterTitle: ctx?.chapterTitle || ch?.title || '',
      unitText: ctx?.unitText || curUnit?.spoken_text || '',
      quote: ctx?.quote || '',
    }
  },
  getServerTranscribeAvailable: () => Boolean(state.transcribe?.available),
  onSheetTextChange: (nextText) => {
    if (!state.noteSheet) return
    state.noteSheet.text = nextText
    state.noteSheet.dictated = true
    state.noteSheet.error = ''
    if (noteSheetRefs?.textarea) {
      if (noteSheetRefs.textarea.value !== nextText) noteSheetRefs.textarea.value = nextText
      autoGrowNoteField(noteSheetRefs.textarea)
    }
    syncNoteSheetControls()
  },
  onHoldTranscript: (transcript) => {
    state.recording = false
    state.transcribing = false
    pendingHoldSub = ''
    render()
    saveHoldTranscript(transcript)
  },
  onHoldNotice: (notice) => {
    const text = String(notice?.text || '').trim()
    if (!text) return
    // Tuck a quiet polish-fallback note into the saved-note confirmation toast
    // (whether the POST is still in flight or the toast is already rendered).
    if (/^Polish did not run/i.test(text)) {
      if (state.noteToast) {
        state.noteToast = { ...state.noteToast, sub: text }
        render()
      } else {
        pendingHoldSub = text
      }
      return
    }
    const hs = noteVoice.holdState()
    state.recording = hs.recording
    state.transcribing = hs.transcribing
    showFlash(text, 4000)
  },
  onCaptureChange: (active, who) => {
    if (who === 'sheet') {
      if (active) {
        if (state.playing) {
          state.resumeAfterSheetMic = true
          pausePlayback()
        }
      } else if (state.resumeAfterSheetMic) {
        state.resumeAfterSheetMic = false
        startPlayback()
      }
      return
    }
    if (who === 'hold' && !active) {
      state.recording = false
      if (state.resumeAfterRecord) {
        state.resumeAfterRecord = false
        startPlayback()
      }
    }
  },
  onUpdate: ({ holdWaveOnly } = {}) => {
    const hs = noteVoice.holdState()
    const prevRec = state.recording
    const prevTrans = state.transcribing
    state.recording = hs.recording
    state.transcribing = hs.transcribing
    state.waveLevels = hs.levels

    if (state.noteSheet) {
      syncNoteSheetControls()
    }
    if (holdWaveOnly && prevRec && hs.recording) {
      updateWaveBarsOnly()
      return
    }
    if (prevRec !== hs.recording || prevTrans !== hs.transcribing) {
      render()
    } else if (!state.noteSheet && state.view === 'listen') {
      updateNoteButtonAvailabilityOnly()
    }
  },
  openSettings: openLoamSettings,
})

const notePress = createHoldTapTracker({
  delayMs: HOLD_DELAY_MS,
  canHold: () => Boolean(state.book && !state.recording && !state.transcribing && !state.noteSheet && noteVoice.isAvailable()),
  getAnchor: () => resolveNoteAnchor(),
  onTap: (anchor) => {
    if (!state.book || state.recording || state.transcribing) return
    openNoteSheet({ anchor, fromPlayer: true })
  },
  onHoldStart: (anchor) => {
    startHoldToSpeak({ anchor })
  },
  onHoldEnd: () => {
    stopHoldToSpeak()
  },
  onHoldCancel: () => {
    stopHoldToSpeak()
  },
})

function updateNoteButtonAvailabilityOnly() {
  const btn = document.querySelector('[data-action="note"]')
  if (!btn || state.recording || state.transcribing || !state.book) return
  const hasVoice = noteVoice.isAvailable()
  const hasDraft = noteDrafts.has(state.book.id)
  const sub = btn.querySelector('small')
  const wantSub = noteButtonSubLabel(hasVoice, hasDraft)
  if (sub && sub.textContent !== wantSub) sub.textContent = wantSub
  btn.setAttribute('aria-label', noteButtonAriaLabel(hasVoice, hasDraft))
}

function noteButtonSubLabel(hasVoice, hasDraft) {
  if (hasDraft) return hasVoice ? 'draft · hold to speak' : 'draft · tap to write'
  return hasVoice ? 'hold to speak · tap to write' : 'tap to write'
}

function noteButtonAriaLabel(hasVoice, hasDraft) {
  if (state.recording) return 'Recording spoken note, let go to save'
  if (state.transcribing) return 'Transcribing spoken note'
  if (hasVoice) {
    return hasDraft
      ? 'Note, draft saved: hold to speak, tap to continue writing'
      : 'Note: hold to speak, tap to write'
  }
  return hasDraft ? 'Note, draft saved: tap to continue writing' : 'Note: tap to write'
}

async function startHoldToSpeak({ anchor = null } = {}) {
  if (!state.book || state.recording || state.transcribing || state.noteSheet) return
  if (!noteVoice.isAvailable()) {
    openNoteSheet({ anchor, fromPlayer: true })
    return
  }
  const resolved = anchor?.sentId ? anchor : resolveNoteAnchor()
  if (!resolved?.sentId) {
    showFlash('Nothing to anchor a note to yet — play a sentence first.')
    return
  }
  dismissNoteToast({ redraw: false })
  state.recordAnchor = resolved
  state.recordAnchorSentId = resolved.sentId
  state.resumeAfterRecord = state.playing
  if (state.playing) pausePlayback()
  state.recording = true
  render()

  const started = await noteVoice.startHold()
  if (!started) {
    state.recording = false
    if (state.resumeAfterRecord) {
      state.resumeAfterRecord = false
      startPlayback()
    }
    render()
  }
}

function stopHoldToSpeak() {
  const hs = noteVoice.holdState()
  if (!state.recording && !hs.recording) return
  state.recording = false
  noteVoice.stopHold()
  const after = noteVoice.holdState()
  state.recording = after.recording
  state.transcribing = after.transcribing
  render()
}

// Drive: one tap starts a spoken note (audio pauses), one tap ends it, saves it and resumes.
let driveRecAt = 0
let driveRecTimer = null
function driveRecSeconds() {
  return driveRecAt ? Math.max(0, (Date.now() - driveRecAt) / 1000) : 0
}
function driveNoteTap() {
  if (state.transcribing) return
  if (state.recording) {
    try { navigator.vibrate?.([20, 40, 20]) } catch {}
    stopHoldToSpeak()
    return
  }
  if (!noteVoice.isAvailable()) { openNoteSheet({ fromPlayer: true }); return }
  try { navigator.vibrate?.(20) } catch {}
  driveRecAt = Date.now()
  clearInterval(driveRecTimer)
  driveRecTimer = setInterval(() => {
    const el = document.querySelector('[data-rec-clock]')
    if (!state.recording || !el) {
      if (!state.recording) { clearInterval(driveRecTimer); driveRecTimer = null }
      return
    }
    el.textContent = fmtClock(driveRecSeconds())
  }, 250)
  startHoldToSpeak({ anchor: resolveNoteAnchor() })
}

function cancelHoldToSpeak() {
  noteVoice.cancelHold()
  state.recording = false
  state.transcribing = false
  if (state.resumeAfterRecord) {
    state.resumeAfterRecord = false
    startPlayback()
  }
  render()
}

function autoGrowNoteField(textarea) {
  if (!textarea) return
  textarea.style.height = 'auto'
  const minH = 92
  const maxH = Math.min(240, Math.max(120, Math.round((window.visualViewport?.height || window.innerHeight) * 0.34)))
  const next = Math.max(minH, Math.min(maxH, textarea.scrollHeight))
  textarea.style.height = `${next}px`
}

function syncNoteSheetViewportOffset() {
  const host = document.getElementById('note-sheet-host')
  if (!host) return
  const vv = window.visualViewport
  if (!vv || !state.noteSheet || window.innerWidth >= 720) {
    host.style.removeProperty('--kb-offset')
    return
  }
  const offset = Math.max(0, Math.round(window.innerHeight - (vv.height + vv.offsetTop)))
  host.style.setProperty('--kb-offset', `${offset}px`)
  if (noteSheetRefs?.textarea) autoGrowNoteField(noteSheetRefs.textarea)
}

window.visualViewport?.addEventListener?.('resize', syncNoteSheetViewportOffset)
window.visualViewport?.addEventListener?.('scroll', syncNoteSheetViewportOffset)

function isApplePlatform() {
  const plat = navigator.userAgentData?.platform || navigator.platform || navigator.userAgent || ''
  return /mac|iphone|ipad|ipod/i.test(plat)
}

function unmountNoteSheet() {
  const host = document.getElementById('note-sheet-host')
  if (host) {
    host.replaceChildren()
    host.style.removeProperty('--kb-offset')
  }
  noteSheetRefs = null
}

function syncNoteSheetControls() {
  const sheet = state.noteSheet
  const refs = noteSheetRefs
  if (!sheet || !refs) return

  const phase = noteVoice.sheetPhase()
  const taking = phase === 'recording' || phase === 'cleaning'
  const hasVoice = noteVoice.isAvailable()

  refs.fieldWrap.classList.toggle('is-taking', taking)
  refs.fieldWrap.classList.toggle('is-cleaning', phase === 'cleaning')
  refs.textarea.disabled = sheet.saving
  refs.textarea.placeholder = hasVoice ? 'Write or dictate a note…' : 'Write a note…'

  const takeNode = noteVoice.sheetTakeSurface()
  noteVoice.morph(refs.takeSlot, takeNode ? [takeNode] : [])
  if (takeNode) noteVoice.followTake()

  const noticeNode = noteVoice.sheetNoticeNode()
  noteVoice.morph(refs.noticeSlot, noticeNode ? [noticeNode] : [])
  refs.noticeSlot.hidden = !noticeNode

  if (refs.micBtn) {
    refs.micBtn.hidden = !hasVoice
    const isRec = phase === 'recording'
    const isClean = phase === 'cleaning'
    refs.micBtn.classList.toggle('is-recording', isRec)
    refs.micBtn.classList.toggle('is-cleaning', isClean)
    refs.micBtn.disabled = sheet.saving || isClean
    refs.micBtn.setAttribute('aria-pressed', String(isRec))
    refs.micBtn.setAttribute('aria-label', isRec ? 'Stop dictation' : isClean ? 'Transcribing dictation' : 'Dictate note')
    refs.micBtn.title = isRec ? 'Tap to stop' : isClean ? 'Transcribing…' : 'Dictate into note'
    refs.micBtn.replaceChildren(isRec ? ICONS.stop(15) : ICONS.mic(17))
  }

  const canSave = Boolean(sheet.text.trim()) && !sheet.saving && !taking
  refs.saveBtn.disabled = !canSave
  refs.saveBtn.textContent = sheet.saving ? 'Saving…' : 'Save'

  if (refs.discardBtn) {
    const showDiscard = sheet.mode === 'new' && sheet.fromPlayer && (sheet.restoredDraft || Boolean(sheet.text.trim()))
    refs.discardBtn.hidden = !showDiscard
    refs.discardBtn.disabled = sheet.saving
  }

  if (refs.errorEl) {
    refs.errorEl.textContent = sheet.error || ''
    refs.errorEl.hidden = !sheet.error
  }
}

function mountNoteSheet({ focus = true } = {}) {
  const sheet = state.noteSheet
  if (!sheet) {
    unmountNoteSheet()
    return
  }
  let host = document.getElementById('note-sheet-host')
  if (!host) {
    host = document.createElement('div')
    host.id = 'note-sheet-host'
    document.body.appendChild(host)
  }

  const isEdit = sheet.mode === 'edit'
  const headingText = isEdit ? 'Edit note' : 'Note'
  const shortcutLabel = isApplePlatform() ? '⌘↵' : 'Ctrl↵'

  const quoteEl = sheet.quote
    ? h('blockquote', {
        class: `note-compose-quote${sheet.quoteExpanded ? ' is-expanded' : ''}`,
        title: 'Anchored sentence',
        text: `“${sheet.quote}”`,
        onclick: () => {
          sheet.quoteExpanded = !sheet.quoteExpanded
          quoteEl.classList.toggle('is-expanded', sheet.quoteExpanded)
        },
      })
    : null

  const textarea = h('textarea', {
    class: 'note-compose-input',
    rows: '3',
    'aria-label': isEdit ? 'Edit note text' : 'Note text',
    placeholder: noteVoice.isAvailable() ? 'Write or dictate a note…' : 'Write a note…',
    oninput: (e) => {
      sheet.text = e.target.value
      sheet.typed = true
      sheet.error = ''
      noteVoice.hushSheet()
      autoGrowNoteField(textarea)
      syncNoteSheetControls()
    },
    onkeydown: (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault()
        saveNoteSheet()
      }
    },
  })
  textarea.value = sheet.text || ''

  const takeSlot = h('div', { class: 'note-compose-take-slot' })
  const fieldWrap = h('div', { class: 'note-compose-field-wrap' }, textarea, takeSlot)
  const noticeSlot = h('div', { class: 'note-compose-notice-slot', hidden: true })
  const errorEl = h('div', { class: 'note-compose-error', role: 'alert', hidden: true })

  const discardBtn = h('button', {
    class: 'note-compose-discard',
    type: 'button',
    'data-action': 'note-discard',
    text: 'Discard',
    hidden: true,
    onclick: () => closeNoteSheet({ discard: true }),
  })

  const micBtn = h('button', {
    class: 'note-mic-btn',
    type: 'button',
    'data-action': 'note-mic',
    'aria-label': 'Dictate note',
    'aria-pressed': 'false',
    onmousedown: (e) => e.preventDefault(),
    onclick: () => noteVoice.toggleSheetMic(),
  }, ICONS.mic(17))

  const saveBtn = h('button', {
    class: 'btn btn-primary note-save-btn',
    type: 'button',
    'data-action': 'note-save',
    text: 'Save',
    onclick: () => saveNoteSheet(),
  })

  const section = h('section', {
    class: 'note-compose-sheet',
    role: 'dialog',
    'aria-modal': 'true',
    'aria-label': headingText,
    onkeydown: (e) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        e.preventDefault()
        saveNoteSheet()
      }
    },
  },
    h('div', { class: 'sheet-grab', 'aria-hidden': 'true' }),
    h('header', { class: 'note-compose-head' },
      h('div', { class: 'note-compose-title-row' },
        h('h2', { class: 'note-compose-title', text: headingText }),
        sheet.restoredDraft
          ? h('span', { class: 'note-compose-badge', text: 'Draft' })
          : null,
      ),
      h('div', { class: 'note-compose-head-right' },
        discardBtn,
        h('button', {
          class: 'icon-btn note-compose-close',
          type: 'button',
          'data-action': 'note-close',
          'aria-label': 'Close note',
          onclick: () => closeNoteSheet(),
        }, ICONS.close(18)),
      ),
    ),
    quoteEl,
    fieldWrap,
    noticeSlot,
    errorEl,
    h('footer', { class: 'note-compose-foot' },
      h('div', { class: 'note-compose-foot-left' }, micBtn),
      h('div', { class: 'note-compose-foot-right' },
        h('span', { class: 'note-compose-kbd', 'aria-hidden': 'true', text: shortcutLabel }),
        saveBtn,
      ),
    ),
  )

  const scrim = h('div', {
    class: 'sheet-scrim note-compose-scrim',
    onpointerdown: (e) => {
      if (e.target === scrim) scrim.dataset.scrimDown = '1'
      else delete scrim.dataset.scrimDown
    },
    onclick: (e) => {
      if (e.target === scrim && scrim.dataset.scrimDown === '1') {
        closeNoteSheet()
      }
      delete scrim.dataset.scrimDown
    },
  }, section)

  noteSheetRefs = {
    scrim,
    sheet: section,
    textarea,
    fieldWrap,
    takeSlot,
    noticeSlot,
    micBtn,
    saveBtn,
    discardBtn,
    errorEl,
    quoteEl,
  }

  host.replaceChildren(scrim)
  autoGrowNoteField(textarea)
  syncNoteSheetControls()
  syncNoteSheetViewportOffset()

  if (focus) {
    const end = textarea.value.length
    try {
      textarea.focus({ preventScroll: true })
      textarea.setSelectionRange(end, end)
    } catch {}
    requestAnimationFrame(() => {
      if (state.noteSheet === sheet && noteSheetRefs?.textarea === textarea && document.activeElement !== textarea) {
        try {
          textarea.focus({ preventScroll: true })
          textarea.setSelectionRange(textarea.value.length, textarea.value.length)
        } catch {}
      }
    })
  }
}

function openNoteSheet({ anchor = null, fromPlayer = true } = {}) {
  if (!state.book) return false
  noteVoice.resetForSheet()
  dismissNoteToast({ redraw: false })

  const bookId = state.book.id
  const savedDraft = fromPlayer ? noteDrafts.get(bookId) : null
  if (savedDraft && savedDraft.sentId) {
    state.noteSheet = {
      mode: 'new',
      fromPlayer: true,
      bookId,
      markId: null,
      sentId: savedDraft.sentId,
      quote: savedDraft.quote || findSentenceMeta(savedDraft.sentId)?.quote || '',
      unitText: savedDraft.unitText || '',
      chapterTitle: savedDraft.chapterTitle || '',
      text: savedDraft.text,
      restoredDraft: true,
      quoteExpanded: false,
      saving: false,
      error: '',
      dictated: Boolean(savedDraft.dictated),
      typed: Boolean(savedDraft.typed),
    }
    mountNoteSheet({ focus: true })
    return true
  }

  const resolved = anchor?.sentId ? anchor : resolveNoteAnchor()
  if (!resolved?.sentId) {
    showFlash('Nothing to anchor a note to yet — play a sentence first.')
    return false
  }
  // Freeze the exact sentence heard at the moment of the tap; playback keeps going!
  state.noteSheet = {
    mode: 'new',
    fromPlayer,
    bookId,
    markId: null,
    sentId: resolved.sentId,
    quote: resolved.quote || '',
    unitText: resolved.unitText || '',
    chapterTitle: resolved.chapterTitle || '',
    text: '',
    restoredDraft: false,
    quoteExpanded: false,
    saving: false,
    error: '',
    dictated: false,
    typed: false,
  }
  mountNoteSheet({ focus: true })
  return true
}

function openNoteSheetForEdit(mark) {
  if (!state.book || !mark?.id) return false
  noteVoice.resetForSheet()
  dismissNoteToast({ redraw: false })
  const meta = mark.sent_id ? findSentenceMeta(mark.sent_id) : null
  state.noteSheet = {
    mode: 'edit',
    fromPlayer: false,
    bookId: state.book.id,
    markId: mark.id,
    sentId: mark.sent_id || null,
    quote: String(mark.text || meta?.quote || '').trim(),
    unitText: String(mark.paragraph_text || meta?.unitText || '').trim(),
    chapterTitle: String(mark.chapter_title || meta?.chapterTitle || '').trim(),
    text: String(mark.spoken_text || ''),
    restoredDraft: false,
    quoteExpanded: false,
    saving: false,
    error: '',
    dictated: false,
    typed: false,
  }
  mountNoteSheet({ focus: true })
  render()
  return true
}

function closeNoteSheet({ discard = false, silent = false } = {}) {
  const sheet = state.noteSheet
  if (!sheet) return
  noteVoice.resetForSheet()
  if (sheet.mode === 'new' && sheet.fromPlayer && sheet.bookId) {
    const clean = String(sheet.text || '').trim()
    if (discard || !clean) {
      noteDrafts.clear(sheet.bookId)
    } else {
      noteDrafts.set(sheet.bookId, {
        sentId: sheet.sentId,
        quote: sheet.quote,
        unitText: sheet.unitText,
        chapterTitle: sheet.chapterTitle,
        text: sheet.text,
        dictated: sheet.dictated,
        typed: sheet.typed,
      })
    }
  }
  state.noteSheet = null
  unmountNoteSheet()
  if (!silent) render()
}

async function saveNoteSheet() {
  const sheet = state.noteSheet
  if (!sheet || sheet.saving) return
  const phase = noteVoice.sheetPhase()
  if (phase === 'recording' || phase === 'cleaning') return
  const clean = String(sheet.text || '').trim()
  if (!clean) return

  sheet.saving = true
  sheet.error = ''
  syncNoteSheetControls()

  try {
    if (sheet.mode === 'edit' && sheet.markId) {
      const res = await apiJson(
        'PATCH',
        `api/books/${encodeURIComponent(sheet.bookId)}/marks/${encodeURIComponent(sheet.markId)}`,
        { spoken_text: clean },
      )
      if (state.book?.id === sheet.bookId && res?.mark) {
        const idx = state.marks.findIndex((m) => m.id === sheet.markId)
        if (idx >= 0) state.marks[idx] = res.mark
        updateBookSummaryNoteCounts(sheet.bookId)
      }
      state.noteSheet = null
      unmountNoteSheet()
      if (state.view === 'note' && state.book?.id === sheet.bookId) await loadBookNote()
      showFlash('Note updated')
      return
    }

    const inputMode = sheet.dictated && !sheet.typed ? 'spoken' : 'typed'
    const res = await apiJson(
      'POST',
      `api/books/${encodeURIComponent(sheet.bookId)}/spoken-note`,
      {
        sent_id: sheet.sentId,
        spoken_text: clean,
        source: 'phone',
        input: inputMode,
      },
    )
    if (sheet.fromPlayer) noteDrafts.clear(sheet.bookId)
    if (state.book?.id === sheet.bookId && res?.mark) {
      state.marks.push(res.mark)
      updateBookSummaryNoteCounts(sheet.bookId)
    }
    if (!sheet.fromPlayer) state.selectedSentId = null
    state.noteSheet = null
    unmountNoteSheet()
    if (state.view === 'note' && state.book?.id === sheet.bookId) await loadBookNote()
    showFlash('Note saved')
  } catch (err) {
    if (state.noteSheet === sheet) {
      sheet.saving = false
      sheet.error = err?.message || 'Could not save note. Try again.'
      syncNoteSheetControls()
    }
  }
}

// ---------------- Data Loading & Navigation ----------------

function applyRuntimeMeta(data) {
  let changed = false
  if (data?.speech) {
    const prevAvail = state.speech?.available
    const prevProv = state.speech?.provider
    const wasLoaded = state.speechLoaded
    state.speech = data.speech
    state.speechLoaded = true
    if (!wasLoaded || prevAvail !== data.speech.available || prevProv !== data.speech.provider) changed = true
  }
  if (data?.library_folder) {
    const prev = state.libraryFolder
    const next = data.library_folder
    if (
      !prev
      || prev.path !== next.path
      || prev.exists !== next.exists
      || prev.configured !== next.configured
      || prev.from_env !== next.from_env
      || prev.book_count !== next.book_count
    ) {
      state.libraryFolder = next
      changed = true
    }
  }
  if (typeof data?.remarkable_available === 'boolean') {
    if (state.remarkableAvailable !== data.remarkable_available) {
      state.remarkableAvailable = data.remarkable_available
      changed = true
    }
    if (!state.remarkableAvailable && state.statusTab === 'on_remarkable') {
      state.statusTab = 'all'
      changed = true
    }
  }
  return changed
}

async function loadStatus() {
  try {
    const data = await apiJson('GET', 'api/status')
    let changed = false
    if (typeof data?.voice === 'string' && data.voice.trim() && data.voice.trim() !== state.voice) {
      state.voice = data.voice.trim()
      changed = true
    }
    if (applyRuntimeMeta(data)) changed = true
    if (data?.transcribe) state.transcribe = data.transcribe
    if (data?.remarkable) state.remarkableStatus = data.remarkable
    if (state.noteSheet) syncNoteSheetControls()
    else if (state.view === 'listen') updateNoteButtonAvailabilityOnly()
    if (changed && !state.loadingLibrary) render()
  } catch {}
}

async function openFolderSheet() {
  state.cardMenuBookId = null
  state.folderSheet = {
    loading: true,
    saving: false,
    rescanning: false,
    input: libraryFolderPath(),
    folders: [],
    error: '',
  }
  render()
  try {
    const data = await apiJson('GET', 'api/folder')
    if (!state.folderSheet) return
    if (data?.folder) {
      state.libraryFolder = data.folder
      state.folderSheet.input = data.folder.path || libraryFolderPath()
    }
    state.folderSheet.folders = Array.isArray(data?.folders) ? data.folders : []
    state.folderSheet.loading = false
    render()
  } catch (err) {
    if (!state.folderSheet) return
    state.folderSheet.loading = false
    state.folderSheet.error = err?.message || 'Could not load vault folders.'
    render()
  }
}

function closeFolderSheet() {
  if (!state.folderSheet || state.folderSheet.saving) return
  state.folderSheet = null
  render()
}

async function saveLibraryFolder(rawPath = state.folderSheet?.input, { create = false } = {}) {
  const sheet = state.folderSheet
  const check = validateFolderInput(rawPath)
  if (!check.ok) {
    if (sheet) { sheet.error = check.error; render() }
    return false
  }
  if (sheet) {
    sheet.saving = true
    sheet.error = ''
    render()
  }
  try {
    const out = await apiJson('PUT', 'api/folder', { path: check.path, create })
    if (out?.folder) state.libraryFolder = out.folder
    state.books = out.books || []
    state.remarkableStatus = out.remarkable || null
    applyRuntimeMeta(out)
    bookContentsCache.clear()
    loadedCovers.clear()
    failedCovers.clear()
    state.bookSheet = null
    state.cardMenuBookId = null
    if (state.folderSheet) state.folderSheet = null
    const count = state.books.length
    showFlash(
      `Library folder set to ${state.libraryFolder.path} (${count} ${count === 1 ? 'book' : 'books'}).`,
      4000,
    )
    render()
    syncRemarkablePolling()
    return true
  } catch (err) {
    if (state.folderSheet) {
      state.folderSheet.saving = false
      state.folderSheet.error = err?.message || 'Could not change library folder.'
      render()
    } else {
      showFlash(err?.message || 'Could not change library folder.', 4500)
    }
    return false
  }
}

async function rescanLibraryFolder() {
  const sheet = state.folderSheet
  if (sheet) {
    sheet.rescanning = true
    sheet.error = ''
    render()
  }
  try {
    await loadLibrary({ rescan: true })
    if (state.folderSheet) {
      const data = await apiJson('GET', 'api/folder')
      if (state.folderSheet) {
        if (data?.folder) state.libraryFolder = data.folder
        state.folderSheet.folders = Array.isArray(data?.folders) ? data.folders : state.folderSheet.folders
        state.folderSheet.rescanning = false
      }
    }
    const count = state.books.length
    showFlash(`Rescanned ${libraryFolderPath()} — ${count} ${count === 1 ? 'book' : 'books'}.`, 3200)
    render()
  } catch (err) {
    if (state.folderSheet) {
      state.folderSheet.rescanning = false
      state.folderSheet.error = err?.message || 'Could not rescan folder.'
      render()
    }
  }
}

async function openVoiceSheet() {
  state.voiceSheet = {
    loading: true,
    filter: 'all',
    samplePreview: null,
    playingVoice: null,
    loadingVoice: null,
    savingVoice: null,
    savedVoice: null,
    error: '',
  }
  render()
  try {
    const qs = new URLSearchParams()
    if (state.book?.id) qs.set('book_id', state.book.id)
    const curUnitId = state.units[state.unitIndex]?.id
    if (state.book?.id && curUnitId) qs.set('unit_id', curUnitId)
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    const data = await apiJson('GET', `api/voice${suffix}`)
    if (!state.voiceSheet) return
    if (typeof data?.voice === 'string' && data.voice.trim()) state.voice = data.voice.trim()
    if (data?.speech) { state.speech = data.speech; state.speechLoaded = true }
    if (Array.isArray(data?.voices) && data.voices.length) state.voices = data.voices
    state.voiceSheet.samplePreview = data?.sample_preview || null
    state.voiceSheet.loading = false
    render()
  } catch (err) {
    if (!state.voiceSheet) return
    state.voiceSheet.loading = false
    state.voiceSheet.error = err?.message || 'Could not load voice settings.'
    render()
  }
}

function closeVoiceSheet() {
  if (!state.voiceSheet) return
  stopVoiceSample({ redraw: false })
  state.voiceSheet = null
  render()
}

async function playVoiceSample(voiceId) {
  if (!state.voiceSheet) return
  const same = state.voiceSheet.playingVoice === voiceId || state.voiceSheet.loadingVoice === voiceId
  stopVoiceSample({ redraw: false })
  state.voiceSheet.error = ''
  if (same) {
    render()
    return
  }

  // Pause book playback so sample never fights the main player
  if (state.playing || !audioEl.paused) {
    pausePlayback()
  }

  const ticket = ++sampleTicket
  state.voiceSheet.loadingVoice = voiceId
  state.voiceSheet.playingVoice = null
  render()

  try {
    const payload = { voice: voiceId }
    if (state.book?.id) {
      payload.book_id = state.book.id
      const curUnitId = state.units[state.unitIndex]?.id
      if (curUnitId) payload.unit_id = curUnitId
    }
    const data = await apiJson('POST', 'api/voice/sample', payload)
    if (ticket !== sampleTicket || !state.voiceSheet) return

    if (data?.text && data?.source === 'tts') {
      state.voiceSheet.samplePreview = {
        ...(state.voiceSheet.samplePreview || {}),
        book_id: data.book_id ?? state.voiceSheet.samplePreview?.book_id ?? null,
        book_title: data.book_title ?? state.voiceSheet.samplePreview?.book_title ?? null,
        unit_id: data.unit_id ?? state.voiceSheet.samplePreview?.unit_id ?? null,
        text: data.text,
        mode: 'tts',
      }
    }
    sampleAudioEl.src = data.audio_url
    state.voiceSheet.loadingVoice = null
    state.voiceSheet.playingVoice = voiceId
    render()
    await sampleAudioEl.play()
    // Keep Media Session bound to the book (paused) or clear if no book is open
    restoreMediaSessionAfterSample()
  } catch (err) {
    if (ticket !== sampleTicket || !state.voiceSheet) return
    stopVoiceSample({ redraw: false })
    state.voiceSheet.error = err?.message || `Couldn’t play ${voiceId}’s sample.`
    render()
  }
}

async function selectVoice(voiceId) {
  if (!voiceId) return
  if (state.voiceSheet) {
    state.voiceSheet.error = ''
    state.voiceSheet.savingVoice = voiceId
    render()
  }
  try {
    const res = await apiJson('PUT', 'api/voice', { voice: voiceId })
    const saved = res?.voice || voiceId
    const changed = saved !== state.voice
    state.voice = saved

    // Flush the ahead-buffer when changing voice mid-book so the next paragraph uses the new voice
    if (changed && bufferMgr) {
      const midParagraph = state.currentTime >= 0.25 || state.playing
      bufferMgr.setVoice(saved, { preserveCurrent: midParagraph })
      if (midParagraph) {
        player.truncateAfterCurrentUnit()
        if (player.wantPlaying) triggerServerPrefetch(state.unitIndex + 1)
      } else {
        player.reset()
        player.unitIndex = state.unitIndex
        player.localTime = state.currentTime
      }
    }
    if (state.voiceSheet) {
      state.voiceSheet.savingVoice = null
      state.voiceSheet.savedVoice = saved
    }
    if (state.view === 'listen') renderStatusRowOnly()
    render()
  } catch (err) {
    if (state.voiceSheet) {
      state.voiceSheet.savingVoice = null
      state.voiceSheet.error = err?.message || 'Could not save voice.'
    } else {
      showFlash(`Could not save voice: ${err.message}`)
    }
    render()
  }
}

function applyUpdatedBook(updated) {
  if (!updated?.id) return
  const idx = state.books.findIndex((x) => x.id === updated.id)
  if (idx >= 0) state.books[idx] = updated
  if (state.book?.id === updated.id) {
    state.book = updated
    state.engagedInBook = updated.status === 'reading'
  }
  if (state.bookSheet?.bookId === updated.id) {
    state.bookSheet.summary = updated
  }
}

function syncRemarkablePolling() {
  if (!state.remarkableAvailable) {
    if (rmPollTimer) {
      clearTimeout(rmPollTimer)
      rmPollTimer = null
    }
    return
  }
  const anyBusy = state.books.some((b) => ['preparing', 'sending', 'removing'].includes(rmStateOf(b)))
    || (state.bookSheet?.summary && ['preparing', 'sending', 'removing'].includes(rmStateOf(state.bookSheet.summary)))
  if (anyBusy && !rmPollTimer) {
    rmPollTimer = setTimeout(async () => {
      rmPollTimer = null
      await refreshLibrarySilently()
    }, 1500)
  } else if (!anyBusy && rmPollTimer) {
    clearTimeout(rmPollTimer)
    rmPollTimer = null
  }
}

async function refreshLibrarySilently() {
  try {
    const data = await apiJson('GET', 'api/books')
    state.books = data.books || []
    state.remarkableStatus = data.remarkable || null
    applyRuntimeMeta(data)
    if (state.bookSheet) {
      const fresh = state.books.find((b) => b.id === state.bookSheet.bookId)
      if (fresh) state.bookSheet.summary = fresh
    }
    if (state.book) {
      const fresh = state.books.find((b) => b.id === state.book.id)
      if (fresh) state.book = fresh
    }
    render()
  } catch {}
  syncRemarkablePolling()
}

async function loadLibrary({ rescan = false } = {}) {
  state.loadingLibrary = state.books.length === 0
  render()
  try {
    const data = await apiJson('GET', `api/books${rescan ? '?rescan=1' : ''}`)
    state.books = data.books || []
    state.remarkableStatus = data.remarkable || null
    applyRuntimeMeta(data)
  } catch (err) {
    showFlash(`Could not load library: ${err.message}`)
  } finally {
    state.loadingLibrary = false
    render()
    syncRemarkablePolling()
  }
}

function openBookSheet(bookId) {
  state.cardMenuBookId = null
  const existing = state.books.find((b) => b.id === bookId) || (state.book?.id === bookId ? state.book : null)
  if (!existing) return
  state.bookSheet = {
    bookId,
    summary: existing,
    contents: bookContentsCache.get(bookId) || null,
    contentsOpen: false,
    contentsLoading: false,
    contentsError: '',
    statusMenuOpen: false,
  }
  render()
}

async function toggleSheetContents() {
  const sheet = state.bookSheet
  if (!sheet) return
  const nextOpen = !sheet.contentsOpen
  sheet.contentsOpen = nextOpen
  if (!nextOpen) {
    render()
    return
  }
  if (sheet.contents || sheet.contentsLoading) {
    render()
    return
  }
  const targetId = sheet.bookId
  sheet.contentsLoading = true
  sheet.contentsError = ''
  render()
  try {
    const data = await apiJson('GET', `api/books/${encodeURIComponent(targetId)}/contents`)
    bookContentsCache.set(targetId, data)
    if (data?.book) applyUpdatedBook(data.book)
    if (state.bookSheet?.bookId !== targetId) return
    state.bookSheet.contents = data
    state.bookSheet.contentsLoading = false
    render()
  } catch (err) {
    if (state.bookSheet?.bookId !== targetId) return
    state.bookSheet.contentsLoading = false
    state.bookSheet.contentsError = err?.message || 'Could not load contents.'
    render()
  }
}

async function sendBookToRemarkable(bookId, device) {
  state.cardMenuBookId = null
  const existing = state.books.find((b) => b.id === bookId) || state.bookSheet?.summary
  if (existing) {
    applyUpdatedBook(withTabletState(existing, device, { state: 'preparing' }))
    render()
  }
  try {
    const out = await apiJson('POST', `api/books/${encodeURIComponent(bookId)}/remarkable/send`, { device })
    if (out?.book) applyUpdatedBook(out.book)
    render()
    syncRemarkablePolling()
  } catch (err) {
    showFlash(err?.message || 'Couldn’t start sending to reMarkable.', 4200)
    await refreshLibrarySilently()
  }
}

async function removeBookFromRemarkable(bookId, device) {
  state.cardMenuBookId = null
  const existing = state.books.find((b) => b.id === bookId) || state.bookSheet?.summary
  const many = existing ? rmTabletsFor(existing).length > 1 : false
  if (existing) {
    applyUpdatedBook(withTabletState(existing, device, { state: 'removing' }))
    render()
  }
  try {
    const out = await apiJson('POST', `api/books/${encodeURIComponent(bookId)}/remarkable/remove`, { device })
    if (out?.book) applyUpdatedBook(out.book)
    render()
    syncRemarkablePolling()
    showFlash(`Moved ${many ? `the ${RM_SHORT[device]} copy` : 'Loam’s copy'} to your reMarkable trash. Your notes stay in Loam.`, 4200)
  } catch (err) {
    showFlash(err?.message || 'Couldn’t remove this book from reMarkable.', 4200)
    await refreshLibrarySilently()
  }
}

function closeBookSheet() {
  if (!state.bookSheet) return
  state.bookSheet = null
  render()
}

async function setBookStatus(bookId, nextStatus) {
  state.cardMenuBookId = null
  try {
    const out = await apiJson('PATCH', `api/books/${encodeURIComponent(bookId)}`, { status: nextStatus })
    const updated = out.book
    applyUpdatedBook(updated)
    if (state.bookSheet?.bookId === bookId) {
      state.bookSheet.statusMenuOpen = false
    }
    render()
  } catch (err) {
    showFlash(err.message)
  }
}

async function openBook(bookId, view = 'listen', { chapterIndex = null } = {}) {
  detachNoteWindowPointerListeners()
  notePress.reset()
  if (state.recording) cancelHoldToSpeak()
  if (state.noteSheet) closeNoteSheet({ silent: true })
  dismissNoteToast({ redraw: false })
  player.reset()
  state.bookSheet = null
  state.view = view
  state.preparingUnit = true
  state.playbackError = ''
  state.bufferingLate = false
  state.waitingForNetwork = false
  state.selectedSentId = null
  state.chapterDrawerOpen = false
  state.jumpSheet = null
  lastScrolledUnitIndex = -1
  lastMediaMetaKey = ''
  render()

  try {
    const detail = await apiJson('GET', `api/books/${encodeURIComponent(bookId)}`)
    state.book = detail.book
    state.chapters = detail.chapters || []
    state.totalUnits = detail.unit_count || 0
    state.marks = detail.marks || []
    try { localStorage.setItem(STORAGE_LAST_BOOK_KEY, bookId) } catch {}

    const allUnits = []
    for (let from = 0; from < state.totalUnits; from += 250) {
      const page = await apiJson('GET', `api/books/${encodeURIComponent(bookId)}/units?from=${from}&count=250`)
      allUnits.push(...(page.units || []))
    }
    state.units = allUnits

    // Determine starting unit: explicit chapter jump > saved place (only for Reading) > bodymatter start
    const saved = state.book.status === 'reading' ? state.book.place : null
    let startUnit = Number.isInteger(detail.start_unit_index)
      ? Math.max(0, Math.min(state.units.length - 1, detail.start_unit_index))
      : 0
    let startOffset = 0
    if (chapterIndex !== null && state.chapters[chapterIndex]) {
      const targetCh = state.chapters[chapterIndex]
      startUnit = targetCh.first_text_unit_index ?? targetCh.first_unit_index ?? 0
      startOffset = 0
    } else if (saved) {
      if (saved.unit_id) {
        const idx = state.units.findIndex((u) => u.id === saved.unit_id)
        if (idx >= 0) startUnit = idx
      } else if (typeof saved.unit_index === 'number') {
        startUnit = Math.max(0, Math.min(state.units.length - 1, saved.unit_index))
      }
      startOffset = Number(saved.offset_s) || 0
    }

    state.lastHeardSentId = null
    state.prevUnitHeardSentId = null
    state.sessionPlayedS = 0
    state.lastTickAudioTime = null
    state.engagedInBook = state.book.status === 'reading'
    state.placeDirty = false

    initBufferForBook()
    initMarkController()
    registerMediaSessionHandlers()

    state.unitIndex = startUnit
    state.currentTime = startOffset
    player.unitIndex = startUnit
    player.localTime = startOffset
    state.textChapterIndex = chapterIndex !== null ? chapterIndex : (state.units[startUnit]?.chapter_index ?? 0)
    state.preparingUnit = false
    updateMediaSessionMetadata()

    if (view === 'listen') {
      render()
      // #6: Prepare ONLY this single first paragraph, without saving place or flipping status!
      loadUnit(startUnit, { autoplay: false, seekTime: startOffset, savePlace: false })
    } else if (view === 'text') {
      await loadTextChapter(state.textChapterIndex)
    } else if (view === 'note') {
      await loadBookNote()
    }
  } catch (err) {
    state.preparingUnit = false
    showFlash(`Could not open book: ${err.message}`)
    state.view = 'library'
    render()
  }
}

async function loadTextChapter(chIdx) {
  if (!state.book) return
  state.textChapterIndex = Math.max(0, Math.min(state.chapters.length - 1, chIdx))
  state.textChapterData = null
  state.selectedSentId = null
  render()
  try {
    state.textChapterData = await apiJson(
      'GET',
      `api/books/${encodeURIComponent(state.book.id)}/chapter/${state.textChapterIndex}`,
    )
  } catch (err) {
    showFlash(`Could not load chapter: ${err.message}`)
  }
  render()
  const mainPane = document.querySelector('.text-main-pane')
  if (mainPane) mainPane.scrollTop = 0
  else window.scrollTo({ top: 0 })
}

async function loadBookNote() {
  if (!state.book) return
  state.noteData = null
  render()
  try {
    state.noteData = await apiJson('GET', `api/books/${encodeURIComponent(state.book.id)}/note`)
    state.marks = state.noteData.marks || []
    if (state.book?.remarkable?.new_from_remarkable > 0) {
      apiJson('POST', `api/books/${encodeURIComponent(state.book.id)}/remarkable/seen`, {})
        .then((res) => { if (res?.book && state.book?.id === res.book.id) state.book = res.book })
        .catch(() => {})
    }
  } catch (err) {
    showFlash(`Could not load book note: ${err.message}`)
  }
  render()
}

async function switchView(nextView) {
  if (nextView === 'library') {
    detachNoteWindowPointerListeners()
    notePress.reset()
    if (state.recording) cancelHoldToSpeak()
    if (state.noteSheet) closeNoteSheet({ silent: true })
    dismissNoteToast({ redraw: false })
    pausePlayback()
    state.view = 'library'
    state.chapterDrawerOpen = false
    state.selectedSentId = null
    await loadLibrary()
    return
  }
  if (!state.book) return
  if (state.view === nextView) return
  state.view = nextView
  state.chapterDrawerOpen = false
  state.jumpSheet = null
  if (nextView === 'text') {
    const ch = state.units[state.unitIndex]?.chapter_index ?? state.textChapterIndex ?? 0
    await loadTextChapter(ch)
  } else if (nextView === 'note') {
    await loadBookNote()
  } else if (nextView === 'listen') {
    lastScrolledUnitIndex = -1
    render()
    if (!state.unitMeta || state.unitMeta.unit_id !== state.units[state.unitIndex]?.id) {
      loadUnit(state.unitIndex, { autoplay: false, seekTime: state.currentTime, savePlace: false })
    }
  }
}

async function uploadBookFile(file) {
  if (!file) return
  showFlash(`Adding “${file.name}”…`, 6000)
  const form = new FormData()
  form.append('file', file, file.name)
  try {
    const res = await fetch('api/books/upload?source=upload', {
      method: 'POST',
      body: form,
      credentials: 'same-origin',
    })
    const data = await res.json().catch(() => ({}))
    if (!res.ok) throw new Error(data?.error || `Upload failed (${res.status})`)
    await loadLibrary()
    showFlash(
      data.duplicate
        ? `“${bookTitle(data.book)}” is already in your library.`
        : `Added “${bookTitle(data.book)}” to Want to read.`,
      4200,
    )
  } catch (err) {
    showFlash(`Could not add book: ${err.message}`, 5000)
  }
}

function openNoteInFiles(notePath) {
  const href = '/files/vault/' + notePath.split('/').map(encodeURIComponent).join('/')
  if (window.parent && window.parent !== window) {
    window.parent.postMessage({ reading: 'open', href }, location.origin)
  } else {
    location.assign(href)
  }
}

// ---------------- Lightweight Incremental DOM Updates ----------------

function updateListenLiveHighlights() {
  if (document.hidden) return
  const activeIdx = activeSentenceIndex()
  const spans = document.querySelectorAll('.listen-active-sents .sent-span')
  let activeSpan = null
  let changedActive = false
  spans.forEach((el, i) => {
    const wasNow = el.classList.contains('now')
    const isNow = i === activeIdx
    el.classList.toggle('past', i < activeIdx)
    el.classList.toggle('now', isNow)
    el.classList.toggle('next', i > activeIdx)
    if (isNow) {
      activeSpan = el
      if (!wasNow) changedActive = true
    }
  })
  if (changedActive && activeSpan) {
    const stage = document.querySelector('.listen-stage')
    if (stage) {
      const sRect = stage.getBoundingClientRect()
      const fRect = activeSpan.getBoundingClientRect()
      if (fRect.top < sRect.top + 12 || fRect.bottom > sRect.bottom - 16) {
        const relTop = fRect.top - sRect.top + stage.scrollTop
        stage.scrollTo({ top: Math.max(0, relTop - 24), behavior: 'smooth' })
      }
    }
  }
  const dq = document.querySelector('.drive-mark .drive-quote')
  if (dq) {
    const q = markTargetQuote()
    const txt = q ? `“${q}”` : ''
    if (dq.textContent !== txt) dq.textContent = txt
  }
  if (state.scrubbing) return
  const chProgress = computeChapterProgress()
  const pct = Math.min(100, Math.max(0, chProgress.pct))
  const fill = document.querySelector('.prog-fill')
  const thumb = document.querySelector('.prog-thumb')
  if (fill) fill.style.width = `${pct}%`
  if (thumb) thumb.style.left = `${pct}%`
  const bar = document.querySelector('.prog-bar')
  if (bar) bar.setAttribute('aria-valuenow', String(Math.round(pct)))
  const elElapsed = document.querySelector('[data-clock="elapsed"]')
  const elRemain = document.querySelector('[data-clock="remain"]')
  if (elElapsed) elElapsed.textContent = fmtClock(chProgress.elapsedS)
  if (elRemain) elRemain.textContent = `−${fmtClock(chProgress.remainS)}`
}

function updateWaveBarsOnly() {
  const bars = document.querySelectorAll('.speak-btn .wave i, .drive-wave i')
  bars.forEach((b, i) => {
    b.style.height = `${state.waveLevels[i] || 10}px`
  })
}

function bufferStatusDisplay() {
  const s = state.bufferStats
  if (state.waitingForNetwork) return { dot: 'offline', text: 'Paused · waiting for connection' }
  if (state.bufferingLate) return { dot: 'loading', text: 'Buffering next paragraph…' }
  if (state.preparingUnit) return { dot: 'loading', text: 'Preparing…' }
  if (state.playbackError) return { dot: 'offline', text: state.playbackError }
  if (s?.offline) return { dot: 'offline', text: `Offline · ${Math.max(0, Math.round(s.aheadReadyS / 60))}m cached` }
  if (s && s.aheadReadyS >= 60) {
    const aheadM = Math.round(s.aheadReadyS / 60)
    const behindM = Math.round(s.behindReadyS / 60)
    return { dot: '', text: behindM > 0 ? `${aheadM}m ahead · ${behindM}m behind` : `${aheadM}m ahead` }
  }
  if (s?.loadingCount) return { dot: 'loading', text: 'Buffering…' }
  return { dot: 'idle', text: state.voice || 'Aoede' }
}

// The player only speaks about the buffer when something is wrong.
function bufferHasIssue(disp) {
  return disp.dot === 'offline' || !!state.bufferingLate
}

function renderStatusRowOnly() {
  if (document.hidden) return
  const el = document.querySelector('.buffer-pill')
  if (!el) return
  const disp = bufferStatusDisplay()
  const dot = el.querySelector('.buffer-dot')
  const txt = el.querySelector('.buffer-text')
  if (dot) dot.className = `buffer-dot${disp.dot ? ` ${disp.dot}` : ''}`
  if (txt) txt.textContent = disp.text
  el.classList.toggle('has-issue', bufferHasIssue(disp))
}

function computeChapterProgress() {
  const u = state.units[state.unitIndex]
  const chIdx = u?.chapter_index ?? 0
  const ch = state.chapters[chIdx]
  const label = shortChapterLabel(ch, chIdx)

  let elapsedS = 0
  let totalS = 0
  for (const unit of state.units) {
    if (unit.chapter_index !== chIdx) continue
    const ready = bufferMgr?.getReady(unit.unit_index)
    const d = ready?.duration_s || Number(unit.est_duration_s) || 8
    if (unit.unit_index < state.unitIndex) elapsedS += d
    else if (unit.unit_index === state.unitIndex) elapsedS += Math.min(d, state.currentTime || 0)
    totalS += d
  }
  totalS = Math.max(1, totalS)
  return {
    label,
    elapsedS,
    remainS: Math.max(0, totalS - elapsedS),
    totalS,
    pct: (elapsedS / totalS) * 100,
  }
}

function seekChapterFraction(frac) {
  const u = state.units[state.unitIndex]
  const chIdx = u?.chapter_index ?? 0
  const chUnits = state.units.filter((x) => x.chapter_index === chIdx)
  if (!chUnits.length) return
  clearRemarkableBannerLocal()
  const clamped = Math.max(0, Math.min(1, frac))
  // Map fraction across chapter duration for accurate scrubbing
  const durs = chUnits.map((unit) => {
    const ready = bufferMgr?.getReady(unit.unit_index)
    return ready?.duration_s || Number(unit.est_duration_s) || 8
  })
  const totalS = durs.reduce((a, b) => a + b, 0) || 1
  const targetS = clamped * totalS
  let acc = 0
  for (let i = 0; i < chUnits.length; i += 1) {
    if (acc + durs[i] >= targetS || i === chUnits.length - 1) {
      const within = Math.max(0, Math.min(durs[i] - 0.2, targetS - acc))
      if (chUnits[i].unit_index === state.unitIndex && player.isLoadedFor(chUnits[i].id)) {
        seekInCurrentUnit(within)
      } else {
        loadUnit(chUnits[i].unit_index, { autoplay: state.playing, seekTime: within })
      }
      return
    }
    acc += durs[i]
  }
}

// ---------------- SVG Icons ----------------

const svg = (pathD, size = 18) => {
  const el = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  el.setAttribute('viewBox', '0 0 24 24')
  el.setAttribute('width', String(size))
  el.setAttribute('height', String(size))
  el.setAttribute('fill', 'none')
  el.setAttribute('stroke', 'currentColor')
  el.setAttribute('stroke-width', '2')
  el.setAttribute('stroke-linecap', 'round')
  el.setAttribute('stroke-linejoin', 'round')
  el.setAttribute('aria-hidden', 'true')
  el.innerHTML = pathD
  return el
}

const ICONS = {
  back: () => svg('<path d="M15 18l-6-6 6-6"/>', 18),
  chevronDown: (sz = 14) => svg('<path d="M6 9l6 6 6-6"/>', sz),
  chevronRight: (sz = 14) => svg('<path d="M9 18l6-6-6-6"/>', sz),
  play: (sz = 22) => svg('<path d="M6.6 4.9v14.2c0 .8.9 1.3 1.6.9l11.2-7.1c.6-.4.6-1.3 0-1.7L8.2 4c-.7-.4-1.6.1-1.6.9z" fill="currentColor" stroke="none"/>', sz),
  stop: (sz = 22) => svg('<rect x="6" y="6" width="12" height="12" rx="2.6" fill="currentColor" stroke="none"/>', sz),
  pause: (sz = 22) => svg('<rect x="6.2" y="4.5" width="4" height="15" rx="1.6" fill="currentColor" stroke="none"/><rect x="13.8" y="4.5" width="4" height="15" rx="1.6" fill="currentColor" stroke="none"/>', sz),
  prev: (sz = 22) => svg('<path d="M8.5 4.5L4 9l4.5 4.5"/><path d="M4 9h10a5.5 5.5 0 010 11h-4"/>', sz),
  next: (sz = 22) => svg('<path d="M15.5 4.5L20 9l-4.5 4.5"/><path d="M20 9H10a5.5 5.5 0 000 11h4"/>', sz),
  car: (sz = 18) => svg('<path d="M5 16.5V12l1.8-4.6A2 2 0 018.7 6h6.6a2 2 0 011.9 1.4L19 12v4.5"/><path d="M4 16.5h16v1.8a1 1 0 01-1 1h-1.5a1 1 0 01-1-1v-.8h-9v.8a1 1 0 01-1 1H5a1 1 0 01-1-1z"/><path d="M5 12h14"/><circle cx="8" cy="14.4" r=".6" fill="currentColor"/><circle cx="16" cy="14.4" r=".6" fill="currentColor"/>', sz),
  bookmark: (sz = 18) => svg('<path d="M6.5 3.5h11a1 1 0 011 1v16l-6.5-4.2L5.5 20.5v-16a1 1 0 011-1z"/>', sz),
  search: () => svg('<circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35"/>', 15),
  plus: () => svg('<path d="M12 5v14M5 12h14"/>', 15),
  close: (sz = 17) => svg('<path d="M18 6L6 18M6 6l12 12"/>', sz),
  check: (sz = 14) => svg('<path d="M20 6L9 17l-5-5"/>', sz),
  list: (sz = 15) => svg('<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>', sz),
  more: (sz = 18) => svg('<circle cx="12" cy="12" r="1.4" fill="currentColor" stroke="none"/><circle cx="5" cy="12" r="1.4" fill="currentColor" stroke="none"/><circle cx="19" cy="12" r="1.4" fill="currentColor" stroke="none"/>', sz),
  mic: (sz = 14) => svg('<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0014 0M12 17v5M8 22h8"/>', sz),
  pen: (sz = 14) => svg('<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4L16.5 3.5z"/>', sz),
  bookInfo: (sz = 17) => svg('<path d="M4 19.5A2.5 2.5 0 016.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 014 19.5v-15A2.5 2.5 0 016.5 2z"/>', sz),
  external: (sz = 13) => svg('<path d="M18 13v6a2 2 0 01-2 2H5a2 2 0 01-2-2V8a2 2 0 012-2h6M15 3h6v6M10 14L21 3"/>', sz),
  voice: (sz = 17) => svg('<path d="M4 10v4M8 7v10M12 4v16M16 7v10M20 10v4"/>', sz),
  stop: (sz = 14) => svg('<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>', sz),
  folder: (sz = 14) => svg('<path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2V7z"/>', sz),
  refresh: (sz = 14) => svg('<path d="M21 12a9 9 0 11-2.64-6.36"/><path d="M21 3v6h-6"/>', sz),
}

// ---------------- Shared Visual Components ----------------

function renderCoverTile(book, { eager = false, size = 'md', className = '', showProgress = false, showFinished = false } = {}) {
  const title = bookTitle(book)
  const author = bookAuthor(book)
  const pal = COVER_PALETTES[hashString(title) % COVER_PALETTES.length]
  const pct = book.status === 'reading' ? Math.round(Number(readingPlace(book).progress_pct || 0)) : 0

  let imgNode = null
  if (book.has_cover && !failedCovers.has(book.id)) {
    const alreadyLoaded = loadedCovers.has(book.id)
    imgNode = h('img', {
      class: `cover-img${alreadyLoaded ? ' loaded' : ''}`,
      src: book.cover_url,
      alt: '',
      loading: eager ? 'eager' : 'lazy',
      decoding: 'async',
      onload: (e) => {
        loadedCovers.add(book.id)
        e.currentTarget.classList.add('loaded')
        e.currentTarget.parentElement?.classList.add('cover-ready')
      },
      onerror: (e) => {
        failedCovers.add(book.id)
        e.currentTarget.remove()
      },
    })
  }

  return h('div', {
    class: `cover-frame size-${size}${className ? ` ${className}` : ''}${imgNode && loadedCovers.has(book.id) ? ' cover-ready' : ''}`,
    style: { '--cover-bg': pal[0], '--cover-fg': pal[1], '--cover-rule': pal[2] },
  },
    h('div', { class: 'cover-fallback', 'aria-hidden': imgNode ? 'true' : null },
      h('div', {},
        h('div', { class: 'cover-fb-title', text: title }),
        h('span', { class: 'cover-fb-rule' }),
      ),
      author ? h('div', { class: 'cover-fb-author', text: author }) : null,
    ),
    imgNode,
    showProgress && pct > 0
      ? h('div', { class: 'cover-progress-edge' }, h('i', { style: { width: `${Math.max(3, pct)}%` } }))
      : null,
    showFinished && book.status === 'finished'
      ? h('div', { class: 'tile-badge-finished', title: 'Finished' }, ICONS.check(12))
      : null,
  )
}

function renderBookTopbar(activeView) {
  return h('header', { class: 'book-topbar' },
    h('div', { class: 'book-topbar-left' },
      h('button', {
        class: 'nav-back',
        type: 'button',
        onclick: () => switchView('library'),
      }, ICONS.back(), 'Library'),
    ),
    h('nav', { class: 'view-seg', role: 'tablist', 'aria-label': 'Reading mode' },
      ...[
        ['listen', 'Listen'],
        ['text', 'Text'],
        ['note', 'Notes'],
      ].map(([id, label]) =>
        h('button', {
          class: `view-seg-btn${activeView === id ? ' on' : ''}`,
          type: 'button',
          role: 'tab',
          'aria-selected': String(activeView === id),
          onclick: () => switchView(id),
        }, label),
      ),
    ),
    h('div', { class: 'book-topbar-right' },
      activeView === 'listen'
        ? h('button', {
            class: `drive-toggle${state.drive ? ' on' : ''}`,
            type: 'button',
            'aria-pressed': String(state.drive),
            title: state.drive ? 'Drive mode is on: tap for the normal player' : 'Drive mode: big buttons, no text',
            'data-action': 'toggle-drive',
            onclick: toggleDrive,
          }, ICONS.car(18), h('span', { text: 'Drive' }))
        : null,
      h('button', {
        class: `icon-btn${activeView === 'listen' ? ' topbar-voice' : ''}`,
        type: 'button',
        title: `Narration voice (${state.voice})`,
        'aria-label': `Narration voice: ${state.voice}`,
        'data-action': 'open-voice',
        onclick: openVoiceSheet,
      }, ICONS.voice(17)),
      h('button', {
        class: 'icon-btn',
        type: 'button',
        title: 'Book details & status',
        'aria-label': 'Book details and status',
        onclick: () => state.book && openBookSheet(state.book.id),
      }, ICONS.bookInfo(17)),
    ),
  )
}

function renderChapterRows(activeChIdx, onSelectChapter) {
  return state.chapters.map((c) =>
    h('button', {
      class: `chapter-row${c.index === activeChIdx ? ' on' : ''}${c.is_front_matter ? ' is-fm' : ''}`,
      type: 'button',
      'data-ch-index': String(c.index),
      onclick: () => onSelectChapter(c),
    },
      h('span', { text: c.title }),
      c.page ? h('span', { class: 'chapter-page', text: `p. ${c.page}` }) : null,
    ),
  )
}

function renderDesktopChapterRail(activeChIdx, onSelectChapter) {
  const b = state.book
  return h('aside', { class: 'chapter-rail', 'aria-label': 'Book chapters' },
    h('button', {
      class: 'rail-book',
      type: 'button',
      title: 'Open book details',
      onclick: () => openBookSheet(b.id),
    },
      renderCoverTile(b, { eager: true, size: 'sm', className: 'rail-book-cover' }),
      h('div', { class: 'rail-book-meta' },
        h('div', { class: 'rail-book-title', text: bookTitle(b) }),
        bookAuthor(b) ? h('div', { class: 'rail-book-author', text: bookAuthor(b) }) : null,
      ),
    ),
    h('div', { class: 'rail-kicker', text: `Contents · ${state.chapters.length}` }),
    h('div', { class: 'rail-list' }, ...renderChapterRows(activeChIdx, onSelectChapter)),
  )
}

// ---------------- Library View ----------------

function renderLibrary() {
  const q = state.search.trim().toLowerCase()
  const matchesQuery = (b) => {
    if (!q) return true
    const hay = `${bookTitle(b)} ${bookSubtitle(b)} ${bookAuthor(b)} ${b.title} ${b.author} ${b.filename}`.toLowerCase()
    return hay.includes(q)
  }

  const rmOn = state.remarkableAvailable
  const rmBooks = rmOn ? state.books.filter(isOnRemarkableFilter) : []
  const counts = {
    all: state.books.length,
    reading: state.books.filter((b) => b.status === 'reading').length,
    want_to_read: state.books.filter((b) => b.status === 'want_to_read').length,
    finished: state.books.filter((b) => b.status === 'finished').length,
    on_remarkable: rmBooks.length,
  }

  const tabs = [
    ['all', 'All'],
    ['reading', 'Reading'],
    ['want_to_read', 'Want to read'],
    ['finished', 'Finished'],
    ...(rmOn ? [['on_remarkable', 'On reMarkable']] : []),
  ]

  const isRmTab = rmOn && state.statusTab === 'on_remarkable'
  const activeTab = isRmTab ? 'on_remarkable' : (state.statusTab === 'on_remarkable' ? 'all' : state.statusTab)
  const inProgress = state.books.filter((b) => b.status === 'reading' && matchesQuery(b))
  const showContinueBand = !q && (activeTab === 'all' || activeTab === 'reading') && inProgress.length > 0

  const rmStateRank = { preparing: 0, sending: 1, removing: 2, failed: 3, synced: 4, in_finished: 5, none: 9 }
  const rmTabBooks = isRmTab
    ? [...rmBooks.filter(matchesQuery)].sort((a, b) => {
        const ra = rmStateRank[rmStateOf(a)] ?? 9
        const rb = rmStateRank[rmStateOf(b)] ?? 9
        if (ra !== rb) return ra - rb
        return bookTitle(a).localeCompare(bookTitle(b))
      })
    : []

  let shelfBooks = isRmTab
    ? []
    : state.books.filter((b) => {
        if (activeTab !== 'all' && b.status !== activeTab) return false
        return matchesQuery(b)
      })
  if (showContinueBand && activeTab === 'all') {
    const readingIds = new Set(inProgress.map((b) => b.id))
    shelfBooks = shelfBooks.filter((b) => !readingIds.has(b.id))
  } else if (showContinueBand && activeTab === 'reading') {
    shelfBooks = []
  }

  const rmPaired = state.remarkableStatus?.paired !== false

  const renderCardMenu = (b) => {
    const tabletItem = (t) => {
      const busy = RM_BUSY.includes(t.st)
      const on = t.st === 'synced' || t.st === 'in_finished'
      const text = t.st === 'preparing' ? `Preparing for ${t.label}…`
        : t.st === 'sending' ? `Sending to ${t.label}…`
          : t.st === 'removing' ? `Removing from ${t.label}…`
            : t.st === 'failed' ? (t.copy.on_remarkable ? `Retry ${t.label} sync` : `Retry send to ${t.label}`)
              : on ? `Remove from ${t.label}` : `Send to ${t.label}`
      return h('button', {
        class: `card-menu-item${on ? ' is-rm-remove' : ' is-rm-send'}`,
        type: 'button',
        role: 'menuitem',
        'data-action': on ? 'card-rm-remove' : 'card-rm-send',
        'data-device': t.id,
        disabled: busy || (!on && !rmPaired),
        title: !on && !rmPaired ? 'Pair your reMarkable in Settings › Plugins › reMarkable' : null,
        onclick: (e) => {
          e.stopPropagation()
          if (on) removeBookFromRemarkable(b.id, t.id)
          else sendBookToRemarkable(b.id, t.id)
        },
      },
        h('span', { class: 'status-opt-left' },
          h('span', { class: `card-menu-dot ${on ? 'remove' : 'send'}` }),
          h('span', { text }),
        ),
      )
    }

    return h('div', {
      class: 'card-popover',
      role: 'menu',
      onclick: (e) => e.stopPropagation(),
    },
      ...(rmOn ? rmTabletsFor(b).map(tabletItem) : []),
      h('button', {
        class: 'card-menu-item',
        type: 'button',
        role: 'menuitem',
        'data-action': 'card-details',
        onclick: (e) => {
          e.stopPropagation()
          openBookSheet(b.id)
        },
      }, h('span', { text: 'Book details & contents' })),
      h('div', { class: 'card-menu-div', role: 'separator' }),
      ...[
        ['reading', 'Reading'],
        ['want_to_read', 'Want to read'],
        ['finished', 'Finished'],
      ].map(([val, lbl]) =>
        h('button', {
          class: `card-menu-item${b.status === val ? ' on' : ''}`,
          type: 'button',
          role: 'menuitemradio',
          'aria-checked': String(b.status === val),
          onclick: (e) => {
            e.stopPropagation()
            setBookStatus(b.id, val)
          },
        },
          h('span', { class: 'status-opt-left' },
            h('span', { class: `status-opt-dot ${val}` }),
            h('span', { text: lbl }),
          ),
          b.status === val ? ICONS.check(13) : null,
        ),
      ),
    )
  }

  const renderBookCard = (b, { showStatus = false } = {}) => {
    const at = readingPlace(b)
    const pct = Math.round(Number(at.progress_pct || 0))
    const chLabel = at.chapter_title
      ? shortChapterLabel({ title: at.chapter_title }, at.chapter_index ?? 0)
      : (at.chapter_index != null ? `Ch. ${at.chapter_index + 1}` : '')
    const metaLeft = b.status === 'reading'
      ? [chLabel || null, pct > 0 ? `${pct}%` : 'Just started'].filter(Boolean).join(' · ')
      : statusLabelOf(b.status)
    const metaRight = [
      b.mark_count ? `${b.mark_count} ${b.mark_count === 1 ? 'mark' : 'marks'}` : null,
      formatNoteCount(b.spoken_count, b.typed_count),
    ].filter(Boolean).join(' · ')

    const rm = b.remarkable || {}
    const menuOpen = state.cardMenuBookId === b.id

    const rmChips = []
    if (showStatus) {
      rmChips.push(h('span', { class: `rm-card-chip status-pill status-${b.status}`, text: statusLabelOf(b.status) }))
    }
    for (const line of rmOn ? rmStateLines(b) : []) {
      rmChips.push(line.state === 'failed'
        ? h('span', { class: 'rm-card-chip is-failed', 'data-rm-state': 'failed' },
            h('span', { text: line.text }),
            h('span', { class: 'rm-chip-sep', 'aria-hidden': 'true', text: '·' }),
            h('button', {
              class: 'rm-chip-retry',
              type: 'button',
              'data-action': 'card-rm-retry',
              onclick: (e) => {
                e.stopPropagation()
                sendBookToRemarkable(b.id, line.device)
              },
            }, 'Retry'),
          )
        : h('span', { class: `rm-card-chip ${line.tone}`, 'data-rm-state': line.state },
            line.busy ? h('span', { class: 'rm-mini-spinner', 'aria-hidden': 'true' }) : null,
            h('span', { text: line.text }),
          ))
    }
    if (rmOn && rm.new_from_remarkable > 0) {
      rmChips.push(h('span', { class: 'rm-card-chip new-marks', text: `${rm.new_from_remarkable} new from reMarkable` }))
    }
    for (const t of rmOn ? rmTabletsFor(b) : []) {
      if (!t.copy.fallback_page || t.st === 'none') continue
      rmChips.push(h('span', { class: 'rm-card-chip fallback-page', text: `Pick up at p. ${t.copy.fallback_page}${t.many ? ` on ${t.short}` : ''}` }))
    }

    return h('article', {
      class: `continue-card${menuOpen ? ' has-menu-open' : ''}`,
      'data-book-id': b.id,
      onclick: () => {
        if (state.cardMenuBookId) {
          state.cardMenuBookId = null
          render()
          return
        }
        if (b.status === 'reading') openBook(b.id, 'listen')
        else openBookSheet(b.id)
      },
    },
      renderCoverTile(b, { eager: true, size: 'md', className: 'continue-cover' }),
      h('div', { class: 'continue-body' },
        h('div', { class: 'continue-top' },
          h('div', { style: { minWidth: 0, flex: 1 } },
            h('h3', { class: 'continue-title', text: bookTitle(b) }),
            bookAuthor(b) ? h('div', { class: 'continue-author', text: bookAuthor(b) }) : null,
          ),
          h('div', { class: 'card-menu-wrap' },
            h('button', {
              class: `continue-more${menuOpen ? ' on' : ''}`,
              type: 'button',
              title: 'Book actions',
              'aria-label': `Actions for ${bookTitle(b)}`,
              'aria-haspopup': 'menu',
              'aria-expanded': String(menuOpen),
              'data-action': 'card-more',
              onclick: (e) => {
                e.stopPropagation()
                state.cardMenuBookId = menuOpen ? null : b.id
                render()
              },
            }, ICONS.more(17)),
            menuOpen ? renderCardMenu(b) : null,
          ),
        ),
        rmChips.length ? h('div', { class: 'rm-card-chips' }, ...rmChips) : null,
        b.status === 'reading'
          ? h('div', { class: 'continue-prog-wrap' },
              h('div', { class: 'continue-prog-bar' }, h('i', { style: { width: `${Math.max(pct > 0 ? 3 : 0, pct)}%` } })),
              h('div', { class: 'continue-prog-meta' },
                h('span', { text: metaLeft }),
                metaRight ? h('span', { text: metaRight }) : null,
              ),
            )
          : (metaRight
              ? h('div', { class: 'continue-prog-meta', style: { marginTop: '8px' } }, h('span', { text: metaRight }))
              : null),
        h('div', { class: 'continue-actions' },
          h('button', {
            class: 'btn btn-primary',
            type: 'button',
            onclick: (e) => {
              e.stopPropagation()
              openBook(b.id, 'listen')
            },
          }, ICONS.play(14), b.status === 'reading' ? 'Resume' : 'Listen'),
          showStatus
            ? h('button', {
                class: 'btn btn-secondary',
                type: 'button',
                onclick: (e) => {
                  e.stopPropagation()
                  openBookSheet(b.id)
                },
              }, 'Details')
            : null,
        ),
      ),
    )
  }

  const renderGridTile = (b, idx) => {
    const rmInfo = rmOn ? rmStateLines(b, { surface: 'tile' })[0] : null
    return h('button', {
      class: 'cover-tile',
      type: 'button',
      'data-book-id': b.id,
      onclick: () => openBookSheet(b.id),
    },
      renderCoverTile(b, {
        eager: idx < 24,
        size: 'md',
        showProgress: b.status === 'reading',
        showFinished: b.status === 'finished',
      }),
      h('div', { class: 'tile-title', text: bookTitle(b) }),
      bookAuthor(b) ? h('div', { class: 'tile-author', text: bookAuthor(b) }) : null,
      rmInfo
        ? h('div', { class: `tile-rm-line ${rmInfo.tone}`, 'data-rm-state': rmInfo.state, text: rmInfo.text })
        : null,
    )
  }

  const shelfTitle = q
    ? 'Results'
    : activeTab === 'want_to_read'
      ? 'Want to read'
      : activeTab === 'finished'
        ? 'Finished'
        : showContinueBand
          ? 'Shelf'
          : 'All books'

  const rmPaused = rmOn ? state.remarkableStatus?.paused_since : null
  const pausedInfo = rmPaused
    ? sanitizeEngineReason(state.remarkableStatus?.paused_reason, state.remarkableStatus?.paused_detail)
    : null
  const showUnpairedBanner = rmOn && !rmPaused && state.remarkableStatus?.paired === false && (isRmTab || counts.on_remarkable > 0)

  const isEmptyLibrary = !state.loadingLibrary && state.books.length === 0
  const folderPath = libraryFolderPath()
  const folderReady = Boolean(state.libraryFolder?.configured || state.libraryFolder?.exists)
  const noVoiceKey = isSpeechMissing()

  const renderFirstRunEmpty = () =>
    h('section', { class: 'empty-library', 'aria-label': 'Get started' },
      h('div', { class: 'empty-library-inner' },
        h('div', { class: 'empty-rule', 'aria-hidden': 'true' }),
        h('h2', { class: 'empty-title', text: 'Your shelf is empty' }),
        h('p', {
          class: 'empty-body',
          text: folderReady
            ? `No EPUB or PDF files in ${folderPath} yet. Add a file here, drop one onto the page, or share one to Commonplace from your phone — or point at a different folder in your vault.`
            : `Add an EPUB or PDF here, drop one onto the page, or share one to Commonplace from your phone. New books and their notes are saved in ${folderPath}, or you can point at a folder you already keep in your vault.`,
        }),
        h('div', { class: 'empty-actions' },
          h('button', {
            class: 'btn btn-primary',
            type: 'button',
            'data-action': 'empty-add-book',
            onclick: () => document.getElementById('file-upload-input')?.click(),
          }, ICONS.plus(), 'Add book'),
          h('button', {
            class: 'btn btn-secondary',
            type: 'button',
            'data-action': 'empty-choose-folder',
            onclick: openFolderSheet,
          }, ICONS.folder(14), 'Choose folder'),
        ),
        noVoiceKey
          ? h('div', { class: 'empty-key-block' },
              h('div', { class: 'empty-kicker', text: 'Listening' }),
              h('p', { class: 'empty-key-body' },
                'You can read and take notes right away. To have books read aloud, add a Google (Gemini) or OpenAI API key. Narration is generated on demand and billed per book to your own key.',
              ),
              renderApiKeysLink('Open API keys in Settings', 'empty-settings-link'),
            )
          : null,
      ),
    )

  return h('div', {
    class: 'library-wrap',
    onclick: (e) => {
      if (state.cardMenuBookId && !e.target.closest('.card-menu-wrap')) {
        state.cardMenuBookId = null
        render()
      }
    },
  },
    h('header', { class: 'library-head' },
      h('div', { class: 'library-head-main' },
        h('h1', { class: 'library-title', text: 'Library' }),
        h('p', { class: 'library-sub' },
          h('span', { text: `${state.books.length} ${state.books.length === 1 ? 'book' : 'books'}` }),
          h('span', { class: 'library-sub-sep', 'aria-hidden': 'true', text: '·' }),
          h('button', {
            class: 'library-folder-btn',
            type: 'button',
            'data-action': 'open-folder',
            title: `Library folder: ${folderPath} — click to change`,
            'aria-label': `Library folder: ${folderPath}. Change library folder`,
            onclick: openFolderSheet,
          }, h('span', { class: 'library-folder-path', text: folderPath })),
        ),
      ),
      h('div', { class: 'library-head-actions' },
        h('button', {
          class: 'btn btn-secondary voice-trigger-btn',
          type: 'button',
          title: `Narration voice (${state.voice})`,
          'aria-label': `Narration voice: ${state.voice}`,
          'data-action': 'open-voice',
          onclick: openVoiceSheet,
        }, ICONS.voice(15), h('span', { text: 'Voice' }), h('span', { class: 'voice-trigger-cur', text: state.voice })),
        !isEmptyLibrary
          ? h('button', {
              class: 'btn btn-secondary',
              type: 'button',
              onclick: () => document.getElementById('file-upload-input')?.click(),
            }, ICONS.plus(), 'Add book')
          : null,
      ),
    ),

    rmPaused
      ? h('div', { class: 'rm-paused-banner', role: 'status' },
          h('div', { class: 'rm-paused-line' },
            h('strong', { text: `reMarkable sync paused ${fmtPausedDuration(rmPaused)}` }),
            h('span', { text: ` — ${pausedInfo.plain}` }),
          ),
          pausedInfo.detail
            ? h('details', { class: 'rm-error-details' },
                h('summary', { text: 'Details' }),
                h('pre', { text: pausedInfo.detail }),
              )
            : null,
        )
      : showUnpairedBanner
        ? h('div', { class: 'rm-paused-banner is-info', role: 'status' },
            h('strong', { text: 'reMarkable isn’t connected' }),
            h('span', { text: ' — pair your tablet in Settings › Plugins › reMarkable to send and sync books.' }),
          )
        : null,

    !isEmptyLibrary
      ? h('div', { class: 'library-controls' },
          h('div', { class: 'tabs', role: 'tablist', 'aria-label': 'Filter library' },
            ...tabs.map(([id, label]) =>
              h('button', {
                class: `tab${activeTab === id ? ' on' : ''}`,
                type: 'button',
                role: 'tab',
                'data-tab': id,
                'aria-selected': String(activeTab === id),
                onclick: () => { state.statusTab = id; state.cardMenuBookId = null; render() },
              }, label, h('span', { class: 'tab-count', text: String(counts[id]) })),
            ),
          ),
          h('div', { class: 'search-box' },
            h('span', { class: 'search-icon' }, ICONS.search()),
            h('input', {
              class: 'search-input',
              type: 'search',
              placeholder: 'Search title or author…',
              'aria-label': 'Search library',
              value: state.search,
              oninput: (e) => { state.search = e.target.value; render() },
            }),
            state.search
              ? h('button', {
                  class: 'search-clear',
                  type: 'button',
                  'aria-label': 'Clear search',
                  onclick: () => { state.search = ''; render() },
                }, ICONS.close(13))
              : null,
          ),
        )
      : null,

    state.loadingLibrary
      ? h('div', { class: 'note-empty' }, h('p', { text: 'Opening your library…' }))
      : isEmptyLibrary
        ? renderFirstRunEmpty()
        : isRmTab
        ? (rmTabBooks.length > 0
            ? h('section', { class: 'continue-section', 'aria-label': 'On reMarkable' },
                h('div', { class: 'shelf-kicker' },
                  h('h2', { text: 'On reMarkable' }),
                  h('span', { text: String(rmTabBooks.length) }),
                ),
                h('div', { class: 'continue-strip' }, ...rmTabBooks.map((b) => renderBookCard(b, { showStatus: true }))),
              )
            : h('div', { class: 'note-empty' },
                h('p', { text: q ? 'No reMarkable books match your search.' : 'No books on your reMarkable yet. Open any book and send it to a tablet.' }),
              ))
        : [
            showContinueBand
              ? h('section', { class: 'continue-section', 'aria-label': 'Continue listening' },
                  h('div', { class: 'shelf-kicker' },
                    h('h2', { text: 'Continue' }),
                  ),
                  h('div', { class: 'continue-strip' }, ...inProgress.map((b) => renderBookCard(b, { showStatus: false }))),
                )
              : null,
            shelfBooks.length > 0
              ? h('section', { 'aria-label': shelfTitle },
                  h('div', { class: 'shelf-kicker' },
                    h('h2', { text: shelfTitle }),
                    h('span', { text: String(shelfBooks.length) }),
                  ),
                  h('div', { class: 'cover-grid' }, ...shelfBooks.map(renderGridTile)),
                )
              : !showContinueBand
                ? h('div', { class: 'note-empty' },
                    h('p', { text: q ? 'No books match your search.' : 'No books on this shelf yet.' }),
                  )
                : null,
          ],
  )
}

// ---------------- Book Sheet ----------------

function renderBookSheet() {
  const sheet = state.bookSheet
  if (!sheet || !sheet.summary) return null
  const b = sheet.summary
  const toc = sheet.contents
  const chapters = toc?.chapters || []
  const chapterCount = toc?.chapter_count ?? (typeof b.chapter_count === 'number' ? b.chapter_count : null)
  const pct = b.status === 'reading' ? Math.round(Number(readingPlace(b).progress_pct || 0)) : 0
  const estTotalS = toc?.est_total_s || b.est_total_s || 0
  const estStr = estTotalS ? fmtDurationBrief(estTotalS) : ''
  const activeChIdx = b.status === 'reading' ? (readingPlace(b).chapter_index ?? -1) : -1

  const metaBits = [
    b.format?.toUpperCase(),
    estStr ? `~${estStr} listen` : null,
    b.mark_count ? `${b.mark_count} ${b.mark_count === 1 ? 'mark' : 'marks'}` : null,
    formatNoteCount(b.spoken_count, b.typed_count),
  ].filter(Boolean)

  const notesBadge = (b.mark_count || 0) + (b.spoken_count || 0)
  const rm = b.remarkable || {}
  const rmPaired = state.remarkableStatus?.paired !== false

  const tabletRow = (t) => {
    const busy = RM_BUSY.includes(t.st)
    const on = t.st === 'synced' || t.st === 'in_finished'
    const tone = busy ? 'working' : on ? 'on-device' : t.st === 'failed' ? 'failed' : 'none'
    const button = (label, action, kind, fn, disabled = false) => h('button', {
      class: `btn ${kind} sheet-rm-btn`,
      type: 'button',
      disabled,
      title: disabled ? 'Pair your reMarkable in Settings › Plugins › reMarkable' : null,
      'aria-label': `${label} ${label === 'Remove' ? 'from' : 'to'} ${t.label}`,
      'data-action': action,
      'data-device': t.id,
      onclick: () => fn(b.id, t.id),
    }, label)
    return h('li', { class: 'sheet-rm-row', 'data-device': t.id, 'data-rm-state': t.st },
      busy
        ? h('span', { class: 'rm-mini-spinner', 'aria-hidden': 'true' })
        : h('span', { class: `sheet-rm-dot tone-${tone}`, 'aria-hidden': 'true' }),
      h('div', { class: 'sheet-rm-status' },
        h('div', { class: 'sheet-rm-line', text: t.short }),
        h('div', { class: `sheet-rm-sub tone-${tone}`, role: 'status', text: rmTabletLine(t) }),
        t.st === 'failed' && t.copy.error_detail && t.copy.error_detail !== rmErrorText(t.copy)
          ? h('details', { class: 'rm-error-details' },
              h('summary', { text: 'Details' }),
              h('pre', { text: t.copy.error_detail }),
            )
          : null,
      ),
      h('div', { class: 'sheet-rm-actions' },
        t.st === 'failed' ? button('Retry', 'sheet-rm-retry', 'btn-primary', sendBookToRemarkable) : null,
        on || (t.st === 'failed' && t.copy.on_remarkable)
          ? button('Remove', 'sheet-rm-remove', 'btn-secondary', removeBookFromRemarkable)
          : null,
        t.st === 'none' ? button('Send', 'sheet-rm-send', 'btn-secondary', sendBookToRemarkable, !rmPaired) : null,
      ),
    )
  }
  const tablets = state.remarkableAvailable ? rmTabletsFor(b) : []
  const tabletNote = tablets.length > 1
    ? `${b.format === 'pdf'
        ? 'This book is a PDF, so both tablets get the same pages.'
        : 'Each tablet gets pages set for its own screen, and your place follows you between them.'} Finished files every copy under Finished. Removing keeps your notes.`
    : 'Marking a book Finished moves its copy to Finished on the tablet. Removing keeps your notes.'

  return h('div', {
    class: 'sheet-scrim book-sheet-scrim',
    onclick: (e) => {
      if (e.target === e.currentTarget) closeBookSheet()
    },
  },
    h('section', {
      class: 'book-sheet',
      role: 'dialog',
      'aria-modal': 'true',
      'aria-label': bookTitle(b),
      onclick: (e) => {
        if (sheet.statusMenuOpen && !e.target.closest('.status-menu-wrap')) {
          sheet.statusMenuOpen = false
          render()
        }
      },
    },
      h('div', { class: 'sheet-grab', 'aria-hidden': 'true' }),
      h('div', { class: 'sheet-close-bar' },
        h('button', {
          class: 'icon-btn',
          type: 'button',
          'aria-label': 'Close book details',
          onclick: closeBookSheet,
        }, ICONS.close(18)),
      ),
      h('div', { class: 'sheet-scroll' },
        h('div', { class: 'sheet-hero' },
          renderCoverTile(b, { eager: true, size: 'lg', className: 'sheet-cover' }),
          h('div', { class: 'sheet-info' },
            h('h2', { class: 'sheet-title', text: bookTitle(b) }),
            bookSubtitle(b) ? h('p', { class: 'sheet-subtitle', text: bookSubtitle(b) }) : null,
            bookAuthor(b) ? h('div', { class: 'sheet-author', text: bookAuthor(b) }) : null,
            h('div', { class: 'sheet-meta-row' },
              h('div', { class: 'status-menu-wrap' },
                h('button', {
                  class: `status-trigger status-${b.status}`,
                  type: 'button',
                  'aria-haspopup': 'menu',
                  'aria-expanded': String(Boolean(sheet.statusMenuOpen)),
                  'data-action': 'status-menu',
                  onclick: (e) => {
                    e.stopPropagation()
                    sheet.statusMenuOpen = !sheet.statusMenuOpen
                    render()
                  },
                },
                  h('span', { class: 'status-dot' }),
                  h('span', { text: statusLabelOf(b.status) }),
                  ICONS.chevronDown(13),
                ),
                sheet.statusMenuOpen
                  ? h('div', { class: 'status-popover', role: 'menu' },
                      ...[
                        ['want_to_read', 'Want to read'],
                        ['reading', 'Reading'],
                        ['finished', 'Finished'],
                      ].map(([val, lbl]) =>
                        h('button', {
                          class: `status-opt${b.status === val ? ' on' : ''}`,
                          type: 'button',
                          role: 'menuitemradio',
                          'aria-checked': String(b.status === val),
                          onclick: (e) => {
                            e.stopPropagation()
                            setBookStatus(b.id, val)
                          },
                        },
                          h('span', { class: 'status-opt-left' },
                            h('span', { class: `status-opt-dot ${val}` }),
                            h('span', { text: lbl }),
                          ),
                          b.status === val ? ICONS.check(14) : null,
                        ),
                      ),
                    )
                  : null,
              ),
              ...metaBits.map((bit) => h('span', { text: bit })),
            ),
            b.status === 'reading' && pct > 0
              ? h('div', { class: 'sheet-progress' },
                  h('div', { class: 'sheet-progress-bar' }, h('i', { style: { width: `${Math.max(3, pct)}%` } })),
                  h('div', { class: 'sheet-progress-label', text: `${pct}% ${readingPlace(b).onTablet ? 'read' : 'listened'}` }),
                )
              : null,
          ),
          h('div', { class: 'sheet-actions' },
            h('button', {
              class: 'btn btn-primary',
              type: 'button',
              'data-action': 'sheet-listen',
              onclick: () => openBook(b.id, 'listen'),
            }, ICONS.play(15), b.status === 'reading' && pct > 0 ? 'Continue listening' : 'Listen'),
            h('button', {
              class: 'btn btn-secondary',
              type: 'button',
              'data-action': 'sheet-text',
              onclick: () => openBook(b.id, 'text'),
            }, 'Text'),
            h('button', {
              class: 'btn btn-secondary',
              type: 'button',
              'data-action': 'sheet-notes',
              onclick: () => openBook(b.id, 'note'),
            }, notesBadge > 0 ? `Notes (${notesBadge})` : 'Notes'),
          ),
        ),

        state.remarkableAvailable
          ? h('section', { class: 'sheet-rm-box', 'aria-label': 'reMarkable' },
              h('div', { class: 'sheet-rm-head' },
                h('div', { class: 'sheet-rm-kicker', text: 'reMarkable' }),
                rm.new_from_remarkable > 0
                  ? h('span', { class: 'sheet-rm-new', text: `${rm.new_from_remarkable} new ${rm.new_from_remarkable === 1 ? 'mark' : 'marks'}` })
                  : null,
              ),
              h('ul', { class: 'sheet-rm-tablets' }, ...tablets.map(tabletRow)),
              h('p', { class: 'sheet-rm-note', text: tabletNote }),
            )
          : null,

        h('div', { class: 'sheet-chapters' },
          h('button', {
            class: `sheet-contents-toggle${sheet.contentsOpen ? ' open' : ''}`,
            type: 'button',
            'aria-expanded': String(Boolean(sheet.contentsOpen)),
            'data-action': 'sheet-contents-toggle',
            onclick: toggleSheetContents,
          },
            h('span', { class: 'sheet-contents-label' },
              h('span', { text: 'Contents' }),
              chapterCount != null ? h('span', { class: 'sheet-contents-count', text: `· ${chapterCount}` }) : null,
            ),
            h('span', { class: 'sheet-contents-chevron', 'aria-hidden': 'true' }, ICONS.chevronRight(15)),
          ),
          sheet.contentsOpen
            ? h('div', { class: 'sheet-contents-body' },
                sheet.contentsLoading
                  ? h('div', { class: 'sheet-contents-loading', role: 'status' },
                      h('span', { class: 'rm-mini-spinner', 'aria-hidden': 'true' }),
                      h('span', { text: 'Loading contents…' }),
                    )
                  : sheet.contentsError
                    ? h('div', { class: 'sheet-contents-error' },
                        h('span', { text: sheet.contentsError }),
                        h('button', {
                          class: 'btn btn-secondary',
                          type: 'button',
                          style: { minHeight: '30px', padding: '0 12px', fontSize: '12.5px' },
                          onclick: () => { sheet.contentsError = ''; sheet.contentsOpen = false; toggleSheetContents() },
                        }, 'Retry'),
                      )
                    : chapters.length === 0
                      ? h('div', { class: 'sheet-contents-empty', text: 'No chapters found.' })
                      : h('div', { class: 'sheet-chapter-list' },
                          ...chapters.map((c) =>
                            h('button', {
                              class: `chapter-row${c.index === activeChIdx ? ' on' : ''}${c.is_front_matter ? ' is-fm' : ''}`,
                              type: 'button',
                              onclick: () => openBook(b.id, 'listen', { chapterIndex: c.index }),
                            },
                              h('span', { text: c.title }),
                              c.page ? h('span', { class: 'chapter-page', text: `p. ${c.page}` }) : null,
                            ),
                          ),
                        ),
              )
            : null,
        ),
      ),
    ),
  )
}

// ---------------- Listening View ----------------

// ---------------- Drive mode & Jump to ----------------

function toggleDrive() {
  state.drive = !state.drive
  try { localStorage.setItem('commonplace.drive', state.drive ? '1' : '0') } catch {}
  render()
}

function unitText(u) {
  if (!u) return ''
  const t = (u.sentences || []).map((x) => x.text).join(' ').trim()
  return t || String(u.spoken_text || '').trim()
}

function unitDurS(u) {
  const ready = bufferMgr?.getReady(u.unit_index)
  return ready?.duration_s || Number(u.est_duration_s) || 8
}

const NUM_WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'eleven', 'twelve', 'thirteen', 'fourteen', 'fifteen', 'sixteen', 'seventeen', 'eighteen', 'nineteen']
const TENS_WORDS = { twenty: 20, thirty: 30, forty: 40, fifty: 50, sixty: 60 }
function wordToNumber(w) {
  const x = String(w || '').toLowerCase()
  if (/^\d+$/.test(x)) return Number(x)
  if (/^[ivxlc]+$/.test(x)) {
    const v = { i: 1, v: 5, x: 10, l: 50, c: 100 }
    let n = 0
    for (let i = 0; i < x.length; i++) n += v[x[i]] < (v[x[i + 1]] || 0) ? -v[x[i]] : v[x[i]]
    return n
  }
  const idx = NUM_WORDS.indexOf(x)
  if (idx >= 0) return idx
  const m = x.match(/^(twenty|thirty|forty|fifty|sixty)(?:[- ]?(one|two|three|four|five|six|seven|eight|nine))?$/)
  if (m) return TENS_WORDS[m[1]] + (m[2] ? NUM_WORDS.indexOf(m[2]) : 0)
  return null
}

// The chapter's own number when its title carries one ("Chapter Five", "Chapter 5", "5. …"), else null
function chapterNumber(ch) {
  const raw = String(ch?.title || '').trim()
  const m = raw.match(/^(?:chapter|ch\.?)\s+([0-9]+|[ivxlc]+|[a-z]+(?:[- ][a-z]+)?)\b/i) || raw.match(/^([0-9]+)[.:)]\s/)
  return m ? wordToNumber(m[1]) : null
}

function chapterDisplayTitle(ch) {
  const raw = String(ch?.title || '').replace(/\s+/g, ' ').trim()
  const stripped = raw.replace(/^(?:chapter|ch\.?)\s+[\w-]+\s*[:.–—-]\s*/i, '').trim()
  return stripped || raw
}

// A chapter's length and its sections (the headings inside it, after the chapter's own title)
function chapterOutline(chIdx) {
  const units = state.units.filter((x) => x.chapter_index === chIdx)
  const ch = state.chapters[chIdx]
  if (!units.length) return { durS: 0, sections: [] }
  const firstProseAfter = (pos) => {
    for (let i = pos; i < units.length; i++) {
      const k = units[i].kind
      if (k !== 'heading' && k !== 'figure' && k !== 'table') {
        const first = (units[i].sentences || [])[0]
        return first?.text || unitText(units[i])
      }
    }
    return ''
  }
  const startIdx = ch?.first_text_unit_index ?? units[0].unit_index
  const startPos = Math.max(0, units.findIndex((x) => x.unit_index === startIdx))
  const sections = [{ title: 'Start of chapter', unitIndex: startIdx, offS: 0, quote: firstProseAfter(startPos), isStart: true }]
  let t = 0
  let seenProse = false
  units.forEach((u, i) => {
    if (u.kind === 'heading') {
      if (seenProse) {
        const title = unitText(u)
        if (title) sections.push({ title, unitIndex: u.unit_index, offS: t, quote: firstProseAfter(i + 1) })
      }
    } else if (u.kind !== 'figure' && u.kind !== 'table') {
      seenProse = true
    }
    t += unitDurS(u)
  })
  return { durS: t, sections }
}

function currentSectionOf(outline) {
  let cur = null
  for (const sec of outline.sections) if (sec.unitIndex <= state.unitIndex) cur = sec
  return cur
}

// The sentence a tap on Mark would save right now
function markTargetQuote() {
  const cu = state.units[state.unitIndex]
  if (!cu) return ''
  const unitKind = cu.kind || 'paragraph'
  const sents = currentSentences()
  const id = resolveTargetSentence({
    sentences: sents,
    currentTime: state.currentTime,
    unitKind,
    heardPrevSentenceId:
      unitKind === 'figure' || unitKind === 'table' ? state.lastHeardSentId : state.prevUnitHeardSentId,
  })
  if (!id) return ''
  const inCur = sents.find((x) => x.id === id)
  if (inCur) return inCur.text
  for (let i = state.unitIndex - 1; i >= Math.max(0, state.unitIndex - 4); i--) {
    const f = (state.units[i]?.sentences || []).find((x) => x.id === id)
    if (f) return f.text
  }
  return ''
}

function openJumpSheet() {
  const chIdx = state.units[state.unitIndex]?.chapter_index ?? 0
  state.jumpSheet = { openCh: new Set([chIdx]), showFm: Boolean(state.chapters[chIdx]?.is_front_matter), pick: null }
  render()
  requestAnimationFrame(() => {
    const el = document.querySelector('.jump-ch.cur')
    if (el) el.scrollIntoView({ block: 'start' })
  })
}

function restoreJumpScroll() {
  const list = document.querySelector('.jump-list[data-restore-scroll]')
  if (list) list.scrollTop = Number(list.dataset.restoreScroll) || 0
  const sel = document.querySelector('.jump-sec.sel')
  if (sel) sel.scrollIntoView({ block: 'nearest' })
}

function closeJumpSheet() {
  state.jumpSheet = null
  render()
}

let jumpBackTimer = null
function confirmJump() {
  const pick = state.jumpSheet?.pick
  if (!pick) return
  state.jumpBack = { unitIndex: state.unitIndex, time: state.currentTime || 0 }
  state.jumpSheet = null
  clearTimeout(jumpBackTimer)
  jumpBackTimer = setTimeout(() => { state.jumpBack = null; render() }, 10000)
  loadUnit(pick.unitIndex, { autoplay: state.playing, seekTime: 0 })
  render()
}

function jumpBackToWhereIWas() {
  const jb = state.jumpBack
  if (!jb) return
  state.jumpBack = null
  clearTimeout(jumpBackTimer)
  loadUnit(jb.unitIndex, { autoplay: state.playing, seekTime: jb.time })
  render()
}

function renderJumpSheet() {
  const js = state.jumpSheet
  if (!js || state.view !== 'listen' || !state.book) return null
  const curCh = state.units[state.unitIndex]?.chapter_index ?? 0
  const fmCount = state.chapters.filter((c) => c.is_front_matter).length
  const numbered = state.chapters.filter((c) => !c.is_front_matter && chapterNumber(c) != null).length
  const bodyCount = numbered || state.chapters.filter((c) => !c.is_front_matter).length
  const prevScroll = document.querySelector('.jump-list')?.scrollTop
  const rows = []
  for (const c of state.chapters) {
    const bodyNo = c.is_front_matter ? null : chapterNumber(c)
    if (c.is_front_matter && !js.showFm) continue
    const outline = chapterOutline(c.index)
    if (!outline.sections.length) continue
    const isCur = c.index === curCh
    const isOpen = js.openCh.has(c.index)
    const here = isCur ? currentSectionOf(outline) : null
    rows.push(h('div', { class: `jump-ch${isCur ? ' cur' : ''}${isOpen ? ' open' : ''}${c.is_front_matter ? ' is-fm' : ''}`, 'data-ch-index': String(c.index) },
      h('button', {
        class: 'jump-ch-row',
        type: 'button',
        'aria-expanded': String(isOpen),
        onclick: () => {
          if (js.openCh.has(c.index)) js.openCh.delete(c.index)
          else js.openCh.add(c.index)
          render()
        },
      },
        h('span', { class: 'jump-ch-n', text: bodyNo != null ? String(bodyNo) : '' }),
        h('span', { class: 'jump-ch-title', text: c.is_front_matter ? c.title : chapterDisplayTitle(c) }),
        h('span', { class: 'jump-ch-dur', text: fmtDurationBrief(outline.durS) }),
        h('span', { class: 'jump-ch-chev' }, ICONS.chevronDown(16)),
      ),
      isOpen
        ? h('div', { class: 'jump-secs' },
            ...outline.sections.map((sec) => {
              const isHere = here && sec.unitIndex === here.unitIndex
              const isPick = js.pick && js.pick.unitIndex === sec.unitIndex
              return h('button', {
                class: `jump-sec${isHere ? ' here' : ''}${isPick ? ' sel' : ''}`,
                type: 'button',
                onclick: () => {
                  js.pick = { unitIndex: sec.unitIndex, title: sec.isStart ? (c.is_front_matter ? c.title : chapterDisplayTitle(c)) : sec.title, kicker: sec.isStart ? (bodyNo != null ? `Chapter ${bodyNo}` : '') : (bodyNo != null ? `Chapter ${bodyNo} · ${chapterDisplayTitle(c)}` : (c.is_front_matter ? c.title : chapterDisplayTitle(c))), quote: sec.quote }
                  render()
                },
              },
                h('span', { class: 'jump-sec-title' }, sec.title, isHere ? h('em', { text: ' · you are here' }) : null),
                h('span', { class: 'jump-sec-dur', text: fmtClock(sec.offS) }),
              )
            }),
          )
        : null,
    ))
  }
  return h('div', { class: 'jump-scrim', onclick: (e) => { if (e.target === e.currentTarget) closeJumpSheet() } },
    h('section', { class: 'jump-sheet', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Jump to' },
      h('div', { class: 'jump-head' },
        h('div', {},
          h('h2', { text: 'Jump to' }),
          h('p', { text: `${bookTitle(state.book)} · ${bodyCount} chapters` }),
        ),
        h('button', { class: 'jump-close', type: 'button', 'aria-label': 'Close', onclick: closeJumpSheet }, ICONS.close(18)),
      ),
      h('div', {
        class: 'jump-list',
        'data-restore-scroll': prevScroll != null ? String(prevScroll) : null,
      },
        fmCount
          ? h('button', {
              class: 'jump-fm-toggle',
              type: 'button',
              onclick: () => { js.showFm = !js.showFm; render() },
            }, h('span', { text: js.showFm ? 'Hide front and back matter' : 'Front and back matter' }), h('span', { text: js.showFm ? '' : `${fmCount}` }))
          : null,
        ...rows,
      ),
      js.pick
        ? h('div', { class: 'jump-confirm', role: 'group', 'aria-label': 'Listen from here?' },
            js.pick.kicker ? h('div', { class: 'jump-confirm-k', text: js.pick.kicker }) : null,
            h('div', { class: 'jump-confirm-t', text: js.pick.title }),
            js.pick.quote ? h('div', { class: 'jump-confirm-q', text: `“${js.pick.quote}”` }) : null,
            h('div', { class: 'jump-confirm-btns' },
              h('button', { class: 'jump-cancel', type: 'button', text: 'Cancel', onclick: () => { js.pick = null; render() } }),
              h('button', { class: 'jump-yes', type: 'button', 'data-action': 'listen-from-here', onclick: confirmJump }, ICONS.play(18), h('span', { text: 'Listen from here' })),
            ),
          )
        : null,
    ),
  )
}

function renderListen() {
  const b = state.book
  const u = state.units[state.unitIndex]
  const chIdx = u?.chapter_index ?? 0
  const ch = state.chapters[chIdx]
  const chShort = shortChapterLabel(ch, chIdx)
  const sents = currentSentences()
  const activeIdx = activeSentenceIndex()
  const markedSourceBySent = new Map()
  for (const m of state.marks) {
    const ids = m.sent_ids?.length ? m.sent_ids : (m.sent_id ? [m.sent_id] : [])
    for (const sid of ids) {
      if (!markedSourceBySent.has(sid) || m.source === 'phone') {
        markedSourceBySent.set(sid, m.source === 'remarkable' ? 'remarkable' : 'phone')
      }
    }
  }
  const chProg = computeChapterProgress()
  const bufDisp = bufferStatusDisplay()

  // Gather surrounding units within this chapter for the desktop editorial reading column (#12)
  const chUnits = state.units.filter((x) => x.chapter_index === chIdx)
  const posInCh = chUnits.findIndex((x) => x.unit_index === state.unitIndex)
  const winStart = Math.max(0, posInCh - 12)
  const winEnd = Math.min(chUnits.length - 1, posInCh + 18)
  const visibleUnits = posInCh >= 0 ? chUnits.slice(winStart, winEnd + 1) : (u ? [u] : [])

  const renderActiveSpans = () =>
    sents.map((s, i) => {
      const mSrc = markedSourceBySent.get(s.id)
      const markCls = mSrc === 'remarkable' ? ' marked-rm' : mSrc ? ' marked' : ''
      return h('span', {
        class: `sent-span ${i < activeIdx ? 'past' : i === activeIdx ? 'now' : 'next'}${markCls}`,
        'data-sent-id': s.id,
        text: s.text + (i < sents.length - 1 ? ' ' : ''),
        onclick: () => {
          seekInCurrentUnit(s.start_s, { persist: false })
        },
      })
    })

  const stageItems = visibleUnits.map((unit) => {
    const isActive = unit.unit_index === state.unitIndex
    if (isActive) {
      // #9: Chapter opening / heading unit gets a real typeset title moment (never sentence-highlighted)
      if (unit.kind === 'heading') {
        const nextProse = chUnits[posInCh + 1]
        const nextPreviewText = nextProse && nextProse.kind !== 'figure' && nextProse.kind !== 'table'
          ? (nextProse.sentences || []).map((s) => s.text).join(' ')
          : ''
        const headingText = (unit.sentences || []).map((s) => s.text).join(' ') || unit.spoken_text || ch?.title || ''
        return h('div', { class: 'listen-chapter-opening is-active-unit', 'data-unit-index': String(unit.unit_index) },
          h('div', { class: 'opening-kicker', text: chapterOpeningKicker(ch, chIdx) }),
          h('div', { class: 'opening-rule', 'aria-hidden': 'true' }),
          h('h2', { class: 'opening-heading', text: headingText }),
          nextPreviewText
            ? h('p', {
                class: 'opening-preview',
                text: nextPreviewText,
                onclick: () => loadUnit(nextProse.unit_index, { autoplay: state.playing, seekTime: 0 }),
              })
            : null,
        )
      }
      return h('div', { class: 'listen-unit is-active is-active-unit', 'data-unit-index': String(unit.unit_index) },
        unit.kind === 'figure'
          ? h('div', { class: 'listen-figure-note', text: 'Figure · spoken description' })
          : null,
        h('p', { class: 'listen-active-sents', style: { margin: 0 } }, ...renderActiveSpans()),
      )
    }

    // Surrounding chapter context paragraph (visible on desktop reading studio, hidden on phone walking view)
    const unitText = (unit.sentences || []).map((s) => s.text).join(' ') || unit.spoken_text || ''
    return h('p', {
      class: `listen-unit is-context${unit.kind === 'heading' ? ' is-heading-context' : ''}`,
      'data-unit-index': String(unit.unit_index),
      text: unitText,
      onclick: () => loadUnit(unit.unit_index, { autoplay: state.playing, seekTime: 0 }),
    })
  })

  // #11: Bottom-anchored Mark pop-up right above the Mark button, pauses on hover/focus
  const markToastNode = state.markToast
    ? (() => {
        const meta = scopeMeta(state.markToast.scope)
        return h('div', { class: 'mark-toast-anchor' },
          h('div', {
            class: 'mark-toast',
            role: 'status',
            'data-mark-scope': String(state.markToast.scope),
            onpointerenter: () => markCtrl?.pauseTimer(),
            onpointerleave: () => markCtrl?.resumeTimer(),
            onfocusin: () => markCtrl?.pauseTimer(),
            onfocusout: () => markCtrl?.resumeTimer(),
          },
            h('div', { class: 'mark-toast-top' },
              h('span', { class: 'mark-toast-label' },
                meta.label,
                h('span', { class: 'mark-dots', 'aria-label': `Scope ${state.markToast.scope} of 3` },
                  ...[1, 2, 3].map((n) => h('i', { class: `mark-dot${n <= state.markToast.scope ? ' on' : ''}` })),
                ),
              ),
              h('div', { class: 'mark-toast-actions' },
                h('button', { class: 'mark-undo', type: 'button', text: 'Undo', onclick: undoActiveMark }),
                h('button', {
                  class: 'mark-dismiss',
                  type: 'button',
                  'aria-label': 'Dismiss',
                  onclick: () => markCtrl?.dismiss(),
                }, ICONS.close(14)),
              ),
            ),
            h('div', { class: 'mark-toast-quote', text: `“${state.markToast.text}”` }),
            h('div', { class: 'mark-toast-hint', text: meta.hint }),
          ),
        )
      })()
    : null

  const noteToastNode = !state.markToast && state.noteToast
    ? h('div', { class: 'mark-toast-anchor' },
        h('div', {
          class: 'mark-toast note-saved-toast',
          role: 'status',
          'data-note-toast-id': state.noteToast.markId,
          onpointerenter: () => pauseNoteToast(),
          onpointerleave: () => resumeNoteToast(),
          onfocusin: () => pauseNoteToast(),
          onfocusout: () => resumeNoteToast(),
        },
          h('div', { class: 'mark-toast-top' },
            h('span', { class: 'mark-toast-label', text: state.noteToast.label || 'Note saved' }),
            h('div', { class: 'mark-toast-actions' },
              h('button', {
                class: 'mark-undo note-toast-edit',
                type: 'button',
                'data-action': 'edit-saved-note',
                text: 'Edit',
                onclick: () => {
                  const id = state.noteToast?.markId
                  const found = state.marks.find((m) => m.id === id) || (id
                    ? {
                        id,
                        sent_id: state.noteToast.sentId,
                        text: state.noteToast.quote,
                        spoken_text: state.noteToast.text,
                      }
                    : null)
                  if (found) openNoteSheetForEdit(found)
                },
              }),
              h('button', {
                class: 'mark-dismiss',
                type: 'button',
                'aria-label': 'Dismiss',
                onclick: () => dismissNoteToast(),
              }, ICONS.close(14)),
            ),
          ),
          state.noteToast.text
            ? h('div', { class: 'mark-toast-quote', text: `“${state.noteToast.text}”` })
            : null,
          state.noteToast.sub
            ? h('div', { class: 'mark-toast-hint', text: state.noteToast.sub })
            : null,
        ),
      )
    : null

  const rmBanner = shouldShowRemarkableResumeBanner(b)
    ? h('aside', {
        class: 'rm-resume-banner',
        role: 'region',
        'aria-label': `Resume from reMarkable page ${b.remarkable_place.page}`,
      },
        h('div', { class: 'rm-resume-copy' },
          h('div', { class: 'rm-resume-kicker' },
            h('span', { class: 'rm-resume-dot', 'aria-hidden': 'true' }),
            h('span', { text: 'reMarkable' }),
          ),
          h('div', { class: 'rm-resume-title', text: `You read to p. ${b.remarkable_place.page} on ${rmTabletsFor(b).length > 1 && RM_SHORT[b.remarkable_place.device] ? `your ${RM_SHORT[b.remarkable_place.device]}` : 'reMarkable'}` }),
          b.remarkable_place.first_line
            ? h('p', { class: 'rm-resume-quote', text: `“${b.remarkable_place.first_line}”` })
            : null,
        ),
        h('div', { class: 'rm-resume-actions' },
          h('button', {
            class: 'btn rm-resume-cta',
            type: 'button',
            'data-action': 'rm-resume-continue',
            onclick: () => continueFromRemarkablePlace(),
          }, 'Continue there'),
          h('button', {
            class: 'rm-resume-dismiss',
            type: 'button',
            'aria-label': 'Dismiss',
            title: 'Dismiss',
            'data-action': 'rm-resume-dismiss',
            onclick: () => dismissRemarkablePlace(),
          }, ICONS.close(15)),
        ),
      )
    : null

  const markSubLabel = state.markToast
    ? (state.markToast.scope === 1
        ? 'tap again: + sentence before'
        : state.markToast.scope === 2
          ? 'tap again: whole paragraph'
          : 'whole paragraph saved')
    : 'the sentence you just heard'

  const hasVoice = noteVoice.isAvailable()
  const hasDraft = Boolean(b?.id && noteDrafts.has(b.id))
  const speakBtn = h('button', {
    class: `big-btn speak-btn${state.recording ? ' recording' : ''}${hasDraft && !state.recording && !state.transcribing ? ' has-draft' : ''}`,
    type: 'button',
    'data-action': 'note',
    'aria-label': noteButtonAriaLabel(hasVoice, hasDraft),
    onpointerdown: (e) => {
      if (e.pointerType === 'mouse' && e.button !== 0) return
      e.preventDefault()
      if (state.drive) return
      if (state.recording || state.transcribing) return
      if (notePress.down({ pointerId: e.pointerId, button: e.button, pointerType: e.pointerType })) {
        attachNoteWindowPointerListeners(e.pointerId)
      }
    },
    onclick: (e) => {
      if (state.drive) {
        e.preventDefault()
        driveNoteTap()
        return
      }
      if (state.recording || state.transcribing) {
        e.preventDefault()
        return
      }
      notePress.clickFallback()
    },
    oncontextmenu: (e) => e.preventDefault(),
    onkeydown: (e) => {
      if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) {
        e.preventDefault()
        if (state.drive) driveNoteTap()
        else if (state.recording) stopHoldToSpeak()
        else if (!state.transcribing) openNoteSheet({ fromPlayer: true })
      }
    },
  },
    state.recording && state.drive
      ? [
          h('span', { class: 'drive-chip is-stop', 'aria-hidden': 'true' }, ICONS.stop(34)),
          h('span', { class: 'drive-tile-label', text: 'End note' }),
          h('small', { class: 'drive-tile-hint', text: 'Saves it and keeps listening' }),
        ]
      : state.recording
      ? [
          h('div', { class: 'wave', 'aria-hidden': 'true' }, ...state.waveLevels.map((lv) => h('i', { style: { height: `${lv}px` } }))),
          h('small', { text: 'let go to save' }),
        ]
      : state.transcribing
        ? (state.drive
            ? [
                h('span', { class: 'drive-chip is-saving', 'aria-hidden': 'true' }, h('i', { class: 'drive-spin' })),
                h('span', { class: 'drive-tile-label', text: 'Saving note' }),
                h('small', { class: 'drive-tile-hint', text: 'The book carries on' }),
              ]
            : [h('span', { class: 'big-btn-label', text: 'Transcribing…' }), h('small', { text: 'anchoring to sentence' })])
        : state.drive
          ? [
              h('span', { class: 'drive-chip', 'aria-hidden': 'true' }, hasVoice ? ICONS.mic(26) : ICONS.pen(24)),
              h('span', { class: 'drive-tile-label', text: hasVoice ? 'Voice note' : 'Note' }),
              h('small', { class: 'drive-tile-hint', text: hasVoice ? 'Tap and speak. The book pauses.' : 'Tap to write' }),
            ]
        : [
            h('span', { class: 'big-btn-label' },
              hasVoice ? ICONS.mic(17) : ICONS.pen(16),
              h('span', { text: 'Note' }),
              hasDraft ? h('i', { class: 'note-draft-dot', 'aria-hidden': 'true' }) : null,
            ),
            h('small', { text: noteButtonSubLabel(hasVoice, hasDraft) }),
          ],
  )

  // #10: Interactive Scrubber with tactile thumb + pointer drag
  const pctNow = Math.min(100, Math.max(0, chProg.pct))
  const progBar = h('div', {
    class: 'prog-bar',
    role: 'slider',
    tabindex: '0',
    'aria-label': 'Chapter progress',
    'aria-valuemin': '0',
    'aria-valuemax': '100',
    'aria-valuenow': String(Math.round(pctNow)),
    onpointerdown: (e) => {
      e.preventDefault()
      const bar = e.currentTarget
      try { bar.setPointerCapture(e.pointerId) } catch {}
      state.scrubbing = true
      bar.classList.add('dragging')
      const updateVisual = (clientX) => {
        const rect = bar.getBoundingClientRect()
        const frac = Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)))
        const fill = bar.querySelector('.prog-fill')
        const thumb = bar.querySelector('.prog-thumb')
        if (fill) fill.style.width = `${frac * 100}%`
        if (thumb) thumb.style.left = `${frac * 100}%`
        const elElapsed = document.querySelector('[data-clock="elapsed"]')
        const elRemain = document.querySelector('[data-clock="remain"]')
        const tS = frac * chProg.totalS
        if (elElapsed) elElapsed.textContent = fmtClock(tS)
        if (elRemain) elRemain.textContent = `−${fmtClock(Math.max(0, chProg.totalS - tS))}`
        return frac
      }
      let lastFrac = updateVisual(e.clientX)
      const onMove = (ev) => { lastFrac = updateVisual(ev.clientX) }
      const onEnd = () => {
        state.scrubbing = false
        bar.classList.remove('dragging')
        bar.removeEventListener('pointermove', onMove)
        bar.removeEventListener('pointerup', onEnd)
        bar.removeEventListener('pointercancel', onEnd)
        seekChapterFraction(lastFrac)
      }
      bar.addEventListener('pointermove', onMove)
      bar.addEventListener('pointerup', onEnd)
      bar.addEventListener('pointercancel', onEnd)
    },
    onkeydown: (e) => {
      if (e.key === 'ArrowRight') { e.preventDefault(); nextSentence() }
      else if (e.key === 'ArrowLeft') { e.preventDefault(); prevSentence() }
    },
  },
    h('div', { class: 'prog-rail' },
      h('div', { class: 'prog-fill', style: { width: `${pctNow}%` } }),
      h('div', { class: 'prog-thumb', style: { left: `${pctNow}%` } }),
    ),
  )

  const outline = chapterOutline(chIdx)
  const curSec = currentSectionOf(outline)
  const whereCard = h('button', {
    class: 'where-card',
    type: 'button',
    'data-action': 'open-jump',
    'aria-label': `${bookTitle(b)}, ${ch?.title || chShort}. Jump to another chapter or section`,
    onclick: openJumpSheet,
  },
    h('span', { class: 'where-text' },
      h('span', { class: 'where-book', text: bookTitle(b) }),
      h('span', { class: 'where-t', text: chapterDisplayTitle(ch) || chShort }),
      h('span', { class: 'where-k', text: `${chShort}${chProg.remainS ? ` · ${fmtDurationBrief(chProg.remainS)} left` : ''}` }),
      curSec && !curSec.isStart ? h('span', { class: 'where-s', 'data-where-section': '', text: curSec.title }) : null,
    ),
    h('span', { class: 'where-go' }, ICONS.list(16), h('span', { text: 'Jump to' })),
  )

  const jumpBackNode = state.jumpBack
    ? h('div', { class: 'jump-back-toast', role: 'status' },
        h('span', { text: 'Jumped' }),
        h('button', { type: 'button', 'data-action': 'jump-back', onclick: jumpBackToWhereIWas, text: 'Back to where you were' }),
      )
    : null

  if (state.drive) speakBtn.classList.add('drive-note')
  const drivePad = state.drive
    ? (() => {
        const q = markTargetQuote()
        if (state.recording || state.transcribing) {
          const aq = state.recordAnchor?.quote || q
          return h('div', { class: 'drive-pad is-recording' },
            h('div', { class: `drive-rec${state.recording ? '' : ' is-saving'}`, role: 'status' },
              state.recording
                ? h('button', { class: 'drive-rec-discard', type: 'button', 'data-action': 'discard-note', onclick: cancelHoldToSpeak }, ICONS.close(14), h('span', { text: 'Discard' }))
                : null,
              h('span', { class: 'drive-rec-head' },
                h('i', { class: 'drive-rec-dot', 'aria-hidden': 'true' }),
                h('span', { 'data-rec-clock': '', text: state.recording ? fmtClock(driveRecSeconds()) : 'Saved' }),
              ),
              h('div', { class: 'wave drive-wave', 'aria-hidden': 'true' }, ...state.waveLevels.map((lv) => h('i', { style: { height: `${lv}px` } }))),
              h('span', { class: 'drive-tile-label', text: state.recording ? 'Speak your note' : 'Saving your note' }),
              h('span', { class: 'drive-rec-on' },
                h('span', { class: 'drive-tile-hint', text: 'On the sentence' }),
                h('span', { class: 'drive-quote', text: aq ? `“${aq}”` : '' }),
              ),
            ),
            speakBtn,
          )
        }
        return h('div', { class: 'drive-pad' },
          h('button', {
            class: `drive-mark${state.markToast ? ' is-active' : ''}`,
            type: 'button',
            'data-action': 'mark',
            onclick: () => triggerMark({ via: 'button' }),
          },
            h('span', { class: 'drive-chip', 'aria-hidden': 'true' }, ICONS.bookmark(26)),
            h('span', { class: 'drive-tile-label', text: state.markToast ? 'Marked' : 'Mark' }),
            h('span', { class: 'drive-mark-foot' },
              h('span', { class: 'drive-tile-hint', text: state.markToast ? markSubLabel : 'Saves the sentence you just heard' }),
              h('span', { class: 'drive-quote', text: q ? `“${q}”` : '' }),
            ),
          ),
          speakBtn,
        )
      })()
    : null

  return h('div', { class: `listen-shell${state.drive ? ' is-drive' : ''}` },
    renderBookTopbar('listen'),
    h('div', { class: 'listen-workspace' },
      renderDesktopChapterRail(chIdx, (c) => {
        loadUnit(c.first_text_unit_index ?? c.first_unit_index ?? 0, { autoplay: state.playing, seekTime: 0 })
      }),
      h('div', { class: 'listen-main' },
        whereCard,
        rmBanner,
        state.drive
          ? drivePad
          : h('main', { class: 'listen-stage', 'aria-live': 'off' },
              h('div', { class: 'listen-column' }, ...stageItems),
            ),
        markToastNode,
        noteToastNode,
        jumpBackNode,
        h('section', { class: `player-console${state.playing ? ' is-playing' : ''}${isSpeechMissing() ? ' is-no-key' : ''}`, 'aria-label': 'Audio player' },
          h('div', { class: 'player-inner' },
            isSpeechMissing()
              ? h('div', { class: 'listen-nokey-card', role: 'status' },
                  h('div', { class: 'listen-nokey-copy' },
                    h('strong', { text: 'No voice API key set' }),
                    h('span', { text: ' — add a Google (Gemini) or OpenAI key to listen. Narration is billed per book to your own key.' }),
                  ),
                  h('div', { class: 'listen-nokey-actions' },
                    renderApiKeysLink('Open API keys in Settings', 'listen-nokey-link'),
                    h('button', {
                      class: 'listen-nokey-text-btn',
                      type: 'button',
                      'data-action': 'nokey-read-text',
                      text: 'Read in Text',
                      onclick: () => switchView('text'),
                    }),
                  ),
                )
              : null,
            h('div', { class: 'prog-wrap' },
              h('div', { class: 'player-meta-row' },
                h('button', {
                  class: 'player-ch-btn',
                  type: 'button',
                  title: 'Chapters',
                  'aria-label': `Chapter: ${ch?.title || chShort}. Open chapters`,
                  'data-action': 'open-chapters',
                  onclick: () => { state.chapterDrawerOpen = true; render() },
                }, h('span', { text: ch?.title || chShort }), ICONS.chevronDown(11)),
                h('span', {
                  class: `buffer-pill${bufferHasIssue(bufDisp) ? ' has-issue' : ''}`,
                  role: 'status',
                },
                  h('i', { class: `buffer-dot${bufDisp.dot ? ` ${bufDisp.dot}` : ''}` }),
                  h('span', { class: 'buffer-text', text: bufDisp.text }),
                ),
                state.drive ? null : h('span', { class: 'prog-times' },
                  h('span', { class: 'prog-elapsed', 'data-clock': 'elapsed', text: fmtClock(chProg.elapsedS) }),
                  h('span', { class: 'prog-remain', 'data-clock': 'remain', text: `−${fmtClock(chProg.remainS)}` }),
                ),
              ),
              progBar,
              state.drive
                ? h('div', { class: 'drive-times' },
                    h('span', { class: 'drive-clock', 'data-clock': 'elapsed', text: fmtClock(chProg.elapsedS) }),
                    h('span', { class: 'drive-meta' },
                      h('button', { class: 'rate-btn', type: 'button', 'aria-label': `Playback speed ${state.rate}x`, 'data-action': 'cycle-rate', onclick: cycleRate }, `${state.rate}×`),
                      h('button', { class: 'voice-btn', type: 'button', 'aria-label': `Narration voice: ${state.voice}`, 'data-action': 'open-voice', onclick: openVoiceSheet }, ICONS.voice(15), h('span', { text: state.voice || 'Voice' })),
                    ),
                    h('span', { class: 'drive-clock is-remain', 'data-clock': 'remain', text: `−${fmtClock(chProg.remainS)}` }),
                  )
                : null,
            ),
            h('div', { class: 'transport' },
              h('button', {
                class: 'rate-btn',
                type: 'button',
                title: 'Change playback speed',
                'aria-label': `Playback speed ${state.rate}x`,
                'data-action': 'cycle-rate',
                onclick: cycleRate,
              }, `${state.rate}×`),
              h('button', { class: 'ic-btn', type: 'button', title: 'Previous sentence (←)', 'aria-label': 'Previous sentence', 'data-action': 'prev-sentence', onclick: prevSentence }, ICONS.prev()),
              h('button', {
                class: `play-btn${isSpeechMissing() ? ' is-no-key' : ''}`,
                type: 'button',
                title: isSpeechMissing()
                  ? 'Add a Google (Gemini) or OpenAI key in Settings to listen'
                  : (state.playing ? 'Pause (Space)' : 'Play (Space)'),
                'aria-label': isSpeechMissing()
                  ? 'Play unavailable — add a Google (Gemini) or OpenAI API key in Settings'
                  : (state.playing ? 'Pause' : 'Play'),
                'data-action': 'play-pause',
                onclick: togglePlayback,
              }, state.playing ? ICONS.pause(24) : ICONS.play(24)),
              h('button', { class: 'ic-btn', type: 'button', title: 'Next sentence (→)', 'aria-label': 'Next sentence', 'data-action': 'next-sentence', onclick: nextSentence }, ICONS.next()),
              h('button', {
                class: 'voice-btn',
                type: 'button',
                title: `Narration voice (${state.voice}) — tap to change`,
                'aria-label': `Narration voice: ${state.voice}`,
                'data-action': 'open-voice',
                onclick: openVoiceSheet,
              }, ICONS.voice(15), h('span', { text: state.voice || 'Voice' })),
            ),
            state.drive ? null : h('div', { class: 'big-dock' },
              h('button', {
                class: `big-btn mark-btn${state.markToast ? ' is-active' : ''}`,
                type: 'button',
                'data-action': 'mark',
                onclick: () => triggerMark({ via: 'button' }),
              },
                h('span', { class: 'big-btn-label' }, ICONS.bookmark(17), h('span', { text: 'Mark' })),
                h('small', { text: markSubLabel }),
              ),
              speakBtn,
            ),
          ),
        ),
      ),
    ),
  )
}

// ---------------- Text View ----------------

function renderTextView() {
  const b = state.book
  const chData = state.textChapterData
  const ch = state.chapters[state.textChapterIndex]
  const placeSentId = b?.status === 'reading' ? b?.place?.sent_id : null

  const sentColor = new Map()
  const sentSpoken = new Map()
  const paraMargins = new Map()
  for (const m of state.marks) {
    if (m.source === 'remarkable' && (m.kind === 'margin_note' || m.kind === 'inserted_page' || m.ink_image)) {
      if (m.para_id) {
        const list = paraMargins.get(m.para_id) || []
        list.push(m)
        paraMargins.set(m.para_id, list)
      }
      continue
    }
    const ids = m.sent_ids?.length ? m.sent_ids : (m.sent_id ? [m.sent_id] : [])
    for (const sid of ids) {
      if (m.kind !== 'spoken') {
        sentColor.set(sid, m.source === 'remarkable' ? 'remarkable' : (m.color || 'rust'))
      }
      if (m.spoken_text) {
        const list = sentSpoken.get(sid) || []
        list.push({ text: m.spoken_text, typed: m.input === 'typed' })
        sentSpoken.set(sid, list)
      }
    }
  }

  const findSelectedQuote = () => {
    if (!state.selectedSentId || !chData) return ''
    for (const p of chData.paragraphs || []) {
      const s = (p.sentences || []).find((x) => x.id === state.selectedSentId)
      if (s) return s.text
    }
    return ''
  }

  const hlBar = state.selectedSentId
    ? h('div', { class: 'hl-bar', role: 'toolbar', 'aria-label': 'Sentence actions' },
        h('div', { class: 'hl-bar-row' },
          h('div', { class: 'color-dots' },
            ...COLORS.map((c) =>
              h('button', {
                class: `color-dot c-${c}${state.selectedColor === c ? ' on' : ''}`,
                type: 'button',
                title: `Highlight color: ${c}`,
                'aria-label': `Color ${c}`,
                onclick: () => { state.selectedColor = c; render() },
              }),
            ),
          ),
          h('button', {
            class: 'icon-btn',
            type: 'button',
            'aria-label': 'Close bar',
            onclick: () => { state.selectedSentId = null; render() },
          }, ICONS.close(16)),
        ),
        h('div', { class: 'hl-bar-row' },
          h('button', {
            class: 'btn btn-primary',
            type: 'button',
            text: 'Highlight',
            onclick: async () => {
              try {
                const res = await apiJson('POST', `api/books/${encodeURIComponent(b.id)}/marks`, {
                  sent_id: state.selectedSentId,
                  scope: 1,
                  color: state.selectedColor,
                  source: 'phone',
                })
                state.marks.push(res.mark)
                state.selectedSentId = null
                showFlash(`Highlighted (${state.selectedColor})`)
              } catch (err) {
                showFlash(err.message)
              }
            },
          }),
          h('button', {
            class: 'btn btn-secondary',
            type: 'button',
            text: 'Listen here',
            onclick: () => {
              const sid = state.selectedSentId
              const targetUnit = state.units.find((u) => (u.sentence_ids || []).includes(sid))
              state.selectedSentId = null
              state.view = 'listen'
              lastScrolledUnitIndex = -1
              if (targetUnit) loadUnit(targetUnit.unit_index, { autoplay: false, seekSentenceId: sid, savePlace: false })
              else render()
            },
          }),
          h('button', {
            class: 'btn btn-secondary',
            type: 'button',
            text: 'Add note',
            onclick: () => {
              const sid = state.selectedSentId
              const meta = findSentenceMeta(sid) || { sentId: sid, quote: findSelectedQuote(), unitText: '', chapterTitle: ch?.title || '' }
              if (!meta.quote) meta.quote = findSelectedQuote()
              openNoteSheet({ anchor: meta, fromPlayer: false })
            },
          }),
        ),
      )
    : null

  return h('div', { class: 'text-shell' },
    renderBookTopbar('text'),
    h('div', { class: 'text-workspace' },
      renderDesktopChapterRail(state.textChapterIndex, (c) => loadTextChapter(c.index)),
      h('div', { class: 'text-main-pane' },
        h('main', { class: 'reader-wrap' },
          h('div', { class: 'reader-phone-chbar' },
            h('button', {
              class: 'player-ch-btn',
              type: 'button',
              onclick: () => { state.chapterDrawerOpen = true; render() },
            }, ICONS.list(14), h('span', { text: shortChapterLabel(ch, state.textChapterIndex) }), ICONS.chevronDown(12)),
            h('span', { style: { fontSize: '12px', color: 'var(--r-ink-3)' }, text: `${state.textChapterIndex + 1} / ${state.chapters.length}` }),
          ),
          h('header', { class: 'reader-ch-head' },
            h('div', { class: 'reader-ch-kicker', text: chapterOpeningKicker(ch, state.textChapterIndex) }),
            h('h1', { class: 'reader-ch-title', text: ch?.title || bookTitle(b) }),
          ),
          !chData
            ? h('div', { class: 'note-empty' }, h('p', { text: 'Loading chapter…' }))
            : (chData.paragraphs || []).filter((p, idx) => {
                if (idx === 0 && p.kind === 'heading' && ch?.title) {
                  const norm = (s) => s.toLowerCase().replace(/[^a-z0-9]+/g, '')
                  if (norm(p.text) === norm(ch.title)) return false
                }
                return true
              }).map((p) => {
                if (p.kind === 'figure') {
                  const fig = p.figure || {}
                  const imgUrl = fig.image_path ? `api/books/${encodeURIComponent(b.id)}/figures/${encodeURIComponent(fig.image_path.split('/').pop())}` : null
                  return h('div', { class: 'reader-para kind-figure', 'data-para-id': p.id },
                    imgUrl ? h('img', { class: 'reader-fig-img', src: imgUrl, alt: fig.caption || fig.alt || 'Figure', loading: 'lazy' }) : null,
                    h('div', { text: p.text }),
                    fig.description ? h('div', { class: 'reader-fig-desc', text: fig.description }) : null,
                  )
                }
                const marginNotes = paraMargins.get(p.id) || []
                return h('div', { class: `reader-para-row${marginNotes.length ? ' has-margin' : ''}`, 'data-para-id': p.id },
                  h('p', { class: `reader-para kind-${p.kind}` },
                    ...(p.sentences || []).flatMap((s, si) => {
                      const hl = sentColor.get(s.id)
                      const spokenList = sentSpoken.get(s.id) || []
                      const cls = [
                        'reader-sent',
                        hl ? `hl-${hl}` : '',
                        state.selectedSentId === s.id ? 'selected' : '',
                        placeSentId === s.id ? 'is-place' : '',
                      ].filter(Boolean).join(' ')
                      return [
                        h('span', {
                          class: cls,
                          'data-sent-id': s.id,
                          text: s.text + (si < p.sentences.length - 1 ? ' ' : ''),
                          onclick: () => {
                            state.selectedSentId = state.selectedSentId === s.id ? null : s.id
                            if (shouldPersistPlace()) {
                              const targetUnit = state.units.find((u) => (u.sentence_ids || []).includes(s.id))
                              if (targetUnit) {
                                state.unitIndex = targetUnit.unit_index
                                scheduleSavePlace()
                              }
                            }
                            render()
                          },
                        }),
                        ...spokenList.map((item) =>
                          h('span', { class: 'inline-note-chip', title: item.text },
                            item.typed ? ICONS.pen(11) : ICONS.mic(11),
                            `${item.text.slice(0, 42)}${item.text.length > 42 ? '…' : ''}`,
                          ),
                        ),
                      ]
                    }),
                  ),
                  marginNotes.length
                    ? h('div', { class: 'reader-margin-rail', 'aria-label': 'reMarkable margin notes' },
                        ...marginNotes.map((mn) =>
                          h('button', {
                            class: `margin-mark-btn${mn.needs_review ? ' needs-review' : ''}`,
                            type: 'button',
                            title: mn.spoken_text || (mn.kind === 'inserted_page' ? `Inserted page after p. ${mn.page}` : 'Handwritten margin note'),
                            onclick: () => {
                              state.marginModal = { mark: mn, draft: mn.spoken_text || '', editing: Boolean(mn.needs_review) }
                              render()
                            },
                          },
                            ICONS.pen(12),
                            h('span', { text: mn.kind === 'inserted_page' ? `p. ${mn.page || '?'} +` : `p. ${mn.page || '?'}` }),
                            mn.needs_review ? h('i', { class: 'margin-review-dot', title: 'Uncertain transcription — tap to review' }) : null,
                          ),
                        ),
                      )
                    : null,
                )
              }),
          h('div', { class: 'reader-nav-foot' },
            state.textChapterIndex > 0
              ? h('button', { class: 'btn btn-secondary', type: 'button', text: '← Previous chapter', onclick: () => loadTextChapter(state.textChapterIndex - 1) })
              : h('span'),
            state.textChapterIndex + 1 < state.chapters.length
              ? h('button', { class: 'btn btn-secondary', type: 'button', text: 'Next chapter →', onclick: () => loadTextChapter(state.textChapterIndex + 1) })
              : h('span'),
          ),
        ),
      ),
    ),
    hlBar,
  )
}

// ---------------- Book Notes View (Mockup Screen 4) ----------------

function highlightQuoteInParagraph(paraText, quoteText) {
  if (!quoteText || !paraText) return [paraText || '']
  const idx = paraText.indexOf(quoteText)
  if (idx < 0 || quoteText.length === paraText.length) return [paraText]
  const out = []
  if (idx > 0) out.push(paraText.slice(0, idx))
  out.push(h('mark', { text: quoteText }))
  if (idx + quoteText.length < paraText.length) out.push(paraText.slice(idx + quoteText.length))
  return out
}

function renderBookNoteView() {
  const b = state.book
  const data = state.noteData
  const marks = data?.marks || state.marks || []
  const generalNotes = data?.general_notes || []
  const pct = b.status === 'reading' ? Math.round(Number(readingPlace(b).progress_pct || 0)) : 0

  const markCount = marks.filter((m) => m.kind !== 'spoken').length
  const spokenCount = marks.filter((m) => m.kind === 'spoken' || (m.kind === 'mark' && Boolean(m.spoken_text))).length
  const typedCount = marks.filter((m) => m.input === 'typed').length
  const rmCount = marks.filter((m) => m.source === 'remarkable').length

  const metaBits = [
    bookAuthor(b) || null,
    statusLabelOf(b.status),
    pct > 0 ? `${pct}%` : null,
    `${markCount} ${markCount === 1 ? 'mark' : 'marks'}`,
    formatNoteCount(spokenCount, typedCount),
    rmCount ? `${rmCount} from reMarkable` : null,
  ].filter(Boolean)

  const sorted = [...marks].sort((a, c) => (a.para_index - c.para_index) || (a.sent_index - c.sent_index))
  const pairedSpoken = new Set()
  const spokenBySent = new Map()
  for (const m of sorted) {
    if (m.kind === 'spoken' && m.sent_id) {
      const list = spokenBySent.get(m.sent_id) || []
      list.push(m)
      spokenBySent.set(m.sent_id, list)
    }
  }

  const contentNodes = []
  let curCh = null
  for (const m of sorted) {
    if (pairedSpoken.has(m.id)) continue
    const chTitle = m.chapter_title || `Chapter ${(m.chapter_index ?? 0) + 1}`
    if (chTitle !== curCh) {
      contentNodes.push(h('div', { class: 'note-ch', text: chTitle }))
      curCh = chTitle
    }
    const covered = new Set(m.sent_ids?.length ? m.sent_ids : (m.sent_id ? [m.sent_id] : []))
    const attachedSpoken = []
    if (m.kind !== 'spoken') {
      for (const sid of covered) {
        for (const sp of spokenBySent.get(sid) || []) {
          if (sp.id !== m.id && !pairedSpoken.has(sp.id)) {
            pairedSpoken.add(sp.id)
            attachedSpoken.push(sp)
          }
        }
      }
    }
    const isRm = m.source === 'remarkable'
    const isHandwritten = m.kind === 'margin_note' || m.kind === 'inserted_page' || Boolean(m.ink_image)
    const inkUrl = inkImageUrl(m.ink_image)
    const isEditing = state.editingMarkId === m.id
    const tagParts = [
      isRm ? rmMarkLabel(m) : (m.source || 'phone'),
      m.kind === 'inserted_page' && m.page != null
        ? `inserted page after p. ${m.page}`
        : (m.page != null ? `p. ${m.page}` : null),
      m.highlight_color || (m.color && m.color !== 'rust' && !(isRm && m.color === 'green') ? m.color : null),
      isRm && m.ink_image ? (m.spoken_text ? 'transcribed' : 'handwritten') : null,
      fmtLocalTag(m.created_at),
      ...(m.page_tags || []).map((pt) => `#${pt}`),
    ].filter(Boolean)

    contentNodes.push(
      h('article', { class: 'note-item', 'data-mark-id': m.id },
        h('blockquote', {
          class: `note-hl${isRm ? ' rm' : ''}${m.color ? ` c-${m.color}` : ''}`,
          text: m.text,
        }),
        inkUrl
          ? h('div', { class: 'note-ink' }, h('img', { src: inkUrl, alt: m.kind === 'inserted_page' ? `Inserted page after p. ${m.page || ''}` : 'Handwritten margin note' }))
          : null,
        isEditing
          ? h('div', { class: 'note-review-edit' },
              h('textarea', {
                class: 'modal-textarea',
                value: state.editingMarkDraft,
                oninput: (e) => { state.editingMarkDraft = e.target.value },
              }),
              h('div', { class: 'modal-actions' },
                h('button', {
                  class: 'btn btn-secondary',
                  type: 'button',
                  text: 'Cancel',
                  onclick: () => { state.editingMarkId = null; render() },
                }),
                h('button', {
                  class: 'btn btn-primary',
                  type: 'button',
                  text: 'Save transcription',
                  onclick: async () => {
                    try {
                      await apiJson('PATCH', `api/books/${encodeURIComponent(b.id)}/marks/${encodeURIComponent(m.id)}`, {
                        spoken_text: state.editingMarkDraft.trim(),
                        needs_review: false,
                      })
                      state.editingMarkId = null
                      await loadBookNote()
                      showFlash('Transcription saved')
                    } catch (err) {
                      showFlash(err.message)
                    }
                  },
                }),
              ),
            )
          : m.spoken_text
            ? h('div', { class: `note-said${m.needs_review ? ' needs-review' : ''}` },
                h('span', { class: 'note-said-icon' }, (isHandwritten || m.input === 'typed') ? ICONS.pen(14) : ICONS.mic(14)),
                h('span', { text: m.spoken_text }),
                m.needs_review
                  ? h('button', {
                      class: 'note-review-pill',
                      type: 'button',
                      text: 'Needs review · Edit',
                      onclick: () => {
                        state.editingMarkId = m.id
                        state.editingMarkDraft = m.spoken_text || ''
                        render()
                      },
                    })
                  : null,
              )
            : null,
        ...attachedSpoken.map((sp) =>
          h('div', { class: 'note-said', 'data-attached-mark-id': sp.id },
            h('span', { class: 'note-said-icon' }, sp.input === 'typed' ? ICONS.pen(14) : ICONS.mic(14)),
            h('span', { class: 'note-said-body', text: sp.spoken_text }),
            h('button', {
              class: 'note-action-link note-said-edit',
              type: 'button',
              text: 'Edit',
              onclick: () => openNoteSheetForEdit(sp),
            }),
          ),
        ),
        h('div', { class: 'note-tag-row' },
          h('span', { text: tagParts.join(' · ') }),
          h('span', { class: 'note-tag-actions' },
            m.kind === 'spoken' && !isHandwritten
              ? h('button', {
                  class: 'note-action-link',
                  type: 'button',
                  text: 'Edit',
                  onclick: () => openNoteSheetForEdit(m),
                })
              : null,
            isHandwritten && !isEditing
              ? h('button', {
                  class: 'note-action-link',
                  type: 'button',
                  text: m.needs_review ? 'Review transcription' : 'Edit text',
                  onclick: () => {
                    state.editingMarkId = m.id
                    state.editingMarkDraft = m.spoken_text || ''
                    render()
                  },
                })
              : null,
            m.kind === 'mark' && (m.scope || 1) < 3
              ? h('button', {
                  class: 'note-action-link',
                  type: 'button',
                  text: 'Widen to paragraph',
                  onclick: async () => {
                    try {
                      await apiJson('PATCH', `api/books/${encodeURIComponent(b.id)}/marks/${encodeURIComponent(m.id)}`, { scope: 3 })
                      await loadBookNote()
                      showFlash('Widened to whole paragraph')
                    } catch (err) {
                      showFlash(err.message)
                    }
                  },
                })
              : null,
            h('button', {
              class: 'note-action-link danger',
              type: 'button',
              text: 'Remove',
              onclick: async () => {
                try {
                  await apiJson('DELETE', `api/books/${encodeURIComponent(b.id)}/marks/${encodeURIComponent(m.id)}`)
                  await loadBookNote()
                  showFlash('Removed from note')
                } catch (err) {
                  showFlash(err.message)
                }
              },
            }),
          ),
        ),
        m.paragraph_text
          ? h('details', { class: 'note-fold' },
              h('summary', {}, ICONS.chevronRight(13), 'Full paragraph'),
              h('div', { class: `note-fold-body${isRm ? ' rm' : ''}` },
                ...highlightQuoteInParagraph(m.paragraph_text, m.text),
              ),
            )
          : null,
      ),
    )
  }

  if (generalNotes.length) {
    contentNodes.push(h('div', { class: 'note-ch', text: 'Notes' }))
    contentNodes.push(
      h('ul', { class: 'note-general-list' },
        ...generalNotes.map((gn) =>
          h('li', { class: 'note-general-item' },
            h('div', { text: gn.text || '' }),
            h('div', { class: 'note-general-meta', text: [gn.by || gn.source, fmtLocalTag(gn.created_at)].filter(Boolean).join(' · ') }),
          ),
        ),
      ),
    )
  }

  return h('div', { class: 'note-shell' },
    renderBookTopbar('note'),
    h('main', { class: 'note-wrap' },
      h('section', { class: 'note-sheet' },
        h('div', { class: 'note-crumb' },
          h('span', { text: formatFolderCrumb(data?.note_path || b.note_path) }),
          h('button', {
            class: 'btn btn-ghost',
            type: 'button',
            style: { minHeight: '30px', padding: '0 10px', fontSize: '12.5px' },
            onclick: () => openNoteInFiles(data?.note_path || b.note_path),
          }, 'Open in Files', ICONS.external(12)),
        ),
        h('div', { class: 'note-hero' },
          renderCoverTile(b, { eager: true, size: 'sm', className: 'note-hero-cover' }),
          h('div', { class: 'note-hero-text' },
            h('h1', { class: 'note-title', text: `${bookTitle(b)} — notes` }),
            h('div', { class: 'note-meta', text: metaBits.join(' · ') }),
            b.remarkable?.removed_from_remarkable
              ? h('div', { class: 'note-rm-removed', text: 'Removed from reMarkable — kept in Loam.' })
              : null,
          ),
        ),
        contentNodes.length
          ? contentNodes
          : h('div', { class: 'note-empty' },
              h('p', { text: 'Tap Mark or Note while listening to collect passages and thoughts here.' }),
              h('button', { class: 'btn btn-secondary', type: 'button', text: 'Start listening', onclick: () => switchView('listen') }),
            ),
      ),
    ),
  )
}

// ---------------- Drawers & Modals ----------------

function renderChapterDrawer() {
  if (!state.chapterDrawerOpen || !state.book) return null
  const activeCh = state.view === 'text' ? state.textChapterIndex : (state.units[state.unitIndex]?.chapter_index ?? 0)
  return h('div', {
    class: 'drawer-scrim',
    onclick: (e) => { if (e.target === e.currentTarget) { state.chapterDrawerOpen = false; render() } },
  },
    h('aside', { class: 'drawer-panel', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Chapters' },
      h('div', { class: 'drawer-head' },
        h('h2', { text: 'Chapters' }),
        h('button', {
          class: 'icon-btn',
          type: 'button',
          'aria-label': 'Close chapters',
          onclick: () => { state.chapterDrawerOpen = false; render() },
        }, ICONS.close(18)),
      ),
      h('div', { class: 'drawer-list' },
        ...renderChapterRows(activeCh, (c) => {
          state.chapterDrawerOpen = false
          if (state.view === 'text') {
            loadTextChapter(c.index)
          } else {
            loadUnit(c.first_text_unit_index ?? c.first_unit_index ?? 0, { autoplay: state.playing, seekTime: 0 })
          }
        }),
      ),
    ),
  )
}

function renderMarginModal() {
  if (!state.marginModal || !state.book) return null
  const { mark, editing } = state.marginModal
  const inkUrl = inkImageUrl(mark.ink_image)
  const title = mark.kind === 'inserted_page'
    ? `Inserted page after p. ${mark.page || '?'}`
    : `Margin note · ${rmMarkLabel(mark)} · p. ${mark.page || '?'}`
  return h('div', {
    class: 'modal-scrim',
    onclick: (e) => { if (e.target === e.currentTarget) { state.marginModal = null; render() } },
  },
    h('div', { class: 'modal-card margin-modal-card', role: 'dialog', 'aria-modal': 'true', 'aria-label': title },
      h('div', { class: 'margin-modal-head' },
        h('h3', { text: title }),
        h('button', {
          class: 'icon-btn',
          type: 'button',
          'aria-label': 'Close margin note',
          onclick: () => { state.marginModal = null; render() },
        }, ICONS.close(16)),
      ),
      mark.needs_review
        ? h('div', { class: 'margin-review-banner', text: 'Model was unsure of this handwriting — tap below to correct it.' })
        : null,
      inkUrl
        ? h('div', { class: 'note-ink margin-modal-ink' }, h('img', { src: inkUrl, alt: title }))
        : null,
      editing
        ? [
            h('textarea', {
              class: 'modal-textarea',
              value: state.marginModal.draft,
              placeholder: 'Correct or enter transcription…',
              oninput: (e) => { state.marginModal.draft = e.target.value },
            }),
            h('div', { class: 'modal-actions' },
              h('button', {
                class: 'btn btn-secondary',
                type: 'button',
                text: 'Cancel',
                onclick: () => { state.marginModal.editing = false; render() },
              }),
              h('button', {
                class: 'btn btn-primary',
                type: 'button',
                text: 'Save correction',
                onclick: async () => {
                  try {
                    const out = await apiJson('PATCH', `api/books/${encodeURIComponent(state.book.id)}/marks/${encodeURIComponent(mark.id)}`, {
                      spoken_text: state.marginModal.draft.trim(),
                      needs_review: false,
                    })
                    const idx = state.marks.findIndex((x) => x.id === mark.id)
                    if (idx >= 0 && out.mark) state.marks[idx] = out.mark
                    state.marginModal = null
                    showFlash('Transcription saved')
                  } catch (err) {
                    showFlash(err.message)
                  }
                },
              }),
            ),
          ]
        : [
            mark.spoken_text
              ? h('p', { class: 'margin-modal-trans', text: mark.spoken_text })
              : h('p', { class: 'margin-modal-trans muted', text: 'No transcription saved yet.' }),
            (mark.page_tags || []).length
              ? h('div', { class: 'margin-modal-tags', text: mark.page_tags.map((t) => `#${t}`).join(' ') })
              : null,
            h('div', { class: 'modal-actions' },
              h('button', {
                class: 'btn btn-secondary',
                type: 'button',
                text: 'Edit transcription',
                onclick: () => { state.marginModal.editing = true; render() },
              }),
              h('button', {
                class: 'btn btn-primary',
                type: 'button',
                text: 'Done',
                onclick: () => { state.marginModal = null; render() },
              }),
            ),
          ],
    ),
  )
}

function renderVoiceSheet() {
  const sheet = state.voiceSheet
  if (!sheet) return null

  const allVoices = state.voices.length ? state.voices : DEFAULT_VOICES
  const femaleCount = allVoices.filter((v) => v.gender === 'Female').length
  const maleCount = allVoices.filter((v) => v.gender === 'Male').length
  const filtered = sheet.filter === 'all'
    ? allVoices
    : allVoices.filter((v) => v.gender === sheet.filter)

  const curMeta = activeVoiceMeta(state.voice)
  const provider = state.speech?.provider || 'google'
  const isOpenAI = provider === 'openai'
  const noKey = state.speech?.available === false
  const preview = sheet.samplePreview

  const filterTabs = [
    ['all', 'All', allVoices.length],
    ['Female', 'Female', femaleCount],
    ['Male', 'Male', maleCount],
  ]

  const anyFallback = allVoices.some((v) => v.has_fallback_sample === true)
  const previewCard = noKey
    ? (anyFallback
        ? h('div', { class: 'voice-sample-card is-fallback' },
            h('div', { class: 'voice-sample-kicker', text: 'Prerecorded preview clips' }),
            h('p', { class: 'voice-sample-note', text: 'No Google (Gemini) or OpenAI API key is configured, so play buttons use short fallback samples.' }),
          )
        : h('div', { class: 'voice-sample-card is-fallback' },
            h('div', { class: 'voice-sample-kicker', text: 'Voice key needed' }),
            h('p', { class: 'voice-sample-note', text: 'Add a Google (Gemini) or OpenAI key to hear live previews and listen aloud. Narration is billed per book to your own key. You can still choose a default voice below.' }),
            renderApiKeysLink('Open API keys in Settings', 'voice-settings-link'),
          ))
    : preview?.text
      ? h('div', { class: 'voice-sample-card' },
          h('div', {
            class: 'voice-sample-kicker',
            text: preview.book_title ? `Sample from ${preview.book_title}` : 'Sample narration',
          }),
          h('p', { class: 'voice-sample-quote', text: `“${preview.text}”` }),
        )
      : sheet.loading
        ? h('div', { class: 'voice-sample-card' },
            h('div', { class: 'voice-sample-kicker', text: 'Sample narration' }),
            h('p', { class: 'voice-sample-note', text: 'Preparing book passage…' }),
          )
        : null

  return h('div', {
    class: 'sheet-scrim',
    onclick: (e) => {
      if (e.target === e.currentTarget) closeVoiceSheet()
    },
  },
    h('section', {
      class: 'voice-sheet',
      role: 'dialog',
      'aria-modal': 'true',
      'aria-label': 'Narration voice',
    },
      h('div', { class: 'sheet-grab', 'aria-hidden': 'true' }),
      h('header', { class: 'voice-sheet-head' },
        h('div', { class: 'voice-sheet-titles' },
          h('h2', { class: 'voice-sheet-title', text: 'Narration voice' }),
          h('p', { class: 'voice-sheet-sub' },
            h('span', { text: `Current: ${curMeta.id} · ${curMeta.gender}` }),
            sheet.savedVoice === state.voice
              ? h('span', { class: 'voice-saved-pill', text: 'Saved' })
              : null,
          ),
        ),
        h('button', {
          class: 'icon-btn',
          type: 'button',
          'aria-label': 'Close voice settings',
          onclick: closeVoiceSheet,
        }, ICONS.close(18)),
      ),

      h('div', { class: 'voice-sheet-top' },
        previewCard,
        sheet.error
          ? h('div', { class: 'voice-error', role: 'alert', text: sheet.error })
          : null,
        h('div', { class: 'voice-filter-row', role: 'tablist', 'aria-label': 'Filter voices' },
          ...filterTabs.map(([id, label, count]) =>
            h('button', {
              class: `tab${sheet.filter === id ? ' on' : ''}`,
              type: 'button',
              role: 'tab',
              'aria-selected': String(sheet.filter === id),
              onclick: () => { sheet.filter = id; render() },
            }, label, h('span', { class: 'tab-count', text: String(count) })),
          ),
        ),
      ),

      h('div', { class: 'voice-sheet-scroll', role: 'list', 'aria-label': 'Narration voices' },
        ...filtered.map((v) => {
          const isCurrent = v.id === state.voice
          const isPlaying = sheet.playingVoice === v.id
          const isLoading = sheet.loadingVoice === v.id
          const isSaving = sheet.savingVoice === v.id
          const desc = isOpenAI && v.openai_voice ? `${v.gender} · ${v.openai_voice}` : v.gender
          const playDisabled = noKey && v.has_fallback_sample === false

          return h('div', {
            class: `voice-row${isCurrent ? ' is-current' : ''}${isPlaying ? ' is-playing' : ''}`,
            role: 'listitem',
            'data-voice-id': v.id,
          },
            h('button', {
              class: 'voice-pick-btn',
              type: 'button',
              'aria-pressed': String(isCurrent),
              'data-voice-pick': v.id,
              disabled: Boolean(sheet.savingVoice),
              onclick: () => selectVoice(v.id),
            },
              h('span', { class: 'voice-row-main' },
                h('span', { class: 'voice-name', text: v.id }),
                h('span', { class: 'voice-desc', text: desc }),
              ),
              isSaving
                ? h('span', { class: 'voice-current-tag', text: 'Saving…' })
                : isCurrent
                  ? h('span', { class: 'voice-current-tag' }, ICONS.check(13), 'Current')
                  : null,
            ),
            h('button', {
              class: `voice-play-btn${isPlaying ? ' playing' : ''}${isLoading ? ' loading' : ''}`,
              type: 'button',
              disabled: playDisabled,
              'data-voice-sample': v.id,
              'aria-label': isPlaying
                ? `Stop ${v.id} sample`
                : isLoading
                  ? `Loading ${v.id} sample`
                  : `Play ${v.id} sample`,
              'aria-pressed': String(isPlaying),
              title: playDisabled
                ? 'No preview clip available'
                : isPlaying
                  ? 'Stop sample'
                  : `Hear ${v.id}`,
              onclick: () => playVoiceSample(v.id),
            },
              isLoading
                ? h('span', { class: 'voice-spinner', 'aria-hidden': 'true' })
                : isPlaying
                  ? ICONS.stop(13)
                  : ICONS.play(14),
            ),
          )
        }),
      ),
    ),
  )
}

function renderFolderSheet() {
  const sheet = state.folderSheet
  if (!sheet) return null

  const curFolder = libraryFolderPath()
  const curExists = Boolean(state.libraryFolder?.exists)
  const fromEnv = Boolean(state.libraryFolder?.from_env)
  const folders = Array.isArray(sheet.folders) ? sheet.folders : []
  const check = validateFolderInput(sheet.input)
  const typedPath = check.ok ? check.path : ''
  const matchedFolder = typedPath
    ? folders.find((f) => f.path === typedPath)
    : null
  const isSameAsCurrent = Boolean(typedPath && typedPath === curFolder && curExists && state.libraryFolder?.configured)
  const willCreate = Boolean(check.ok && !matchedFolder && !(typedPath === curFolder && curExists))
  const saveDisabled = fromEnv || sheet.saving || sheet.loading || !check.ok || isSameAsCurrent
  const saveLabel = sheet.saving
    ? 'Saving…'
    : willCreate
      ? 'Create & use folder'
      : 'Use folder'

  let hintText = ''
  let hintTone = ''
  if (fromEnv) {
    hintText = 'Set by READING_BOOKS_DIR on this server and cannot be changed here.'
  } else if (!sheet.input.trim()) {
    hintText = 'Path relative to your vault root (for example, Books or Reading/Books).'
  } else if (!check.ok) {
    hintText = check.error
    hintTone = 'is-error'
  } else if (matchedFolder) {
    const n = matchedFolder.book_count || 0
    hintText = n > 0
      ? `Existing folder · ${n} ${n === 1 ? 'book' : 'books'} found`
      : 'Existing folder · no EPUB or PDF files yet'
  } else if (typedPath === curFolder && curExists) {
    hintText = 'Current library folder'
  } else if (!sheet.loading) {
    hintText = 'New folder — will be created in your vault when saved.'
  }

  return h('div', {
    class: 'sheet-scrim folder-sheet-scrim',
    onclick: (e) => {
      if (e.target === e.currentTarget) closeFolderSheet()
    },
  },
    h('section', {
      class: 'voice-sheet folder-sheet',
      role: 'dialog',
      'aria-modal': 'true',
      'aria-label': 'Library folder',
    },
      h('div', { class: 'sheet-grab', 'aria-hidden': 'true' }),
      h('header', { class: 'voice-sheet-head' },
        h('div', { class: 'voice-sheet-titles' },
          h('h2', { class: 'voice-sheet-title', text: 'Library folder' }),
          h('p', {
            class: 'voice-sheet-sub',
            text: 'Books and each book’s notes live here. Switching rescans — it never moves, renames, or deletes files.',
          }),
        ),
        h('button', {
          class: 'icon-btn',
          type: 'button',
          'aria-label': 'Close library folder picker',
          disabled: sheet.saving,
          onclick: closeFolderSheet,
        }, ICONS.close(18)),
      ),

      h('form', {
        class: 'folder-sheet-top',
        onsubmit: (e) => {
          e.preventDefault()
          if (!saveDisabled) saveLibraryFolder(sheet.input, { create: willCreate })
        },
      },
        h('label', { class: 'folder-field-label', for: 'folder-path-input', text: 'Vault folder path' }),
        h('div', { class: 'folder-input-row' },
          h('input', {
            id: 'folder-path-input',
            class: 'folder-path-input',
            type: 'text',
            value: sheet.input,
            placeholder: 'Books',
            autocomplete: 'off',
            spellcheck: false,
            disabled: fromEnv || sheet.saving,
            'aria-describedby': 'folder-path-hint',
            oninput: (e) => {
              sheet.input = e.target.value
              sheet.error = ''
              render()
            },
          }),
        ),
        h('p', {
          id: 'folder-path-hint',
          class: `folder-field-hint${hintTone ? ` ${hintTone}` : ''}`,
          text: hintText,
        }),
        sheet.error
          ? h('div', { class: 'voice-error', role: 'alert', text: sheet.error })
          : null,
      ),

      h('div', { class: 'folder-sheet-list-head' },
        h('span', { text: 'Folders in your vault' }),
        !sheet.loading && folders.length
          ? h('span', { class: 'folder-list-count', text: String(folders.length) })
          : null,
      ),

      h('div', { class: 'voice-sheet-scroll folder-sheet-scroll', role: 'list', 'aria-label': 'Vault folders' },
        sheet.loading
          ? h('div', { class: 'folder-empty-list', role: 'status' },
              h('span', { class: 'rm-mini-spinner', 'aria-hidden': 'true' }),
              h('span', { text: 'Reading vault folders…' }),
            )
          : folders.length === 0
            ? h('p', {
                class: 'folder-empty-list',
                text: 'No folders in your vault yet. Save “Books” above to create one, or enter any folder path.',
              })
            : folders.map((f) => {
                const isCurrent = f.path === curFolder && curExists
                const isSelected = typedPath === f.path
                const countText = f.book_count > 0
                  ? `${f.book_count} ${f.book_count === 1 ? 'book' : 'books'}`
                  : 'Empty'
                return h('div', {
                  class: `voice-row folder-row${isSelected ? ' is-current' : ''}`,
                  role: 'listitem',
                  'data-folder-path': f.path,
                },
                  h('button', {
                    class: 'voice-pick-btn folder-pick-btn',
                    type: 'button',
                    disabled: fromEnv || sheet.saving,
                    'aria-pressed': String(isSelected),
                    onclick: () => {
                      sheet.input = f.path
                      sheet.error = ''
                      render()
                    },
                  },
                    h('span', { class: 'folder-row-left' },
                      ICONS.folder(15),
                      h('span', { class: 'folder-row-path', text: f.path }),
                    ),
                    h('span', { class: 'folder-row-right' },
                      h('span', { class: `folder-count-label${f.book_count > 0 ? ' has-books' : ''}`, text: countText }),
                      isCurrent
                        ? h('span', { class: 'voice-current-tag' }, ICONS.check(12), 'Current')
                        : null,
                    ),
                  ),
                )
              }),
      ),

      h('footer', { class: 'folder-sheet-foot' },
        curExists
          ? h('button', {
              class: 'btn btn-ghost folder-rescan-btn',
              type: 'button',
              disabled: sheet.saving || sheet.rescanning,
              'data-action': 'folder-rescan',
              onclick: rescanLibraryFolder,
            }, ICONS.refresh(13), sheet.rescanning ? 'Rescanning…' : 'Rescan')
          : h('span'),
        h('div', { class: 'folder-foot-actions' },
          h('button', {
            class: 'btn btn-secondary',
            type: 'button',
            disabled: sheet.saving,
            onclick: closeFolderSheet,
          }, 'Cancel'),
          h('button', {
            class: 'btn btn-primary',
            type: 'button',
            disabled: saveDisabled,
            'data-action': 'folder-save',
            onclick: () => saveLibraryFolder(sheet.input, { create: willCreate }),
          }, saveLabel),
        ),
      ),
    ),
  )
}

function syncActiveScroll() {
  if (state.view === 'listen' && state.unitIndex !== lastScrolledUnitIndex) {
    lastScrolledUnitIndex = state.unitIndex
    requestAnimationFrame(() => {
      const stage = document.querySelector('.listen-stage')
      const active = document.querySelector('.is-active-unit')
      if (stage && active) {
        const sRect = stage.getBoundingClientRect()
        const focusEl = active.querySelector('.sent-span.now') || active
        const aRect = active.getBoundingClientRect()
        const fRect = focusEl.getBoundingClientRect()
        const relActiveTop = aRect.top - sRect.top + stage.scrollTop
        const relFocusTop = fRect.top - sRect.top + stage.scrollTop
        let targetTop
        if (aRect.height > sRect.height * 0.72) {
          targetTop = Math.max(0, relFocusTop - 20)
        } else {
          targetTop = Math.max(0, relActiveTop - (sRect.height - aRect.height) / 2)
        }
        stage.scrollTo({ top: targetTop, behavior: 'smooth' })
      }
      const railOn = document.querySelector('.chapter-rail .chapter-row.on')
      if (railOn) railOn.scrollIntoView({ block: 'nearest' })
    })
  }
}

function render({ force = false } = {}) {
  if (document.hidden && !force) {
    pendingRenderOnVisible = true
    return
  }
  pendingRenderOnVisible = false
  const root = document.getElementById('app')
  if (!root) return
  const wasSearch = document.activeElement?.classList?.contains('search-input')
  const wasFolderInput = document.activeElement?.classList?.contains('folder-path-input')
  const selStart = (wasSearch || wasFolderInput) ? document.activeElement.selectionStart : null
  const selEnd = (wasSearch || wasFolderInput) ? document.activeElement.selectionEnd : null
  const voiceScrollTop = root.querySelector('.voice-sheet-scroll:not(.folder-sheet-scroll)')?.scrollTop ?? null
  const folderScrollTop = root.querySelector('.folder-sheet-scroll')?.scrollTop ?? null
  const sheetScrollTop = root.querySelector('.sheet-scroll')?.scrollTop ?? null

  let mainNode
  if (state.view === 'listen' && state.book) mainNode = renderListen()
  else if (state.view === 'text' && state.book) mainNode = renderTextView()
  else if (state.view === 'note' && state.book) mainNode = renderBookNoteView()
  else mainNode = renderLibrary()

  const nodes = [
    mainNode,
    renderBookSheet(),
    renderVoiceSheet(),
    renderFolderSheet(),
    renderChapterDrawer(),
    renderJumpSheet(),
    renderMarginModal(),
    state.dragOver
      ? h('div', { class: 'drop-overlay' },
          h('div', { class: 'drop-card' },
            h('h2', { text: 'Drop EPUB or PDF to add' }),
            h('p', { text: `Lands in ${libraryFolderPath()} as Want to read.` }),
          ),
        )
      : null,
    state.flash ? h('div', { class: 'flash-toast', role: 'status', text: state.flash }) : null,
  ].filter(Boolean)

  root.replaceChildren(...nodes)
  restoreJumpScroll()

  if (voiceScrollTop !== null) {
    const vScroll = root.querySelector('.voice-sheet-scroll:not(.folder-sheet-scroll)')
    if (vScroll) vScroll.scrollTop = voiceScrollTop
  }
  if (folderScrollTop !== null) {
    const fScroll = root.querySelector('.folder-sheet-scroll')
    if (fScroll) fScroll.scrollTop = folderScrollTop
  }
  if (sheetScrollTop !== null) {
    const sScroll = root.querySelector('.sheet-scroll')
    if (sScroll) sScroll.scrollTop = sheetScrollTop
  }

  if (wasSearch || wasFolderInput) {
    const inp = root.querySelector(wasSearch ? '.search-input' : '.folder-path-input')
    if (inp) {
      inp.focus()
      if (selStart != null && selEnd != null) {
        try { inp.setSelectionRange(selStart, selEnd) } catch {}
      }
    }
  }

  syncActiveScroll()
}

// ---------------- Global Events & Boot ----------------

document.getElementById('file-upload-input')?.addEventListener('change', (e) => {
  const file = e.target.files?.[0]
  if (file) uploadBookFile(file)
  e.target.value = ''
})

window.addEventListener('dragover', (e) => {
  e.preventDefault()
  if (!state.dragOver) { state.dragOver = true; render() }
})
window.addEventListener('dragleave', (e) => {
  if (e.relatedTarget === null && state.dragOver) { state.dragOver = false; render() }
})
window.addEventListener('drop', (e) => {
  e.preventDefault()
  state.dragOver = false
  render()
  const file = e.dataTransfer?.files?.[0]
  if (file) uploadBookFile(file)
})

window.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if (state.noteSheet) {
      e.preventDefault()
      if (noteVoice.cancelSheetMic()) return
      closeNoteSheet()
      return
    }
    if (state.folderSheet) { closeFolderSheet(); return }
    if (state.voiceSheet) { closeVoiceSheet(); return }
    if (state.bookSheet?.statusMenuOpen) { state.bookSheet.statusMenuOpen = false; render(); return }
    if (state.cardMenuBookId) { state.cardMenuBookId = null; render(); return }
    if (state.marginModal) { state.marginModal = null; render(); return }
    if (state.chapterDrawerOpen) { state.chapterDrawerOpen = false; render(); return }
    if (state.jumpSheet) { if (state.jumpSheet.pick) state.jumpSheet.pick = null; else state.jumpSheet = null; render(); return }
    if (state.bookSheet) { closeBookSheet(); return }
    if (state.noteToast) { dismissNoteToast(); return }
    if (state.selectedSentId) { state.selectedSentId = null; render(); return }
  }
  if (
    state.view !== 'listen'
    || state.folderSheet
    || state.voiceSheet
    || state.noteSheet
    || state.bookSheet
    || state.marginModal
    || state.chapterDrawerOpen
    || e.target?.tagName === 'INPUT'
    || e.target?.tagName === 'TEXTAREA'
    || e.target?.isContentEditable
  ) return
  if (e.ctrlKey || e.metaKey || e.altKey) return
  if (e.key === ' ') { e.preventDefault(); togglePlayback() }
  else if (e.key === 'ArrowRight') { e.preventDefault(); nextSentence() }
  else if (e.key === 'ArrowLeft') { e.preventDefault(); prevSentence() }
  else if (e.key === 'm' || e.key === 'M') { e.preventDefault(); triggerMark({ via: 'keyboard' }) }
  else if ((e.key === 'n' || e.key === 'N') && !state.recording && !state.transcribing) {
    e.preventDefault()
    openNoteSheet({ fromPlayer: true })
  }
})

window.__reading = {
  state,
  audioEl,
  sampleAudioEl,
  openBook,
  openBookSheet,
  closeBookSheet,
  toggleSheetContents,
  sendBookToRemarkable,
  removeBookFromRemarkable,
  refreshLibrarySilently,
  openVoiceSheet,
  closeVoiceSheet,
  openFolderSheet,
  closeFolderSheet,
  saveLibraryFolder,
  rescanLibraryFolder,
  selectVoice,
  playVoiceSample,
  stopVoiceSample,
  setBookStatus,
  switchView,
  loadUnit,
  startPlayback,
  pausePlayback,
  nextSentence,
  prevSentence,
  triggerMark,
  undoActiveMark,
  startHoldToSpeak,
  stopHoldToSpeak,
  cancelHoldToSpeak,
  openNoteSheet,
  openNoteSheetForEdit,
  closeNoteSheet,
  saveNoteSheet,
  dismissNoteToast,
  getNoteVoice: () => noteVoice,
  getNoteDrafts: () => noteDrafts,
  getBuffer: () => bufferMgr,
  getMarkCtrl: () => markCtrl,
  getPlayer: () => player,
  getDiag: () => diag,
  getDiagEvents: () => diag.recent(),
  applyTheme,
  render,
}

async function boot() {
  const params = new URLSearchParams(location.search)
  await Promise.all([loadStatus(), loadLibrary(), noteVoice.refresh()])
  if (params.get('added')) {
    const addedBook = state.books.find((b) => b.id === params.get('added'))
    if (addedBook) showFlash(`Added “${bookTitle(addedBook)}” from Share`, 4500)
  } else if (params.get('share_error')) {
    showFlash('Could not add the shared file. Try Add book instead.', 4500)
  }
  // App shortcut "Continue reading": the book in progress touched most recently.
  // The parameter is removed so a reload never repeats it.
  let continueId = null
  if (params.get('shortcut') === 'reading.continue') {
    const current = state.books
      .filter((b) => b.status === 'reading')
      .sort((a, b) => String(b.place?.updated_at || '').localeCompare(String(a.place?.updated_at || '')))[0]
    continueId = current?.id || null
    params.delete('shortcut')
    const rest = params.toString()
    history.replaceState(history.state, '', location.pathname + (rest ? `?${rest}` : '') + location.hash)
    if (!continueId) showFlash('No book in progress yet. Pick one to start.', 4500)
  }
  const openParam = continueId || params.get('book')
  const viewParam = params.get('view') || 'listen'
  if (openParam) {
    await openBook(openParam, ['listen', 'text', 'note'].includes(viewParam) ? viewParam : 'listen')
  }
}

boot()

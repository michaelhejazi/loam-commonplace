/**
 * Tap-to-grow Mark state machine (Mockup Screen 2).
 *
 * - Grace window: if tapped within `GRACE_WINDOW_S` (~1.0 s) after a sentence
 *   began playing, targets the previous sentence because listeners tap late.
 * - Tap 1: marks the target sentence (scope 1, ●○○).
 * - Tap 2 while toast is showing: grows the SAME mark to include the sentence
 *   before it (scope 2, ●●○).
 * - Tap 3 while toast is showing: grows the SAME mark to the whole logical
 *   paragraph (scope 3, ●●●).
 * - Undo removes the active mark immediately.
 */

export const GRACE_WINDOW_S = 1.0
export const TOAST_DURATION_MS = 12000

const NON_MARKABLE_TEXT_RE = /^\[(?:Figure|Table)[^\]]*\]$/i

export function isMarkableSentence(sent, unitKind = 'paragraph') {
  if (!sent || !sent.id) return false
  if (unitKind === 'figure' || unitKind === 'table') return false
  if (sent.kind === 'figure' || sent.kind === 'table' || sent.markable === false) return false
  const txt = String(sent.text || '').trim()
  if (!txt || NON_MARKABLE_TEXT_RE.test(txt)) return false
  return true
}

export const MARK_HAPTICS = Object.freeze({
  1: 35,
  2: [35, 50, 35],
  3: [35, 50, 35, 50, 50],
  undo: 25,
})

/**
 * Determine which sentence to mark given the active sentence timing and current audio time.
 *
 * - Never targets a figure or table placeholder (e.g. `[Figure]`).
 * - The 1-second grace window only reaches back to a real markable sentence that
 *   was actually heard immediately prior (`heardPrevSentenceId` across a unit
 *   boundary, or a preceding markable sentence inside the same unit).
 *
 * @param {{
 *   sentences: Array<{id: string, start_s: number, end_s: number, text: string, kind?: string, markable?: boolean}>,
 *   currentTime: number,
 *   unitKind?: string,
 *   prevSentenceId?: string | null,
 *   heardPrevSentenceId?: string | null,
 *   prevSentenceMarkable?: boolean,
 * }} ctx
 */
export function resolveTargetSentence({
  sentences,
  currentTime,
  unitKind = 'paragraph',
  prevSentenceId = null,
  heardPrevSentenceId = undefined,
  prevSentenceMarkable = true,
}) {
  const crossUnitPrev =
    heardPrevSentenceId !== undefined
      ? heardPrevSentenceId
      : (prevSentenceMarkable ? prevSentenceId : null)

  // Never mark a figure/table placeholder; fall back only to a real previously-heard sentence.
  if (unitKind === 'figure' || unitKind === 'table') {
    return crossUnitPrev || null
  }
  if (!Array.isArray(sentences) || sentences.length === 0) {
    return crossUnitPrev || null
  }

  let activeIdx = 0
  for (let i = 0; i < sentences.length; i += 1) {
    if (currentTime >= sentences[i].start_s - 0.04) activeIdx = i
    else break
  }

  const active = sentences[activeIdx]
  if (!isMarkableSentence(active, unitKind)) {
    for (let j = activeIdx - 1; j >= 0; j -= 1) {
      if (isMarkableSentence(sentences[j], unitKind)) return sentences[j].id
    }
    return crossUnitPrev || null
  }

  const elapsedInSentence = currentTime - active.start_s
  if (elapsedInSentence >= 0 && elapsedInSentence <= GRACE_WINDOW_S) {
    if (activeIdx > 0) {
      const prevInUnit = sentences[activeIdx - 1]
      if (isMarkableSentence(prevInUnit, unitKind)) return prevInUnit.id
    } else if (crossUnitPrev) {
      return crossUnitPrev
    }
  }
  return active.id
}

export class MarkController {
  constructor({
    createMark,
    growMark,
    deleteMark,
    vibrate = (p) => globalThis.navigator?.vibrate?.(p),
    chime = () => {},
    onChange = () => {},
    toastMs = TOAST_DURATION_MS,
  }) {
    this.createMark = createMark
    this.growMark = growMark
    this.deleteMark = deleteMark
    this.vibrate = vibrate
    this.chime = chime
    this.onChange = onChange
    this.toastMs = toastMs

    /** @type {null | {markId: string, scope: 1|2|3, text: string, sentId: string, pending?: boolean}} */
    this.active = null
    this.timer = null
    this._timerPaused = false
    this._expiresAt = 0
    this._remainingMs = this.toastMs
    this._queue = Promise.resolve()
  }

  _resetTimer(durationMs = this.toastMs) {
    if (this.timer) {
      clearTimeout(this.timer)
      this.timer = null
    }
    this._remainingMs = Math.max(1000, durationMs)
    if (this._timerPaused) return
    this._expiresAt = Date.now() + this._remainingMs
    this.timer = setTimeout(() => {
      this.timer = null
      this.active = null
      this._timerPaused = false
      this.onChange(null)
    }, this._remainingMs)
    this.timer.unref?.()
  }

  pauseTimer() {
    if (!this.active || this._timerPaused) return
    this._timerPaused = true
    if (this.timer) {
      clearTimeout(this.timer)
      this.timer = null
    }
    this._remainingMs = Math.max(4000, this._expiresAt - Date.now())
  }

  resumeTimer() {
    if (!this.active || !this._timerPaused) return
    this._timerPaused = false
    this._resetTimer(Math.max(4000, this._remainingMs))
  }

  _feedback(level, { via = 'button', hidden = false } = {}) {
    let buzzed = false
    try {
      buzzed = this.vibrate?.(MARK_HAPTICS[level]) !== false
    } catch {
      buzzed = false
    }
    // With the screen locked (or earbuds), Chrome suppresses vibrate(); play a
    // soft non-intrusive audio tick (1, 2, or 3 ticks) so you know it landed.
    if (via === 'mediaSession' || hidden || !buzzed) {
      try {
        this.chime?.(level)
      } catch {}
    }
  }

  /**
   * Handle a Mark tap from button, keyboard, or Media Session `nexttrack`.
   */
  tap({ sentId, color = 'rust', via = 'button', hidden = false }) {
    if (!sentId) return Promise.resolve(null)
    const run = async () => {
      if (this.active && this.active.markId) {
        if (this.active.scope >= 3) {
          this._resetTimer()
          this._feedback(3, { via, hidden })
          return this.active
        }
        const nextScope = /** @type {2|3} */ (this.active.scope + 1)
        this._feedback(nextScope, { via, hidden })
        const res = await this.growMark(this.active.markId, nextScope)
        const mark = res?.mark || res
        this.active = {
          markId: mark.id,
          scope: nextScope,
          text: mark.text,
          sentId: mark.sent_id || this.active.sentId,
        }
        this._resetTimer()
        this.onChange(this.active)
        return this.active
      }

      this._feedback(1, { via, hidden })
      const res = await this.createMark({ sentId, scope: 1, color })
      const mark = res?.mark || res
      this.active = {
        markId: mark.id,
        scope: 1,
        text: mark.text,
        sentId: mark.sent_id || sentId,
      }
      this._resetTimer()
      this.onChange(this.active)
      return this.active
    }
    this._queue = this._queue.then(run, run)
    return this._queue
  }

  undo() {
    const run = async () => {
      if (!this.active?.markId) return false
      const id = this.active.markId
      if (this.timer) {
        clearTimeout(this.timer)
        this.timer = null
      }
      this.active = null
      this._timerPaused = false
      this._feedback('undo')
      this.onChange(null)
      await this.deleteMark(id)
      return true
    }
    this._queue = this._queue.then(run, run)
    return this._queue
  }

  dismiss() {
    if (this.timer) {
      clearTimeout(this.timer)
      this.timer = null
    }
    this._timerPaused = false
    this.active = null
    this.onChange(null)
  }
}

export function scopeMeta(scope) {
  if (scope === 1) {
    return {
      label: 'Marked · sentence',
      hint: 'Tap Mark again: + the sentence before · again: the whole paragraph',
    }
  }
  if (scope === 2) {
    return {
      label: 'Marked · 2 sentences',
      hint: 'Tap Mark again: the whole paragraph',
    }
  }
  return {
    label: 'Marked · paragraph',
    hint: 'Whole paragraph saved · folded in your note',
  }
}

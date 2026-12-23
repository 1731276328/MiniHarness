/** Track native IME sessions without intercepting their events or rewriting text. */
const composing = new WeakSet<EventTarget>()
const lastCompositionEnd = new WeakMap<EventTarget, number>()

export function beginImeComposition(target: EventTarget | null): void {
  if (!target) return
  composing.add(target)
  lastCompositionEnd.delete(target)
}

export function finishImeComposition(target: EventTarget | null, timeStamp: number): void {
  if (!target) return
  composing.delete(target)
  lastCompositionEnd.set(target, timeStamp)
}

export function clearImeComposition(target: EventTarget | null): void {
  if (!target) return
  composing.delete(target)
  lastCompositionEnd.delete(target)
}

export function trackImeComposition(root: Document): () => void {
  function start(event: Event): void {
    beginImeComposition(event.target)
  }

  function end(event: Event): void {
    finishImeComposition(event.target, event.timeStamp)
  }

  function clear(event: Event): void {
    clearImeComposition(event.target)
  }

  function release(event: KeyboardEvent): void {
    // A new physical key press after candidate confirmation is a real shortcut.
    if (event.target) lastCompositionEnd.delete(event.target)
  }

  root.addEventListener('compositionstart', start, true)
  root.addEventListener('compositionend', end, true)
  root.addEventListener('blur', clear, true)
  root.addEventListener('keyup', release, true)
  return () => {
    root.removeEventListener('compositionstart', start, true)
    root.removeEventListener('compositionend', end, true)
    root.removeEventListener('blur', clear, true)
    root.removeEventListener('keyup', release, true)
  }
}

export function isImeComposing(target: EventTarget | null): boolean {
  return !!target && (composing.has(target) || (target as EventTarget & { composing?: boolean }).composing === true)
}

export function isImeKeyboardEvent(event: KeyboardEvent): boolean {
  if (event.isComposing || event.keyCode === 229 || event.key === 'Process' || isImeComposing(event.target)) {
    return true
  }
  if (!event.target || (event.key !== 'Enter' && event.key !== 'Escape')) return false
  // WKWebView may emit compositionend before the confirmation keydown, with
  // isComposing already false. Only suppress that same physical key sequence.
  const endedAt = lastCompositionEnd.get(event.target)
  const elapsed = endedAt === undefined ? Infinity : event.timeStamp - endedAt
  return elapsed >= 0 && elapsed <= 50
}

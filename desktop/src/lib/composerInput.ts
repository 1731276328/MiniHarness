import { beginImeComposition, clearImeComposition, finishImeComposition, isImeComposing, isImeKeyboardEvent } from './ime'

interface ComposerInputOptions {
  element: () => HTMLTextAreaElement | null
  readDraft: () => string
  writeDraft: (value: string) => void
  requestFrame?: (callback: FrameRequestCallback) => number
  cancelFrame?: (handle: number) => void
}

/**
 * Let the native textarea own its marked text. Do not bind its value through
 * Vue's v-model/:value: an unrelated render must never rewrite an IME draft.
 * Publish only committed text, after WebKit finishes its native input events.
 */
export function createComposerInput(options: ComposerInputOptions) {
  const requestFrame = options.requestFrame ?? ((callback) => window.requestAnimationFrame(callback))
  const cancelFrame = options.cancelFrame ?? ((handle) => window.cancelAnimationFrame(handle))
  let localComposition = false
  let commitPending = false
  let frame: number | null = null

  function isComposing(): boolean {
    return localComposition || isImeComposing(options.element())
  }

  function cancelScheduledFrame(): void {
    if (frame !== null) {
      cancelFrame(frame)
      frame = null
    }
  }

  function publish(element: HTMLTextAreaElement): void {
    if (options.readDraft() !== element.value) options.writeDraft(element.value)
  }

  function deferCommit(): void {
    localComposition = false
    commitPending = true
    cancelScheduledFrame()
    frame = requestFrame(() => {
      frame = null
      const element = options.element()
      if (!element || isComposing()) return
      commitPending = false
      publish(element)
    })
  }

  function syncExternalDraft(): void {
    const element = options.element()
    if (!element || isComposing() || commitPending) return
    const draft = options.readDraft()
    // Ordinary input echoes into the store; don't touch value/selection for
    // that echo. Only a genuine external change (e.g. send/reset) writes DOM.
    if (element.value !== draft) {
      element.value = draft
    }
  }

  function onCompositionStart(): void {
    beginImeComposition(options.element())
    localComposition = true
    commitPending = false
    cancelScheduledFrame()
  }

  function onCompositionEnd(event: CompositionEvent): void {
    finishImeComposition(options.element(), event.timeStamp)
    // No synchronous synthetic input, value assignment or layout measurement.
    // Some WebKit versions deliver the final input after compositionend.
    deferCommit()
  }

  function isMarkedInput(event: InputEvent): boolean {
    // Some WebKit input methods report marked text through InputEvent even
    // when the corresponding compositionstart is missing or arrives late.
    return event.inputType !== 'insertFromComposition' && (
      event.isComposing || event.inputType === 'insertCompositionText' ||
      event.inputType === 'deleteCompositionText'
    )
  }

  function onBeforeInput(event: InputEvent): void {
    // Mark the session before the native editor mutates its value. Never
    // preventDefault or write to the DOM during the input method's operation.
    if (isMarkedInput(event) && !commitPending) onCompositionStart()
  }

  function onInput(event: InputEvent): void {
    const element = options.element()
    if (!element) return
    if (isMarkedInput(event)) {
      // A trailing marked-input event can also arrive after compositionend;
      // let the already scheduled commit settle rather than reopening it.
      if (!commitPending) onCompositionStart()
      return
    }
    if (isComposing()) {
      // A native, non-composing input (or insertFromComposition) commits the
      // text even when WKWebView has omitted compositionend. Reconcile BOTH
      // the composer and the document-level shortcut guard so neither sticks.
      finishImeComposition(element, event.timeStamp)
      deferCommit()
      return
    }
    if (commitPending) return
    publish(element)
  }

  function onBlur(): void {
    // A focus change can finalize marked text without a normal compositionend.
    const element = options.element()
    const needsCommit = isComposing() || commitPending
    clearImeComposition(element)
    if (needsCommit) deferCommit()
    else {
      if (element) publish(element)
    }
  }

  function submitText(): string | null {
    const element = options.element()
    if (!element || isComposing() || commitPending) return null
    publish(element)
    return element.value
  }

  function isSendKey(event: KeyboardEvent): boolean {
    return event.key === 'Enter' && !event.shiftKey &&
      !isComposing() && !commitPending && !isImeKeyboardEvent(event)
  }

  function dispose(): void {
    cancelScheduledFrame()
    clearImeComposition(options.element())
    localComposition = false
    commitPending = false
  }

  return {
    syncExternalDraft, onCompositionStart, onCompositionEnd, onBeforeInput, onInput, onBlur,
    submitText, isSendKey, dispose,
  }
}

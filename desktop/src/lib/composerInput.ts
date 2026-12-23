import { isImeComposing, isImeKeyboardEvent } from './ime'

interface ComposerInputOptions {
  element: () => HTMLTextAreaElement | null
  readDraft: () => string
  writeDraft: (value: string) => void
  resize: (element: HTMLTextAreaElement) => void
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

  function scheduleFrame(): void {
    cancelScheduledFrame()
    frame = requestFrame(() => {
      frame = null
      const element = options.element()
      if (!element || isComposing()) return
      if (commitPending) {
        commitPending = false
        publish(element)
      }
      options.resize(element)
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
      scheduleFrame()
    }
  }

  function onCompositionStart(): void {
    localComposition = true
    commitPending = false
    cancelScheduledFrame()
  }

  function onCompositionEnd(): void {
    localComposition = false
    commitPending = true
    // No synchronous synthetic input, value assignment or layout measurement.
    // Some WebKit versions deliver the final input after compositionend.
    scheduleFrame()
  }

  function onInput(event: InputEvent): void {
    const element = options.element()
    if (!element || isComposing() || event.isComposing ||
        event.inputType === 'insertCompositionText' || commitPending) return
    publish(element)
    scheduleFrame()
  }

  function onBlur(): void {
    // A focus change can finalize marked text without a normal compositionend.
    if (localComposition || commitPending) onCompositionEnd()
    else {
      const element = options.element()
      if (element && !isComposing()) publish(element)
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
    localComposition = false
    commitPending = false
  }

  return {
    syncExternalDraft, onCompositionStart, onCompositionEnd, onInput, onBlur,
    submitText, isSendKey, dispose,
  }
}

import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

// Use the existing TypeScript dev dependency; no browser or paid API required.
async function transpile(path, imports = {}) {
  let source = await readFile(new URL(path, import.meta.url), 'utf8')
  for (const [name, url] of Object.entries(imports)) {
    source = source.replaceAll(`'${name}'`, JSON.stringify(url))
  }
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
  })
  return `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
}

const imeUrl = await transpile('../src/lib/ime.ts')
const { trackImeComposition } = await import(imeUrl)
const { createComposerInput } = await import(await transpile('../src/lib/composerInput.ts', { './ime': imeUrl }))

function fixture(initial = '') {
  let draft = initial
  let nativeValue = ''
  let domWrites = 0
  let resizeCount = 0
  let nextFrameId = 0
  const frames = new Map()
  const listeners = new Map()
  const element = {
    get value() { return nativeValue },
    set value(value) { nativeValue = value; domWrites++ },
  }
  const root = {
    addEventListener(type, fn) { listeners.set(type, fn) },
    removeEventListener(type) { listeners.delete(type) },
  }
  const stopTracking = trackImeComposition(root)
  const controller = createComposerInput({
    element: () => element,
    readDraft: () => draft,
    writeDraft: (value) => { draft = value },
    resize: () => { resizeCount++ },
    requestFrame: (callback) => { const id = ++nextFrameId; frames.set(id, callback); return id },
    cancelFrame: (id) => { frames.delete(id) },
  })
  function emit(type, timeStamp = 0) {
    listeners.get(type)?.({ target: element, timeStamp })
    if (type === 'compositionstart') controller.onCompositionStart()
    if (type === 'compositionend') controller.onCompositionEnd()
    if (type === 'blur') controller.onBlur()
  }
  function input(value, { isComposing = false, inputType = 'insertText' } = {}) {
    nativeValue = value // simulate WebKit's own marked/committed text update
    controller.onInput({ target: element, isComposing, inputType })
  }
  function key(key = 'Enter', extras = {}) {
    return controller.isSendKey({
      target: element, key, shiftKey: false, isComposing: false, keyCode: 13, timeStamp: 100, ...extras,
    })
  }
  function flush() {
    const pending = [...frames.values()]
    frames.clear()
    pending.forEach((callback) => callback(0))
  }
  controller.syncExternalDraft()
  return {
    controller, emit, input, flush, key,
    state: () => ({ draft, nativeValue, domWrites, resizeCount }),
    external: (value) => { draft = value; controller.syncExternalDraft() },
    close: () => { controller.dispose(); stopTracking() },
  }
}

test('IME marked text is never overwritten or resized; only native commit is published', () => {
  const f = fixture('prefix ')
  f.flush()
  const before = f.state()
  f.emit('compositionstart', 10)
  f.input('prefix ni', { isComposing: true, inputType: 'insertCompositionText' })
  f.controller.syncExternalDraft() // unrelated reactive update
  f.flush()
  assert.deepEqual(f.state(), { ...before, nativeValue: 'prefix ni' })
  assert.equal(f.controller.submitText(), null)
  assert.equal(f.key(), false)

  // WebKit can emit compositionend before the final input. No synchronous
  // publication or layout work may take place between these events.
  f.emit('compositionend', 20)
  assert.equal(f.controller.submitText(), null)
  f.input('prefix 你', { inputType: 'insertText' })
  assert.equal(f.state().draft, 'prefix ')
  f.flush()
  assert.equal(f.state().draft, 'prefix 你')
  assert.equal(f.state().domWrites, before.domWrites)
  assert.equal(f.state().resizeCount, before.resizeCount + 1)
  f.close()
})

test('candidate confirmation never sends; next physical Enter sends; Shift+Enter stays native', () => {
  const f = fixture()
  f.emit('compositionstart', 10)
  f.input('nihao', { isComposing: true, inputType: 'insertCompositionText' })
  assert.equal(f.key('Enter', { isComposing: true }), false)
  assert.equal(f.key('Enter', { keyCode: 229 }), false)
  f.emit('compositionend', 100)
  f.input('你好')
  f.flush()
  assert.equal(f.key('Enter', { timeStamp: 101 }), false)
  f.emit('keyup', 105)
  assert.equal(f.key('Enter', { timeStamp: 110 }), true)
  assert.equal(f.controller.submitText(), '你好')
  assert.equal(f.key('Enter', { shiftKey: true }), false)
  f.input('你好\n下一行', { inputType: 'insertLineBreak' })
  assert.equal(f.controller.submitText(), '你好\n下一行')
  f.close()
})

test('English input and external draft clearing preserve normal editing semantics', () => {
  const f = fixture()
  f.input('hello')
  f.controller.syncExternalDraft()
  assert.equal(f.state().domWrites, 0)
  assert.equal(f.controller.submitText(), 'hello')
  assert.equal(f.key(), true)
  f.external('')
  assert.equal(f.state().nativeValue, '')
  assert.equal(f.state().domWrites, 1)
  f.external('new draft')
  assert.equal(f.state().nativeValue, 'new draft')
  f.close()
})

test('blur fallback commits once when WebKit omits compositionend', () => {
  const f = fixture()
  f.emit('compositionstart')
  f.input('zhong', { isComposing: true, inputType: 'insertCompositionText' })
  f.emit('blur')
  f.input('中')
  f.flush()
  assert.equal(f.state().draft, '中')
  assert.equal(f.controller.submitText(), '中')
  f.close()
})

test('new composition cancels any queued layout work', () => {
  const f = fixture()
  f.input('abc')
  f.emit('compositionstart')
  f.input('abc ni', { isComposing: true, inputType: 'insertCompositionText' })
  f.flush()
  assert.equal(f.state().resizeCount, 0)
  assert.equal(f.state().draft, 'abc')
  f.close()
})

import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const source = await readFile(new URL('../src/lib/conversationTree.ts', import.meta.url), 'utf8')
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
})
const { buildConversationTree } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)

const projects = [{ project_id: 'p1', name: 'Backend' }, { project_id: 'p2', name: 'MiniHarness' }]
const runs = [
  { run_id: 'a', project_id: 'p1', title: 'Fix API', task: 'fix bug', updated_at: '2026-12-23T08:00:00Z' },
  { run_id: 'b', project_id: 'p1', title: 'New API', task: 'add route', updated_at: '2026-12-23T09:00:00Z' },
  { run_id: 'c', project_id: 'p2', title: '流式输出', task: 'Trace', updated_at: '2026-12-23T08:00:00Z' },
  { run_id: 'd', project_id: null, title: 'Hello', task: 'hi', updated_at: '2026-12-23T07:00:00Z' },
  { run_id: 'e', project_id: 'deleted', title: 'Orphan', task: 'old', updated_at: '2026-12-23T07:00:00Z' },
]

test('all project conversations are nested exactly once and sorted newest first', () => {
  const tree = buildConversationTree(projects, runs, '')
  assert.deepEqual(tree.folders.map(f => f.children.map(r => r.run_id)), [['b', 'a'], ['c']])
  assert.deepEqual(tree.standalone.map(r => r.run_id), ['d', 'e'])
  assert.equal(tree.folders[0].count, 2)
  assert.equal(tree.folders.flatMap(f => f.children).length + tree.standalone.length, runs.length)
})

test('global search finds Chinese conversation in another project and only shows matching folder', () => {
  const tree = buildConversationTree(projects, runs, '流式')
  assert.deepEqual(tree.folders.map(f => f.project.project_id), ['p2'])
  assert.deepEqual(tree.folders[0].children.map(r => r.run_id), ['c'])
  assert.deepEqual(tree.standalone, [])
})

test('project-name search shows its children and moving/deleting projects keeps conversations reachable', () => {
  assert.deepEqual(buildConversationTree(projects, runs, 'backend').folders[0].children.map(r => r.run_id), ['b', 'a'])
  const moved = runs.map(r => r.run_id === 'b' ? { ...r, project_id: 'p2' } : r)
  assert.deepEqual(buildConversationTree(projects, moved, '').folders[1].children.map(r => r.run_id), ['b', 'c'])
  const deleted = buildConversationTree(projects.slice(1), runs, '')
  assert.deepEqual(deleted.standalone.map(r => r.run_id), ['b', 'a', 'd', 'e'])
})

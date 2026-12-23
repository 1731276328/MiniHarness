<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { ArrowDownToLine, Box, Check, ChevronRight, Globe, Plug, Plus, RefreshCw, Search, Shield, X } from 'lucide-vue-next'
import { api } from '@/lib/api'
import { useSkillsStore } from '@/stores/skills'
import type { ExtensionInventory, ExtensionCatalogItem, MCPConfig, MCPStatus, NetworkSettings, SkillPreview } from '@/lib/types'

const inventory = ref<ExtensionInventory | null>(null)
const skillsStore = useSkillsStore()
const tab = ref<'discover' | 'installed' | 'network'>('discover')
const search = ref('')
const category = ref<'all' | 'mcp' | 'skill' | 'network'>('all')
const busy = ref(false)
const error = ref('')
const notice = ref('')
const panel = ref<'mcp' | 'import' | 'skill' | null>(null)
const editor = ref('')
const editingId = ref('')
const editorMode = ref<'form' | 'json'>('form')
const formDraft = ref<MCPConfig | null>(null)
const argumentLines = ref('')
const credentialJson = ref('{}')
const skillInput = ref('')
const preview = ref<SkillPreview | null>(null)
const network = ref<NetworkSettings | null>(null)
const expanded = ref<string | null>(null)

const emptyConfig = (): MCPConfig => ({ id:'', name:'', transport:'stdio', command:'', args:[], url:'', env:{}, headers:{}, enabled:false, trusted_local:false, permission:'ask', denied_tools:[] })
const catalog = computed(() => (inventory.value?.catalog ?? []).filter(item => (category.value === 'all' || item.kind === category.value)
  && [item.name, item.description, item.publisher].join(' ').toLowerCase().includes(search.value.toLowerCase())))
const servers = computed(() => (inventory.value?.servers ?? []).filter(item => item.config.name.toLowerCase().includes(search.value.toLowerCase()) || item.config.id.toLowerCase().includes(search.value.toLowerCase())))
const skills = computed(() => (inventory.value?.skills ?? []).filter(item => item.name.toLowerCase().includes(search.value.toLowerCase())))
const providerStatus = computed(() => inventory.value?.network_status)
const selectedSearch = computed(() => {
  if (!network.value || network.value.mode === 'off' || network.value.search_provider === 'mcp') return null
  const ready = providerStatus.value?.search_ready
  if (network.value.search_provider === 'auto') return ready?.deepseek ? 'deepseek' : ready?.brave ? 'brave' : null
  return ready?.[network.value.search_provider] ? network.value.search_provider : null
})
const selectedFetch = computed(() => {
  if (!network.value || network.value.mode === 'off') return null
  return providerStatus.value?.fetch_ready[network.value.fetch_provider] ? network.value.fetch_provider : null
})

async function refresh() {
  inventory.value = await api.listExtensions()
  network.value = { ...inventory.value.network }
}
async function perform(work: () => Promise<void>, message = '') {
  busy.value = true; error.value = ''; notice.value = ''
  try { await work(); if (message) notice.value = message } catch (err) { error.value = (err as Error).message } finally { busy.value = false }
}
onMounted(() => perform(refresh))
function isInstalled(item: ExtensionCatalogItem) {
  if (item.kind === 'network') return inventory.value?.network.mode !== 'off'
  if (item.kind === 'mcp') return inventory.value?.servers.some(it => it.config.id === item.id)
  return inventory.value?.skills.some(it => it.name.toLowerCase() === item.id.toLowerCase())
}
function edit(config: Partial<MCPConfig> = {}, existing = false) {
  panel.value = 'mcp'; editingId.value = existing ? config.id ?? '' : ''
  const draft = {...emptyConfig(), ...config}
  populateForm(draft)
  editorMode.value = 'form'
}
function populateForm(draft: MCPConfig) {
  formDraft.value = {...draft}
  argumentLines.value = draft.args.join('\n')
  credentialJson.value = JSON.stringify(draft.transport === 'stdio' ? draft.env : draft.headers, null, 2)
  editor.value = JSON.stringify(draft, null, 2)
}
function readForm(): MCPConfig {
  if (!formDraft.value) throw new Error('No MCP configuration.')
  const draft = {...formDraft.value}
  const credentials = JSON.parse(credentialJson.value || '{}')
  if (!credentials || typeof credentials !== 'object' || Array.isArray(credentials)) throw new Error('Credentials must be a JSON object.')
  return draft.transport === 'stdio'
    ? {...draft, args:argumentLines.value.split('\n').filter(Boolean), env:credentials, headers:{}, url:''}
    : {...draft, command:'', args:[], env:{}, headers:credentials, trusted_local:false}
}
function switchEditor(mode: 'form' | 'json') {
  if (mode === editorMode.value) return
  error.value = ''
  try {
    if (mode === 'json') editor.value = JSON.stringify(readForm(), null, 2)
    else populateForm({...emptyConfig(), ...JSON.parse(editor.value)})
    editorMode.value = mode
  } catch (err) { error.value = (err as Error).message }
}
function changeTransport() {
  credentialJson.value = '{}'
  if (formDraft.value) {
    formDraft.value.enabled = false
    formDraft.value.trusted_local = false
  }
}
function openImport() { panel.value = 'import'; editor.value = JSON.stringify({mcpServers: {example: {command:'uvx', args:['your-mcp-server']}}}, null, 2) }
function openSkill(url = '') { panel.value = 'skill'; skillInput.value = url; preview.value = null }
function pick(item: ExtensionCatalogItem) {
  if (item.kind === 'network') { tab.value = 'network'; return }
  if (isInstalled(item)) { tab.value = 'installed'; return }
  if (item.kind === 'skill') openSkill(item.url)
  else edit(item.config)
}
function closePanel() { panel.value = null; preview.value = null; editor.value = '' }
async function saveMCP() {
  await perform(async () => {
    const payload = editorMode.value === 'form' ? readForm() : {...emptyConfig(), ...JSON.parse(editor.value)} as MCPConfig
    if (!payload.id || !payload.name) throw new Error('Enter a server ID and name.')
    if (editingId.value && payload.id !== editingId.value) throw new Error('Server ID cannot be changed.')
    if (!editingId.value && inventory.value?.servers.some(s => s.config.id === payload.id)) throw new Error('Server ID already exists.')
    if (payload.trusted_local && payload.transport === 'stdio' && !window.confirm('Trust this executable? Local MCP processes run outside the Shell sandbox with your OS account permissions. Review the command and arguments.')) return
    if (payload.permission === 'allow' && !window.confirm('Allow this MCP server’s tools to run without per-call approval, including possible external writes?')) return
    await api.saveMCP(payload); await refresh(); closePanel(); tab.value = 'installed'
    notice.value = 'Configuration saved.'
  })
}
async function importMCP() {
  await perform(async () => { await api.importMCP(JSON.parse(editor.value)); await refresh(); closePanel(); tab.value = 'installed' }, 'Imported disabled servers. Review before enabling.')
}
async function toggle(config: MCPConfig) {
  await perform(async () => {
    if (!config.enabled && config.transport === 'stdio' && !config.trusted_local) { edit(config, true); throw new Error('Set trusted_local to true only after reviewing the executable.') }
    await api.saveMCP({...config, enabled:!config.enabled}); await refresh()
  })
}
async function test(config: MCPConfig) {
  await perform(async () => {
    if (config.transport === 'stdio' && !config.trusted_local) throw new Error('Review and trust the local executable first.')
    const status = await api.testMCP(config.id)
    await refresh(); expanded.value = config.id
    if (!status.ok) throw new Error(status.message)
    notice.value = status.message
  })
}
async function remove(config: MCPConfig) {
  if (!window.confirm('Remove this MCP configuration?')) return
  await perform(async () => { await api.deleteMCP(config.id); await refresh() })
}
async function toggleTool(config: MCPConfig, name: string, status: MCPStatus | null) {
  const denied = config.denied_tools.includes(name) ? config.denied_tools.filter(n => n !== name) : [...config.denied_tools,name]
  await perform(async () => {
    await api.saveMCP({...config, denied_tools:denied}); await refresh()
    const entry = inventory.value?.servers.find(s => s.config.id === config.id)
    if (entry && !entry.status) entry.status = status
  })
}
async function previewRemote() {
  await perform(async () => {
    const input = skillInput.value.trim()
    // Extract a URL from a simple curl command; never invoke a shell.
    const url = input.match(/^curl\s+-fsSL\s+(https:\/\/[^\s]+)$/)?.[1] ?? input
    if (!/^https:\/\/[^\s]+$/.test(url)) throw new Error('Enter an HTTPS SKILL.md URL or curl -fsSL followed by a URL.')
    preview.value = await api.previewSkill(url)
  })
}
async function install() {
  if (!preview.value) return
  await perform(async () => {
    const result = await api.installSkill(preview.value!.preview_id, preview.value!.sha256)
    await refresh(); await skillsStore.fetchSkills(); closePanel(); tab.value = 'installed'
    notice.value = 'Installed ' + result.name + ' (disabled until you enable it).'
  })
}
async function skillToggle(name: string, enabled: boolean) {
  await perform(async () => { await api.toggleSkill(name, enabled); await refresh(); await skillsStore.fetchSkills() })
}
async function saveNetwork() {
  if (network.value) await perform(async () => { await api.updateNetwork(network.value!); await refresh() }, 'Network policy saved for subsequent runs.')
}
</script>

<template>
  <div class="extension-page h-full overflow-y-auto px-6 md:px-10 py-7">
    <div class="mx-auto max-w-[1060px] space-y-6">
      <header class="flex items-start justify-between gap-4 flex-wrap">
        <div><h1 class="text-[27px] font-semibold tracking-tight">Extensions</h1><p class="text-[13px] text-[var(--text-secondary)] mt-1">Manage the capabilities available to your assistant.</p></div>
        <button class="ex-button" :disabled="busy" @click="perform(refresh)"><RefreshCw class="h-3.5 w-3.5" :class="{'animate-spin':busy}"/> Refresh</button>
      </header>
      <div class="flex items-center justify-between flex-wrap gap-3">
        <div class="ex-tabs">
          <button v-for="t in (['discover','installed','network'] as const)" :key="t" :class="{active:tab===t}" @click="tab=t">{{ {discover:'Discover',installed:'Installed',network:'Network'}[t] }}</button>
        </div>
        <label v-if="tab !== 'network'" class="ex-search"><Search class="h-4 w-4"/><input v-model="search" placeholder="Search extensions…" aria-label="Search extensions" /></label>
      </div>
      <p v-if="error" class="ex-alert error" role="alert">{{ error }}</p>
      <p v-if="notice" class="ex-alert" role="status">{{ notice }}</p>
      <div v-if="tab==='discover'" class="space-y-4">
        <div class="flex flex-wrap gap-1.5">
          <button v-for="c in (['all','mcp','skill','network'] as const)" :key="c" class="ex-filter" :class="{selected:category===c}" @click="category=c">{{ {all:'All',mcp:'MCP servers',skill:'Skills',network:'Network'}[c] }}</button>
        </div>
        <div class="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-3">
          <article v-for="item in catalog" :key="item.id" class="ex-card flex flex-col gap-3">
            <div class="flex items-center gap-3">
              <span class="ex-icon" :data-kind="item.kind"><Plug v-if="item.kind==='mcp'" class="h-5 w-5"/><Box v-else-if="item.kind==='skill'" class="h-5 w-5"/><Globe v-else class="h-5 w-5"/></span>
              <div class="min-w-0 flex-1"><h3 class="font-semibold text-[14px] truncate">{{item.name}}</h3><p class="text-[11.5px] text-[var(--text-tertiary)] truncate">{{item.publisher}} · {{item.kind.toUpperCase()}}</p></div>
            </div>
            <p class="text-[12.5px] leading-relaxed text-[var(--text-secondary)] flex-1">{{item.description}}</p>
            <button class="ex-button self-end" :disabled="busy" @click="pick(item)"><Check v-if="isInstalled(item)" class="h-3.5 w-3.5"/><Plus v-else class="h-3.5 w-3.5"/>{{isInstalled(item) ? 'Manage' : item.kind==='network' ? 'Configure' : 'Add'}}</button>
          </article>
        </div>
        <p v-if="!catalog.length" class="text-sm text-[var(--text-tertiary)]">No matching extensions.</p>
        <div class="ex-card flex items-center justify-between gap-3 flex-wrap">
          <div><h3 class="font-semibold text-[14px]">Add your own extension</h3><p class="text-[12px] text-[var(--text-secondary)]">Use an MCP configuration or an online SKILL.md.</p></div>
          <div class="flex gap-2 flex-wrap"><button class="ex-button" @click="openSkill()"><ArrowDownToLine class="h-4 w-4"/> Skill URL</button><button class="ex-button" @click="openImport()">Import JSON</button><button class="ex-button primary" @click="edit()"><Plus class="h-4 w-4"/> MCP Server</button></div>
        </div>
      </div>
      <div v-else-if="tab==='installed'" class="space-y-5">
        <div class="flex items-center justify-between"><h2 class="font-semibold">MCP servers</h2><button class="ex-button" @click="edit()"><Plus class="h-4 w-4"/> Add</button></div>
        <p v-if="!servers.length" class="text-sm text-[var(--text-tertiary)]">No configured MCP servers.</p>
        <article v-for="row in servers" :key="row.config.id" class="ex-card space-y-3">
          <div class="flex items-center gap-3 flex-wrap">
            <span class="ex-icon" data-kind="mcp"><Plug class="h-5 w-5"/></span>
            <div class="flex-1 min-w-[100px]"><h3 class="font-semibold text-[14px]">{{ row.config.name }}</h3><p class="text-xs text-[var(--text-tertiary)] truncate">{{row.config.transport}} · {{row.config.enabled?'Enabled':'Disabled'}}{{row.status?' · '+(row.status.ok?'Test passed':'Test failed'):''}}</p></div>
            <div class="flex gap-1.5 flex-wrap">
              <button class="ex-button" :disabled="busy" @click="test(row.config)">Test</button><button class="ex-button" @click="edit(row.config,true)">Edit</button><button class="ex-button" :disabled="busy" @click="toggle(row.config)">{{row.config.enabled?'Disable':'Enable'}}</button><button class="ex-button danger" :disabled="busy" @click="remove(row.config)">Remove</button>
            </div>
          </div>
          <button v-if="row.status" class="text-[12px] flex items-center gap-1 text-[var(--text-secondary)]" @click="expanded=expanded===row.config.id?null:row.config.id"><ChevronRight class="h-3.5 w-3.5" :class="{'rotate-90':expanded===row.config.id}"/> {{row.status.tools.length}} discovered tools · {{row.status.message}}</button>
          <div v-if="row.status && expanded===row.config.id" class="divide-y divide-[var(--border-subtle)]">
            <div v-for="tool in row.status.tools" :key="tool.name" class="flex gap-3 items-center py-2"><div class="flex-1 min-w-0"><div class="text-xs font-mono-code truncate">{{tool.alias}}</div><div class="text-[11px] text-[var(--text-tertiary)] truncate">{{tool.description}}</div></div><button class="ex-button" :disabled="busy" @click="toggleTool(row.config,tool.name,row.status)">{{row.config.denied_tools.includes(tool.name)?'Allow':'Block'}}</button></div>
          </div>
        </article>
        <div class="flex items-center justify-between"><h2 class="font-semibold">Skills</h2><button class="ex-button" @click="openSkill()"><ArrowDownToLine class="h-4 w-4"/> Install from URL</button></div>
        <article v-for="skill in skills" :key="skill.name" class="ex-card flex items-center gap-3"><span class="ex-icon" data-kind="skill"><Box class="h-5 w-5"/></span><div class="flex-1 min-w-0"><h3 class="font-semibold text-[14px] truncate">{{skill.name}}</h3><p class="text-[12px] text-[var(--text-secondary)] line-clamp-2">{{skill.description}}</p></div><button class="ex-button" :disabled="busy" @click="skillToggle(skill.name,!skill.enabled)">{{skill.enabled?'Disable':'Enable'}}</button></article>
      </div>
      <section v-else-if="network" class="ex-card max-w-[720px] space-y-4">
        <div class="flex items-center gap-3"><span class="ex-icon" data-kind="network"><Shield class="h-5 w-5"/></span><div><h2 class="font-semibold">Public network access</h2><p class="text-xs text-[var(--text-secondary)]">Shell and Python sandbox permissions are unchanged.</p></div></div>
        <label v-for="mode in (['off','ask','public'] as const)" :key="mode" class="flex items-start gap-2 cursor-pointer"><input type="radio" v-model="network.mode" :value="mode" class="mt-1"/><span class="text-[13px]"><strong>{{{off:'Disabled',ask:'Ask before each tool',public:'Allow public web reads'}[mode]}}</strong><p class="text-xs text-[var(--text-secondary)]">{{{off:'Built-in network tools are not exposed.',ask:'Uses the existing approval dialog.',public:'Available search and fetch tools are allowed; downloads require approval.'}[mode]}}</p></span></label>
        <div class="border-t border-[var(--border-hairline)] pt-4 space-y-3">
          <div class="flex items-center justify-between gap-3 flex-wrap">
            <h3 class="text-[13px] font-semibold">Web providers</h3>
            <span class="text-[11px] text-[var(--text-tertiary)]">Applied to new runs</span>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div class="space-y-1.5">
              <label class="ex-label">Search provider
                <select v-model="network.search_provider">
                  <option value="auto">Automatic (DeepSeek / Brave)</option>
                  <option value="deepseek">DeepSeek Search API</option>
                  <option value="brave">Brave Search</option>
                  <option value="mcp">MCP tools only</option>
                </select>
              </label>
              <div class="flex items-center gap-1.5 text-[11.5px]">
                <span class="rounded-full w-1.5 h-1.5" :class="selectedSearch ? 'bg-emerald-500' : 'bg-[var(--text-tertiary)]'"/>
                <span :class="selectedSearch ? 'text-[var(--text-secondary)]' : 'text-[var(--text-tertiary)]'">{{ network.mode === 'off' ? 'Disabled' : network.search_provider === 'mcp' ? 'Use installed MCP tools' : selectedSearch ? 'Configured · ' + (selectedSearch === 'deepseek' ? 'DeepSeek' : 'Brave') : 'Missing search credentials' }}</span>
              </div>
            </div>
            <div class="space-y-1.5">
              <label class="ex-label">Fetch provider
                <select v-model="network.fetch_provider">
                  <option value="http">Local HTTP</option>
                  <option value="deepseek">DeepSeek Fetch API</option>
                </select>
              </label>
              <div class="flex items-center gap-1.5 text-[11.5px]">
                <span class="rounded-full w-1.5 h-1.5" :class="selectedFetch ? 'bg-emerald-500' : 'bg-[var(--text-tertiary)]'"/>
                <span class="text-[var(--text-secondary)]">{{ network.mode === 'off' ? 'Disabled' : selectedFetch === 'http' ? 'No API key required' : selectedFetch === 'deepseek' ? 'Configured · DeepSeek' : 'Missing DeepSeek credential' }}</span>
              </div>
            </div>
          </div>
          <p class="text-xs leading-relaxed text-[var(--text-secondary)]">DeepSeek uses the official model API key or DEEPSEEK_API_KEY. Brave uses BRAVE_SEARCH_API_KEY. Credentials stay in the backend. Direct DeepSeek search and fetch are separately billed. Provider status checks configuration only, not connectivity.</p>
          <p v-if="network.search_provider === 'mcp'" class="text-xs text-[var(--text-secondary)]">Native web_search is hidden. Enable a search MCP server in Installed; MCP permissions remain independent.</p>
          <p v-if="network.mode !== 'off' && ((!selectedSearch && network.search_provider !== 'mcp') || !selectedFetch)" class="text-xs text-[var(--accent-orange)]">Tools without configured credentials will not be offered to the model.</p>
        </div>
        <div class="border-t border-[var(--border-hairline)] pt-4 space-y-3">
          <h3 class="text-[13px] font-semibold">Request limits</h3>
          <div class="grid grid-cols-2 gap-3"><label class="ex-label">Requests per run<input v-model.number="network.max_requests" type="number" min="1" max="100"/></label><label class="ex-label">Timeout (seconds)<input v-model.number="network.timeout" type="number" min="1" max="25"/></label><label class="ex-label">Maximum response bytes<input v-model.number="network.max_bytes" type="number" min="1024" max="10000000"/></label></div>
        </div>
        <button class="ex-button primary" :disabled="busy" @click="saveNetwork">Save policy</button>
      </section>
    </div>
    <Teleport to="body">
      <div v-if="panel" class="ex-modal-backdrop" @click.self="closePanel">
        <section class="ex-modal space-y-4" role="dialog" aria-modal="true">
          <header class="flex items-center justify-between"><h2 class="font-semibold text-[17px]">{{panel==='skill'?'Install Skill':panel==='import'?'Import MCP JSON':'MCP configuration'}}</h2><button class="ex-button" @click="closePanel" aria-label="Close"><X class="h-4 w-4"/></button></header>
          <p v-if="error" class="ex-alert error">{{error}}</p>
          <template v-if="panel==='skill'">
            <label class="ex-label">HTTPS URL or curl -fsSL command<input v-model="skillInput" placeholder="https://example.com/SKILL.md" @input="preview=null"/></label>
            <button class="ex-button" :disabled="busy" @click="previewRemote">Preview document</button>
            <template v-if="preview"><p class="text-xs text-[var(--text-secondary)]">Review {{preview.name}} from {{preview.resolved_url || preview.url}}. Installation saves Markdown only, without executing commands; the Skill starts disabled.</p><pre class="ex-preview">{{preview.markdown}}</pre><button class="ex-button primary" :disabled="busy" @click="install">Install reviewed Skill</button></template>
          </template>
          <template v-else>
            <p class="text-xs text-[var(--text-secondary)]">Secrets must be backend environment variable references. Local stdio executables are not sandboxed; explicitly review trusted_local and enabled. Changes affect subsequent runs.</p>
            <div v-if="panel==='mcp'" class="ex-tabs w-fit">
              <button :class="{active:editorMode==='form'}" @click="switchEditor('form')">Configuration</button>
              <button :class="{active:editorMode==='json'}" @click="switchEditor('json')">JSON</button>
            </div>
            <div v-if="panel==='mcp' && editorMode==='form' && formDraft" class="space-y-3">
              <div class="grid grid-cols-2 gap-3">
                <label class="ex-label">Server ID<input v-model="formDraft.id" :disabled="!!editingId" placeholder="my-server"/></label>
                <label class="ex-label">Display name<input v-model="formDraft.name" placeholder="My Server"/></label>
              </div>
              <label class="ex-label">Transport
                <select v-model="formDraft.transport" @change="changeTransport">
                  <option value="stdio">Local process (stdio)</option><option value="streamable_http">Streamable HTTP</option>
                </select>
              </label>
              <template v-if="formDraft.transport==='stdio'">
                <label class="ex-label">Executable<input v-model="formDraft.command" placeholder="npx, uvx, or absolute executable path"/></label>
                <label class="ex-label">Arguments (one per line)<textarea v-model="argumentLines" rows="3" spellcheck="false"/></label>
                <label class="flex items-center gap-2 text-xs"><input v-model="formDraft.trusted_local" type="checkbox"/> I have reviewed and trust this local executable.</label>
              </template>
              <label v-else class="ex-label">Endpoint URL<input v-model="formDraft.url" placeholder="https://example.com/mcp"/></label>
              <label class="ex-label">{{formDraft.transport==='stdio'?'Environment variable references (JSON)':'HTTP header references (JSON)'}}<textarea v-model="credentialJson" rows="3" spellcheck="false"/></label>
              <div class="grid grid-cols-2 items-end gap-3">
                <label class="ex-label">Tool permission<select v-model="formDraft.permission"><option value="ask">Ask each time</option><option value="allow">Allow without asking</option></select></label>
                <label class="flex items-center gap-2 text-xs py-2"><input v-model="formDraft.enabled" type="checkbox"/> Enable for new runs</label>
              </div>
            </div>
            <textarea v-else class="ex-editor" v-model="editor" spellcheck="false" rows="15" aria-label="MCP JSON configuration"/>
            <button class="ex-button primary" :disabled="busy" @click="panel==='import'?importMCP():saveMCP()">{{panel==='import'?'Import disabled':'Save configuration'}}</button>
          </template>
        </section>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.extension-page{color:var(--text-primary)}
.ex-card{border:1px solid var(--border-default,rgba(127,127,127,.16));border-radius:13px;background:var(--bg-card,var(--bg-surface));padding:14px}
.ex-icon{width:39px;height:39px;flex-shrink:0;border-radius:11px;display:grid;place-items:center;background:var(--bg-subtle);color:var(--accent-blue)}
.ex-icon[data-kind=skill]{color:var(--accent-purple)}
.ex-icon[data-kind=mcp]{color:var(--accent-blue)}
.ex-button{display:inline-flex;align-items:center;justify-content:center;gap:5px;border:1px solid var(--border-default,rgba(127,127,127,.18));border-radius:7px;padding:5px 10px;font-size:12px;font-weight:500;cursor:pointer;background:var(--bg-card,var(--bg-surface));color:var(--text-primary)}
.ex-button:hover{background:var(--bg-subtle)}
.ex-button.primary{background:var(--accent-blue);color:white;border-color:transparent}
.ex-button.danger{color:var(--accent-red,#b43f36)}
.ex-button:disabled{opacity:.5;cursor:default}
.ex-tabs{display:flex;gap:2px;background:var(--bg-subtle);border-radius:9px;padding:3px}
.ex-tabs button,.ex-filter{padding:6px 12px;font-size:12px;border-radius:7px;color:var(--text-secondary);cursor:pointer}
.ex-tabs button.active{background:var(--bg-card,var(--bg-surface));color:var(--text-primary);box-shadow:0 1px 2px rgba(0,0,0,.10)}
.ex-filter.selected{background:var(--bg-selected);color:var(--accent-blue);font-weight:600}
.ex-search{display:flex;align-items:center;gap:6px;border:1px solid var(--border-default,rgba(127,127,127,.18));border-radius:8px;padding:6px 10px;color:var(--text-secondary)}
.ex-search input{background:transparent;outline:none;font-size:12px;color:var(--text-primary);width:180px}
.ex-label{display:flex;flex-direction:column;gap:5px;font-size:12px;color:var(--text-secondary)}
.ex-label input,.ex-label select,.ex-label textarea,.ex-editor{border:1px solid var(--border-default,rgba(127,127,127,.18));border-radius:8px;padding:8px;background:var(--bg-subtle);color:var(--text-primary);outline:none}
.ex-label textarea{resize:vertical;font-family:monospace}
.ex-editor{width:100%;font-family:monospace;font-size:12px;resize:vertical;max-height:51vh}
.ex-alert{font-size:12px;padding:9px 12px;border-radius:8px;background:var(--bg-subtle);color:var(--text-primary);overflow-wrap:anywhere}
.ex-alert.error{color:var(--accent-red,#b43f36)}
.ex-modal-backdrop{position:fixed;inset:0;background:rgba(0,0,0,.32);display:flex;justify-content:center;align-items:center;z-index:1000}
.ex-modal{width:min(680px,90vw);max-height:85vh;overflow:auto;border-radius:14px;padding:20px;background:var(--bg-card,var(--bg-app,#fff));color:var(--text-primary);box-shadow:0 18px 60px rgba(0,0,0,.17)}
.ex-preview{max-height:40vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font-size:11.5px;background:var(--bg-subtle);padding:12px;border-radius:8px}
</style>

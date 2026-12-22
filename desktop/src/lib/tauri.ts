/** Safe Tauri 2 IPC bridge with graceful browser-dev fallback. */

import type { BackendConnectionInfo } from './types'

export function isTauriRuntime(): boolean {
  return typeof window !== 'undefined' && '__TAURI_INTERNALS__' in window
}

async function tauriInvoke<T>(command: string, args?: Record<string, unknown>): Promise<T> {
  const { invoke } = await import('@tauri-apps/api/core')
  return invoke<T>(command, args)
}

export async function getBackendConnection(): Promise<BackendConnectionInfo> {
  if (isTauriRuntime()) {
    return tauriInvoke<BackendConnectionInfo>('get_backend_connection')
  }
  // Browser Vite dev fallback (connects to manually started uvicorn on 127.0.0.1:8765)
  const baseUrl =
    (import.meta.env.VITE_MINIHARNESS_API_URL as string | undefined) || 'http://127.0.0.1:8765'
  const token = (import.meta.env.VITE_MINIHARNESS_API_TOKEN as string | undefined) || ''
  return {
    base_url: baseUrl,
    token,
    port: 8765,
    ready: true,
    error: null,
  }
}

export async function restartBackend(): Promise<BackendConnectionInfo> {
  if (isTauriRuntime()) {
    return tauriInvoke<BackendConnectionInfo>('restart_backend')
  }
  return getBackendConnection()
}

export async function pickWorkspaceDir(initialDir?: string): Promise<string | null> {
  if (isTauriRuntime()) {
    return tauriInvoke<string | null>('pick_workspace_dir', {
      initialDir: initialDir || null,
    })
  }
  const entered = window.prompt('Workspace directory path:', initialDir || '')
  return entered && entered.trim() ? entered.trim() : null
}

export async function revealInFinder(path: string): Promise<void> {
  if (!path) return
  if (isTauriRuntime()) {
    await tauriInvoke<void>('reveal_in_finder', { path })
    return
  }
  await navigator.clipboard?.writeText(path)
}

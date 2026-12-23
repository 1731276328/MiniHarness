import type { ProjectItem, RunListItem } from './types'

export function buildConversationTree(projects: ProjectItem[], runs: RunListItem[], search: string) {
  const query = search.trim().toLowerCase()
  const matchesRun = (run: RunListItem) => !query ||
    [run.title, run.task, run.run_id].some((value) => value.toLowerCase().includes(query))
  const ordered = [...runs].sort((a, b) =>
    Date.parse(b.updated_at) - Date.parse(a.updated_at) || b.updated_at.localeCompare(a.updated_at))
  const projectIds = new Set(projects.map((project) => project.project_id))
  const folders = projects.map((project) => {
    const children = ordered.filter((run) => run.project_id === project.project_id)
    const matchesProject = !query || project.name.toLowerCase().includes(query)
    return {
      project,
      count: children.length,
      children: matchesProject ? children : children.filter(matchesRun),
      visible: matchesProject || children.some(matchesRun),
    }
  }).filter((folder) => folder.visible)

  // Conversations from removed/missing projects remain reachable at the root.
  const standalone = ordered.filter((run) =>
    (!run.project_id || !projectIds.has(run.project_id)) && matchesRun(run))
  return { folders, standalone }
}

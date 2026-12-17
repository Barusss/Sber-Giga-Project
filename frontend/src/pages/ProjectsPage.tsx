import {useCallback, useEffect, useMemo, useRef, useState} from 'react'
import {Link, useNavigate, useSearchParams} from 'react-router-dom'
import {Project, request} from '../api/client'
import {EmptyState} from '../components/EmptyState'
import {ErrorMessage} from '../components/ErrorMessage'
import {mergeQuery, type QueryUpdates} from '../components/queryParams'
import {Skeleton} from '../components/Skeleton'
import {CreateProjectDialog} from './CreateProjectDialog'
import {ProjectsOnboarding} from './ProjectsOnboarding'

type ProjectSort = 'created_desc' | 'created_asc' | 'name_asc' | 'name_desc'
type ComparisonPeek = {latest: {id: string} | null; run_count: number}

export function ProjectsPage() {
  const navigate = useNavigate()
  const [searchParams, setSearchParams] = useSearchParams()
  const search = searchParams.get('q') ?? ''
  const rawStatus = searchParams.get('status')
  const status: 'all'|'draft'|'approved' = rawStatus === 'draft' || rawStatus === 'approved' ? rawStatus : 'all'
  const rawSort = searchParams.get('sort')
  const sort: ProjectSort = rawSort === 'created_asc' || rawSort === 'name_asc' || rawSort === 'name_desc'
    ? rawSort : 'created_desc'
  const [items, setItems] = useState<Project[]>([])
  const [showCreate, setShowCreate] = useState(false)
  const [loadError, setLoadError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [retrying, setRetrying] = useState(false)
  const [hasResults, setHasResults] = useState(false)
  const inFlight = useRef(false)

  const loadProjects = useCallback(async (isRetry = false) => {
    if (inFlight.current) return
    inFlight.current = true
    if (isRetry) setRetrying(true)
    setLoadError(null)
    setLoading(true)
    try {
      setItems(await request<Project[]>('/projects'))
      setLoadError(null)
    } catch (e) {
      setLoadError(e)
    } finally {
      inFlight.current = false
      if (isRetry) setRetrying(false)
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    void loadProjects()
  }, [loadProjects])

  useEffect(() => {
    if (!items.length) {
      setHasResults(false)
      return
    }
    let active = true
    void Promise.allSettled(items.map(project =>
      request<ComparisonPeek[]>(`/projects/${project.id}/comparisons`),
    )).then(results => {
      if (!active) return
      const found = results.some(result =>
        result.status === 'fulfilled' && Array.isArray(result.value) && result.value.some(pair =>
          pair != null && (pair.latest != null || (typeof pair.run_count === 'number' && pair.run_count > 0)),
        ),
      )
      setHasResults(found)
    })
    return () => { active = false }
  }, [items])

  function updateQuery(updates: QueryUpdates) {
    setSearchParams(mergeQuery(searchParams, updates), {replace: true})
  }

  const filtered = useMemo(() => items.filter(project =>
    (status === 'all' || project.state === status)
    && project.name.toLocaleLowerCase('ru').includes(search.toLocaleLowerCase('ru').trim())
  ), [items, status, search])

  const sorted = useMemo(() => {
    const rows = [...filtered]
    rows.sort((a, b) => {
      if (sort === 'name_asc' || sort === 'name_desc') {
        const diff = a.name.localeCompare(b.name, 'ru')
        return sort === 'name_asc' ? diff : -diff
      }
      const diff = Date.parse(a.created_at) - Date.parse(b.created_at)
      return sort === 'created_asc' ? diff : -diff
    })
    return rows
  }, [filtered, sort])

  return <div className="projects-workspace">
    <div className="workspace-section-heading">
      <h1>Проекты</h1>
      <button onClick={() => setShowCreate(true)}>Создать проект</button>
    </div>
    {!hasResults && <ProjectsOnboarding/>}
    {showCreate && <CreateProjectDialog onClose={() => setShowCreate(false)}
      onCreated={created => navigate(`/projects/${created.id}`)}/>}
    {loadError != null && <ErrorMessage error={loadError} retrying={retrying}
      onRetry={() => { void loadProjects(true) }}/>}
    <section className="panel">
      <div className="workspace-toolbar">
        <input type="search" value={search} onChange={e => updateQuery({q: e.target.value})}
          placeholder="Поиск по проектам" aria-label="Поиск по проектам"/>
        <select value={status} aria-label="Статус проекта"
          onChange={e => updateQuery({status: e.target.value === 'all' ? null : e.target.value})}>
          <option value="all">Все проекты</option>
          <option value="draft">В работе</option>
          <option value="approved">Утверждены</option>
        </select>
        <select value={sort} aria-label="Сортировка проектов"
          onChange={e => updateQuery({sort: e.target.value === 'created_desc' ? null : e.target.value})}>
          <option value="created_desc">Сначала новые</option>
          <option value="created_asc">Сначала старые</option>
          <option value="name_asc">По названию А–Я</option>
          <option value="name_desc">По названию Я–А</option>
        </select>
      </div>
      {loadError == null && (loading ? (
        <Skeleton rows={4} columns={4} label="Загружаем проекты…" />
      ) : filtered.length ? (
        <div className="workspace-table-scroll"><table className="workspace-table">
          <thead><tr><th>Название</th><th>Статус</th><th>Создан</th></tr></thead>
          <tbody>{sorted.map(project => <tr key={project.id} className="workspace-project-row">
            <td><Link className="workspace-project-name" to={`/projects/${project.id}`}>{project.name}</Link></td>
            <td><span className={'workspace-state '+(project.state === 'approved' ? 'approved':'')}>
              {project.state === 'approved' ? 'Утверждён':'В работе'}
            </span></td>
            <td>{new Date(project.created_at).toLocaleDateString('ru-RU')}</td>
          </tr>)}</tbody>
        </table></div>
      ) : items.length ? (
        <EmptyState
          title="По вашему запросу ничего не найдено"
          description="Измените поиск или сбросьте фильтр статуса."
          action={<button type="button" className="secondary" onClick={() => updateQuery({q: null, status: null})}>
            Сбросить фильтры
          </button>}
        />
      ) : (
        <EmptyState
          title="Проектов пока нет"
          description="Создайте первый проект, чтобы загрузить документы и начать проверку."
          action={<button type="button" onClick={() => setShowCreate(true)}>Создать первый проект</button>}
        />
      ))}
    </section>
  </div>
}

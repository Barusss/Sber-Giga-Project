import {useCallback, useEffect, useMemo, useRef, useState} from 'react'
import {Link, useNavigate, useSearchParams} from 'react-router-dom'
import {Project, json, request} from '../api/client'
import {EmptyState} from '../components/EmptyState'
import {ErrorMessage} from '../components/ErrorMessage'
import {mergeQuery, type QueryUpdates} from '../components/queryParams'
import {Skeleton} from '../components/Skeleton'

type ProjectSort = 'created_desc' | 'created_asc' | 'name_asc' | 'name_desc'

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
  const [name, setName] = useState('')
  const [showCreate, setShowCreate] = useState(false)
  const [error, setError] = useState('')
  const [loadError, setLoadError] = useState<unknown>(null)
  const [loading, setLoading] = useState(true)
  const [retrying, setRetrying] = useState(false)
  const [creating, setCreating] = useState(false)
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

  async function create(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (creating || !name.trim()) return
    setCreating(true);setError('')
    try {
      const created = await request<Project>('/projects', json('POST', {name: name.trim()}))
      navigate(`/projects/${created.id}`)
    } catch(e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setCreating(false)
    }
  }

  return <div className="projects-workspace">
    <div className="workspace-section-heading">
      <h1>Проекты</h1>
      <button onClick={() => setShowCreate(true)}>Создать проект</button>
    </div>
    {showCreate && <section className="panel workspace-create">
      <div className="workspace-section-heading"><h2>Новый проект</h2>
        <button type="button" className="secondary" onClick={() => setShowCreate(false)}>Отмена</button>
      </div>
      <form onSubmit={create} className="workspace-create-form">
        <label>Название проекта
          <input autoFocus required maxLength={180} value={name} placeholder="Название проекта"
            onChange={e => setName(e.target.value)}/>
        </label>
        <button disabled={creating || !name.trim()} type="submit">
          {creating ? 'Создаём…' : 'Создать и открыть'}
        </button>
      </form>
    </section>}
    {loadError != null && <ErrorMessage error={loadError} retrying={retrying}
      onRetry={() => { void loadProjects(true) }}/>}
    {error && <p className="error" role="alert">{error}</p>}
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

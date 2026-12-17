import React from 'react'
import ReactDOM from 'react-dom/client'
import {BrowserRouter, NavLink, Route, Routes, Link, useLocation} from 'react-router-dom'
import {ProjectsPage} from './pages/ProjectsPage'
import {ExpertiseLogsPage} from './pages/ExpertiseLogsPage'
import {ProjectWorkspacePage} from './pages/ProjectWorkspacePage'
import {DocumentsPage} from './pages/DocumentsPage'
import {NormativesPage} from './pages/NormativesPage'
import {RequirementsPage} from './pages/RequirementsPage'
import {ReportsPage} from './pages/ReportsPage'
import {SourceViewerProvider} from './components/SourceViewer'
import {AdminLayout} from './admin/AdminLayout'
import {AdminOverviewPage} from './admin/AdminOverviewPage'
import {AdminDiagnosticsPage} from './admin/AdminDiagnosticsPage'
import {AdminBenchmarksPlaceholder} from './admin/AdminBenchmarksPlaceholder'
import './styles.css'
import './project-workspace.css'

export function App() {
  const location = useLocation()
  const onAdminRoute = location.pathname === '/admin' || location.pathname.startsWith('/admin/')
  return <div className="app">
    <a href="#main-content" className="skip-link">Перейти к содержимому</a>
    <header className="app-topbar">
      <div className="app-topbar-inner">
        <Link className="brand" to="/" aria-label="Экспертиза — к проектам">
          <span className="brand-symbol" aria-hidden="true">Э</span>
          <span className="brand-name">Экспертиза</span>
        </Link>
        <nav className="app-nav" aria-label="Основная навигация">
          <NavLink to="/" end className={({isActive}) => 'nav-link'+(isActive?' active':'')}>
            Проекты
          </NavLink>
          <NavLink to="/normatives" className={({isActive}) => 'nav-link'+(isActive?' active':'')}>
            Реестр ГОСТ и СП
          </NavLink>
          <NavLink to="/logs" className={({isActive}) => 'nav-link'+(isActive?' active':'')}>
            Журнал операций
          </NavLink>
          {onAdminRoute && (
            <NavLink to="/admin" className={({isActive}) => 'nav-link'+(isActive?' active':'')}>
              Администрирование
            </NavLink>
          )}
        </nav>
      </div>
    </header>
    <main className="app-content" id="main-content">
      <div className="content-frame">
        <Routes>
          <Route path="/" element={<ProjectsPage/>}/>
          <Route path="/projects/:projectId/*" element={<ProjectWorkspacePage/>}/>
          <Route path="/normatives" element={<NormativesPage/>}/>
          <Route path="/logs" element={<ExpertiseLogsPage/>}/>
          {/* Existing direct links stay available for compatibility. */}
          <Route path="/documents" element={<DocumentsPage/>}/>
          <Route path="/requirements" element={<RequirementsPage/>}/>
          <Route path="/reports" element={<ReportsPage/>}/>
          <Route path="/admin" element={<AdminLayout/>}>
            <Route index element={<AdminOverviewPage/>}/>
            <Route path="diagnostics" element={<AdminDiagnosticsPage/>}/>
            <Route path="benchmarks" element={<AdminBenchmarksPlaceholder/>}/>
          </Route>
          <Route path="*" element={<ProjectsPage/>}/>
        </Routes>
      </div>
    </main>
  </div>
}

const rootElement = document.getElementById('root')
if (rootElement) {
  ReactDOM.createRoot(rootElement).render(
    <React.StrictMode><BrowserRouter><SourceViewerProvider><App/></SourceViewerProvider></BrowserRouter></React.StrictMode>
  )
}

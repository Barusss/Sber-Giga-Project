import { DebugPanel } from '../debug/DebugPanel'
import { ExpertiseLogsPage } from '../pages/ExpertiseLogsPage'

export function AdminDiagnosticsPage() {
  return (
    <>
      <div className="admin-diagnostics-toolbar">
        <DebugPanel/>
      </div>
      <ExpertiseLogsPage/>
    </>
  )
}

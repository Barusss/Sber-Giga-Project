import type {ReactNode} from 'react'

type EmptyStateProps = {
  title: string
  description: string
  action?: ReactNode
  headingLevel?: 2 | 3
}

export function EmptyState({title, description, action, headingLevel = 2}: EmptyStateProps) {
  const Heading = headingLevel === 3 ? 'h3' : 'h2'
  return (
    <div className="empty-state">
      <Heading>{title}</Heading>
      <p>{description}</p>
      {action && <div className="empty-state-action">{action}</div>}
    </div>
  )
}

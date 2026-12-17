type SkeletonProps = {
  rows?: number
  columns?: number
  label: string
}

export function Skeleton({rows = 3, columns = 3, label}: SkeletonProps) {
  return (
    <div className="skeleton" role="status" aria-label={label}>
      <span className="skeleton-caption">{label}</span>
      <div
        className="skeleton-grid"
        aria-hidden="true"
        style={{gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`}}
      >
        {Array.from({length: rows * columns}, (_, index) => (
          <span key={index} className="skeleton-cell" />
        ))}
      </div>
    </div>
  )
}

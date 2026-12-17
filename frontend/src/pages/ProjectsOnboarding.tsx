const STEPS = [
  'Создайте проект',
  'Загрузите ТУ и ЗнП',
  'Запустите сверку',
  'Проверьте результат',
]

export function ProjectsOnboarding() {
  return (
    <section className="onboarding-steps panel" aria-label="Как начать работу">
      <ol>
        {STEPS.map((step, index) => (
          <li key={step}>
            <span aria-hidden="true">{index + 1}</span>
            <span>{step}</span>
          </li>
        ))}
      </ol>
    </section>
  )
}

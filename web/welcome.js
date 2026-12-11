const video = document.getElementById('welcome-drill-video')
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)')

if (video && !reducedMotion.matches) {
  const visibility = new IntersectionObserver(entries => {
    if (!entries.some(entry => entry.isIntersecting)) return
    visibility.disconnect()
    if (!reducedMotion.matches) video.play().catch(() => {})
  }, { threshold: 0.5 })
  visibility.observe(video)
}

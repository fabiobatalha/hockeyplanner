// Legacy email links can contain a private token in the fragment.
if (!location.hash) startAnalytics()

export function startAnalytics() {
  const { measurementId, containerId } = document.getElementById('google-analytics').dataset
  window.dataLayer = window.dataLayer || []
  function gtag() {
    window.dataLayer.push(arguments)
  }
  gtag('js', new Date())
  const tag = document.createElement('script')
  tag.async = true
  tag.referrerPolicy = 'no-referrer'
  if (containerId) {
    tag.src = 'https://www.googletagmanager.com/gtm.js?id=' + encodeURIComponent(containerId)
  } else {
    const pageLocation = location.origin + location.pathname
    gtag('config', measurementId, {
      send_page_view: false,
      allow_google_signals: false,
      allow_ad_personalization_signals: false,
      ignore_referrer: true,
      page_referrer: '',
      page_location: pageLocation,
    })
    gtag('event', 'page_view', {
      page_location: pageLocation,
      page_title: document.title,
      page_referrer: '',
    })
    tag.src = 'https://www.googletagmanager.com/gtag/js?id=' + encodeURIComponent(measurementId)
  }
  document.head.append(tag)
}

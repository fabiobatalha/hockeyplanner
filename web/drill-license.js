const license = 'CC BY 4.0'
const licenseUrl = 'https://creativecommons.org/licenses/by/4.0/'
const badgeWidth = 60
const badgeHeight = 21
const badge = new Image()
badge.src = new URL('./cc-by-badge.png', import.meta.url).href
badge.alt = ''
badge.width = badgeWidth
badge.height = badgeHeight
await badge.decode().catch(() => {})

export function drillLicenseFooter() {
  const footer = document.createElement('footer')
  footer.className = 'drill-license'
  const link = document.createElement('a')
  link.href = licenseUrl
  link.rel = 'license'
  link.target = '_blank'
  link.append(badge.cloneNode(), document.createTextNode(license))
  footer.append(link)
  return footer
}

export function drawDrillLicense(ctx, x, y, align = 'left') {
  ctx.save()
  ctx.fillStyle = '#536783'
  ctx.font = '16px system-ui'
  ctx.textAlign = 'left'
  const label = license + ' · ' + licenseUrl
  const hasBadge = badge.naturalWidth > 0
  const badgeSpace = hasBadge ? badgeWidth + 8 : 0
  const left = align === 'right' ? x - ctx.measureText(label).width - badgeSpace : x
  if (hasBadge) ctx.drawImage(badge, left, y - 2, badgeWidth, badgeHeight)
  ctx.fillText(label, left + badgeSpace, y)
  ctx.restore()
}

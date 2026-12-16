const BASE = '/x/reading/'

function readingIcon() {
  const img = document.createElement('img')
  img.src = new URL('../assets/icon.svg', import.meta.url).href
  img.alt = ''
  img.style.width = '100%'
  img.style.height = '100%'
  img.style.display = 'block'
  img.style.objectFit = 'cover'
  return img
}

export function activate(loam) {
  loam.places['apps.icon'].add({
    id: 'reading',
    render: () => readingIcon(),
  })

  const onMessage = (event) => {
    if (event.origin !== location.origin) return
    const frames = [...document.querySelectorAll('iframe')]
    const fromReading = frames.some(
      (f) => f.contentWindow === event.source && new URL(f.src, location.origin).pathname.startsWith(BASE),
    )
    if (!fromReading) return
    const { reading, href, page, provider } = event.data || {}
    if (reading === 'open' && typeof href === 'string') {
      const target = new URL(href, location.origin)
      if (target.origin === location.origin && /^\/(files|threads|apps|x)\//.test(target.pathname)) {
        location.assign(target.href)
      }
    } else if (reading === 'settings' && typeof page === 'string') {
      const prov = typeof provider === 'string' && provider ? provider : null
      if (typeof loam.ui?.host?.goSettings === 'function') {
        loam.ui.host.goSettings(page, prov)
      } else {
        const qs = new URLSearchParams({ modal: 'settings' })
        if (page && page !== 'root') qs.set('section', page)
        if (prov) qs.set('provider', prov)
        location.assign(`/?${qs.toString()}`)
      }
    }
  }

  // When the owner puts "Continue reading" on Loam's own icon, open the app there.
  loam.events?.on?.('app.shortcut', (detail) => {
    if (detail?.shortcut !== 'reading.continue') return
    detail.handled = true
    location.assign(`${BASE}?shortcut=reading.continue`)
  })

  window.addEventListener('message', onMessage)
  return () => {
    window.removeEventListener('message', onMessage)
  }
}

// Reading standalone PWA service worker:
// Intercepts Android share_target POSTs on /x/reading/share and uploads them via
// same-origin fetch so auth cookies and gateway origin checks pass cleanly.

self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url)
  if (event.request.method === 'POST' && url.pathname.endsWith('/share')) {
    event.respondWith((async () => {
      try {
        const form = await event.request.formData()
        const file = form.get('book') || form.get('file')
        if (!file || typeof file === 'string') {
          return Response.redirect('/x/reading/?share_error=no-file', 303)
        }
        const upload = new FormData()
        upload.append('file', file, file.name || 'shared-book.epub')
        const res = await fetch('/x/reading/api/books/upload?source=share', {
          method: 'POST',
          body: upload,
          credentials: 'same-origin',
        })
        if (!res.ok) {
          return Response.redirect('/x/reading/?share_error=upload-failed', 303)
        }
        const data = await res.json().catch(() => ({}))
        const id = data?.book?.id ? encodeURIComponent(data.book.id) : ''
        return Response.redirect(`/x/reading/?added=${id}`, 303)
      } catch {
        return Response.redirect('/x/reading/?share_error=offline', 303)
      }
    })())
  }
})

// Zeigt Mitteilungen an. Speichert nichts zwischen.
self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('push', e => {
  let d = {};
  try { d = e.data.json(); } catch {}
  e.waitUntil(self.registration.showNotification(d.title || 'Unser Camper', { body: d.body || '', icon: 'icon.png', tag: d.tag }));
});
self.addEventListener('notificationclick', e => {
  e.notification.close();
  e.waitUntil(self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then(l => {
    if (!l.length) return self.clients.openWindow('./#anfragen');
    l[0].postMessage('anfragen');
    return l[0].focus();
  }));
});

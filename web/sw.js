// Shows an invitation and opens the help page. It never handles page requests, so nothing is cached.
self.addEventListener("push", (event) => {
  event.waitUntil(self.registration.showNotification("OurTally", { body: event.data.text(), icon: "/web/icon.svg", tag: "help" }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  event.waitUntil(self.clients.openWindow("/help"));
});

// Hears from the server that there are newer results, and mostly gets them too, see GET /results/stream.
const SILENT = 60000; // the server says something every 25 seconds, so after this the connection is dead

/** Calls `hear(number, spread, news)` for each message, with `news` { results, areas } when they came along, and `changed` when it starts or stops to work. It is open only while
    somebody can see the page. After a break it tries again up to three times, then every 10 to 20 minutes. */
export function listen(address, hear, changed) {
  let source = null, timer, works = false, tries = 0, opened = 0, wanted = false;
  function close() {
    clearTimeout(timer);
    source?.close();
    source = null;
    if (works) { works = false; changed(); }
  }
  function lost() {
    close();
    tries += 1;
    const most = tries < 4 ? 10000 * 2 ** tries : 1200000; // 20, 40 and 80 seconds
    timer = setTimeout(open, tries < 4 ? 1000 + Math.random() * most : most * (1 + Math.random()) / 2);
  }
  function open() {
    close();
    if (!wanted || document.hidden) return;
    source = new EventSource(address);
    opened = Date.now();
    timer = setTimeout(lost, SILENT);
    source.addEventListener("changed", (event) => {
      clearTimeout(timer);
      timer = setTimeout(lost, SILENT);
      if (Date.now() - opened > SILENT) tries = 0;
      const { number, spread, ...news } = JSON.parse(event.data);
      if (!works) { works = true; changed(); }
      hear(number, spread, news.results && news);
    });
    source.onerror = lost; // the browser would try again by itself, but every phone at the same moment
  }
  document.addEventListener("visibilitychange", () => { if (document.hidden) close(); else { tries = 0; open(); } });
  addEventListener("online", () => { close(); if (wanted) timer = setTimeout(open, Math.random() * 5000); });
  return {
    works: () => works,
    start() { if (!wanted) { wanted = true; open(); } },
    stop() { wanted = false; close(); },
  };
}

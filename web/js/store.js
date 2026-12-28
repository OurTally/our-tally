// Saved on this phone. Some browsers block storage, so fall back to memory for this visit.
const memory = {}, unsaved = new Set(); // unsaved: the phone was full, so only memory has the newest value
export const store = {
  get(name, otherwise) { if (unsaved.has(name)) return memory[name] ?? otherwise; try { return JSON.parse(localStorage.getItem(name)) ?? otherwise; } catch { return memory[name] ?? otherwise; } },
  set(name, value) { memory[name] = value; try { localStorage.setItem(name, JSON.stringify(value)); unsaved.delete(name); } catch { unsaved.add(name); } },
  drop(name) { delete memory[name]; unsaved.delete(name); try { localStorage.removeItem(name); } catch { /* memory only */ } },
};

/** After staff struck off this person's name, one reply says so. Returns the name of the text to show once. */
export function readNotice(reply) {
  if (!reply?.notice?.name_removed) return null;
  if (!reply.notice.progress_reset) return "leaders.removed";
  store.set("sent", 0);
  return "leaders.reset";
}

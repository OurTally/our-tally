// Fills the gaps of browsers from 2020 to 2022. Our oldest are Chrome 80, Samsung Internet 13, Safari 14 and Firefox 79.
// ops/check_old_browsers.py knows what the pages may use only because it is here.
const add = (on, name, value) => { if (!on[name]) Object.defineProperty(on, name, { value, configurable: true, writable: true }); };
function at(n) { return this[n < 0 ? this.length + n : n]; }
add(Array.prototype, "at", at);
add(String.prototype, "at", at);
add(Array.prototype, "findLastIndex", function (fits) { for (let i = this.length - 1; i >= 0; i--) if (fits(this[i], i, this)) return i; return -1; });
add(Object, "hasOwn", (object, name) => Object.prototype.hasOwnProperty.call(object, name));
add(String.prototype, "replaceAll", function (old, fresh) { return this.split(old).join(fresh); }); // for plain text only
add(Element.prototype, "replaceChildren", function (...nodes) { this.textContent = ""; this.append(...nodes); });
add(Element.prototype, "getAnimations", () => []);
add(HTMLFormElement.prototype, "requestSubmit", function () { this.querySelector("button:not([type=button])").click(); });
add(AbortSignal, "timeout", (ms) => { const stop = new AbortController(); setTimeout(() => stop.abort(), ms); return stop.signal; });

if (!window.HTMLDialogElement || !HTMLDialogElement.prototype.showModal) { // Safari before 15.4, Firefox before 98
  document.documentElement.classList.add("no-dialog");
  const on = (window.HTMLDialogElement || HTMLElement).prototype;
  let before;
  on.showModal = function () {
    before = document.activeElement;
    this.setAttribute("open", "");
    this.setAttribute("role", "dialog");
    this.setAttribute("aria-modal", "true");
    this.tabIndex = -1;
    this.focus();
  };
  on.close = function () {
    this.removeAttribute("open");
    this.dispatchEvent(new Event("close"));
    before?.focus();
  };
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") document.querySelector("dialog[open]")?.close(); });
}

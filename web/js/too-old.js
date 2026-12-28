// Says so when the scripts cannot run: the browser is too old, or they did not arrive on a weak network.
// Only words from before 2015 here, or it would not run in an old browser either.
(function () {
  function tell(id) { document.getElementById(id).hidden = false; }
  if (!("noModule" in document.createElement("script"))) tell("too-old");
  window.addEventListener("error", function (event) {
    if (/SyntaxError/.test(event.message)) tell("too-old");
    else if (event.target.tagName === "SCRIPT" && event.target.type === "module") tell("not-loaded");
  }, true);
})();

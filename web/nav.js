// Adds "Morning queue" to the main navigation, but only when the queue page has enough answered issues
// (the server decides: /api/queue says `linked`). Without it the navigation is left exactly as it is.
(function () {
  fetch("/api/queue").then(function (r) { return r.json(); }).then(function (d) {
    if (!d || !d.linked) return;
    var nav = document.querySelector(".nav .links");
    if (!nav || nav.querySelector("[data-queue]")) return;
    var a = document.createElement("a");
    a.href = "/queue"; a.textContent = "Morning queue"; a.setAttribute("data-queue", "");
    if (location.pathname === "/queue") a.setAttribute("aria-current", "page");
    nav.insertBefore(a, nav.querySelector(".btn"));
  }).catch(function () {});
})();

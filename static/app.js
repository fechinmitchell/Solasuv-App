// Small helpers. No framework.
document.addEventListener("submit", function (e) {
  var f = e.target;
  if (f.dataset.busy) {
    if (f.dataset.busyTitle) document.getElementById("busy-title").textContent = f.dataset.busyTitle;
    if (f.dataset.busyText) document.getElementById("busy-text").textContent = f.dataset.busyText;
    document.getElementById("busy").classList.add("show");
    f.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
  }
  if (f.dataset.confirm && !window.confirm(f.dataset.confirm)) e.preventDefault();
});
// Pick an egg on the candle page from the list chips.
document.addEventListener("change", function (e) {
  if (e.target.id === "egg-pick") {
    var o = e.target.selectedOptions[0];
    var info = document.getElementById("egg-info");
    if (info && o) info.textContent = o.dataset.info || "";
  }
});
// Coming back to a page from the back/forward cache: hide a stale busy overlay.
window.addEventListener("pageshow", function () {
  var b = document.getElementById("busy");
  if (b) b.classList.remove("show");
  document.querySelectorAll("form[data-busy] button").forEach(function (x) { x.disabled = false; });
});
// Forms that set the Pi's clock send this device's time at the moment of the tap.
document.addEventListener("submit", function (e) {
  if (e.target.hasAttribute("data-phone-time")) e.target.elements.epoch_ms.value = Date.now();
}, true);

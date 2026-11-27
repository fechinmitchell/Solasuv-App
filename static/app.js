// Small helpers. No framework.
document.addEventListener("submit", function (e) {
  var f = e.target;
  if (f.dataset.busy) {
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

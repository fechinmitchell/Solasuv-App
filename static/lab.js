// Light lab: live sliders, sweep size estimate, progress of a running test.
(function () {
  var keys = window.LAB.keys;
  var sliders = {};
  document.querySelectorAll("input[data-light]").forEach(function (s) { sliders[s.dataset.light] = s; });

  function levels() {
    var out = {};
    keys.forEach(function (k) { out[k] = parseInt(sliders[k].value, 10) || 0; });
    return out;
  }
  function show(lv) {
    keys.forEach(function (k) {
      sliders[k].value = lv[k] || 0;
      document.getElementById("out-" + k).textContent = lv[k] || 0;
    });
    var json = JSON.stringify(lv);
    document.querySelectorAll("#score-now input[name=levels], #use-now input[name=levels]")
      .forEach(function (i) { i.value = json; });
  }

  // Send at most one request at a time; always end on the latest levels.
  var sending = false, again = false;
  function send() {
    if (sending) { again = true; return; }
    sending = true;
    fetch("/lab/lights", {method: "POST", headers: {"Content-Type": "application/json"},
                          body: JSON.stringify({levels: levels()})})
      .then(function (r) {
        if (r.status === 401) { location.href = "/login?next=/lab"; return null; }
        return r.json().then(function (j) { return {ok: r.ok, j: j}; });
      })
      .then(function (res) {
        if (!res) return;
        var msg = document.getElementById("lab-msg");
        if (res.ok) msg.textContent = res.j.label;
        else if (res.j.error === "busy") { msg.textContent = "The rig is busy (a capture or light test). Try again when it's done."; show(res.j.levels); }
      })
      .catch(function () { document.getElementById("lab-msg").textContent = "Couldn't reach the rig."; })
      .then(function () { sending = false; if (again) { again = false; send(); } });
  }

  // "Keep the total at 100 %": share what's left among the other lights in
  // proportion to where they were.
  function rebalance(moved) {
    var lv = levels(), others = keys.filter(function (k) { return k !== moved; });
    var left = 100 - lv[moved], was = others.reduce(function (s, k) { return s + lv[k]; }, 0);
    others.forEach(function (k, i) {
      lv[k] = was ? Math.round(left * lv[k] / was) : Math.round(left / others.length);
    });
    var total = keys.reduce(function (s, k) { return s + lv[k]; }, 0);
    if (others.length && total !== 100) lv[others[0]] += 100 - total;
    others.forEach(function (k) { lv[k] = Math.max(0, Math.min(100, lv[k])); });
    show(lv);
  }

  keys.forEach(function (k) {
    sliders[k].addEventListener("input", function () {
      if (document.getElementById("keep-total").checked) rebalance(k);
      else show(levels());
      send();
    });
  });
  document.querySelectorAll("[data-preset]").forEach(function (b) {
    b.addEventListener("click", function () {
      var p = JSON.parse(b.dataset.preset), lv = {};
      keys.forEach(function (k) { lv[k] = p[k] || 0; });
      show(lv); send();
    });
  });
  show(levels());
  document.getElementById("score-now").addEventListener("submit", function (e) {
    if (!keys.some(function (k) { return levels()[k] > 0; })) {
      e.preventDefault(); alert("Turn at least one light up first.");
    }
  }, true);

  // How many pictures a sweep takes (mirrors lights.sweep_plan).
  function planSize(mode, step) {
    var vals = [];
    for (var v = 0; v <= 100; v += step) vals.push(v);
    if (vals[vals.length - 1] !== 100) vals.push(100);
    var n = keys.length, count = 0;
    if (mode === "solo") return n * (vals.length - 1);
    (function walk(i, sum, any) {
      if (i === n) { if (mode === "grid" ? any : sum === 100) count++; return; }
      vals.forEach(function (v) { walk(i + 1, sum + v, any || v > 0); });
    })(0, 0, false);
    return mode === "mix" && !count ? n : count;
  }
  var form = document.querySelector("form[action='/lab/start']:not(#score-now)");
  function estimate() {
    var f = form.elements;
    var blends = planSize(f.mode.value, parseInt(f.step.value, 10));
    var angles = parseInt(f.angles.value, 10), reps = parseInt(f.repeats.value, 10);
    var shots = angles * (blends * reps + 1);
    var mins = Math.max(1, Math.round(shots * 3 / 60));
    document.getElementById("sweep-count").textContent =
      blends + " blends × " + reps + " shot" + (reps > 1 ? "s" : "") + " × " + angles + " angle" +
      (angles > 1 ? "s" : "") + " + drift check = " + shots + " pictures, about " + mins + " min." +
      (shots > 400 ? " That's too many: use a bigger step." : "");
  }
  form.addEventListener("change", estimate);
  estimate();

  // Progress of a running test.
  var box = document.getElementById("lab-running");
  function poll() {
    fetch("/lab/status").then(function (r) { return r.json(); }).then(function (s) {
      if (s.running) {
        box.hidden = false;
        document.getElementById("lab-bar").style.width = (100 * s.done / s.total) + "%";
        document.getElementById("lab-open").href = "/lab/test/" + s.test_id;
        document.getElementById("lab-progress").textContent =
          s.done + " of " + s.total + " pictures" + (s.current ? " · now: " + s.current : "") +
          (s.eta_s != null ? " · about " + Math.max(1, Math.round(s.eta_s / 60)) + " min left" : "");
        setTimeout(poll, 2000);
      } else if (!box.hidden) {
        location.href = "/lab/test/" + s.test_id;
      }
    }).catch(function () { setTimeout(poll, 5000); });
  }
  if (!box.hidden) poll();
})();

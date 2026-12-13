// Swipe review: right = developing, left = not developing, down/skip = unsure.
// Each swipe is saved straight away; undo marks the last one undone on the server.
(function () {
  var cards = JSON.parse(document.getElementById("cards").textContent);
  var deck = document.getElementById("deck");
  var done = document.getElementById("done");
  var undoBtn = document.getElementById("undo");
  var leftEl = document.getElementById("n-left");
  var remaining = parseInt(leftEl.dataset.total, 10) || cards.length;
  var history = [];   // [{id, card}]
  var busy = false;
  var THRESHOLD = 90; // px of drag that counts as a swipe

  function post(url, body) {
    return fetch(url, {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(body)
    }).then(function (r) {
      if (r.status === 401) { location.href = "/login?next=/review"; throw new Error("locked"); }
      if (!r.ok) throw new Error(r.status);
      return r.json();
    });
  }

  function setCounts(counts) {
    for (var k in counts) {
      var el = document.getElementById("n-" + k);
      if (el) el.textContent = counts[k];
    }
    leftEl.textContent = remaining;
  }

  function shot(src, light) {
    var f = document.createElement("figure");
    f.className = "shot";
    if (src) {
      var img = document.createElement("img");
      img.src = src; img.alt = light + " light"; img.draggable = false;
      f.appendChild(img);
    } else {
      f.classList.add("missing");
    }
    var cap = document.createElement("figcaption");
    cap.innerHTML = '<span class="dot ' + light + '"></span>' + light;
    f.appendChild(cap);
    return f;
  }

  function build(card) {
    var el = document.createElement("div");
    el.className = "swipe";
    el.angle = 0;
    el.innerHTML =
      '<div class="stamp yes">Developing</div><div class="stamp no">Not developing</div>' +
      '<div class="pair"></div>' +
      '<div class="swmeta"><span><b></b> <span class="muted"></span></span><span class="angles"></span></div>';
    el.querySelector(".swmeta b").textContent = card.egg_id;
    el.querySelector(".swmeta .muted").textContent =
      (card.day != null ? "day " + card.day + " · " : "") + card.when;
    var dots = el.querySelector(".angles");
    card.angles.forEach(function (_, i) {
      var d = document.createElement("i");
      if (i === 0) d.className = "on";
      dots.appendChild(d);
    });
    showAngle(el, card, 0);
    return el;
  }

  function showAngle(el, card, i) {
    var a = card.angles[i] || {};
    var pair = el.querySelector(".pair");
    pair.innerHTML = "";
    pair.className = "pair";
    if (a.green || a.red) {
      pair.appendChild(shot(a.green, "green"));
      pair.appendChild(shot(a.red, "red"));
    } else {
      pair.appendChild(shot(a.white || a.mixed, a.white ? "white" : "mixed"));
      pair.classList.add("single");
    }
    el.angle = i;
    el.querySelectorAll(".angles i").forEach(function (d, j) {
      d.className = j === i ? "on" : "";
    });
  }

  function render() {
    // This page holds a batch; fetch the next one once it runs out.
    if (!cards.length && remaining > 0) { location.reload(); return; }
    deck.querySelectorAll(".swipe").forEach(function (n) { n.remove(); });
    done.hidden = cards.length > 0;
    document.getElementById("swipebtns").classList.toggle("off", !cards.length);
    // Top card last so it sits above; one card peeks behind it.
    cards.slice(0, 2).reverse().forEach(function (c, i, arr) {
      var el = build(c);
      if (i === arr.length - 1) { el.classList.add("front"); attach(el, c); }
      else el.classList.add("behind");
      deck.appendChild(el);
    });
    // Warm the cache for the next few cards.
    cards.slice(2, 5).forEach(function (c) {
      var a = c.angles[0] || {};
      [a.green, a.red].forEach(function (s) { if (s) (new Image()).src = s; });
    });
    undoBtn.disabled = !history.length;
  }

  function decide(label) {
    if (busy || !cards.length) return;
    var el = deck.querySelector(".swipe.front");
    var card = cards[0];
    busy = true;
    var dx = label === "developing" ? 1 : label === "not_developing" ? -1 : 0;
    if (navigator.vibrate) navigator.vibrate(12);
    if (el) {
      var st = el.querySelector(dx > 0 ? ".stamp.yes" : ".stamp.no");
      if (dx) st.style.opacity = 1;
      el.style.transition = "transform .3s ease-out, opacity .3s";
      el.style.transform = dx
        ? "translate(" + dx * 140 + "%, 0) rotate(" + dx * 18 + "deg)"
        : "translate(0, 60%) scale(.9)";
      el.style.opacity = "0";
    }
    post("/review/label", {run_id: card.run_id, label: label})
      .then(function (res) {
        history.push({id: res.id, card: card});
        cards.shift();
        remaining = Math.max(0, remaining - 1);
        setCounts(res.counts);
      })
      .catch(function () { alertBox("Couldn't save that swipe. Check the rig is on and try again."); })
      .then(function () { setTimeout(function () { busy = false; render(); }, 220); });
  }

  function undo() {
    if (busy || !history.length) return;
    busy = true;
    var last = history[history.length - 1];
    post("/review/undo", {id: last.id})
      .then(function (res) {
        history.pop();
        cards.unshift(last.card);
        remaining += 1;
        setCounts(res.counts);
      })
      .catch(function () { alertBox("Couldn't undo. Try again."); })
      .then(function () { busy = false; render(); });
  }

  function alertBox(msg) {
    var n = document.createElement("div");
    n.className = "note"; n.textContent = msg;
    deck.parentNode.insertBefore(n, deck);
    setTimeout(function () { n.remove(); }, 4000);
  }

  function attach(el, card) {
    var startX = 0, startY = 0, dx = 0, dragging = false, moved = false;
    el.addEventListener("pointerdown", function (e) {
      if (busy) return;
      dragging = true; moved = false; dx = 0;
      startX = e.clientX; startY = e.clientY;
      el.setPointerCapture(e.pointerId);
      el.style.transition = "none";
    });
    el.addEventListener("pointermove", function (e) {
      if (!dragging) return;
      dx = e.clientX - startX;
      var dy = e.clientY - startY;
      if (Math.abs(dx) > 6 || Math.abs(dy) > 6) moved = true;
      el.style.transform = "translate(" + dx + "px," + dy * 0.2 + "px) rotate(" + dx / 18 + "deg)";
      var p = Math.min(1, Math.abs(dx) / THRESHOLD);
      el.querySelector(".stamp.yes").style.opacity = dx > 0 ? p : 0;
      el.querySelector(".stamp.no").style.opacity = dx < 0 ? p : 0;
    });
    function end() {
      if (!dragging) return;
      dragging = false;
      if (dx > THRESHOLD) return decide("developing");
      if (dx < -THRESHOLD) return decide("not_developing");
      el.style.transition = "transform .2s";
      el.style.transform = "";
      el.querySelectorAll(".stamp").forEach(function (s) { s.style.opacity = 0; });
      if (!moved && card.angles.length > 1) showAngle(el, card, (el.angle + 1) % card.angles.length);
    }
    el.addEventListener("pointerup", end);
    el.addEventListener("pointercancel", end);
  }

  document.querySelectorAll("[data-label]").forEach(function (b) {
    b.addEventListener("click", function () { decide(b.dataset.label); });
  });
  undoBtn.addEventListener("click", undo);
  document.addEventListener("keydown", function (e) {
    if (e.target.matches("input,select,textarea")) return;
    if (e.key === "ArrowRight") decide("developing");
    else if (e.key === "ArrowLeft") decide("not_developing");
    else if (e.key === "ArrowDown") decide("unsure");
    else if (e.key === "u" || e.key === "U" || (e.key === "z" && (e.ctrlKey || e.metaKey))) undo();
    else return;
    e.preventDefault();
  });

  render();
})();

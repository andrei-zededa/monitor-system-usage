(function () {
  var tip = document.getElementById('tip');
  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function fmt(v, d) {
    if (v == null) return '–';
    var a = Math.abs(v);
    if (d == null) d = a >= 100 ? 0 : (a >= 10 ? 1 : 2);
    return v.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  function two(n) { return (n < 10 ? '0' : '') + n; }
  var MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function tfmt(t, kind) {
    var d = new Date(t * 1000);
    var hms = two(d.getUTCHours()) + ':' + two(d.getUTCMinutes()) + ':' + two(d.getUTCSeconds());
    if (kind === 'dhm') return d.getUTCDate() + ' ' + MONTHS[d.getUTCMonth()] + ' ' + hms.slice(0, 5) + ' UTC';
    return hms + ' UTC';
  }
  function place(x, y) {
    tip.hidden = false;
    var w = tip.offsetWidth, h = tip.offsetHeight, vw = window.innerWidth, vh = window.innerHeight;
    var left = x + 14, top = y + 14;
    if (left + w > vw - 8) left = x - w - 14;
    if (top + h > vh - 8) top = y - h - 14;
    tip.style.left = Math.max(4, left) + 'px'; tip.style.top = Math.max(4, top) + 'px';
  }
  function hide() { tip.hidden = true; }
  function clear() { while (tip.firstChild) tip.removeChild(tip.firstChild); }

  // ---- line / area charts: crosshair + one tooltip listing every series
  document.querySelectorAll('svg.lc').forEach(function (svg) {
    var data = JSON.parse(document.getElementById(svg.dataset.c).textContent);
    var xh = svg.querySelector('.xh'), idx = -1;
    function show(i, cx, cy) {
      idx = i;
      var vb = svg.viewBox.baseVal, x = data.x0 + (data.t[i] - data.t0) / (data.t1 - data.t0) * (data.x1 - data.x0);
      xh.setAttribute('x1', x); xh.setAttribute('x2', x); xh.setAttribute('visibility', 'visible');
      clear();
      tip.appendChild(el('div', 'tt', tfmt(data.t[i], data.tf)));
      var tot = 0;
      data.s.forEach(function (s) {
        var r = el('div', 'tr'); r.appendChild(el('span', 'k s' + s.slot));
        r.appendChild(el('b', null, fmt(s.v[i], data.d))); r.appendChild(el('span', 'nm', s.n)); tip.appendChild(r);
        tot += s.v[i] || 0;
      });
      if (data.tot) { var r2 = el('div', 'tr'); r2.appendChild(el('span', 'k')); r2.appendChild(el('b', null, fmt(tot, data.d))); r2.appendChild(el('span', 'nm', 'Total')); tip.appendChild(r2); }
      tip.appendChild(el('div', 'tt', data.u));
      if (cx == null) { var rc = svg.getBoundingClientRect(); cx = rc.left + x / vb.width * rc.width; cy = rc.top + 30; }
      place(cx, cy);
    }
    function nearest(clientX) {
      var rc = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal;
      var x = (clientX - rc.left) / rc.width * vb.width;
      var t = data.t0 + (x - data.x0) / (data.x1 - data.x0) * (data.t1 - data.t0), best = 0, bd = Infinity;
      for (var i = 0; i < data.t.length; i++) { var dd = Math.abs(data.t[i] - t); if (dd < bd) { bd = dd; best = i; } }
      return best;
    }
    svg.addEventListener('pointermove', function (e) { show(nearest(e.clientX), e.clientX, e.clientY); });
    svg.addEventListener('pointerleave', function () { xh.setAttribute('visibility', 'hidden'); hide(); });
    svg.addEventListener('focus', function () { show(idx < 0 ? Math.floor(data.t.length / 2) : idx); });
    svg.addEventListener('blur', function () { xh.setAttribute('visibility', 'hidden'); hide(); });
    svg.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') { e.preventDefault(); show(Math.max(0, Math.min(data.t.length - 1, (idx < 0 ? 0 : idx) + (e.key === 'ArrowLeft' ? -1 : 1)))); }
    });
  });

  // ---- heatmaps: cell under the pointer
  document.querySelectorAll('svg.hm').forEach(function (svg) {
    var data = JSON.parse(document.getElementById(svg.dataset.c).textContent), hv = svg.querySelector('.hover'), cur = [0, 0];
    function show(r, c, cx, cy) {
      cur = [r, c];
      hv.setAttribute('x', data.ml + c * data.cw); hv.setAttribute('y', data.mt + r * data.ch); hv.setAttribute('width', data.cw); hv.setAttribute('height', data.ch); hv.setAttribute('visibility', 'visible');
      clear();
      tip.appendChild(el('div', 'tt', data.lab + ' ' + r + ', ' + tfmt(data.t[c], 'hms')));
      var row = el('div', 'tr'); row.appendChild(el('b', null, fmt(data.rows[r][c], 0))); row.appendChild(el('span', 'nm', data.u)); tip.appendChild(row);
      if (cx == null) { var rc = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal; cx = rc.left + (data.ml + c * data.cw) / vb.width * rc.width; cy = rc.top + (data.mt + r * data.ch) / vb.height * rc.height; }
      place(cx, cy);
    }
    svg.addEventListener('pointermove', function (e) {
      var rc = svg.getBoundingClientRect(), vb = svg.viewBox.baseVal;
      var x = (e.clientX - rc.left) / rc.width * vb.width, y = (e.clientY - rc.top) / rc.height * vb.height;
      var c = Math.floor((x - data.ml) / data.cw), r = Math.floor((y - data.mt) / data.ch);
      if (c < 0 || r < 0 || c >= data.t.length || r >= data.rows.length) { hv.setAttribute('visibility', 'hidden'); hide(); return; }
      show(r, c, e.clientX, e.clientY);
    });
    svg.addEventListener('pointerleave', function () { hv.setAttribute('visibility', 'hidden'); hide(); });
    svg.addEventListener('focus', function () { show(cur[0], cur[1]); });
    svg.addEventListener('blur', function () { hv.setAttribute('visibility', 'hidden'); hide(); });
    svg.addEventListener('keydown', function (e) {
      var d = { ArrowLeft: [0, -1], ArrowRight: [0, 1], ArrowUp: [-1, 0], ArrowDown: [1, 0] }[e.key];
      if (!d) return; e.preventDefault();
      show(Math.max(0, Math.min(data.rows.length - 1, cur[0] + d[0])), Math.max(0, Math.min(data.t.length - 1, cur[1] + d[1])));
    });
  });

  // ---- marks with their own tooltip (bars, segments, columns)
  function tipFor(target, cx, cy) {
    clear();
    target.dataset.tip.split(' | ').forEach(function (part, i) { tip.appendChild(el('div', i === 0 ? 'tt' : null, part)); });
    if (cx == null) { var rc = target.getBoundingClientRect(); cx = rc.left + rc.width / 2; cy = rc.top; }
    place(cx, cy);
  }
  document.querySelectorAll('[data-tip]').forEach(function (m) {
    m.addEventListener('pointermove', function (e) { tipFor(m, e.clientX, e.clientY); });
    m.addEventListener('pointerleave', hide);
    m.addEventListener('focus', function () { tipFor(m); });
    m.addEventListener('blur', hide);
  });
})();

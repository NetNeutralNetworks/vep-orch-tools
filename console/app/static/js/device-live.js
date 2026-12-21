// The device page's live parts: the WAN namespaces and a service's latest log lines,
// read from the device when asked (app/live.py). Everything the device says is put
// on the page as text, never as HTML.
(function () {
  var root = document.getElementById('ncLive');
  if (!root || typeof io === 'undefined') return;
  var deviceId = Number(root.dataset.device);
  var socket = io();
  var wanBody = document.getElementById('ncWanBody');
  var wanState = document.getElementById('ncWanState');
  var wanAgain = document.getElementById('ncWanAgain');
  var logOut = document.getElementById('ncLogOut');
  var logState = document.getElementById('ncLogState');
  var logButtons = Array.prototype.slice.call(document.querySelectorAll('[data-nc-log]'));
  var wanTimer = null, logTimer = null, wantedLog = null;
  var STATES = {up: ['ok', 'Internet reachable'], down: ['down', 'Link up, no internet'],
                nolink: ['off', 'No link']};

  function el(tag, text, cls) {
    var e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = text;
    if (cls) e.className = cls;
    return e;
  }
  function ago(seconds) {
    if (seconds === null || seconds === undefined) return 'no handshake yet';
    if (seconds < 90) return seconds + ' s ago';
    if (seconds < 5400) return Math.round(seconds / 60) + ' min ago';
    if (seconds < 172800) return Math.round(seconds / 3600) + ' h ago';
    return Math.round(seconds / 86400) + ' d ago';
  }
  function bytes(n) {
    if (n === null || n === undefined) return '–';
    var units = ['B', 'kB', 'MB', 'GB', 'TB'], i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return (i ? n.toFixed(1) : n) + ' ' + units[i];
  }
  function message(text) {
    wanBody.textContent = '';
    var row = el('tr'), cell = el('td', text, 'text-muted');
    cell.colSpan = 6; row.appendChild(cell); wanBody.appendChild(row);
  }
  function tunnelLines(cell, tunnels) {
    if (!tunnels.length) { cell.appendChild(el('span', 'none', 'text-muted')); return; }
    tunnels.forEach(function (t) {
      var line = el('div');
      // Stale after three minutes: WireGuard handshakes again every two.
      var fresh = t.handshake_age !== null && t.handshake_age < 180;
      line.appendChild(el('span', '', 'nc-led nc-led-' + (fresh ? 'ok' : 'bad')));
      line.appendChild(el('strong', ' ' + t.name));
      line.appendChild(el('span', ' to ' + (t.endpoint || 'no endpoint') + ' · handshake ' +
        ago(t.handshake_age) + ' · ' + bytes(t.rx) + ' in, ' + bytes(t.tx) + ' out', 'text-muted'));
      cell.appendChild(line);
    });
  }
  function showWan(d) {
    clearTimeout(wanTimer);
    wanAgain.disabled = false;
    if (d.error) { wanState.textContent = ''; message(d.error); return; }
    var known = JSON.parse(root.dataset.wan || '{}');
    wanBody.textContent = '';
    d.namespaces.forEach(function (ns) {
      var row = el('tr');
      row.appendChild(el('td')).appendChild(el('strong', ns.label));
      var state = STATES[known[ns.label]] || ['off', 'Unknown'];
      var stateCell = row.appendChild(el('td'));
      var pair = stateCell.appendChild(el('span', '', 'nc-led-pair'));
      pair.appendChild(el('span', '', 'nc-led nc-led-' + state[0]));
      pair.appendChild(document.createTextNode(state[1]));
      row.appendChild(ns.public_ip ? el('td', ns.public_ip) : el('td', 'not found', 'text-muted'));
      var addresses = row.appendChild(el('td'));
      var shown = ns.addresses.filter(function (a) { return a.addresses.length; });
      if (!shown.length) addresses.appendChild(el('span', 'none', 'text-muted'));
      shown.forEach(function (a) {
        var line = addresses.appendChild(el('div', a.addresses.join(', ') + ' '));
        line.appendChild(el('span', a.interface, 'text-muted'));
      });
      row.appendChild(ns.gateway ? el('td', ns.gateway) : el('td', 'none', 'text-muted'));
      tunnelLines(row.appendChild(el('td')), ns.tunnels);
      wanBody.appendChild(row);
    });
    if (d.other_tunnels.length) {
      var row = el('tr');
      row.appendChild(el('td')).appendChild(el('strong', 'Elsewhere'));
      var note = el('td', 'Tunnels not on a WAN namespace', 'text-muted'); note.colSpan = 4;
      row.appendChild(note);
      tunnelLines(row.appendChild(el('td')), d.other_tunnels);
      wanBody.appendChild(row);
    }
    if (!d.namespaces.length && !d.other_tunnels.length) message('The device reports no WAN namespaces.');
    wanState.textContent = 'read ' + new Date().toLocaleTimeString();
  }
  function askWan() {
    wanAgain.disabled = true;
    wanState.textContent = 'Reading from the device…';
    socket.emit('device_wan', {device_id: deviceId});
    clearTimeout(wanTimer);
    wanTimer = setTimeout(function () { showWan({error: 'No answer from the device within 40 seconds.'}); }, 40000);
  }
  function showLog(d) {
    if (d.service !== wantedLog) return;
    clearTimeout(logTimer);
    logButtons.forEach(function (b) { b.disabled = false; });
    if (d.error) { logState.textContent = d.error; logOut.textContent = ''; return; }
    logState.textContent = d.service + ', read ' + new Date().toLocaleTimeString();
    logOut.textContent = (d.file ? d.file : '(the log file is empty or missing)') +
      (d.journal ? '\n\n--- systemd journal ---\n' + d.journal : '');
    logOut.scrollTop = logOut.scrollHeight;
  }
  function askLog(service) {
    wantedLog = service;
    logButtons.forEach(function (b) {
      b.disabled = true;
      b.classList.toggle('btn-primary', b.dataset.ncLog === service);
      b.classList.toggle('btn-default', b.dataset.ncLog !== service);
    });
    logOut.style.display = '';
    logOut.textContent = '';
    logState.textContent = 'Reading the ' + service + ' log from the device…';
    socket.emit('device_log', {device_id: deviceId, service: service});
    clearTimeout(logTimer);
    logTimer = setTimeout(function () {
      showLog({service: service, error: 'No answer from the device within 40 seconds.'});
    }, 40000);
  }

  socket.on('device_wan_result', function (d) { if (d.device_id === deviceId || d.error) showWan(d); });
  socket.on('device_log_result', showLog);
  wanAgain.addEventListener('click', askWan);
  logButtons.forEach(function (b) { b.addEventListener('click', function () { askLog(b.dataset.ncLog); }); });
  var started = false;
  socket.on('connect', function () {
    if (started) return;
    started = true;
    if (root.dataset.reachable === '1') askWan();
    else { wanAgain.disabled = false; message('The device does not answer over the tunnel; nothing was read.'); }
  });
})();

/* A task's log: the stored lines, then the live ones (Socket.IO, app/events.py).
 *
 * Used by the task page (Logs -> Tasks), the host page's cards and Scheduled jobs.
 *
 *   NcTaskLog.follow(socket, taskId, pre, {onComplete, onInput, onSkipped})
 *     joins the task: one 'task_log_batch' with what is stored (at most the last
 *     lines; onSkipped(n) for the rest), then 'task_log' per new line. A live line
 *     that arrives before the batch waits for it, and one already in the batch is
 *     dropped (by sequence). Returns {stop()}.
 *   NcTaskLog.render(pre, lines)   lines from a JSON history route
 *   NcTaskLog.prompt(after, socket, msg)   the Yes/No or text question of a task
 */
(function () {
  'use strict';

  function time(ts) {
    if (!ts) return '';
    var d = new Date(/Z|[+-]\d\d:?\d\d$/.test(ts) ? ts : ts + 'Z');
    if (isNaN(d)) return '';
    return d.toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false});
  }

  function line(pre, msg, withTime) {
    var row = document.createElement('span');
    row.className = 'nc-log-line' + (msg.level === 'error' ? ' nc-log-error'
      : msg.level === 'warning' ? ' nc-log-warning' : '');
    if (withTime) {
      var t = document.createElement('span');
      t.className = 'nc-log-time';
      t.textContent = time(msg.timestamp);
      row.appendChild(t);
    }
    row.appendChild(document.createTextNode(msg.message + '\n'));
    pre.appendChild(row);
  }

  // Keep following the end unless the reader scrolled up.
  function atEnd(pre) { return pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40; }

  function render(pre, lines, opts) {
    var follow = atEnd(pre);
    lines.forEach(function (msg) { line(pre, msg, opts && opts.time); });
    if (follow || (opts && opts.scroll)) pre.scrollTop = pre.scrollHeight;
  }

  function prompt(after, socket, msg) {
    var box = document.createElement('div');
    box.className = 'nc-input-request';
    box.setAttribute('data-task-id', String(msg.task_id));
    var label = document.createElement('div');
    label.className = 'nc-input-question';
    label.textContent = msg.question;
    box.appendChild(label);
    function answer(value) {
      socket.emit('task_input_response',
                  {task_id: msg.task_id, request_id: msg.request_id, value: value});
      box.remove();
    }
    if (msg.type === 'confirm') {
      [['Yes', 'btn-success', 'yes'], ['No', 'btn-danger', 'no']].forEach(function (b, i) {
        var btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn btn-sm ' + b[1];
        if (i) btn.style.marginLeft = '8px';
        btn.textContent = b[0];
        btn.onclick = function () { answer(b[2]); };
        box.appendChild(btn);
      });
    } else {
      var input = document.createElement('input');
      input.type = 'text';
      input.className = 'form-control input-sm';
      input.style.cssText = 'display:inline-block;width:200px;margin-right:8px;';
      var submit = document.createElement('button');
      submit.type = 'button';
      submit.className = 'btn btn-sm btn-primary';
      submit.textContent = 'Submit';
      submit.onclick = function () { answer(input.value); };
      input.addEventListener('keydown', function (e) { if (e.key === 'Enter') submit.click(); });
      box.appendChild(input);
      box.appendChild(submit);
    }
    after.parentNode.insertBefore(box, after.nextSibling);
    return box;
  }

  function removePrompts(taskId) {
    document.querySelectorAll('.nc-input-request[data-task-id="' + taskId + '"]')
      .forEach(function (el) { el.remove(); });
  }

  function follow(socket, taskId, pre, opts) {
    opts = opts || {};
    var last = 0, replayed = false, waiting = [];

    function add(msg) {
      if (msg.sequence <= last) return;
      last = msg.sequence;
      removePrompts(taskId);
      render(pre, [msg], opts);
      if (msg.level === 'error' && opts.onError) opts.onError(msg);
    }
    var onBatch = function (d) {
      if (d.task_id !== taskId || replayed) return;
      replayed = true;
      if (d.skipped && opts.onSkipped) opts.onSkipped(d.skipped);
      render(pre, d.lines, {time: opts.time, scroll: true});
      if (d.lines.length) last = d.lines[d.lines.length - 1].sequence;
      if (d.lines.some(function (m) { return m.level === 'error'; }) && opts.onError) opts.onError();
      waiting.forEach(add);
      waiting = [];
    };
    var onLog = function (msg) {
      if (msg.task_id !== taskId) return;
      if (replayed) add(msg); else waiting.push(msg);
    };
    var onComplete = function (msg) {
      if (msg.task_id !== taskId) return;
      removePrompts(taskId);
      stop();
      if (opts.onComplete) opts.onComplete(msg.status);
    };
    var onInput = function (msg) {
      if (msg.task_id !== taskId) return;
      removePrompts(taskId);
      if (opts.onInput) opts.onInput(msg);
      else if (opts.prompts !== false) prompt(pre, socket, msg);
    };
    var onConnect = function () { replayed = false; waiting = []; join(); };
    function join() { socket.emit('join_task', {task_id: taskId, after: last}); }
    function stop() {
      socket.off('task_log_batch', onBatch);
      socket.off('task_log', onLog);
      socket.off('task_complete', onComplete);
      socket.off('task_input_request', onInput);
      socket.off('connect', onConnect);
    }
    socket.on('task_log_batch', onBatch);
    socket.on('task_log', onLog);
    socket.on('task_complete', onComplete);
    socket.on('task_input_request', onInput);
    // After a dropped connection: join again and get only what was missed.
    socket.on('connect', onConnect);
    if (socket.connected) join();
    return {stop: stop};
  }

  window.NcTaskLog = {follow: follow, render: render, prompt: prompt, line: line};
})();

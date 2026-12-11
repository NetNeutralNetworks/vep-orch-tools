/* vep-console sidebar: sections fold open one at a time (an accordion), and the
 * section holding the current page opens on load with its item marked. */
document.addEventListener('DOMContentLoaded', function () {
  var sidebar = document.querySelector('.nc-sidebar');
  if (!sidebar) return;
  var sections = Array.prototype.slice.call(sidebar.querySelectorAll('li.nc-section, li.nc-user'));

  function open(li, on) {
    li.classList.toggle('nc-open', on);
    var toggle = li.querySelector('.nc-section-toggle');
    if (toggle) toggle.setAttribute('aria-expanded', on ? 'true' : 'false');
  }

  sections.forEach(function (li) {
    var toggle = li.querySelector('.nc-section-toggle');
    if (!toggle) return;
    toggle.addEventListener('click', function () {
      var willOpen = !li.classList.contains('nc-open');
      sections.forEach(function (other) { open(other, false); });
      open(li, willOpen);
    });
  });

  // The current page's item: the longest link that prefixes the path, else one
  // sharing its first path segment (a show/edit page of the same view).
  var path = window.location.pathname;
  var seg = path.split('/')[1] || '';
  var best = null, bestLen = -1, segLink = null;
  sidebar.querySelectorAll('a[href]').forEach(function (a) {
    var href = a.getAttribute('href') || '';
    if (!href || href === '/' || href.charAt(0) !== '/') return;
    var h = href.split('?')[0].replace(/\/$/, '');
    if ((path === h || path.indexOf(h + '/') === 0) && h.length > bestLen) {
      best = a; bestLen = h.length;
    }
    if (!segLink && (h.split('/')[1] || '') === seg) segLink = a;
  });
  var active = best || segLink;
  if (active) {
    active.parentElement.classList.add('active');
    var section = active.closest('li.nc-section');
    if (section) open(section, true);
  }
});

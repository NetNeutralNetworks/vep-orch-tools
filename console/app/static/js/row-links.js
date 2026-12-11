/* Clicking a table row opens its show page.
 *
 * The page is the row's data-href, else its own link to a show page (FAB lists
 * have one per row: the magnifier button). Clicks on links, buttons and form
 * controls keep doing their own thing; selecting text is not a click. Ctrl/Cmd
 * or the middle button open a new tab. Rows with nothing to open are left alone.
 */
(function () {
  'use strict';

  var INTERACTIVE = 'a, button, input, select, textarea, label, .nc-colfilter-btn, .dropdown-menu';

  function target(row) {
    if (row.dataset.href) return row.dataset.href;
    var link = row.querySelector('a[href*="/show/"]');
    return link ? link.getAttribute('href') : null;
  }

  function open(row, event, newTab) {
    if (event.target.closest(INTERACTIVE)) return;
    if (window.getSelection && String(window.getSelection()).length) return;
    var href = target(row);
    if (!href) return;
    if (newTab) window.open(href, '_blank', 'noopener');
    else window.location.href = href;
  }

  document.addEventListener('click', function (e) {
    var row = e.target.closest('.nc-main table tbody tr');
    if (!row || row.closest('[data-nc-norowlink]')) return;
    open(row, e, e.ctrlKey || e.metaKey);
  });
  document.addEventListener('auxclick', function (e) {
    if (e.button !== 1) return;
    var row = e.target.closest('.nc-main table tbody tr');
    if (row && !row.closest('[data-nc-norowlink]')) open(row, e, true);
  });
})();

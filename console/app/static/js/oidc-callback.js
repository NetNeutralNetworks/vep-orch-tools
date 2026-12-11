// The ID token arrives in the URL fragment. Take it out of the address bar (and so
// out of the history), then post it to the server, which verifies it.
(function () {
  var form = document.getElementById('ncOidcForm');
  var params = new URLSearchParams(window.location.hash.replace(/^#/, ''));
  history.replaceState(null, '', window.location.pathname);
  if (params.get('id_token')) {
    form.elements.id_token.value = params.get('id_token');
    form.elements.state.value = params.get('state') || '';
    form.submit();
  } else if (params.get('error')) {
    window.location.replace(form.dataset.failed);
  } else {
    // Opened without a token (a reload, a bookmark): start over.
    window.location.replace(form.dataset.login);
  }
})();

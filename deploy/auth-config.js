/* Cookie-session auth: wrap fetch so every API request includes credentials.
   No Bearer token is set — auth state lives in the httpOnly woi_sid cookie
   issued by /auth/login. Public GETs work without a session.
*/
(function () {
  var API_BASE = (window.__APP_CONFIG__ && window.__APP_CONFIG__.API_BASE) || '/php-api/index.php';
  var originalFetch = window.fetch;

  window.fetch = function (resource, init) {
    try {
      var url = typeof resource === 'string' ? resource : (resource && resource.url) || '';
      var isApi =
        (url && (url.indexOf(API_BASE) === 0 || url.indexOf('/php-api') === 0 || url.indexOf('/api') === 0)) ||
        (typeof resource !== 'string' && resource instanceof Request && resource.url && resource.url.indexOf(API_BASE) === 0);

      if (isApi) {
        init = init || {};
        if (init.credentials == null) init.credentials = 'include';
      }
    } catch (e) {
      // Non-fatal — fall through to original fetch.
    }
    return originalFetch.call(this, resource, init);
  };
})();

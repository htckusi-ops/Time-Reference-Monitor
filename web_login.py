"""web_login.py – login page and the small script shared by all pages."""
from __future__ import annotations

import json

from web_settings import _CSS

# Marks our own changing requests (see web_security.py) and leads to the login page
# when a session has ended.
TRM_JS = """(() => {
  const orig = window.fetch.bind(window);
  window.fetch = async (url, opts = {}) => {
    const method = (opts.method || 'GET').toUpperCase();
    if (method !== 'GET' && String(url).startsWith('/')) {
      opts = {...opts, headers: {...(opts.headers || {}), 'X-TRM-Request': '1'}};
    }
    const r = await orig(url, opts);
    if (r.status === 401) {
      const d = await r.clone().json().catch(() => ({}));
      if (d.login_required && d.login_url) window.location.href = d.login_url;
    }
    return r;
  };
})();
"""

_LOGIN = """<!doctype html>
<html lang="de">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Anmelden – Time Reference Monitor</title>
  <style>%(css)s</style>
  <script src="/trm.js"></script>
</head>
<body>
<div class="wrap" style="max-width:440px;">
  <a class="back" href="/">&#8592; Zurück zum Monitor</a>
  <h1>Anmelden</h1>
  <p class="sub">Für System-, Netzwerk- und PTP-Einstellungen</p>
  <form class="card" id="form">
    <div class="field">
      <label for="password">Passwort</label>
      <input id="password" type="password" autocomplete="current-password" maxlength="256" required autofocus/>
    </div>
    <button class="btn btn-primary" id="btnLogin" type="submit">Anmelden</button>
    <div class="msg" id="msg" role="alert"></div>
    <div class="warn-box" id="info" style="display:none"></div>
  </form>
</div>
<script>
(async () => {
  const next = %(next)s;
  const $ = id => document.getElementById(id);
  const show = text => { $('msg').className = 'msg err'; $('msg').textContent = text; };
  $('form').addEventListener('submit', async ev => {
    ev.preventDefault();
    $('btnLogin').disabled = true;
    try {
      const r = await fetch('/api/auth/login', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({password: $('password').value}),
      });
      const d = await r.json();
      if (d.ok) { window.location.href = next; return; }
      show(d.message);
      $('password').select();
    } catch (e) {
      show('Fehler: ' + e.message);
    } finally {
      $('btnLogin').disabled = false;
    }
  });
  const s = await (await fetch('/api/auth/status', {cache: 'no-store'})).json();
  let info = '';
  if (!s.secure) info = 'Anmeldung nur über HTTPS möglich, HTTPS ist auf diesem Gerät nicht aktiv.';
  else if (!s.password_set) info = 'Es ist noch kein Passwort gesetzt. Bitte zuerst am Gerät setzen: auth.py set-password';
  if (info) { $('info').textContent = info; $('info').style.display = 'block'; $('btnLogin').disabled = true; }
})();
</script>
</body>
</html>
"""


def login_html(next_path: str) -> str:
    # "<" escaped so the value cannot close the script element
    return _LOGIN % {"css": _CSS, "next": json.dumps(next_path).replace("<", "\\u003c")}
